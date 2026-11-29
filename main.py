"""
智能错题与分层作业助手 - FastAPI 后端
- GET /          : 返回前端 HTML 页面
- POST /api/run  : 智能路由代理
    * 无图片（纯文字对话）→ 透传到上游 /run（OpenAI 风格 messages，流式透传）
    * 学生 + 图片        → 调用上游 /api/student 错题分析工作流
    * 老师 + 图片        → 调用上游 /api/teacher 批量作业分层工作流
  图片分析工作流返回结构化 JSON，后端格式化为可读文本后按 /run 的
  {messages:[{type:"ai",content:"..."}]} 结构返回，前端无需区分。
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent / ".env")

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from providers import AnalysisContext, OpenAIAnalysisProvider, ProviderError
from providers.teacher_report import normalize_teacher_report
import case_store
import batch_store
import student_store
import practice_store
import auth
import ai_usage
from batch_analysis import router as batch_router
from student_api import router as student_router
from student_stage_review import router as stage_review_router
from admin_api import router as admin_router
from pdf_export import router as pdf_router
from practice_api import router as practice_router
from app_logging import RequestLoggingMiddleware, configure_logging, log_event

# ---------- 配置 ----------
BASE_DIR = Path(__file__).resolve().parent
WEB_DIST = BASE_DIR / "web" / "dist"

COZE_BASE_URL = os.environ.get("COZE_RUN_BASE", "")
COZE_RUN_URL = f"{COZE_BASE_URL}/run" if COZE_BASE_URL else ""
COZE_STUDENT_URL = f"{COZE_BASE_URL}/api/student" if COZE_BASE_URL else ""
COZE_TEACHER_URL = f"{COZE_BASE_URL}/api/teacher" if COZE_BASE_URL else ""
COZE_AUTH_TOKEN = os.environ.get("COZE_RUN_TOKEN", "")
AI_PROVIDER = os.environ.get("AI_PROVIDER", "openai").strip().lower()
# 上游整体超时（分钟级，兼容长对话/图片分析）
UPSTREAM_TIMEOUT = httpx.Timeout(connect=10.0, read=300.0, write=60.0, pool=10.0)

# 图片元信息默认值（上游工作流必填；前端可通过 meta 覆盖）
DEFAULT_SUBJECT = "数学"
DEFAULT_GRADE = "小学"
DEFAULT_CLASS_NAME = "本班"
DEFAULT_HOMEWORK_TOPIC = "本次作业"
MAX_ANALYSIS_IMAGES = 6
MAX_ANALYSIS_BYTES = 10 * 1024 * 1024
DEMO_FALLBACK_ENABLED = os.getenv("DEMO_FALLBACK_ENABLED", "1").strip().lower() not in {
    "0",
    "false",
    "no",
    "off",
}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    await asyncio.to_thread(ai_usage.initialize)
    await batch_store.recover_interrupted()
    await student_store.recover_interrupted()
    await practice_store.recover_interrupted()
    log_event(logging.INFO, "application.started")
    yield


app = FastAPI(title="智能错题与分层作业助手", version="1.0.0", lifespan=lifespan)
app.add_middleware(RequestLoggingMiddleware)
app.include_router(batch_router)
app.include_router(pdf_router)
app.include_router(practice_router)
app.include_router(student_router)
app.include_router(stage_review_router)
app.include_router(admin_router)

app.mount(
    "/assets", StaticFiles(directory=WEB_DIST / "assets", check_dir=False), name="web-assets"
)


@app.post("/api/auth/login")
async def login(request: Request) -> Response:
    try:
        body = await request.json()
        username, password = body.get("username"), body.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            raise ValueError
    except Exception:
        return JSONResponse({"error": "请输入用户名和密码。"}, status_code=400)
    key = f"{request.client.host if request.client else 'unknown'}:{username.strip().lower()}"
    result = await auth.login(username, password, key)
    if result is None:
        return JSONResponse({"error": "用户名或密码错误，或账号已禁用。"}, status_code=401)
    token, user = result
    response = JSONResponse({"user": user})
    auth.set_session_cookie(response, token, secure=auth.COOKIE_SECURE and auth.request_is_secure(request))
    return response


@app.get("/api/auth/me")
async def auth_me(user: dict[str, Any] = Depends(auth.current_user)) -> dict[str, Any]:
    return {"user": user}


@app.post("/api/auth/logout")
async def auth_logout(request: Request) -> Response:
    response = JSONResponse({"ok": True})
    await auth.logout(request, response)
    return response


def _openai_provider() -> OpenAIAnalysisProvider:
    return OpenAIAnalysisProvider()


async def _analyze_images(
    role: str, file_objs: list[dict[str, str]], meta: dict[str, Any], user_note: str
) -> tuple[dict[str, Any] | None, str | None]:
    """统一图片分析入口；比赛版默认 OpenAI，可通过 AI_PROVIDER=coze 兼容旧工作流。"""
    context = AnalysisContext(
        subject=meta.get("subject") or DEFAULT_SUBJECT,
        grade=meta.get("grade") or DEFAULT_GRADE,
        class_name=meta.get("class_name") or DEFAULT_CLASS_NAME,
        homework_topic=meta.get("homework_topic") or user_note or "",
    )
    if AI_PROVIDER in {"openai", "deepseek"}:
        try:
            provider = _openai_provider()
            if role == "teacher":
                result = await provider.analyze_teacher(file_objs, context)
                return {"final_report": result.final_report}, None
            result = await provider.analyze_student(file_objs, context)
            return {"report": result.report}, None
        except ProviderError as exc:
            return None, str(exc)

    if not COZE_BASE_URL or not COZE_AUTH_TOKEN:
        return None, "Coze 未配置，请设置 AI_PROVIDER=openai 或配置 COZE_RUN_BASE / COZE_RUN_TOKEN。"
    url = COZE_TEACHER_URL if role == "teacher" else COZE_STUDENT_URL
    payload = (
        {"homework_images": file_objs, "class_name": context.class_name, "subject": context.subject, "grade": context.grade, "homework_topic": context.homework_topic or DEFAULT_HOMEWORK_TOPIC}
        if role == "teacher"
        else {"images": file_objs, "subject": context.subject, "grade": context.grade}
    )
    return await _call_workflow(url, payload)


# ---------- 基础页面 ----------
@app.get("/")
@app.get("/teacher")
@app.get("/student")
@app.get("/admin")
@app.get("/admin/accounts")
@app.get("/admin/accounts/{account_id}")
@app.get("/admin/usage")
@app.get("/admin/ai-usage")
async def index() -> Response:
    """Serve the React production build without caching its asset manifest."""
    production_index = WEB_DIST / "index.html"
    if not production_index.exists():
        return Response(
            content="Frontend build missing. Run: npm --prefix web ci && npm --prefix web run build",
            status_code=503,
            media_type="text/plain",
        )
    return FileResponse(
        production_index,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/api/cases/demo")
async def create_demo_case(user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    return JSONResponse(await case_store.create_demo_case(user["id"]), status_code=201)


@app.post("/api/cases/analyze")
async def analyze_case(request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    # Bound the request while reading, before JSON/base64 expands it in memory.
    raw_body = bytearray()
    async for chunk in request.stream():
        if len(raw_body) + len(chunk) > MAX_ANALYSIS_BYTES:
            return JSONResponse({"error": "图片数据超过 10 MB，请减少图片数量后重试。"}, status_code=413)
        raw_body.extend(chunk)
    try:
        body = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError):
        return JSONResponse({"error": "请求数据无效"}, status_code=400)
    del raw_body
    if not isinstance(body, dict) or not isinstance(body.get("images"), list):
        return JSONResponse({"error": "请提供图片"}, status_code=400)
    if not 1 <= len(body["images"]) <= MAX_ANALYSIS_IMAGES:
        return JSONResponse({"error": "每次请上传 1 至 6 张作业图片。"}, status_code=400)
    signatures = {
        "data:image/jpeg;base64": (b"\xff\xd8\xff",),
        "data:image/png;base64": (b"\x89PNG\r\n\x1a\n",),
        "data:image/gif;base64": (b"GIF87a", b"GIF89a"),
        "data:image/webp;base64": (b"RIFF",),
    }
    images = []
    for index, img in enumerate(body["images"], 1):
        url = img.get("url") if isinstance(img, dict) else None
        try:
            if not isinstance(url, str):
                raise ValueError
            header, _, encoded = url.partition(",")
            if header not in signatures:
                raise ValueError
            decoded = base64.b64decode(encoded, validate=True)
            if not decoded.startswith(signatures[header]):
                raise ValueError
            if header == "data:image/webp;base64" and decoded[8:12] != b"WEBP":
                raise ValueError
            del decoded
        except (ValueError, binascii.Error):
            return JSONResponse({"error": f"第 {index} 张图片无效，请选择 JPEG、PNG、WebP 或 GIF 图片。"}, status_code=400)
        images.append({"url": url, "file_type": "image"})
    supplied_meta = body.get("meta", {})
    if not isinstance(supplied_meta, dict):
        return JSONResponse({"error": "班级与作业信息格式无效。"}, status_code=400)
    meta = {}
    defaults = {"class_name": DEFAULT_CLASS_NAME, "subject": DEFAULT_SUBJECT,
                "grade": DEFAULT_GRADE, "homework_topic": ""}
    for key, default in defaults.items():
        value = supplied_meta.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            value = body.get(key, default)
        if not isinstance(value, str) or len(value.strip()) > 240:
            return JSONResponse({"error": "班级与作业信息须为不超过 240 字的文字。"}, status_code=400)
        meta[key] = value.strip() or default
    try:
        data, err = await _analyze_images("teacher", images, meta, meta["homework_topic"])
    except Exception:
        data, err = None, "analysis service unavailable"
    if err:
        return await _analysis_fallback_or_error(meta, len(images), user_id=user["id"])
    try:
        report = normalize_teacher_report(
            (data or {}).get("final_report") or data, AnalysisContext(**meta), len(images)
        )
    except ProviderError:
        return await _analysis_fallback_or_error(meta, len(images), user_id=user["id"])
    meta["homework_topic"] = report["class_info"]["homework_topic"]
    case = await case_store.create_case(report, meta, user_id=user["id"])
    return JSONResponse(case, status_code=201)


async def _analysis_fallback_or_error(meta: dict[str, str], image_count: int, *, user_id: str | None = None) -> Response:
    """Return a labelled local demo case when the live provider is unavailable.

    Request validation happens before this helper, so malformed or oversized
    uploads still receive their normal 4xx response. The fallback contains
    only the bundled, synthetic report and trusted request context; provider
    errors are deliberately not returned to the browser.
    """
    if not DEMO_FALLBACK_ENABLED:
        return JSONResponse({"error": "分析服务暂时不可用，请稍后重试。"}, status_code=502)
    try:
        meta = {**meta, "homework_topic": meta.get("homework_topic") or DEFAULT_HOMEWORK_TOPIC}
        report = normalize_teacher_report(
            case_store._demo_report(), AnalysisContext(**meta), image_count
        )
        case = await case_store.create_case(report, meta, source_mode="demo_fallback", user_id=user_id)
    except Exception:
        return JSONResponse({"error": "分析服务暂时不可用，请稍后重试。"}, status_code=502)
    case["fallback"] = True
    case["notice"] = "实时分析暂不可用，已载入演示案例。"
    return JSONResponse(case, status_code=201, headers={"X-Analysis-Source": "demo-fallback"})


@app.get("/api/cases")
async def list_analysis_cases(user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    return JSONResponse({"cases": await case_store.list_cases(user["id"])})


@app.get("/api/cases/{case_id}")
async def get_analysis_case(case_id: str, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    case = await case_store.get_case(case_id, user["id"])
    if not case:
        return JSONResponse({"error": "案例不存在"}, status_code=404)
    return JSONResponse(case)


@app.patch("/api/cases/{case_id}")
async def update_analysis_case(case_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    try:
        body = await request.json()
        report = body.get("report") if isinstance(body, dict) else None
        status = body.get("status", "reviewing") if isinstance(body, dict) else "reviewing"
        if not isinstance(report, dict) or not report:
            raise ValueError("report must be an object")
        case = await case_store.update_case(case_id, report, status, user["id"])
    except (ValueError, TypeError):
        return JSONResponse({"error": "请求数据无效"}, status_code=400)
    if not case:
        return JSONResponse({"error": "案例不存在"}, status_code=404)
    return JSONResponse(case)


@app.post("/api/cases/{case_id}/questions/{tier}/{question_index}/illustration")
async def generate_question_illustration(case_id: str, tier: str, question_index: int, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    """Generate and persist an optional illustration for one reviewed question."""
    if tier not in {"A", "B", "C"} or question_index < 0:
        return JSONResponse({"error": "题目位置无效"}, status_code=400)
    case = await case_store.get_case(case_id, user["id"])
    if not case:
        return JSONResponse({"error": "案例不存在"}, status_code=404)
    report = case.get("report") if isinstance(case.get("report"), dict) else {}
    questions = report.get("layered_homework", {}).get(tier, {}).get("questions", [])
    if not isinstance(questions, list) or question_index >= len(questions):
        return JSONResponse({"error": "题目不存在"}, status_code=404)
    question = questions[question_index]
    if not isinstance(question, dict):
        return JSONResponse({"error": "题目数据无效"}, status_code=400)
    try:
        body = await request.json()
    except Exception:
        body = {}
    prompt = body.get("prompt") if isinstance(body, dict) else None
    if not isinstance(prompt, str) or not prompt.strip():
        prompt = (
            f"为一道{question.get('knowledge_point', '数学')}练习题制作简洁、温暖、适合小学课堂的情境插图。"
            f"题目内容：{question.get('question_content', '')}。"
            "只画帮助理解题意的物体和关系，不生成文字、数字、公式、字母或答案，白色背景，扁平教材插画风。"
        )
    if len(prompt.strip()) > 1200:
        return JSONResponse({"error": "图片描述不能超过 1200 字"}, status_code=400)
    try:
        provider = _openai_provider()
        with ai_usage.scope(task_type="teacher_illustration", task_id=case_id):
            result = await provider.generate_image(prompt.strip(), size="1024x1024", quality="low")
        image_url = result.get("url")
        if not isinstance(image_url, str) and isinstance(result.get("b64_json"), str):
            image_url = "data:image/png;base64," + result["b64_json"]
        if not isinstance(image_url, str) or not image_url or not _is_safe_image_url(image_url):
            raise ProviderError("图片生成结果无效")
    except ProviderError:
        return JSONResponse({"error": "图片生成暂时不可用，请稍后重试。"}, status_code=502)
    saved = await case_store.attach_question_illustration(
        case_id, tier, question_index, image_url, user["id"]
    )
    if not saved:
        return JSONResponse({"error": "案例不存在"}, status_code=404)
    return JSONResponse({"case": saved, "illustration_url": image_url, "notice": "情境插图已生成"})


def _is_safe_image_url(value: str) -> bool:
    """Allow only hosted HTTP(S) images or inline PNG/JPEG data URLs."""
    if value.startswith(("data:image/png;base64,", "data:image/jpeg;base64,")):
        return len(value) <= 4 * 1024 * 1024
    parsed = urlparse(value)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


@app.delete("/api/cases/{case_id}/questions/{tier}/{question_index}/illustration")
async def remove_question_illustration(case_id: str, tier: str, question_index: int, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    if tier not in {"A", "B", "C"} or question_index < 0:
        return JSONResponse({"error": "题目位置无效"}, status_code=400)
    saved = await case_store.attach_question_illustration(case_id, tier, question_index, None, user["id"])
    if not saved:
        return JSONResponse({"error": "案例或题目不存在"}, status_code=404)
    return JSONResponse({"case": saved, "notice": "情境插图已移除"})


# ---------- 工具函数 ----------
def _auth_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {COZE_AUTH_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        "Accept-Encoding": "gzip",
    }


def _extract_text_from_messages(body: Any) -> str:
    """从前端请求中提取用户文字（兼容 messages 数组 / query 字段 / 多模态 content）。"""
    if not isinstance(body, dict):
        return ""
    messages = body.get("messages")
    if isinstance(messages, list) and messages:
        last = messages[-1]
        if isinstance(last, dict):
            content = last.get("content")
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):  # 多模态
                parts = [
                    p.get("text", "")
                    for p in content
                    if isinstance(p, dict) and p.get("type") == "text"
                ]
                return " ".join(p for p in parts if p).strip()
    q = body.get("query")
    return q.strip() if isinstance(q, str) else ""


def _pct(value: Any) -> str:
    if value is None:
        return "—"
    try:
        return f"{round(float(value) * 100)}%"
    except (TypeError, ValueError):
        return str(value)


# ---- 学生分层：统一为教师视角 A=学有余力 / B=中等水平 / C=基础薄弱 ----
# 展示顺序（也是人数统计、分层作业的输出顺序）：A(学有余力)、B(中等水平)、C(基础薄弱)
TIER_OUTPUT_ORDER: tuple[str, ...] = ("A", "B", "C")
TIER_DISPLAY: dict[str, dict[str, str]] = {
    "A": {"name": "学有余力", "desc": "面向掌握较好的学生，侧重拓展提升、综合应用"},
    "B": {"name": "中等水平", "desc": "面向中等水平的学生，侧重巩固提升、举一反三"},
    "C": {"name": "基础薄弱", "desc": "面向基础薄弱的学生，侧重夯实基础、过关练习"},
}
# 语义关键词：根据上游各层 label / target_description 文本判断它真正属于哪一档
_TIER_KEYWORDS: dict[str, tuple[str, ...]] = {
    "A": (  # 学有余力 / 拓展挑战
        "拓展提升", "拓展挑战", "拓展", "挑战", "拔高", "提优", "培优",
        "优秀", "学霸", "能力强", "学有余力", "综合应用", "举一反三", "创新",
    ),
    "B": (  # 中等水平 / 巩固提升
        "能力提升", "巩固提升", "巩固强化", "中等", "稳步", "提升", "强化",
        "熟练", "综合练习", "基础练习", "巩固基础", "巩固",
    ),
    "C": (  # 基础薄弱 / 夯实基础
        "基础巩固", "夯实", "基础", "薄弱", "补差", "过关", "达标",
        "入门", "简单应用", "基本概念", "基本练习",
    ),
}


def _classify_tier(*texts: Any) -> str | None:
    """根据一段或多段文本（如上游 label、目标描述）判断其属于 A/B/C 哪一档；无法判断返回 None。"""
    joined = " ".join(str(t) for t in texts if t)
    if not joined:
        return None
    best_tier: str | None = None
    best_score = 0
    for tier in TIER_OUTPUT_ORDER:
        score = 0
        for kw in _TIER_KEYWORDS[tier]:
            if kw and kw in joined:
                # 更长更具体的关键词权重更高
                score += len(kw)
        if score > best_score:
            best_score = score
            best_tier = tier
    return best_tier


def _map_tier_keys(blocks: dict[str, Any]) -> dict[str, Any]:
    """
    把上游的 A/B/C 三块（学生分层或分层作业）按语义映射到教师视角的 A/B/C。
    上游约定可能与教师视角相反（上游 A=基础巩固、C=拓展挑战）。
    若语义识别齐全且无冲突则采用识别结果；否则回退为「字母反转」兜底，
    保证三块都有归属且不重复。
    返回：{out_tier: block} 顺序按 TIER_OUTPUT_ORDER。
    """
    if not isinstance(blocks, dict):
        return {}
    mapping: dict[str, Any] = {}
    unknown: list[str] = []
    for key in ("A", "B", "C"):
        blk = blocks.get(key)
        if not blk:
            continue
        if not isinstance(blk, dict):
            unknown.append(key)
            continue
        tier = _classify_tier(blk.get("label"), blk.get("target_description"), blk.get("tier_label"))
        if tier and tier not in mapping:
            mapping[tier] = blk
        elif tier and tier in mapping:
            unknown.append(key)  # 识别冲突，稍后兜底
        else:
            unknown.append(key)
    # 若三块未能齐全归位，使用字母反转兜底（上游 A/C 语义与教师视角相反的常见情况）
    if set(mapping.keys()) != set(TIER_OUTPUT_ORDER) or unknown:
        mapping = {}
        for i, key in enumerate(("C", "B", "A")):  # 上游 A 基础 -> 教师 C；上游 C 拓展 -> 教师 A
            out = TIER_OUTPUT_ORDER[i]
            blk = blocks.get(key)
            if blk:
                mapping[out] = blk
    # 按输出顺序返回
    return {t: mapping.get(t) for t in TIER_OUTPUT_ORDER}


def _as_int(value: Any) -> int:
    """尽力把上游返回的人数/数字转成 int，失败返回 0。"""
    try:
        if value is None:
            return 0
        return int(round(float(value)))
    except (TypeError, ValueError):
        return 0


def _clean_stem(raw: Any) -> str:
    """上游 stem 偶尔是嵌套的 JSON 字符串（含转义），尝试提取真正的题干。"""
    if not isinstance(raw, str):
        return str(raw or "")
    s = raw.strip()
    # 形如 {\n  "question_st...": "....", ...} 的脏数据
    if s.startswith("{") and ("question" in s or "stem" in s):
        import json as _json
        import re as _re

        try:
            obj = _json.loads(s)
            if isinstance(obj, dict):
                for key in ("question_stem", "stem", "question", "题目", "content"):
                    if obj.get(key):
                        return str(obj[key]).strip()
        except Exception:
            m = _re.search(r'"(?:question_stem?|stem|question)"\s*:\s*"([^"]+)"', s)
            if m:
                return m.group(1).encode("utf-8").decode("unicode_escape", errors="ignore")
    return s


def _format_student_report(data: dict[str, Any]) -> str:
    """把 /api/student 的结构化错题报告格式化为可读 Markdown 文本。"""
    report = data.get("report", data)
    lines: list[str] = ["📚 错题分析报告", ""]

    # 题目信息
    oq = report.get("original_question") or {}
    stem = _clean_stem(oq.get("stem")) if oq.get("stem") else ""
    student_answer = oq.get("student_answer") or ""
    correct_answer = oq.get("correct_answer") or ""
    subject = report.get("subject") or DEFAULT_SUBJECT
    grade = report.get("grade") or DEFAULT_GRADE
    lines.append(f"**学科 / 年级**：{subject} · {grade}")
    if stem:
        lines.append(f"**题目**：{stem}")
    if student_answer:
        lines.append(f"**你的答案**：{student_answer}")
    if correct_answer:
        lines.append(f"**正确答案**：{correct_answer}")
    lines.append("")

    # 错因分析
    err = report.get("error_analysis") or {}
    kps = err.get("knowledge_points") or []
    if kps:
        lines.append("### 🔍 考察知识点")
        for kp in kps:
            lines.append(f"- {kp}")
        lines.append("")
    if err.get("error_type"):
        lines.append(f"**错误类型**：{err.get('error_type')}")
    if err.get("error_detail"):
        lines.append("")
        lines.append("### ❌ 错因分析")
        lines.append(str(err.get("error_detail")))
        lines.append("")

    # 学习建议
    suggestions = report.get("learning_suggestions") or []
    if suggestions:
        lines.append("### 💡 学习建议")
        for i, s in enumerate(suggestions, 1):
            lines.append(f"{i}. {s}")
        lines.append("")

    # 变式练习
    similar = report.get("similar_questions") or []
    if similar:
        lines.append("### ✏️ 变式练习")
        for q in similar:
            idx = q.get("index", "")
            question = q.get("question", "")
            answer = q.get("answer", "")
            lines.append(f"**{idx}. {question}**")
            if q.get("options"):
                for opt in q["options"]:
                    lines.append(f"   {opt}")
            if answer:
                lines.append(f"   参考答案：{answer}")
            if q.get("explanation"):
                lines.append(f"   解析：{q['explanation']}")
            lines.append("")

    return "\n".join(lines).strip() or "图片分析完成，但未获取到详细内容。"


def _mentions_shape(text: str) -> bool:
    """题干是否核心涉及需要配图的几何图形（用于判断是否生成示意图）。"""
    t = text or ""
    return any(k in t for k in (
        "直角三角形", "等腰三角形", "三角形", "平行四边形", "梯形",
        "正方形", "长方形", "矩形", "圆",
    ))


def _geo_figure_svg(text: str) -> str:
    """根据几何题题干关键词，返回对应的内联 SVG 示意图（无匹配返回空串）。"""
    t = text or ""
    # 统一配色与画布
    S = '#4f46e5'   # 主线条（靛蓝）
    M = '#ef4444'   # 辅助标记（红）
    stroke = f'stroke="{S}" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round"'
    lbl = f'fill="{S}" font-size="15" font-family="serif" font-style="italic" text-anchor="middle"'
    head = '<svg viewBox="0 0 200 140" width="200" height="140" xmlns="http://www.w3.org/2000/svg" style="max-width:220px;height:auto;display:block;margin:6px 0;">'
    tail = '</svg>'

    def poly(pts: str) -> str:
        return f'<polygon points="{pts}" {stroke}/>'

    if "直角三角形" in t:
        return (head + poly("30,120 165,120 30,35")
                + f'<path d="M30 105 L45 105 L45 120" stroke="{M}" stroke-width="1.6" fill="none"/>'
                + f'<text x="22" y="132" {lbl}>A</text><text x="172" y="128" {lbl}>B</text>'
                + f'<text x="24" y="30" {lbl}>C</text>' + tail)
    if "等腰三角形" in t or "等边三角形" in t or "正三角形" in t:
        return (head + poly("35,120 165,120 100,32")
                + f'<text x="30" y="132" {lbl}>A</text><text x="172" y="132" {lbl}>B</text>'
                + f'<text x="100" y="26" {lbl}>C</text>' + tail)
    if "三角形" in t:
        return (head + poly("30,120 175,120 125,34")
                + f'<text x="24" y="132" {lbl}>A</text><text x="182" y="130" {lbl}>B</text>'
                + f'<text x="128" y="28" {lbl}>C</text>' + tail)
    if "平行四边形" in t:
        return (head + poly("55,120 175,120 145,38 25,38")
                + f'<text x="42" y="132" {lbl}>A</text><text x="184" y="132" {lbl}>B</text>'
                + f'<text x="156" y="34" {lbl}>C</text><text x="14" y="34" {lbl}>D</text>' + tail)
    if "梯形" in t:
        return (head + poly("40,120 165,120 130,46 82,46")
                + f'<text x="34" y="132" {lbl}>A</text><text x="172" y="132" {lbl}>B</text>'
                + f'<text x="136" y="42" {lbl}>C</text><text x="74" y="42" {lbl}>D</text>' + tail)
    if "正方形" in t:
        return (head + f'<rect x="52" y="28" width="88" height="88" {stroke}/>'
                + f'<text x="44" y="124" {lbl}>A</text><text x="148" y="124" {lbl}>B</text>'
                + f'<text x="148" y="24" {lbl}>C</text><text x="44" y="24" {lbl}>D</text>' + tail)
    if "长方形" in t or "矩形" in t:
        return (head + f'<rect x="32" y="48" width="138" height="64" {stroke}/>'
                + f'<text x="24" y="120" {lbl}>A</text><text x="178" y="120" {lbl}>B</text>'
                + f'<text x="178" y="44" {lbl}>C</text><text x="24" y="44" {lbl}>D</text>' + tail)
    if "圆" in t:
        return (head + f'<circle cx="100" cy="70" r="46" {stroke}/>'
                + f'<line x1="100" y1="70" x2="146" y2="70" stroke="{M}" stroke-width="1.6" stroke-dasharray="4 3"/>'
                + f'<circle cx="100" cy="70" r="2.4" fill="{S}"/>'
                + f'<text x="94" y="62" {lbl}>O</text><text x="126" y="64" {lbl}>r</text>' + tail)
    if "角平分" in t or ("角" in t and ("°" in t or "度" in t)):
        return (head
                + f'<line x1="40" y1="112" x2="175" y2="104" {stroke}/>'
                + f'<line x1="40" y1="112" x2="150" y2="30" {stroke}/>'
                + f'<line x1="40" y1="112" x2="168" y2="60" stroke="{M}" stroke-width="1.8" stroke-dasharray="5 4"/>'
                + f'<path d="M70 110 A32 32 0 0 0 66 92" stroke="{M}" stroke-width="1.6" fill="none"/>'
                + f'<text x="30" y="126" {lbl}>O</text>' + tail)
    return ""


def _split_counts(raw: list[int], total: int) -> list[int]:
    """把各层原始人数按比例换算为整数，保证之和等于 total（最大余数法）。"""
    if total <= 0 or not raw or sum(raw) <= 0:
        return raw
    src = sum(raw)
    if src == total:
        return raw
    exact = [c * total / src for c in raw]
    base = [int(x) for x in exact]
    rem = total - sum(base)
    order = sorted(range(len(raw)), key=lambda i: exact[i] - base[i], reverse=True)
    for i in order[:rem]:
        base[i] += 1
    return base


def _format_teacher_report(data: dict[str, Any], image_count: int = 0) -> str:
    """把 /api/teacher 的结构化班级分层报告格式化为可读 Markdown 文本。"""
    fr = data.get("final_report", data)
    lines: list[str] = []

    title = fr.get("report_title") or "班级学情分析报告"
    lines.append(f"👨‍🏫 {title}")
    lines.append("")

    info = fr.get("class_info") or {}
    if info:
        lines.append(
            f"**班级**：{info.get('class_name','')} · "
            f"{info.get('grade','')} · {info.get('subject','')} · "
            f"作业主题：{info.get('homework_topic','')}"
        )
        lines.append("")

    # 总体数据（学生人数以实际上传的作业图片数为准：一张作业即一名学生）
    overview = fr.get("overall_data_overview") or {}
    total_students = image_count or _as_int(overview.get("total_students")) or 0
    if overview or total_students:
        lines.append("### 📊 总体数据")
        lines.append(f"- 学生人数：{total_students or '-'}（按上传作业份数统计）")
        if "accuracy_rate" in overview:
            lines.append(f"- 正确率：{_pct(overview.get('accuracy_rate'))}")
        if "average_score" in overview:
            average_score = overview.get("average_score")
            lines.append(f"- 平均分：{average_score if average_score is not None else '—'}")
        hfe = overview.get("high_frequency_errors") or []
        if hfe:
            lines.append("- 高频错误：")
            for e in hfe:
                lines.append(
                    f"  - {e.get('knowledge_point','')}（错误率 {_pct(e.get('error_rate'))}）"
                    f"{('：' + e.get('common_error_type','')) if e.get('common_error_type') else ''}"
                )
        lines.append("")

    # 薄弱知识点
    weak = fr.get("weak_knowledge_points_ranking") or []
    if weak:
        lines.append("### ⚠️ 薄弱知识点排行")
        for i, w in enumerate(weak, 1):
            lines.append(f"{i}. {w.get('knowledge_point','')}（错误率 {_pct(w.get('error_rate'))}）")
            for te in (w.get("typical_errors") or []):
                lines.append(f"   - 典型错误：{te}")
        lines.append("")

    # 学生分层（只显示各层人数，不列姓名；A=学有余力 / B=中等水平 / C=基础薄弱；人数之和=学生总数）
    # 上游 A/B/C 语义可能与教师视角相反，按文本语义重映射
    tiers = _map_tier_keys(fr.get("student_tier_list") or {})
    if tiers:
        lines.append("### 👥 学生分层")
        raw_counts: list[int] = []
        for out in TIER_OUTPUT_ORDER:
            t = tiers.get(out) or {}
            names = t.get("student_names") or []
            raw_counts.append(_as_int(t.get("student_count")) or len(names))
        counts = _split_counts(raw_counts, total_students) if (total_students and sum(raw_counts) > 0) else raw_counts
        for idx, out in enumerate(TIER_OUTPUT_ORDER):
            n = counts[idx] if idx < len(counts) else 0
            lines.append(f"- **{out} 层 · {TIER_DISPLAY[out]['name']}**：{n} 人")
        lines.append("")

    # 分层作业（图形类题目自动配图；层级同样重映射为 教师视角 A/B/C）
    homework = _map_tier_keys(fr.get("layered_homework") or {})
    if homework:
        lines.append("### 📝 分层作业建议")
        for out in TIER_OUTPUT_ORDER:
            h = homework.get(out) or {}
            if not h:
                continue
            disp = TIER_DISPLAY[out]
            lines.append("")
            lines.append(f"**{out} 层 · {disp['name']}**")
            lines.append(f"> {disp['desc']}")
            qnum = 0
            for q in (h.get("questions") or [])[:3]:
                qnum += 1
                content = (q.get("question_content") or q.get("question") or "").strip()
                qtype = str(q.get("question_type") or "").strip()
                num = q.get("question_number") or qnum
                label = f"第 {num} 题" + (f" · {qtype}" if qtype else "")
                lines.append("")
                lines.append(f"**{label}**")
                lines.append("")
                lines.append(content)
                # 选择题选项：上游放在 options 数组中，需单独渲染，否则只显示题干没有 A/B/C/D
                opts = q.get("options") or []
                if isinstance(opts, list) and any(str(o).strip() for o in opts):
                    lines.append("")
                    for opt in opts:
                        opt = str(opt).strip()
                        if opt:
                            lines.append(f"- {opt}")
                # 图形题自动配图（仅图形辨析类选择题，避免填空题/解答题误配图）
                fig = ""
                if "选择" in qtype and _mentions_shape(content):
                    fig = _geo_figure_svg(content) or ""
                if fig:
                    lines.append("")
                    lines.append(fig)
                # 答案 + 解析
                ans = str(q.get("answer") or "").strip()
                analysis = str(q.get("analysis") or "").strip()
                if ans or analysis:
                    lines.append("")
                    segs: list[str] = []
                    if ans:
                        segs.append(f"**答案：{ans}**")
                    if analysis:
                        segs.append(f"**解析：**{analysis}")
                    for i, seg in enumerate(segs):
                        if i > 0:
                            lines.append(">")
                        lines.append(f"> {seg}")
                lines.append("")
            lines.append("")

    # 教学建议
    suggestions = fr.get("teaching_suggestions") or []
    if suggestions:
        lines.append("### 🎯 教学建议")
        for i, s in enumerate(suggestions, 1):
            lines.append(f"{i}. {s}")
        lines.append("")

    return "\n".join(lines).strip() or "作业分析完成，但未获取到详细内容。"


async def _call_workflow(
    url: str, upstream_payload: dict[str, Any]
) -> tuple[dict[str, Any] | None, str | None]:
    """调用图片分析工作流，返回 (解析后的JSON, 错误信息)。成功时错误为 None。

    对网络抖动 / 网关 5xx / 超时自动重试（WORKFLOW_MAX_ATTEMPTS 次）；
    4xx 业务错误不重试。
    """
    max_attempts = int(os.getenv("WORKFLOW_MAX_ATTEMPTS", "3"))
    last_err = "图片分析失败，请稍后重试。"
    for attempt in range(1, max_attempts + 1):
        try:
            async with httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT) as client:
                resp = await client.post(url, json=upstream_payload, headers=_auth_headers())
        except httpx.TimeoutException:
            last_err = "图片分析超时，已自动重试，请稍候。"
            if attempt < max_attempts:
                await asyncio.sleep(1.5 * attempt)
                continue
            return None, "图片分析耗时较长导致超时，请减少图片数量后重试。"
        except httpx.RequestError as exc:
            last_err = f"图片分析服务暂时不可用：{exc}"
            if attempt < max_attempts:
                await asyncio.sleep(1.5 * attempt)
                continue
            return None, last_err

        # 网关 / 服务端错误（5xx）可重试；4xx 为业务参数错误，直接返回
        if resp.status_code >= 500 and attempt < max_attempts:
            last_err = f"图片分析服务繁忙（HTTP {resp.status_code}），已自动重试。"
            await asyncio.sleep(1.5 * attempt)
            continue

        if resp.status_code != 200:
            detail = ""
            try:
                err = resp.json().get("detail", {})
                detail = err.get("error_message", "") if isinstance(err, dict) else str(err)
            except Exception:
                detail = resp.text[:200]
            return None, "图片分析失败，请稍后重试。" + (f"（{detail[:200]}）" if detail else "")

        try:
            return resp.json(), None
        except Exception:
            last_err = "图片分析结果解析失败，请稍后重试。"
            if attempt < max_attempts:
                await asyncio.sleep(1.0)
                continue
            return None, last_err

    return None, last_err


# ---------- 主入口 ----------
@app.post("/api/run")
async def api_run(request: Request, user: dict[str, Any] = Depends(auth.current_user)) -> Response:
    """智能路由：有图走图片分析工作流，无图走对话流。"""
    if user["account_type"] == "admin":
        return JSONResponse({"error": "管理员请使用管理后台。"}, status_code=403)
    try:
        body = await request.json()
    except Exception:
        body = {}

    images = body.get("images") if isinstance(body, dict) else None
    images = images if isinstance(images, list) else []
    role = (body.get("role") if isinstance(body, dict) else "") or "student"
    meta = body.get("meta") if isinstance(body, dict) else None
    meta = meta if isinstance(meta, dict) else {}
    text = _extract_text_from_messages(body)

    # 去掉身份声明前缀，仅保留用户实际输入作为可选描述
    user_note = text
    for marker in ("\n\n",):
        if marker in user_note:
            user_note = user_note.split(marker, 1)[1].strip()
    user_note = user_note or text

    # ---- 有图片：走专用图片分析工作流 ----
    if images:
        file_objs = [
            {"url": img.get("url"), "file_type": img.get("file_type", "image")}
            for img in images
            if isinstance(img, dict) and img.get("url")
        ]
        if not file_objs:
            return JSONResponse(
                {"messages": [{"type": "ai", "content": "未检测到有效图片，请重新上传。"}]},
                status_code=200,
            )

        if role == "teacher":
            if user["account_type"] != "teacher":
                return JSONResponse({"error": "当前账号无权使用教师分析。"}, status_code=403)
            data, err = await _analyze_images(role, file_objs, meta, user_note)
            if err:
                if DEMO_FALLBACK_ENABLED:
                    fallback = normalize_teacher_report(
                        case_store._demo_report(),
                        AnalysisContext(
                            subject=meta.get("subject") or DEFAULT_SUBJECT,
                            grade=meta.get("grade") or DEFAULT_GRADE,
                            class_name=meta.get("class_name") or DEFAULT_CLASS_NAME,
                            homework_topic=meta.get("homework_topic") or user_note or DEFAULT_HOMEWORK_TOPIC,
                        ),
                        len(file_objs),
                    )
                    content = "⚠️ 实时分析暂不可用，已载入演示报告。\n\n" + _format_teacher_report(
                        {"final_report": fallback}, image_count=len(file_objs)
                    )
                else:
                    content = "教师分析暂时不可用，请稍后重试。"
            else:
                content = _format_teacher_report(data or {}, image_count=len(file_objs))
            return JSONResponse({"messages": [{"type": "ai", "content": content}]}, status_code=200)
        else:
            if user["account_type"] != "student":
                return JSONResponse({"error": "当前账号无权使用学生分析。"}, status_code=403)
            data, err = await _analyze_images(role, file_objs, meta, user_note)
            if err:
                content = err
            else:
                content = _format_student_report(data or {})
                # ---- 学生错题入库（供教师端「班级错题板」汇总）----
                class_name = (meta.get("class_name") or "").strip()
                student_name = (meta.get("student_name") or "").strip()
                if class_name and student_name and isinstance(data, dict):
                    try:
                        import db as _db

                        fields = _db.extract_student_fields(data)
                        # 题干再走一遍清洗，去除嵌套 JSON
                        if fields.get("question_stem"):
                            fields["question_stem"] = _clean_stem(fields["question_stem"])
                        record = {
                            "user_id": user["id"],
                            "class_name": class_name,
                            "student_name": student_name,
                            "subject": fields.get("subject") or meta.get("subject") or DEFAULT_SUBJECT,
                            "grade": fields.get("grade") or meta.get("grade") or DEFAULT_GRADE,
                            "question_stem": fields.get("question_stem") or "",
                            "knowledge_point": fields.get("knowledge_point") or "",
                            "error_reason": fields.get("error_reason") or "",
                            "suggestion": fields.get("suggestion") or "",
                            "report_md": content,
                        }
                        await _db.insert_wrong_question(record)
                    except Exception as exc:  # noqa: BLE001
                        print(f"[run] save wrong question failed: {exc}")
            return JSONResponse({"messages": [{"type": "ai", "content": content}]}, status_code=200)

    # ---- 无图片：透传对话 /run（流式）----
    if not COZE_RUN_URL or not COZE_AUTH_TOKEN:
        return JSONResponse(
            {"error": "文字对话暂未配置上游服务；请上传作业，或配置 AI_PROVIDER / COZE_RUN_TOKEN。", "messages": []},
            status_code=503,
        )
    headers = {
        "Authorization": f"Bearer {COZE_AUTH_TOKEN}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream, application/json",
        "Accept-Encoding": "gzip",
    }
    url = COZE_RUN_URL
    if request.url.query:
        url = f"{url}?{request.url.query}"

    try:
        client = httpx.AsyncClient(timeout=UPSTREAM_TIMEOUT)
        upstream = await client.send(
            client.build_request("POST", url, content=await request.body(), headers=headers),
            stream=True,
        )
    except httpx.RequestError as exc:
        return JSONResponse(
            {"error": f"上游请求失败: {exc}", "messages": []}, status_code=502
        )

    async def stream_proxy() -> Any:
        try:
            async for chunk in upstream.aiter_bytes():  # httpx 自动解压 gzip
                yield chunk
        finally:
            await upstream.aclose()
            await client.aclose()

    resp_headers: dict[str, str] = {}
    for key in ("content-type", "cache-control"):
        val = upstream.headers.get(key)
        if val:
            resp_headers[key] = val

    return StreamingResponse(
        stream_proxy(),
        status_code=upstream.status_code,
        headers=resp_headers,
        media_type=upstream.headers.get("content-type"),
    )


# ---------- 班级错题板（教师端）----------
@app.get("/api/class-board")
async def class_board(request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    """
    教师端「班级错题板」数据：按班级 + 学科聚合学生错题。
    查询参数：class_name（必填，需与学生端填写的班级一致）、subject（学科，与学生端一致才同步）
    返回：{overall, students, top_questions} 或 {empty:true, reason}
    """
    class_name = (request.query_params.get("class_name") or "").strip()
    subject = (request.query_params.get("subject") or "").strip()
    if not class_name:
        return JSONResponse(
            {"empty": True, "reason": "请先填写或选择班级名称。"}, status_code=200
        )
    try:
        import db as _db

        result = await _db.fetch_class_board(class_name, subject, user_id=user["id"])
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            {"empty": True, "reason": f"错题板数据读取失败：{exc}"}, status_code=200
        )
    return JSONResponse(result, status_code=200)


@app.get("/api/student-questions")
async def student_questions(request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> Response:
    """
    某班级某学生（+学科）的全部错题完整报告（教师端点击学生姓名查看）。
    查询参数：class_name、student_name（均必填）、subject（学科，可选）
    返回：{class_name, student_name, total, questions:[{...report_md...}]} 或 {empty:true,reason}
    """
    class_name = (request.query_params.get("class_name") or "").strip()
    student_name = (request.query_params.get("student_name") or "").strip()
    subject = (request.query_params.get("subject") or "").strip()
    if not class_name or not student_name:
        return JSONResponse(
            {"empty": True, "reason": "缺少班级名称或学生姓名。"}, status_code=200
        )
    try:
        import db as _db

        result = await _db.fetch_student_questions(class_name, student_name, subject, user_id=user["id"])
    except Exception as exc:  # noqa: BLE001
        return JSONResponse(
            {"empty": True, "reason": f"学生错题报告读取失败：{exc}"}, status_code=200
        )
    if not result.get("questions"):
        return JSONResponse(
            {"empty": True, "reason": "该学生暂无错题记录", **result}, status_code=200
        )
    return JSONResponse(result, status_code=200)
