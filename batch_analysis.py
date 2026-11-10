"""Small, resumable requests for one-page homework batches."""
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
from providers.batch_report import aggregate_results

router = APIRouter(prefix="/api/analysis-jobs")
MAX_FILES = 60
MAX_BATCH_SIZE = 4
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


def _failure_reason(exc: ProviderError, *, template_ready: bool) -> str:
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
        return "本批识别结果不完整，请重试。" if template_ready else "无法建立完整题目模板，请替换第一张图片或将其排除。"
    return "分析服务暂不可用，请重试。"


def _lock(job_id: str) -> asyncio.Lock:
    lock = _locks.get(job_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[job_id] = lock
    if lock.locked():
        raise HTTPException(409, "这份作业正在处理，请等待当前请求完成。")
    return lock


def _public(job: dict[str, Any]) -> dict[str, Any]:
    counts = Counter(item["status"] for item in job["items"])
    return {**job, "counts": {"total": len(job["items"]), **{
        key: counts[key] for key in ("pending", "processing", "valid", "needs_review", "failed", "excluded")
    }}}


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


@router.post("", status_code=201)
async def create_job(request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    data = await _body(request, 64 * 1024)
    try:
        meta = Metadata.model_validate(data.get("meta")).model_dump()
        files = data.get("files")
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_FILES:
            raise ValueError
        names = [file.get("name") if isinstance(file, dict) else None for file in files]
        if any(not isinstance(name, str) or not name.strip() or len(name) > 240 for name in names):
            raise ValueError
    except (ValidationError, ValueError):
        raise HTTPException(400, "请填写班级信息，并选择 1 至 60 张作业图片。") from None
    job = await batch_store.create(meta, names, user["id"])
    log_event(logging.INFO, "batch.created", job_id=job["id"], image_count=len(names))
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
        if not isinstance(supplied, list) or not 1 <= len(supplied) <= MAX_BATCH_SIZE:
            raise HTTPException(400, "每批请发送 1 至 4 张图片。")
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
        if not job["template"]:
            first = next((item for item in job["items"] if item["status"] != "excluded"), None)
            if len(images) != 1 or not first or images[0]["id"] != first["id"]:
                raise HTTPException(400, "请先发送第一张完整作业，建立题目模板。")
        for image in images:
            items[image["id"]].update(status="processing", reason="", questions=[], name=image["name"])
        job.update(status="analyzing", error="")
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
                        template = await provider.build_homework_template(images[0], context)
                job["template"] = template
                log_event(logging.INFO, "batch.template_ready", job_id=job_id,
                          question_count=len(template["questions"]))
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
                items[result["id"]].update(result)
        except ProviderError as exc:
            log_event(logging.WARNING, "batch.failed", job_id=job_id, item_ids=item_ids,
                      stage=stage, **exception_details(exc))
            reason = _failure_reason(exc, template_ready=bool(job["template"]))
            status = "needs_review" if isinstance(exc, ProviderResponseError) and not job["template"] else "failed"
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


@router.patch("/{job_id}/items/{item_id}")
async def exclude_item(job_id: str, item_id: str, request: Request, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id, user["id"])
        _editable(job)
        data = await _body(request, 1024)
        if data.get("action") != "exclude":
            raise HTTPException(400, "无效操作。")
        item = next((item for item in job["items"] if item["id"] == item_id), None)
        if item is None:
            raise HTTPException(404, "图片不存在。")
        if item["status"] in {"valid", "processing"}:
            raise HTTPException(409, "该图片已完成或正在处理。")
        item.update(status="excluded", reason="教师已排除，不计入统计。", questions=[])
        await batch_store.save(job)
        return _public(job)


@router.post("/{job_id}/finalize")
async def finalize_job(job_id: str, user: dict[str, Any] = Depends(auth.require_type("teacher"))) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id, user["id"])
        if job["status"] == "completed":
            return _public(job)
        if not job["template"] or not any(item["status"] == "valid" for item in job["items"]):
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
            aggregate = aggregate_results(job["template"], job["items"])
            stage = "report"
            async with MODEL_SLOTS:
                with ai_usage.scope(task_type="teacher_batch", task_id=job_id):
                    report = await _provider().generate_batch_report(job["template"], aggregate, AnalysisContext(**job["meta"]))
            report["batch_job_id"] = job["id"]
            stage = "save_report"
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
            job.update(status="ready", error="报告生成暂未完成，已保留批改结果，请重试生成。")
            await batch_store.save(job)
        log_event(logging.INFO, "batch.report_finished", job_id=job_id, status=job["status"],
                  elapsed_ms=round((monotonic() - started) * 1000))
        return _public(job)
