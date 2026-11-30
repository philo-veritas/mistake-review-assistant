"""Small, resumable requests for class homework batches.

Each uploaded image is one page item. With several pages per submission the
pages are graded independently and grouped by the student ID in their header.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import weakref
from collections import Counter
from time import monotonic
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import batch_store
import auth
import ai_usage
from app_logging import exception_details, log_event
from providers import AnalysisContext, OpenAIAnalysisProvider
from providers.protocol import ProviderConfigurationError, ProviderError, ProviderResponseError
from providers.batch_report import (
    MAX_PAGES,
    aggregate_results,
    build_submissions,
    normalize_student_id,
    page_count_warning,
    template_alignment,
    template_candidates,
)
from providers.openai_provider import assemble_aligned_report

router = APIRouter(prefix="/api/analysis-jobs")
MAX_FILES = 300
MAX_BATCH_SIZE = 4
MAX_PROBE_SIZE = 6
UPLOAD_MODES = ("ordered", "unordered")
MAX_MANIFEST_BYTES = 256 * 1024
REPORT_PARTS = ("A", "B", "C", "suggestions")
MAX_IMAGE_BYTES = 1_000_000
MAX_BODY_BYTES = 10 * 1024 * 1024
MODEL_SLOTS = asyncio.Semaphore(2)
_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


class Metadata(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)
    class_name: str = Field(min_length=1, max_length=240)
    subject: str = Field(default="数学", min_length=1, max_length=240)
    grade: str = Field(default="六年级", min_length=1, max_length=240)
    homework_topic: str = Field(default="", max_length=240)


def _provider() -> OpenAIAnalysisProvider:
    return OpenAIAnalysisProvider()


def _failure_reason(exc: ProviderError, *, template_ready: bool, unordered: bool = False) -> str:
    if isinstance(exc, ProviderConfigurationError):
        return "分析服务未配置，请检查服务端模型凭证。"
    if exc.code == "timeout":
        return "模型响应超时，请重试本批作业。"
    if exc.code == "network_error":
        return "连接模型服务时中断，请稍后重试本批作业。"
    if exc.status_code in {500, 502, 503, 504}:
        return f"模型服务暂时不可用（HTTP {exc.status_code}），请稍后重试。"
    if exc.status_code in {401, 403}:
        return "模型服务鉴权失败，请检查服务端 API 凭证或权限。"
    if exc.status_code == 429:
        return "模型服务限流或额度受限，请稍后重试并检查服务端日志。"
    if exc.code == "truncated_response":
        return "模型输出被截断，请重试本批作业。"
    if isinstance(exc, ProviderResponseError):
        if template_ready:
            return "本批识别结果不完整，请重试。"
        return ("这组图片未能建立完整题目模板，将改用其他学生的页面。" if unordered
                else "无法建立完整题目模板，请替换模板图片或将其排除。")
    return "分析服务暂不可用，请重试。"


def _lock(job_id: str) -> asyncio.Lock:
    lock = _locks.get(job_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[job_id] = lock
    if lock.locked():
        raise HTTPException(409, "这份作业正在处理，请等待当前请求完成。")
    return lock


def _with_counts(job: dict[str, Any]) -> dict[str, Any]:
    counts = Counter(item["status"] for item in job["items"])
    return {**job, "counts": {"total": len(job["items"]), **{
        key: counts[key] for key in ("pending", "processing", "valid", "needs_review", "failed", "excluded")
    }}}


def _public(job: dict[str, Any]) -> dict[str, Any]:
    pages = job.get("pages_per_submission", 1)
    probing = not job["template"] and job.get("upload_mode") == "unordered"
    return {
        **_with_counts(job),
        "upload_mode": job.get("upload_mode", "ordered"),
        "template_candidates": template_candidates(job["items"], pages, job.get("template_attempts", [])) if probing else [],
        "page_count_warning": page_count_warning(job["items"], pages) if pages > 1 else "",
    }


async def _get(job_id: str, user_id: str | None = None) -> dict[str, Any]:
    job = await batch_store.get(job_id, user_id)
    if job is None:
        raise HTTPException(404, "分析任务不存在。")
    return job


def _editable(job: dict[str, Any]) -> None:
    if job["status"] == "completed":
        raise HTTPException(409, "该任务已生成报告，请新建分析。")


async def _body(request: Request, limit: int = MAX_BODY_BYTES) -> dict[str, Any]:
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > limit:
            raise HTTPException(413, "本批图片超过 10 MiB，请减少本批数量或压缩图片。")
        raw.extend(chunk)
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(400, "请求数据无效。") from None
    if not isinstance(data, dict):
        raise HTTPException(400, "请求数据无效。")
    return data


def _image(value: Any) -> str:
    signatures = {
        "data:image/jpeg;base64": (b"\xff\xd8\xff",),
        "data:image/png;base64": (b"\x89PNG\r\n\x1a\n",),
        "data:image/webp;base64": (b"RIFF",),
    }
    try:
        if not isinstance(value, str):
            raise ValueError
        header, _, encoded = value.partition(",")
        if header not in signatures:
            raise ValueError
        decoded = base64.b64decode(encoded, validate=True)
        if not decoded.startswith(signatures[header]):
            raise ValueError
        if header == "data:image/webp;base64" and decoded[8:12] != b"WEBP":
            raise ValueError
    except (ValueError, binascii.Error):
        raise HTTPException(400, "图片无效，请选择 JPEG、PNG 或 WebP 图片。") from None
    if len(decoded) > MAX_IMAGE_BYTES:
        raise HTTPException(413, "单张上传图片不能超过 1 MB，请压缩后重试。")
    return value


def _number(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError
    return float(value)


def _tier_rule(value: Any) -> dict[str, float]:
    if value is None:
        return {}
    try:
        if not isinstance(value, dict):
            raise ValueError
        rule = {"A_min": _number(value["A_min"]), "C_below": _number(value["C_below"])}
        if not 0 < rule["C_below"] <= rule["A_min"] <= 1:
            raise ValueError
    except (KeyError, ValueError):
        raise HTTPException(400, "分层阈值无效：需满足 0 < C 层上限 ≤ A 层下限 ≤ 100%。") from None
    return rule


@router.post("", status_code=201)
async def create_job(request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    data = await _body(request, MAX_MANIFEST_BYTES)
    try:
        meta = Metadata.model_validate(data.get("meta")).model_dump()
        files = data.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
            raise ValueError
        names = [file.get("name") if isinstance(file, dict) else None for file in files]
        if any(not isinstance(name, str) or not name.strip() or len(name) > 240 for name in names):
            raise ValueError
    except (ValidationError, ValueError):
        raise HTTPException(400, f"请填写班级信息，并选择 1 至 {MAX_FILES} 张作业图片。") from None
    pages = data.get("pages_per_submission", 1)
    if type(pages) is not int or not 1 <= pages <= MAX_PAGES:
        raise HTTPException(400, f"每份作业页数需为 1 至 {MAX_PAGES}。")
    if len(names) < pages:
        raise HTTPException(400, f"图片数量少于每份页数，至少需要 {pages} 张。")
    rule = _tier_rule(data.get("tier_rule"))
    mode = data.get("upload_mode", "ordered")
    if mode not in UPLOAD_MODES:
        raise HTTPException(400, "上传方式无效。")
    # With one page per submission any image can define the template.
    mode = mode if pages > 1 else "ordered"
    job = await batch_store.create(meta, names, user["id"], pages_per_submission=pages, tier_rule=rule, upload_mode=mode)
    log_event(logging.INFO, "batch.created", job_id=job["id"], image_count=len(names), page_count=pages, upload_mode=mode)
    return _public(job)


@router.get("/{job_id}")
async def get_job(job_id: str, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    return _public(await _get(job_id, user["id"]))


@router.post("/{job_id}/batch")
async def analyze_batch(job_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id, user["id"])
        _editable(job)
        data = await _body(request)
        supplied = data.get("items")
        page_count = job.get("pages_per_submission", 1)
        limit = MAX_BATCH_SIZE if job["template"] else page_count
        if not isinstance(supplied, list) or not 1 <= len(supplied) <= limit:
            raise HTTPException(400, f"每批请发送 1 至 {MAX_BATCH_SIZE} 张图片。" if job["template"] else f"请先发送 {page_count} 张图片建立题目模板。")
        items = {item["id"]: item for item in job["items"]}
        images = []
        for entry in supplied:
            item_id = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(item_id, str) or item_id not in items or item_id in {i["id"] for i in images}:
                raise HTTPException(400, "图片编号无效或重复。")
            name = entry.get("name", items[item_id]["name"])
            if not isinstance(name, str) or not name.strip() or len(name) > 240:
                raise HTTPException(400, "图片文件名无效。")
            images.append({"id": item_id, "url": _image(entry.get("url")), "file_type": "image", "name": name})
        # A retried response must not grade an already accepted submission twice.
        if all(items[image["id"]]["status"] == "valid" for image in images):
            return _public(job)
        if any(items[image["id"]]["status"] not in {"pending", "failed", "needs_review"} for image in images):
            raise HTTPException(409, "本批包含已完成或已排除的图片，请刷新进度。")
        if not job["template"] and len(images) != page_count:
            # Any N usable pages may define the questions: the first N in
            # ordered mode, probed or teacher-picked pages otherwise.
            raise HTTPException(400, "请先发送第一张完整作业，建立题目模板。" if page_count == 1
                                else f"请一次发送 {page_count} 张覆盖第 1 至 {page_count} 页的图片，建立题目模板。")
        template_ids = [image["id"] for image in images] if not job["template"] else None
        unordered = job.get("upload_mode") == "unordered"
        for image in images:
            items[image["id"]].update(status="processing", reason="", questions=[], name=image["name"],
                                      student_id="", page=None, student_id_edited=False)
        job.update(status="analyzing", error="")
        job.pop("report_drafts", None)
        context = AnalysisContext(**job["meta"])
        started = monotonic()
        item_ids = [image["id"] for image in images]
        stage = "save_progress"
        log_event(logging.INFO, "batch.started", job_id=job_id, item_ids=item_ids,
                  image_count=len(images), template_ready=bool(job["template"]))
        try:
            await batch_store.save(job)
            stage = "provider_configuration"
            provider = _provider()
            if not job["template"]:
                stage = "template"
                async with MODEL_SLOTS:
                    with ai_usage.scope(task_type="teacher_batch", task_id=job_id):
                        template = await provider.build_homework_template(images, context, page_count)
                job["template"] = template
                job["template_item_ids"] = template_ids
                log_event(logging.INFO, "batch.template_ready", job_id=job_id,
                          question_count=len(template["questions"]), page_count=page_count)
                job["meta"]["homework_topic"] = context.homework_topic or template["homework_topic"]
                context = AnalysisContext(**job["meta"])
                stage = "save_template"
                await batch_store.save(job)
            stage = "grading"
            async with MODEL_SLOTS:
                with ai_usage.scope(task_type="teacher_batch", task_id=job_id):
                    results = await provider.grade_homework_batch(images, job["template"], context)
            stage = "apply_results"
            for result in results:
                items[result["id"]].update({**result, "student_id": normalize_student_id(result.get("student_id"))})
        except ProviderError as exc:
            log_event(logging.WARNING, "batch.failed", job_id=job_id, item_ids=item_ids,
                      stage=stage, **exception_details(exc))
            reason = _failure_reason(exc, template_ready=bool(job["template"]), unordered=unordered)
            status = "needs_review" if isinstance(exc, ProviderResponseError) and not job["template"] else "failed"
            if status == "needs_review" and unordered:
                # The set, not necessarily each page, failed: keep the pages
                # for grading and let the next candidate set be tried.
                job.setdefault("template_attempts", []).append(sorted(template_ids or []))
                status = "pending"
            for image in images:
                items[image["id"]].update(status=status, reason=reason)
        except Exception as exc:
            log_event(logging.ERROR, "batch.failed", job_id=job_id, item_ids=item_ids,
                      stage=stage, **exception_details(exc))
            for image in images:
                items[image["id"]].update(status="failed", reason="分析服务暂不可用，请重试。")
        except asyncio.CancelledError:
            log_event(logging.WARNING, "batch.cancelled", job_id=job_id, item_ids=item_ids, stage=stage)
            for image in images:
                items[image["id"]].update(status="failed", reason="请求已中断，请重试。")
            raise
        finally:
            job["status"] = "ready" if job["template"] else "waiting_template"
            await batch_store.save(job)
            log_event(logging.INFO, "batch.finished", job_id=job_id, item_ids=item_ids,
                      elapsed_ms=round((monotonic() - started) * 1000),
                      statuses={item_id: items[item_id]["status"] for item_id in item_ids})
        return _public(job)


@router.post("/{job_id}/probe")
async def probe_pages(job_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    """Read header student IDs from page strips until a template set is found."""
    async with _lock(job_id):
        job = await _get(job_id, user["id"])
        _editable(job)
        if job["template"] or job.get("upload_mode") != "unordered":
            raise HTTPException(409, "当前任务无需识别学号选取模板。")
        data = await _body(request)
        supplied = data.get("items")
        if not isinstance(supplied, list) or not 1 <= len(supplied) <= MAX_PROBE_SIZE:
            raise HTTPException(400, f"每次请发送 1 至 {MAX_PROBE_SIZE} 张图片。")
        items = {item["id"]: item for item in job["items"]}
        images = []
        for entry in supplied:
            item_id = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(item_id, str) or item_id not in items or item_id in {i["id"] for i in images}:
                raise HTTPException(400, "图片编号无效或重复。")
            if items[item_id]["status"] not in {"pending", "failed", "needs_review"}:
                raise HTTPException(409, "本批包含已完成或已排除的图片，请刷新进度。")
            images.append({"id": item_id, "url": _image(entry.get("url")), "file_type": "image"})
        item_ids = [image["id"] for image in images]
        started = monotonic()
        try:
            provider = _provider()
            async with MODEL_SLOTS:
                with ai_usage.scope(task_type="teacher_batch", task_id=job_id):
                    results = await provider.probe_pages(images, job.get("pages_per_submission", 1))
        except ProviderError as exc:
            log_event(logging.WARNING, "batch.probe_failed", job_id=job_id, item_ids=item_ids, **exception_details(exc))
            raise HTTPException(502, _failure_reason(exc, template_ready=True)) from None
        for result in results:
            items[result["id"]]["probe"] = {key: result[key] for key in ("student_id", "page", "total")}
        await batch_store.save(job)
        log_event(logging.INFO, "batch.probed", job_id=job_id, item_ids=item_ids,
                  identified=sum(1 for result in results if result["student_id"]),
                  elapsed_ms=round((monotonic() - started) * 1000))
        return _public(job)


@router.patch("/{job_id}/items/{item_id}")
async def update_item(job_id: str, item_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id, user["id"])
        _editable(job)
        data = await _body(request, 1024)
        action = data.get("action")
        if action not in {"exclude", "assign_student"}:
            raise HTTPException(400, "无效操作。")
        item = next((item for item in job["items"] if item["id"] == item_id), None)
        if item is None:
            raise HTTPException(404, "图片不存在。")
        if item["status"] == "processing":
            raise HTTPException(409, "该图片已完成或正在处理。")
        if action == "exclude":
            # A graded page may be dropped only while its student's submission
            # is unusable, such as a duplicated page or a wrong student ID.
            if item["status"] == "valid":
                submission = next((s for s in job["submissions"] if item_id in s["item_ids"]), None)
                if submission is None or submission["status"] == "valid":
                    raise HTTPException(409, "该图片已完成或正在处理。")
            item.update(status="excluded", reason="教师已排除，不计入统计。", questions=[])
        else:
            if item["status"] != "valid":
                raise HTTPException(409, "只能为已完成批改的页面填写学号。")
            student_id = normalize_student_id(data.get("student_id"))
            if not student_id:
                raise HTTPException(400, "学号只能包含 1 至 32 位数字、字母、下划线或连字符。")
            item.update(student_id=student_id, student_id_edited=True)
        job.pop("report_drafts", None)
        await batch_store.save(job)
        return _public(job)


@router.post("/{job_id}/finalize")
async def finalize_job(job_id: str, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id, user["id"])
        if job["status"] == "completed":
            return _public(job)
        submissions = build_submissions(job["items"], job["template"], job.get("pages_per_submission", 1))
        if not job["template"] or not any(submission["status"] == "valid" for submission in submissions):
            raise HTTPException(409, "至少需要一份有效作业才能生成报告。")
        if any(item["status"] in {"pending", "processing"} for item in job["items"]):
            raise HTTPException(409, "仍有图片待处理，请继续上传或排除后生成报告。")
        job.update(status="finalizing", error="")
        started = monotonic()
        stage = "save_progress"
        log_event(logging.INFO, "batch.report_started", job_id=job_id)
        try:
            await batch_store.save(job)
            stage = "aggregate"
            aggregate = aggregate_results(job["template"], submissions, job.get("tier_rule"), job["items"])
            context = AnalysisContext(**job["meta"])
            stage = "report"
            if template_alignment(job["template"]):
                report = await _aligned_report(job, aggregate, context)
            else:
                async with MODEL_SLOTS:
                    with ai_usage.scope(task_type="teacher_batch", task_id=job_id):
                        report = await _provider().generate_batch_report(job["template"], aggregate, context)
            report["batch_job_id"] = job["id"]
            stage = "save_report"
            job.pop("report_drafts", None)
            job = await batch_store.complete(job, report)
        except asyncio.CancelledError:
            log_event(logging.WARNING, "batch.report_cancelled", job_id=job_id, stage=stage)
            persisted = await batch_store.get(job_id)
            if not persisted or persisted["status"] != "completed":
                job.update(status="ready", error="报告生成中断，已完成批改仍保留。")
                await batch_store.save(job)
            raise
        except Exception as exc:
            log_event(logging.ERROR, "batch.report_failed", job_id=job_id, stage=stage, **exception_details(exc))
            job.update(status="ready", error="报告生成暂未完成，已保留批改结果及已生成的层级，请重试生成。")
            await batch_store.save(job)
        log_event(logging.INFO, "batch.report_finished", job_id=job_id, status=job["status"],
                  elapsed_ms=round((monotonic() - started) * 1000))
        return _public(job)


async def _aligned_report(job: dict[str, Any], aggregate: dict[str, Any], context: AnalysisContext) -> dict[str, Any]:
    """Generate each tier separately; finished parts survive a failed retry.

    One request for every question of three tiers risks truncation once the
    homework has more than a few questions.
    """
    provider = _provider()
    drafts = job.setdefault("report_drafts", {})
    missing = [part for part in REPORT_PARTS if part not in drafts]

    async def generate(part: str) -> Any:
        async with MODEL_SLOTS:
            with ai_usage.scope(task_type="teacher_batch", task_id=job["id"]):
                if part == "suggestions":
                    return await provider.generate_teaching_suggestions(job["template"], aggregate, context)
                return await provider.generate_tier_questions(part, job["template"], aggregate, context)

    results = await asyncio.gather(*(generate(part) for part in missing), return_exceptions=True)
    failures = []
    for part, result in zip(missing, results):
        if isinstance(result, BaseException):
            failures.append(result)
        else:
            drafts[part] = result
    log_event(logging.INFO, "batch.report_parts", job_id=job["id"], generated=[p for p in missing if p in drafts],
              failed=[p for p in missing if p not in drafts])
    if failures:
        await batch_store.save(job)
        cancelled = next((exc for exc in failures if isinstance(exc, asyncio.CancelledError)), None)
        raise cancelled or failures[0]
    return assemble_aligned_report(
        job["template"], aggregate, context, {key: drafts[key] for key in ("A", "B", "C")}, drafts["suggestions"],
    )
