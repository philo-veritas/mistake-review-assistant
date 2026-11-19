"""Student submissions share SQLite, but never enter the teacher case list."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from contextlib import closing
from typing import Any

import case_store


def _connect() -> sqlite3.Connection:
    conn = case_store._connect()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS student_homework "
        "(id TEXT PRIMARY KEY, work_json TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    return conn


async def save(work: dict[str, Any]) -> None:
    def operation() -> None:
        with closing(_connect()) as conn, conn:
            conn.execute(
                "INSERT INTO student_homework VALUES (?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET work_json=excluded.work_json",
                (work["id"], json.dumps(work, ensure_ascii=False), work["created_at"]),
            )
    await asyncio.to_thread(operation)


async def create(meta: dict[str, str], image_count: int, user_id: str | None = None) -> dict[str, Any]:
    work = {
        "id": uuid.uuid4().hex, "meta": meta, "image_count": image_count,
        "report": None, "status": "analyzing", "error": "", "created_at": case_store._now(),
        "user_id": user_id,
    }
    await save(work)
    return work


async def get(work_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    def operation() -> dict[str, Any] | None:
        with closing(_connect()) as conn:
            row = conn.execute("SELECT work_json FROM student_homework WHERE id=?", (work_id,)).fetchone()
        if not row:
            return None
        work = json.loads(row[0])
        return work if user_id is None or work.get("user_id") == user_id else None
    return await asyncio.to_thread(operation)


async def list_work(user_id: str | None = None) -> list[dict[str, Any]]:
    def operation() -> list[dict[str, Any]]:
        with closing(_connect()) as conn:
            rows = conn.execute("SELECT json_remove(work_json, '$.report') AS summary_json, json_extract(work_json, '$.report.homework_topic') AS topic FROM student_homework ORDER BY created_at DESC, rowid DESC LIMIT 20").fetchall()
        summaries = []
        for row in rows:
            work = json.loads(row["summary_json"])
            if user_id is not None and work.get("user_id") != user_id:
                continue
            work["homework_topic"] = row["topic"] or work["meta"].get("homework_topic") or "本次作业"
            summaries.append(work)
        return summaries
    return await asyncio.to_thread(operation)


async def list_stage_work(user_id: str, grade: str, subject: str, start: str, end: str) -> list[dict[str, Any]]:
    def operation() -> list[dict[str, Any]]:
        with closing(_connect()) as conn:
            rows = conn.execute(
                """
                SELECT id, created_at,
                       COALESCE(NULLIF(json_extract(work_json, '$.report.homework_topic'), ''),
                                NULLIF(json_extract(work_json, '$.meta.homework_topic'), ''), '本次作业') AS title,
                       json_extract(work_json, '$.report.original_questions') AS questions
                FROM student_homework
                WHERE created_at >= ? AND created_at <= ?
                  AND json_extract(work_json, '$.user_id') = ?
                  AND json_extract(work_json, '$.meta.grade') = ?
                  AND json_extract(work_json, '$.meta.subject') = ?
                  AND json_type(work_json, '$.report.original_questions') = 'array'
                ORDER BY created_at DESC, id DESC
                """,
                (start, end, user_id, grade, subject),
            )
            return [{**dict(row), "questions": json.loads(row["questions"])} for row in rows]

    return await asyncio.to_thread(operation)


async def recover_interrupted() -> None:
    def operation() -> None:
        with closing(_connect()) as conn, conn:
            for row in conn.execute(
                "SELECT id, work_json FROM student_homework "
                "WHERE json_extract(work_json, '$.status') IN ('analyzing', 'illustrating')"
            ).fetchall():
                work = json.loads(row["work_json"])
                if work["status"] not in {"analyzing", "illustrating"}:
                    continue
                if work["status"] == "analyzing":
                    work.update(status="failed", error="分析因服务重启而中断，请重新选择作业图片后重试。")
                else:
                    work.update(status="illustration_failed", error="配图因服务重启而中断，请重试。")
                    for layer in work["report"]["layered_homework"].values():
                        for question in layer["questions"]:
                            if question["illustration_required"] and not question.get("illustration_url"):
                                question["illustration_status"] = "failed"
                conn.execute("UPDATE student_homework SET work_json=? WHERE id=?", (json.dumps(work, ensure_ascii=False), row["id"]))
    await asyncio.to_thread(operation)
