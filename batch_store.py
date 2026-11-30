"""Persist batch facts and progress, without retaining uploaded images."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from contextlib import closing
from typing import Any, Callable

import case_store
from providers.batch_report import DEFAULT_TIER_RULE, summarize_job


def _connect() -> sqlite3.Connection:
    conn = case_store._connect()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS analysis_batches "
        "(id TEXT PRIMARY KEY, job_json TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    return conn


def _with_summary(job: dict[str, Any]) -> dict[str, Any]:
    # Submissions are derived from page items; persisting them lets the admin
    # console count students without regrouping pages in SQL.
    job.setdefault("pages_per_submission", 1)
    job.update(summarize_job(job))
    return job


def _serialize(job: dict[str, Any]) -> str:
    return json.dumps(_with_summary(job), ensure_ascii=False)


def _write(conn: sqlite3.Connection, job: dict[str, Any], payload: str | None = None) -> None:
    conn.execute(
        "INSERT INTO analysis_batches VALUES (?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET job_json=excluded.job_json",
        (job["id"], payload if payload is not None else _serialize(job), job["created_at"]),
    )


async def _commit(operation: Callable[[], None]) -> None:
    # Cancellation cannot stop SQLite's worker thread. Finish its transaction
    # before the caller reads state or writes an interruption marker.
    task = asyncio.create_task(asyncio.to_thread(operation))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def save(job: dict[str, Any]) -> None:
    # Serialize on the event loop: the worker thread must not read a dict that
    # a concurrent coroutine may still be changing.
    payload = _serialize(job)

    def operation() -> None:
        with closing(_connect()) as conn, conn:
            _write(conn, job, payload)
    await _commit(operation)


async def create(
    meta: dict[str, str],
    names: list[str],
    user_id: str | None = None,
    *,
    pages_per_submission: int = 1,
    tier_rule: dict[str, float] | None = None,
    upload_mode: str = "ordered",
) -> dict[str, Any]:
    job = {
        "id": uuid.uuid4().hex,
        "created_at": case_store._now(),
        "meta": meta,
        "user_id": user_id,
        "status": "waiting_template",
        "template": None,
        "case_id": None,
        "error": "",
        "pages_per_submission": pages_per_submission,
        "upload_mode": upload_mode,
        "template_item_ids": None,
        "tier_rule": {**DEFAULT_TIER_RULE, **(tier_rule or {})},
        "items": [
            {"id": str(i), "name": name, "status": "pending", "reason": "", "questions": [],
             "student_id": "", "page": None}
            for i, name in enumerate(names, 1)
        ],
    }
    await save(job)
    return job


async def get(job_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    def operation() -> dict[str, Any] | None:
        with closing(_connect()) as conn:
            row = conn.execute("SELECT job_json FROM analysis_batches WHERE id=?", (job_id,)).fetchone()
        if not row:
            return None
        job = json.loads(row[0])
        if user_id is not None and job.get("user_id") != user_id:
            return None
        return _with_summary(job)
    return await asyncio.to_thread(operation)


async def recover_interrupted() -> None:
    """A restarted single worker has no remaining image requests in memory."""
    def operation() -> None:
        with closing(_connect()) as conn, conn:
            rows = conn.execute("SELECT job_json FROM analysis_batches").fetchall()
            for row in rows:
                job = json.loads(row[0])
                if job["status"] not in {"analyzing", "finalizing"}:
                    continue
                for item in job["items"]:
                    if item["status"] == "processing":
                        item.update(status="failed", reason="服务重启，需重新选择图片后重试。")
                job.update(status="ready" if job["template"] else "waiting_template",
                           error="上次处理已中断，已完成结果仍保留。")
                _write(conn, job)
    await _commit(operation)


async def complete(job: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """Commit the case and completion marker together; retries cannot duplicate it."""
    case_id = "batch-" + job["id"]
    completed = {**job, "status": "completed", "case_id": case_id, "error": ""}

    def operation() -> None:
        with closing(_connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            meta = job["meta"]
            conn.execute(
                "INSERT OR IGNORE INTO analysis_cases "
                "(id,class_name,subject,grade,homework_topic,source_mode,report_json,status,created_at,user_id) "
                "VALUES (?,?,?,?,?,'live',?,'reviewing',?,?)",
                (case_id, meta["class_name"], meta["subject"], meta["grade"],
                 meta["homework_topic"], json.dumps(report, ensure_ascii=False), case_store._now(), job.get("user_id")),
            )
            _write(conn, completed)
    await _commit(operation)
    return completed
