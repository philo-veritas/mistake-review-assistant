"""Per-attempt AI metering. Stores counters and ownership, never model content."""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
from contextlib import asynccontextmanager, closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from time import monotonic
from typing import Any, AsyncIterator, Iterator
from urllib.parse import urlparse
from uuid import uuid4

import auth
from app_logging import log_event, request_id
from providers.protocol import ProviderError

context: ContextVar[dict[str, Any] | None] = ContextVar("ai_usage_context", default=None)
PRICE_VERSION = "public-cny-2026-11-10"
PRICES = {
    "version": PRICE_VERSION,
    "deepseek": {"source": "https://api-docs.deepseek.com/zh-cn/quick_start/pricing/",
                 "input_cached_per_million": [0.02, 0.04], "input_per_million": [1, 2],
                 "output_per_million": [4, 8]},
    "volcengine": {"source": "https://docs.volcengine.com/docs/ark/model-pricing?lang=zh",
                   "per_image": 0.22},
}


@contextmanager
def scope(**values: Any) -> Iterator[None]:
    token = context.set({**(context.get() or {}), **values})
    try:
        yield
    finally:
        context.reset(token)


def _connect() -> sqlite3.Connection:
    conn = auth._connect()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ai_usage_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS ai_usage (
            id TEXT PRIMARY KEY, account_id TEXT, account_type TEXT,
            task_type TEXT NOT NULL, task_id TEXT, request_id TEXT NOT NULL,
            call_id TEXT NOT NULL, attempt INTEGER NOT NULL, kind TEXT NOT NULL,
            provider TEXT NOT NULL, model TEXT NOT NULL, purpose TEXT NOT NULL,
            started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
            error_code TEXT, elapsed_ms INTEGER, http_status INTEGER,
            input_tokens INTEGER, output_tokens INTEGER, total_tokens INTEGER,
            cached_tokens INTEGER, image_count INTEGER,
            cost_min_nano INTEGER, cost_max_nano INTEGER,
            price_status TEXT NOT NULL, price_version TEXT, price_json TEXT,
            UNIQUE(call_id, attempt, kind)
        );
        CREATE INDEX IF NOT EXISTS idx_ai_usage_time ON ai_usage(started_at);
        CREATE INDEX IF NOT EXISTS idx_ai_usage_account_time ON ai_usage(account_id,started_at);
    """)
    conn.execute("INSERT OR IGNORE INTO ai_usage_meta VALUES ('tracking_started_at',?)", (_now(),))
    conn.commit()
    return conn


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize() -> None:
    with closing(_connect()) as conn, conn:
        # Single-worker startup: an unfinished request may have been billed upstream.
        conn.execute("UPDATE ai_usage SET status='interrupted',price_status='unknown',"
                     "error_code='process_interrupted',finished_at=? WHERE status='pending'", (_now(),))


def _integer(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= 10**12 else None


def estimate(row: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {"cost_min_nano": None, "cost_max_nano": None,
                              "price_status": "unpriced", "price_version": None, "price_json": None}
    if row["provider"] == "deepseek" and row["model"] == "deepseek-flash" and row["kind"] == "analysis":
        result.update(price_version=PRICE_VERSION, price_json=json.dumps(PRICES["deepseek"]))
        input_count, output_count = row.get("input_tokens"), row.get("output_tokens")
        if input_count is None or output_count is None:
            return {**result, "price_status": "missing_usage"}
        cached = row.get("cached_tokens")
        # Bounds cover peak/off-peak and, if omitted by the provider, unknown cache hits.
        low_cached = input_count if cached is None else cached
        high_cached = 0 if cached is None else cached
        result.update(cost_min_nano=low_cached * 20 + (input_count - low_cached) * 1000 + output_count * 4000,
                      cost_max_nano=high_cached * 40 + (input_count - high_cached) * 2000 + output_count * 8000,
                      price_status="estimated")
    elif (row["provider"] == "volcengine" and row["model"] == "doubao-seedream-5-0-260128"
          and row["kind"] == "image"):
        result.update(price_version=PRICE_VERSION, price_json=json.dumps(PRICES["volcengine"]))
        if row.get("image_count") is None:
            return {**result, "price_status": "missing_usage"}
        amount = row["image_count"] * 220_000_000
        result.update(cost_min_nano=amount, cost_max_nano=amount, price_status="estimated")
    return result


class Attempt:
    def __init__(self, *, endpoint: str, model: str, kind: str, purpose: str, call_id: str, attempt: int) -> None:
        host = urlparse(endpoint).hostname
        provider = {"api.deepseek.com": "deepseek", "api.tu-zi.com": "tuzi",
                    "ark.cn-beijing.volces.com": "volcengine"}.get(host, "compatible")
        owner = context.get() or {}
        self.enabled = context.get() is not None
        self.started = monotonic()
        self.row = {"id": uuid4().hex, "account_id": owner.get("account_id"),
                    "account_type": owner.get("account_type"), "task_type": owner.get("task_type", "legacy"),
                    "task_id": owner.get("task_id"), "request_id": request_id.get(),
                    "call_id": call_id, "attempt": attempt, "kind": kind,
                    "provider": provider, "model": model, "purpose": purpose,
                    "started_at": _now(), "status": "pending", "price_status": "pending"}

    def capture(self, response: Any) -> None:
        self.row["http_status"] = response.status_code
        try:
            envelope = response.json()
        except ValueError:
            return
        if not isinstance(envelope, dict):
            return
        usage = envelope.get("usage")
        if isinstance(usage, dict):
            for field, names in (("input_tokens", ("prompt_tokens", "input_tokens")),
                                 ("output_tokens", ("completion_tokens", "output_tokens")),
                                 ("total_tokens", ("total_tokens",))):
                value = next((_integer(usage.get(name)) for name in names if _integer(usage.get(name)) is not None), None)
                self.row[field] = value
            details = usage.get("prompt_tokens_details", usage.get("input_tokens_details", {}))
            cached = _integer(usage.get("prompt_cache_hit_tokens"))
            if cached is None and isinstance(details, dict):
                cached = _integer(details.get("cached_tokens"))
            input_count = self.row.get("input_tokens")
            missed = _integer(usage.get("prompt_cache_miss_tokens"))
            if cached is None and input_count is not None and missed is not None and missed <= input_count:
                cached = input_count - missed
            self.row["cached_tokens"] = cached if cached is not None and input_count is not None and cached <= input_count else None
        if self.row.get("input_tokens") is not None and self.row.get("output_tokens") is not None:
            # Sum components once; reasoning tokens are already part of output usage.
            self.row["total_tokens"] = self.row["input_tokens"] + self.row["output_tokens"]
        if self.row["kind"] == "image" and response.is_success:
            data = envelope.get("data")
            generated = _integer(usage.get("generated_images")) if isinstance(usage, dict) else None
            if generated is not None:
                self.row["image_count"] = generated
            elif isinstance(data, list):
                self.row["image_count"] = sum(isinstance(item, dict) and bool(item.get("url") or item.get("b64_json")) for item in data)

    def begin(self) -> None:
        with closing(_connect()) as conn, conn:
            columns = ",".join(self.row)
            conn.execute(f"INSERT INTO ai_usage ({columns}) VALUES ({','.join('?' for _ in self.row)})", tuple(self.row.values()))

    def finish(self, error: BaseException | None) -> None:
        self.row.update(status="cancelled" if isinstance(error, asyncio.CancelledError) else "failed" if error else "succeeded",
                        finished_at=_now(), elapsed_ms=round((monotonic() - self.started) * 1000),
                        error_code=error.code if isinstance(error, ProviderError) else type(error).__name__ if error else None)
        self.row.update(estimate(self.row))
        with closing(_connect()) as conn, conn:
            conn.execute(f"UPDATE ai_usage SET {','.join(f'{key}=?' for key in self.row)} WHERE id=?",
                         (*self.row.values(), self.row["id"]))


@asynccontextmanager
async def meter(**values: Any) -> AsyncIterator[Attempt]:
    record = Attempt(**values)
    error: BaseException | None = None
    if record.enabled:
        try:
            await asyncio.to_thread(record.begin)
        except sqlite3.Error:
            log_event(logging.ERROR, "ai_usage.write_failed", stage="begin")
            raise ProviderError("AI 用量记录暂不可用，请稍后重试。", code="usage_recording_error") from None
    try:
        yield record
    except BaseException as exc:
        error = exc
        raise
    finally:
        if record.enabled:
            try:
                await asyncio.shield(asyncio.to_thread(record.finish, error))
            except sqlite3.Error:
                # Keep the pending row for recovery; never discard a successful model result.
                log_event(logging.ERROR, "ai_usage.write_failed", stage="finish", usage_id=record.row["id"])
