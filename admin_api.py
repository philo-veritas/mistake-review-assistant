"""Administrator-only account maintenance and business usage endpoints."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import date
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response

import admin_store
import ai_usage_store
import auth

require_admin = auth.require_type("admin")


def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin), Depends(private_response)])


def period(start: date | None = Query(None, alias="from"), end: date | None = Query(None, alias="to")) -> dict[str, str]:
    try:
        return admin_store.date_range(start, end)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


async def _call(function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return await asyncio.to_thread(function, *args, **kwargs)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


async def _body(request: Request, fields: set[str]) -> dict[str, Any]:
    scheme = "https" if auth.request_is_secure(request) else "http"
    origin = f"{scheme}://{request.headers.get('host', '')}"
    if (request.headers.get("origin") != origin
            or request.headers.get("x-requested-with") != "admin-console"):
        raise HTTPException(403, "请从同一网站的管理后台提交操作。")
    if request.headers.get("content-type", "").split(";", 1)[0].strip() != "application/json":
        raise HTTPException(400, "请提交 JSON 格式的数据。")
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > 4096:
            raise HTTPException(413, "提交内容过大。")
        content.extend(chunk)
    # Parse explicitly: validation errors must never echo a password value.
    try:
        data = json.loads(content)
    except (ValueError, UnicodeError):
        raise HTTPException(400, "提交内容无效。") from None
    if not isinstance(data, dict) or set(data) != fields:
        raise HTTPException(400, "提交字段不正确。")
    return data


@router.get("/accounts")
async def accounts(dates: dict[str, str] = Depends(period), q: str = Query("", max_length=64),
                   account_type: Literal["teacher", "student"] | None = None, disabled: bool | None = None,
                   sort: Literal["created", "tasks", "recent"] = "created", page: int = Query(1, ge=1),
                   page_size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return await _call(admin_store.list_accounts, dates, q=q, account_type=account_type, disabled=disabled,
                       sort=sort, page=page, page_size=page_size)


@router.post("/accounts", status_code=201)
async def create_account(request: Request, user: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    data = await _body(request, {"username", "password", "account_type"})
    if (not isinstance(data["username"], str) or not isinstance(data["password"], str)
            or data["account_type"] not in ("teacher", "student")):
        raise HTTPException(400, "请输入有效的用户名、密码和账号类型。")
    try:
        account = await _call(auth._create_sync, data["username"], data["password"], data["account_type"], user["id"])
    except sqlite3.IntegrityError as exc:
        if "accounts.username" in str(exc):
            raise HTTPException(409, "该用户名已存在。") from None
        raise
    return {"account": account}


@router.get("/accounts/{account_id}")
async def account_detail(account_id: str, dates: dict[str, str] = Depends(period)) -> dict[str, Any]:
    return await _call(admin_store.account_detail, account_id, dates)


@router.get("/accounts/{account_id}/tasks")
async def account_tasks(account_id: str, dates: dict[str, str] = Depends(period), q: str = Query("", max_length=100),
                        status: Literal["completed", "processing", "attention", "waiting"] | None = None,
                        page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return await _call(admin_store.account_tasks, account_id, dates, q=q, status=status, page=page, page_size=page_size)


@router.patch("/accounts/{account_id}")
async def set_status(account_id: str, request: Request,
                     user: dict[str, Any] = Depends(require_admin)) -> dict[str, Any]:
    data = await _body(request, {"disabled"})
    if type(data["disabled"]) is not bool:
        raise HTTPException(400, "账号状态必须是布尔值。")
    await _call(auth.maintain_account, account_id, user["id"], disabled=data["disabled"])
    return {"ok": True, "id": account_id, "disabled": data["disabled"]}


@router.post("/accounts/{account_id}/reset-password")
async def reset_password(account_id: str, request: Request,
                         user: dict[str, Any] = Depends(require_admin)) -> dict[str, bool]:
    data = await _body(request, {"password"})
    if not isinstance(data["password"], str):
        raise HTTPException(400, "请输入有效的新密码。")
    await _call(auth.maintain_account, account_id, user["id"], password=data["password"])
    return {"ok": True}


@router.get("/usage")
async def usage(dates: dict[str, str] = Depends(period),
                account_type: Literal["teacher", "student"] | None = None) -> dict[str, Any]:
    return await _call(admin_store.usage, dates, account_type)


@router.get("/ai-usage")
@router.get("/ai-usage/requests")
async def ai_usage(request: Request, dates: dict[str, str] = Depends(period),
                   account_id: str | None = Query(None, max_length=64),
                   account_type: Literal["teacher", "student"] | None = None,
                   kind: Literal["analysis", "image"] | None = None,
                   page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return await _call(ai_usage_store.query, dates, account_id=account_id, account_type=account_type,
                       kind=kind, page=page, page_size=page_size, requests=request.url.path.endswith("/requests"))
