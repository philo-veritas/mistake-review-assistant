"""轻量 SQLite 数据访问层（比赛版）。"""
from __future__ import annotations

import asyncio
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DB_PATH = Path(os.getenv("SQLITE_DB_PATH", "data/app.db"))
_SCHEMA = """
CREATE TABLE IF NOT EXISTS wrong_questions (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 class_name TEXT NOT NULL, student_name TEXT NOT NULL,
 subject TEXT NOT NULL DEFAULT '', grade TEXT NOT NULL DEFAULT '',
 question_stem TEXT NOT NULL DEFAULT '', knowledge_point TEXT NOT NULL DEFAULT '',
 error_reason TEXT NOT NULL DEFAULT '', suggestion TEXT NOT NULL DEFAULT '',
 report_md TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_wq_class_subject ON wrong_questions(class_name, subject, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_wq_student ON wrong_questions(class_name, student_name, subject, created_at DESC);
"""


def _connect() -> sqlite3.Connection:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(_DB_PATH, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(_SCHEMA)
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(wrong_questions)").fetchall()}
    if "user_id" not in columns:
        try:
            conn.execute("ALTER TABLE wrong_questions ADD COLUMN user_id TEXT")
        except sqlite3.OperationalError as exc:
            if "duplicate column name" not in str(exc).lower():
                raise
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.commit()


def _norm_class(name: str) -> str:
    return (name or "").strip()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _insert_sync(record: dict[str, Any]) -> None:
    values = {
        "class_name": _norm_class(str(record.get("class_name", ""))),
        "student_name": str(record.get("student_name", "")).strip(),
        "subject": str(record.get("subject", "") or "").strip(),
        "grade": str(record.get("grade", "") or "").strip(),
        "question_stem": str(record.get("question_stem", "") or "").strip(),
        "knowledge_point": str(record.get("knowledge_point", "") or "").strip(),
        "error_reason": str(record.get("error_reason", "") or "").strip(),
        "suggestion": str(record.get("suggestion", "") or "").strip(),
        "report_md": str(record.get("report_md", "") or ""),
        "created_at": str(record.get("created_at") or _now()),
        "user_id": record.get("user_id"),
    }
    with _connect() as conn:
        conn.execute(
            "INSERT INTO wrong_questions (class_name, student_name, subject, grade, question_stem, knowledge_point, error_reason, suggestion, report_md, created_at) "
            "VALUES (:class_name, :student_name, :subject, :grade, :question_stem, :knowledge_point, :error_reason, :suggestion, :report_md, :created_at, :user_id)",
            values,
        )
        conn.commit()


async def insert_wrong_question(record: dict[str, Any]) -> bool:
    if not _norm_class(str(record.get("class_name", ""))) or not str(record.get("student_name", "")).strip():
        return False
    try:
        await asyncio.to_thread(_insert_sync, record)
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"[db] insert wrong_question failed: {exc}")
        return False


def _fetch_class_sync(class_name: str, subject: str, limit: int, user_id: str | None = None) -> list[dict[str, Any]]:
    clauses = ["class_name = ?"]
    params: list[Any] = [class_name]
    if subject:
        clauses.append("subject = ?")
        params.append(subject)
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    safe_limit = max(1, min(int(limit), 5000))
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, class_name, student_name, subject, grade, question_stem, knowledge_point, error_reason, suggestion, report_md, created_at FROM wrong_questions "
            f"WHERE {' AND '.join(clauses)} ORDER BY datetime(created_at) DESC, id DESC LIMIT ?",
            [*params, safe_limit],
        ).fetchall()
    return [dict(row) for row in rows]


async def fetch_class_board(class_name: str, subject: str | None = None, limit: int = 1000, user_id: str | None = None) -> dict[str, Any]:
    norm = _norm_class(class_name)
    if not norm:
        return {"empty": True, "reason": "缺少班级名称"}
    subj = (subject or "").strip()
    try:
        rows = await asyncio.to_thread(_fetch_class_sync, norm, subj, limit, user_id)
    except Exception as exc:  # noqa: BLE001
        print(f"[db] fetch class board failed: {exc}")
        return {"empty": True, "reason": f"数据读取失败：{exc}", "rows": []}
    if not rows:
        hint = f"「{subj}」学科的" if subj else ""
        return {"empty": True, "reason": f"该班级暂无{hint}学生上传错题记录", "rows": []}

    total = len(rows)
    students: dict[str, dict[str, Any]] = {}
    kp_counter: dict[str, int] = {}
    question_counter: dict[str, dict[str, Any]] = {}
    for row in rows:
        sname = (row.get("student_name") or "").strip()
        kp = (row.get("knowledge_point") or "").strip()
        stem = (row.get("question_stem") or "").strip()
        if kp:
            kp_counter[kp] = kp_counter.get(kp, 0) + 1
        student = students.setdefault(sname, {"student_name": sname, "wrong_count": 0, "knowledge_points": {}, "recent": []})
        student["wrong_count"] += 1
        if kp:
            student["knowledge_points"][kp] = student["knowledge_points"].get(kp, 0) + 1
        if len(student["recent"]) < 5:
            student["recent"].append({"id": row.get("id"), "stem": stem[:80] if stem else "", "knowledge_point": kp, "error_reason": (row.get("error_reason") or "")[:120], "created_at": row.get("created_at")})
        if kp:
            grouped = question_counter.setdefault(kp, {"knowledge_point": kp, "count": 0, "students": set(), "sample_stem": stem[:120] if stem else ""})
            grouped["count"] += 1
            grouped["students"].add(sname)
            if not grouped["sample_stem"] and stem:
                grouped["sample_stem"] = stem[:120]

    top_kp = sorted(kp_counter.items(), key=lambda item: item[1], reverse=True)[:8]
    overall = {"class_name": norm, "subject": subj or (rows[0].get("subject") or ""), "total_wrong": total, "student_count": len(students), "grade": rows[0].get("grade") or "", "top_knowledge_points": [{"knowledge_point": k, "count": c, "rate": round(c / total, 3)} for k, c in top_kp]}
    student_list = []
    for student in students.values():
        kps = sorted(student["knowledge_points"].items(), key=lambda item: item[1], reverse=True)
        student_list.append({"student_name": student["student_name"], "wrong_count": student["wrong_count"], "top_knowledge_points": [k for k, _ in kps[:5]], "recent": student["recent"]})
    student_list.sort(key=lambda item: item["wrong_count"], reverse=True)
    top_questions = [{"knowledge_point": q["knowledge_point"], "sample_question_stem": q["sample_stem"], "count": q["count"], "student_count": len(q["students"]), "students": sorted(q["students"])[:10]} for q in question_counter.values()]
    top_questions.sort(key=lambda item: (item["count"], item["student_count"]), reverse=True)
    return {"empty": False, "overall": overall, "students": student_list, "top_questions": top_questions[:10]}


def _fetch_student_sync(class_name: str, student_name: str, subject: str, user_id: str | None = None) -> list[dict[str, Any]]:
    clauses = ["class_name = ?", "student_name = ?"]
    params: list[Any] = [class_name, student_name]
    if subject:
        clauses.append("subject = ?")
        params.append(subject)
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, subject, grade, question_stem, knowledge_point, error_reason, suggestion, report_md, created_at FROM wrong_questions "
            f"WHERE {' AND '.join(clauses)} ORDER BY datetime(created_at) DESC, id DESC LIMIT 100", params
        ).fetchall()
    return [dict(row) for row in rows]


async def fetch_student_questions(class_name: str, student_name: str, subject: str | None = None, user_id: str | None = None) -> dict[str, Any]:
    norm_class, norm_student = _norm_class(class_name), (student_name or "").strip()
    if not norm_class or not norm_student:
        return {"class_name": norm_class, "student_name": norm_student, "total": 0, "questions": []}
    rows = await asyncio.to_thread(_fetch_student_sync, norm_class, norm_student, (subject or "").strip(), user_id)
    questions = [{"id": r.get("id"), "subject": r.get("subject") or "", "grade": r.get("grade") or "", "question_stem": r.get("question_stem") or "", "knowledge_point": r.get("knowledge_point") or "", "error_reason": r.get("error_reason") or "", "suggestion": r.get("suggestion") or "", "report_md": r.get("report_md") or "", "created_at": str(r.get("created_at") or "")} for r in rows]
    return {"class_name": norm_class, "student_name": norm_student, "total": len(questions), "questions": questions}


def _stem_key(stem: str) -> str:  # pragma: no cover
    return re.sub(r"[\s\W_]+", "", stem, flags=re.UNICODE)[:40].lower()


def extract_student_fields(data: dict[str, Any]) -> dict[str, Any]:
    report = data.get("report", data) if isinstance(data, dict) else {}
    if not isinstance(report, dict):
        report = {}
    oq = report.get("original_question") or {}
    stem = str(oq.get("stem") or "").strip() if isinstance(oq, dict) else ""
    err = report.get("error_analysis") or {}
    kps = err.get("knowledge_points") or [] if isinstance(err, dict) else []
    kp = "、".join(str(k) for k in kps if k) if isinstance(kps, list) else ""
    reason = str(err.get("error_detail") or err.get("error_type") or "").strip() if isinstance(err, dict) else ""
    suggestions = report.get("learning_suggestions") or []
    suggestion = "\n".join(f"{i}. {s}" for i, s in enumerate(suggestions, 1) if s) if isinstance(suggestions, list) else ""
    return {"subject": str(report.get("subject") or "").strip(), "grade": str(report.get("grade") or "").strip(), "question_stem": stem, "knowledge_point": kp[:255], "error_reason": reason, "suggestion": suggestion}
