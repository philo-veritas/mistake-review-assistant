"""比赛版案例存储：用 SQLite 保存教师审核工作台所需的最小状态。"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DB_PATH = Path(os.getenv("SQLITE_DB_PATH", "data/app.db"))
VALID_STATUSES = frozenset({"reviewing", "approved", "exported"})


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS analysis_cases (
            id TEXT PRIMARY KEY, class_name TEXT NOT NULL, subject TEXT NOT NULL,
            grade TEXT NOT NULL, homework_topic TEXT NOT NULL, source_mode TEXT NOT NULL,
            report_json TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL
        )"""
    )
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(analysis_cases)").fetchall()}
    if "user_id" not in columns:
        try:
            conn.execute("ALTER TABLE analysis_cases ADD COLUMN user_id TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    conn.execute("CREATE INDEX IF NOT EXISTS idx_analysis_cases_user_created ON analysis_cases(user_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_analysis_cases_created_at ON analysis_cases(created_at DESC)")
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _demo_report() -> dict[str, Any]:
    return {
        "report_title": "六年级二班 · 分数单元学情分析",
        "class_info": {"class_name": "六年级二班", "subject": "数学", "grade": "六年级", "homework_topic": "分数乘除法"},
        "overall_data_overview": {"total_students": 24, "accuracy_rate": 0.71, "average_score": 82, "high_frequency_errors": [{"knowledge_point": "分数乘法", "error_rate": 0.38, "common_error_type": "约分遗漏"}, {"knowledge_point": "单位换算", "error_rate": 0.29, "common_error_type": "进率混淆"}]},
        "weak_knowledge_points_ranking": [{"knowledge_point": "分数乘法", "error_rate": 0.38, "typical_errors": ["分子分母未约分", "带分数没有先化假分数"]}, {"knowledge_point": "单位换算", "error_rate": 0.29, "typical_errors": ["长度单位进率记忆不牢"]}],
        "student_tier_list": {"A": {"student_count": 6, "label": "拓展挑战"}, "B": {"student_count": 11, "label": "巩固提升"}, "C": {"student_count": 7, "label": "基础巩固"}},
        "layered_homework": {
            "A": {"label": "拓展挑战", "questions": [{"question_number": 1, "question_type": "解答题", "question_content": "一项工程，甲单独完成需要 $\\frac{3}{5}$ 天，乙单独完成需要 $\\frac{4}{5}$ 天。两人合作需要多少天？", "options": [], "answer": "$\\frac{12}{11}$ 天", "analysis": "先求每天完成的工作量，再求合作时间。", "knowledge_point": "分数应用", "difficulty": 5}]},
            "B": {"label": "巩固提升", "questions": [{"question_number": 1, "question_type": "选择题", "question_content": "$\\frac{2}{3}\\times\\frac{9}{10}$ 的结果是（ ）。", "options": ["A. $\\frac{3}{5}$", "B. $\\frac{2}{5}$", "C. $\\frac{3}{10}$", "D. $\\frac{9}{15}$"], "answer": "A", "analysis": "先约分，再进行分子与分母相乘。", "knowledge_point": "分数乘法", "difficulty": 3}]},
            "C": {"label": "基础巩固", "questions": [{"question_number": 1, "question_type": "填空题", "question_content": "$\\frac{3}{4}\\times 8=\\underline{\\hspace{1cm}}$。", "options": [], "answer": "6", "analysis": "8 与 4 约分后，3×2=6。", "knowledge_point": "分数乘整数", "difficulty": 2}]},
        },
        "teaching_suggestions": ["用 5 分钟示范“先约分后计算”的标准步骤。", "将单位换算错误学生安排同伴互助，再用一道变式题复测。", "A 层增加综合应用题，避免只做重复计算。"],
    }


def _save_sync(case_id: str, report: dict[str, Any], *, source_mode: str = "demo", context: dict[str, str] | None = None, user_id: str | None = None) -> dict[str, Any]:
    ctx = context or {}
    # Empty strings should behave like omitted context values; this keeps live
    # cases readable when a client only supplies a subset of metadata.
    row = {
        "id": case_id,
        "class_name": str(ctx.get("class_name") or "六年级二班"),
        "subject": str(ctx.get("subject") or "数学"),
        "grade": str(ctx.get("grade") or "六年级"),
        "homework_topic": str(ctx.get("homework_topic") or "分数乘除法"),
        "source_mode": source_mode,
        "report_json": json.dumps(report, ensure_ascii=False),
        "status": "reviewing",
        "created_at": _now(),
        "user_id": user_id,
    }
    with _connect() as conn:
        conn.execute("INSERT OR REPLACE INTO analysis_cases (id,class_name,subject,grade,homework_topic,source_mode,report_json,status,created_at,user_id) VALUES (:id,:class_name,:subject,:grade,:homework_topic,:source_mode,:report_json,:status,:created_at,:user_id)", row)
        conn.commit()
    return {**row, "report": report}


async def create_demo_case(user_id: str | None = None) -> dict[str, Any]:
    def _get_or_create() -> dict[str, Any]:
        with closing(_connect()) as conn, conn:
            # Serialize the lookup and insert so simultaneous clicks reuse one row.
            conn.execute("BEGIN IMMEDIATE")
            if user_id is None:
                row = conn.execute("SELECT * FROM analysis_cases WHERE source_mode='demo' AND user_id IS NULL ORDER BY datetime(created_at) DESC, rowid DESC LIMIT 1").fetchone()
            else:
                row = conn.execute("SELECT * FROM analysis_cases WHERE source_mode='demo' AND user_id=? ORDER BY datetime(created_at) DESC, rowid DESC LIMIT 1", (user_id,)).fetchone()
            if row is None:
                report = _demo_report()
                context = report["class_info"]
                case_id = "demo-" + uuid.uuid4().hex[:8]
                conn.execute(
                    "INSERT INTO analysis_cases "
                "(id,class_name,subject,grade,homework_topic,source_mode,report_json,status,created_at,user_id) "
                    "VALUES (?,?,?,?,?,'demo',?,'reviewing',?,?)",
                    (case_id, context["class_name"], context["subject"], context["grade"],
                     context["homework_topic"], json.dumps(report, ensure_ascii=False), _now(), user_id),
                )
                row = conn.execute("SELECT * FROM analysis_cases WHERE id=?", (case_id,)).fetchone()
            data = dict(row)
            data["report"] = json.loads(data.pop("report_json"))
            return data
    return await asyncio.to_thread(_get_or_create)


async def create_case(
    report: dict[str, Any],
    context: dict[str, str],
    *,
    source_mode: str = "live",
    user_id: str | None = None,
) -> dict[str, Any]:
    """Persist an analysed case.

    ``source_mode`` is kept explicit so a provider failure can persist a
    clearly labelled, sanitised demonstration case without pretending it was
    produced by the live model.
    """
    return await asyncio.to_thread(
        _save_sync,
        ("live-" if source_mode == "live" else "demo-fallback-") + uuid.uuid4().hex[:8],
        report,
        source_mode=source_mode,
        context=context, user_id=user_id,
    )


def _get_sync(case_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM analysis_cases WHERE id = ?", (case_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["report"] = json.loads(data.pop("report_json"))
    return data


async def get_case(case_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    if user_id is None:
        return await asyncio.to_thread(_get_sync, case_id)
    return await asyncio.to_thread(_get_sync_owned, case_id, user_id)


def _get_sync_owned(case_id: str, user_id: str) -> dict[str, Any] | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM analysis_cases WHERE id = ? AND user_id = ?", (case_id, user_id)).fetchone()
    if not row:
        return None
    data = dict(row); data["report"] = json.loads(data.pop("report_json")); return data


def _list_sync() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT id,class_name,subject,grade,homework_topic,source_mode,status,created_at FROM analysis_cases ORDER BY datetime(created_at) DESC LIMIT 20").fetchall()
    return [dict(row) for row in rows]


async def list_cases(user_id: str | None = None) -> list[dict[str, Any]]:
    if user_id is None:
        return await asyncio.to_thread(_list_sync)
    return await asyncio.to_thread(lambda: _list_owned_sync(user_id))


def _list_owned_sync(user_id: str) -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT id,class_name,subject,grade,homework_topic,source_mode,status,created_at FROM analysis_cases WHERE user_id=? ORDER BY datetime(created_at) DESC LIMIT 20", (user_id,)).fetchall()
    return [dict(row) for row in rows]


async def update_case(case_id: str, report: dict[str, Any], status: str = "reviewing", user_id: str | None = None) -> dict[str, Any] | None:
    if not isinstance(report, dict) or not report:
        raise ValueError("report must be a non-empty object")
    if status not in VALID_STATUSES:
        raise ValueError("invalid case status")
    homework = report.get("layered_homework", {})
    if not isinstance(homework, dict) or any(
        not isinstance(layer, dict)
        or not isinstance(layer.get("questions", []), list)
        or any(not isinstance(question, dict) for question in layer.get("questions", []))
        for layer in homework.values()
    ):
        raise ValueError("invalid layered homework")

    def _update() -> dict[str, Any] | None:
        with _connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT report_json FROM analysis_cases WHERE id=? AND (user_id IS ? OR user_id=?)", (case_id, user_id, user_id)).fetchone()
            if not row:
                return None
            current_report = json.loads(row["report_json"])
            next_report = json.loads(json.dumps(report))
            # A batch report mirrors the original homework question by question;
            # edits may change wording but not the per-question type sequence.
            alignment = current_report.get("question_alignment")
            if alignment:
                from providers.teacher_report import alignment_mismatch  # providers import auth, which imports this module
                next_report["question_alignment"] = alignment
                for tier in ("A", "B", "C"):
                    questions = next_report.get("layered_homework", {}).get(tier, {}).get("questions", [])
                    if alignment_mismatch(questions, alignment):
                        raise ValueError("layered homework must mirror the original question types")
            # Image fields belong to the illustration endpoints. A report
            # snapshot submitted during generation must not replace a new image.
            for tier, layer in next_report.get("layered_homework", {}).items():
                current_questions = current_report.get("layered_homework", {}).get(tier, {}).get("questions", [])
                for index, question in enumerate(layer.get("questions", [])):
                    current = current_questions[index] if index < len(current_questions) else {}
                    image_url = current.get("illustration_url")
                    if question.get("illustration_url") != image_url:
                        question["approved"] = False
                    if image_url:
                        question["illustration_url"] = image_url
                    else:
                        question.pop("illustration_url", None)
            pending = any(
                not question.get("approved")
                for layer in next_report.get("layered_homework", {}).values()
                for question in layer.get("questions", [])
            )
            next_status = "reviewing" if pending else status
            conn.execute("UPDATE analysis_cases SET report_json=?, status=? WHERE id=?", (json.dumps(next_report, ensure_ascii=False), next_status, case_id))
            conn.commit()
        return _get_sync(case_id)
    return await asyncio.to_thread(_update)


def _attach_illustration_sync(
    case_id: str, tier: str, question_index: int, illustration_url: str | None, user_id: str | None = None
) -> dict[str, Any] | None:
    """Merge one generated image into the latest report in a transaction.

    Illustration generation can take minutes. Reading and writing the entire
    report around that request would overwrite edits made while the provider
    was running, so this function always loads the newest JSON immediately
    before updating the single question.
    """
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT report_json FROM analysis_cases WHERE id = ? AND (user_id IS ? OR user_id=?)", (case_id, user_id, user_id)
        ).fetchone()
        if not row:
            return None
        report = json.loads(row["report_json"])
        questions = (
            report.get("layered_homework", {}).get(tier, {}).get("questions", [])
            if isinstance(report, dict)
            else []
        )
        if not isinstance(questions, list) or question_index < 0 or question_index >= len(questions):
            return None
        question = questions[question_index]
        if not isinstance(question, dict):
            return None
        if illustration_url:
            question["illustration_url"] = illustration_url
        else:
            question.pop("illustration_url", None)
        question["approved"] = False
        conn.execute(
            "UPDATE analysis_cases SET report_json=?, status=? WHERE id=?",
            (json.dumps(report, ensure_ascii=False), "reviewing", case_id),
        )
        conn.commit()
    return _get_sync(case_id)


async def attach_question_illustration(
    case_id: str, tier: str, question_index: int, illustration_url: str | None, user_id: str | None = None
) -> dict[str, Any] | None:
    return await asyncio.to_thread(
        _attach_illustration_sync, case_id, tier, question_index, illustration_url, user_id
    )
