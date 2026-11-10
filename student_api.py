"""Personal homework analysis and automatic illustrations."""
from __future__ import annotations

import asyncio
import base64
import binascii
import logging
import weakref
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import student_store
import auth
import ai_usage
from app_logging import exception_details, log_event
from batch_analysis import MODEL_SLOTS, _body, _image
from providers import AnalysisContext, OpenAIAnalysisProvider, ProviderError
from providers.protocol import ProviderConfigurationError, ProviderResponseError
from pdf_export import PdfExportError, _fetch_image

router = APIRouter(prefix="/api/student/homework")
_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()


class StudentMetadata(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True)
    subject: str = Field(default="数学", min_length=1, max_length=80)
    grade: str = Field(default="六年级", min_length=1, max_length=80)
    homework_topic: str = Field(default="", max_length=240)


def _provider() -> OpenAIAnalysisProvider:
    return OpenAIAnalysisProvider()


def _lock(work_id: str) -> asyncio.Lock:
    lock = _locks.get(work_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[work_id] = lock
    if lock.locked():
        raise HTTPException(409, "这份作业正在处理，请等待完成。")
    return lock


async def _get(work_id: str, user_id: str | None = None) -> dict[str, Any]:
    work = await student_store.get(work_id, user_id)
    if work is None:
        raise HTTPException(404, "作业不存在。")
    return work


async def _image_url(result: dict[str, Any]) -> str:
    value = result.get("url")
    if not value and isinstance(result.get("b64_json"), str):
        value = "data:image/png;base64," + result["b64_json"]
    if isinstance(value, str) and value:
        if value.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")) and len(value) <= 4 * 1024 * 1024:
            try:
                decoded = base64.b64decode(value.partition(",")[2], validate=True)
                if decoded.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (decoded.startswith(b"RIFF") and decoded[8:12] == b"WEBP"):
                    return value
            except binascii.Error:
                raise ProviderResponseError("图片生成结果无效。") from None
            raise ProviderResponseError("图片生成结果无效。")
        parsed = urlparse(value)
        if parsed.scheme in {"http", "https"} and parsed.netloc and not parsed.username:
            # Store image bytes so automatic worksheets survive expiring provider URLs.
            try:
                async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
                    data, mime = await _fetch_image(client, value)
                encoded = f"data:{mime};base64," + base64.b64encode(data).decode("ascii")
                if len(encoded) <= 4 * 1024 * 1024:
                    return encoded
            except (PdfExportError, httpx.HTTPError, OSError) as exc:
                raise ProviderResponseError("生成的配图下载失败，请重试。") from exc
    raise ProviderResponseError("图片生成结果无效。")


async def _illustrate(work: dict[str, Any], provider: OpenAIAnalysisProvider) -> None:
    work.update(status="illustrating", error="")
    await student_store.save(work)
    failed = False
    for tier, layer in work["report"]["layered_homework"].items():
        for index, question in enumerate(layer["questions"]):
            if not question["illustration_required"] or question.get("illustration_url"):
                continue
            question["illustration_status"] = "generating"
            await student_store.save(work)
            prompt = (
                "为学生练习绘制清晰的教材图示，白色背景，保留完整对象和关系，不裁切。"
                "不要画出答案或解题步骤。精确数据以题干为准，不添加与题干矛盾的标注。"
                f"题干：{question['question_content']}。图示要求：{question['illustration_prompt']}"
            )
            try:
                async with MODEL_SLOTS:
                    with ai_usage.scope(account_id=work.get("user_id"), account_type="student", task_type="student_homework", task_id=work["id"]):
                        result = await provider.generate_image(prompt, size="1024x1024", quality="low")
                question["illustration_url"] = await _image_url(result)
                question["illustration_status"] = "ready"
            except ProviderError as exc:
                question["illustration_status"] = "failed"
                failed = True
                log_event(logging.WARNING, "student.illustration_failed", work_id=work["id"], tier=tier,
                          question_index=index, code=exc.code, status_code=exc.status_code)
            await student_store.save(work)
    work.update(status="illustration_failed" if failed else "ready",
                error="部分题目的配图生成失败，请重试后导出。" if failed else "")
    await student_store.save(work)


async def _process(work: dict[str, Any], images: list[dict[str, str]] | None, lock: asyncio.Lock) -> None:
    try:
        provider = _provider()
        if images is not None:
            async with MODEL_SLOTS:
                with ai_usage.scope(account_id=work.get("user_id"), account_type="student", task_type="student_homework", task_id=work["id"]):
                    report = await provider.analyze_student_homework(images, AnalysisContext(**work["meta"]))
            # Release original image data before potentially slow image generation.
            images.clear()
            work["report"] = report
        await _illustrate(work, provider)
        log_event(logging.INFO, "student.completed", work_id=work["id"], status=work["status"])
    except Exception as exc:
        if work["report"]:
            work.update(status="illustration_failed", error="配图生成中断，请重试。")
            for layer in work["report"]["layered_homework"].values():
                for question in layer["questions"]:
                    if question["illustration_required"] and not question.get("illustration_url"):
                        question["illustration_status"] = "failed"
        else:
            reason = "分析服务暂不可用，请稍后重试。"
            if isinstance(exc, ProviderConfigurationError):
                reason = "分析服务尚未配置，请联系网站维护者。"
            elif isinstance(exc, ProviderResponseError):
                reason = "未能完整识别这份作业，请检查图片是否清晰、完整后重试。"
            work.update(status="failed", error=reason)
        log_event(logging.ERROR, "student.failed", work_id=work["id"], **exception_details(exc))
        await student_store.save(work)
    finally:
        if images is not None:
            images.clear()
        lock.release()


@router.get("")
async def list_homework(user: dict[str, Any] = Depends(auth.require_type("student"))) -> dict[str, Any]:
    return {"homework": await student_store.list_work(user["id"])}


@router.get("/{work_id}")
async def get_homework(work_id: str, user: dict[str, Any] = Depends(auth.require_type("student"))) -> dict[str, Any]:
    return await _get(work_id, user["id"])


@router.post("", status_code=202)
async def analyze_homework(request: Request, background: BackgroundTasks, user: dict[str, Any] = Depends(auth.require_type("student"))) -> dict[str, Any]:
    data = await _body(request)
    try:
        meta = StudentMetadata.model_validate(data.get("meta", {})).model_dump()
        files = data.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= 6 or any(not isinstance(file, dict) for file in files):
            raise ValueError
    except (ValidationError, ValueError):
        raise HTTPException(400, "请填写学科和年级，并选择同一次作业的 1 至 6 张图片。") from None
    images = [{"url": _image(file.get("url")), "file_type": "image"} for file in files]
    retry_id = data.get("retry_id")
    if retry_id is not None:
        if not isinstance(retry_id, str):
            raise HTTPException(400, "作业编号无效。")
        lock = _lock(retry_id)
        await lock.acquire()
        try:
            work = await _get(retry_id, user["id"])
            if work["status"] != "failed":
                raise HTTPException(409, "仅分析失败的作业可以重新分析。")
            work.update(meta=meta, image_count=len(images), status="analyzing", error="")
            await student_store.save(work)
        except BaseException:
            lock.release()
            raise
    else:
        work = await student_store.create(meta, len(images), user["id"])
        lock = _lock(work["id"])
        await lock.acquire()
    background.add_task(_process, work, images, lock)
    log_event(logging.INFO, "student.started", work_id=work["id"], image_count=len(images))
    return work


@router.post("/{work_id}/retry-illustrations", status_code=202)
async def retry_illustrations(work_id: str, background: BackgroundTasks, user: dict[str, Any] = Depends(auth.require_type("student"))) -> dict[str, Any]:
    lock = _lock(work_id)
    await lock.acquire()
    try:
        work = await _get(work_id, user["id"])
        if work["status"] != "illustration_failed":
            raise HTTPException(409, "当前作业没有需要重试的配图。")
        work.update(status="illustrating", error="")
        for layer in work["report"]["layered_homework"].values():
            for question in layer["questions"]:
                if question["illustration_required"] and not question.get("illustration_url"):
                    question["illustration_status"] = "pending"
        await student_store.save(work)
    except BaseException:
        lock.release()
        raise
    background.add_task(_process, work, None, lock)
    return work
