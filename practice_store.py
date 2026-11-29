"""Persist returned-practice uploads per case, without retaining images."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from contextlib import closing
from typing import Any

import case_store
from batch_store import _commit
from providers.practice_report import summarize_practice_job


def _connect() -> sqlite3.Connection:
    conn = case_store._connect()
    conn.execute(
        "CREATE TABLE IF NOT EXISTS practice_returns (id TEXT PRIMARY KEY, case_id TEXT NOT NULL, "
        "user_id TEXT, job_json TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    conn.execute("CREATE INDEX IF NOT EXISTS practice_returns_case ON practice_returns(case_id, created_at)")
    return conn


def _with_summary(job: dict[str, Any]) -> dict[str, Any]:
    job.update(summarize_practice_job(job))
    return job


def _write(conn: sqlite3.Connection, job: dict[str, Any], payload: str | None = None) -> None:
    conn.execute(
        "INSERT INTO practice_returns VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET job_json=excluded.job_json",
        (job["id"], job["case_id"], job.get("user_id"),
         payload if payload is not None else json.dumps(_with_summary(job), ensure_ascii=False), job["created_at"]),
    )


async def save(job: dict[str, Any]) -> None:
    payload = json.dumps(_with_summary(job), ensure_ascii=False)

    def operation() -> None:
        with closing(_connect()) as conn, conn:
            _write(conn, job, payload)
    await _commit(operation)


async def create(
    case_id: str,
    user_id: str | None,
    *,
    meta: dict[str, str],
    key: dict[str, Any],
    roster: dict[str, str],
    tier_rule: dict[str, float],
    names: list[str],
) -> dict[str, Any]:
    job = {
        "id": uuid.uuid4().hex,
        "case_id": case_id,
        "user_id": user_id,
        "created_at": case_store._now(),
        "status": "ready",
        "error": "",
        "meta": meta,
        "key": key,
        "roster": roster,
        "tier_rule": tier_rule,
        "items": [
            {"id": str(i), "name": name, "status": "pending", "reason": "", "questions": [],
             "student_id": "", "tier": "", "page": None}
            for i, name in enumerate(names, 1)
        ],
    }
    await save(job)
    return job


async def get(job_id: str, user_id: str | None = None) -> dict[str, Any] | None:
    def operation() -> dict[str, Any] | None:
        with closing(_connect()) as conn:
            row = conn.execute("SELECT job_json FROM practice_returns WHERE id=?", (job_id,)).fetchone()
        if not row:
            return None
        job = json.loads(row[0])
        if user_id is not None and job.get("user_id") != user_id:
            return None
        return _with_summary(job)
    return await asyncio.to_thread(operation)


async def list_for_case(case_id: str, user_id: str | None = None) -> list[dict[str, Any]]:
    def operation() -> list[dict[str, Any]]:
        with closing(_connect()) as conn:
            rows = conn.execute(
                "SELECT job_json FROM practice_returns WHERE case_id=? ORDER BY created_at", (case_id,)
            ).fetchall()
        jobs = [json.loads(row[0]) for row in rows]
        return [_with_summary(job) for job in jobs if user_id is None or job.get("user_id") == user_id]
    return await asyncio.to_thread(operation)


async def recover_interrupted() -> None:
    """A restarted single worker has no image requests left in memory."""
    def operation() -> None:
        with closing(_connect()) as conn, conn:
            for (payload,) in conn.execute("SELECT job_json FROM practice_returns").fetchall():
                job = json.loads(payload)
                if job["status"] != "analyzing":
                    continue
                for item in job["items"]:
                    if item["status"] == "processing":
                        item.update(status="failed", reason="服务重启，需重新选择图片后重试。")
                job.update(status="ready", error="上次处理已中断，已完成结果仍保留。")
                _write(conn, job)
    await _commit(operation)
