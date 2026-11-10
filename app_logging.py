"""Bounded application diagnostics without request or response content."""

from __future__ import annotations

import json
import logging
import traceback
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path
from time import monotonic
from uuid import uuid4

from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger("mistake_review")
request_id: ContextVar[str] = ContextVar("request_id", default="-")
LOG_DIR = Path(__file__).resolve().parent / "logs"


def configure_logging() -> None:
    if logger.handlers:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        LOG_DIR / "app.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    for handler in (logging.StreamHandler(), file_handler):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def log_event(level: int, event: str, **fields: object) -> None:
    logger.log(level, json.dumps(
        {"event": event, "request_id": request_id.get(), **fields}, ensure_ascii=False
    ))


def exception_details(exc: BaseException) -> dict[str, object]:
    from providers.protocol import ProviderError

    # Exception messages, locals and source lines may contain model/user data.
    details: dict[str, object] = {"error_type": type(exc).__name__}
    if isinstance(exc, ProviderError):
        details.update(error_code=exc.code, status_code=exc.status_code)
    else:
        details["stack"] = [
            {"file": Path(frame.filename).name, "line": frame.lineno, "function": frame.name}
            for frame in traceback.extract_tb(exc.__traceback__)[-12:]
        ]
    return details


class RequestLoggingMiddleware:
    """ASGI wrapper preserves streaming and cancellation of batch requests."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send)
            return
        import ai_usage
        usage_token = ai_usage.context.set(None)
        token = request_id.set(uuid4().hex)
        started = monotonic()
        status: int | None = None

        async def send_response(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": [
                    *message.get("headers", []), (b"x-request-id", request_id.get().encode("ascii"))
                ]}
            await send(message)

        try:
            await self.app(scope, receive, send_response)
        except Exception as exc:
            log_event(logging.ERROR, "request.failed", **exception_details(exc))
            raise
        finally:
            # Route templates exclude user-supplied path and query values.
            route = getattr(scope.get("route"), "path", "unmatched")
            if scope["method"] != "GET" or status is None or status >= 400:
                log_event(logging.INFO, "request.finished", method=scope["method"], route=route,
                          status_code=status, elapsed_ms=round((monotonic() - started) * 1000))
            request_id.reset(token)
            ai_usage.context.reset(usage_token)
