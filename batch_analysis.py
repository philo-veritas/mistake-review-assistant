"""Small, resumable requests for one-page homework batches."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import weakref
from collections import Counter
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

import batch_store
from providers import AnalysisContext, OpenAIAnalysisProvider
from providers.protocol import ProviderResponseError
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


async def _get(job_id: str) -> dict[str, Any]:
    job = await batch_store.get(job_id)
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
async def create_job(request: Request) -> dict[str, Any]:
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
    return _public(await batch_store.create(meta, names))


@router.get("/{job_id}")
async def get_job(job_id: str) -> dict[str, Any]:
    return _public(await _get(job_id))


@router.post("/{job_id}/batch")
async def analyze_batch(job_id: str, request: Request) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id)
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
        try:
            await batch_store.save(job)
            provider = _provider()
            if not job["template"]:
                async with MODEL_SLOTS:
                    template = await provider.build_homework_template(images[0], context)
                job["template"] = template
                job["meta"]["homework_topic"] = context.homework_topic or template["homework_topic"]
                context = AnalysisContext(**job["meta"])
                await batch_store.save(job)
            async with MODEL_SLOTS:
                results = await provider.grade_homework_batch(images, job["template"], context)
            for result in results:
                items[result["id"]].update(result)
        except ProviderResponseError:
            reason = "无法建立完整题目模板，请替换第一张图片或将其排除。" if not job["template"] else "本批识别结果不完整，请重试。"
            for image in images:
                items[image["id"]].update(status="needs_review" if not job["template"] else "failed", reason=reason)
        except Exception:
            for image in images:
                items[image["id"]].update(status="failed", reason="分析服务暂不可用，请重试。")
        except asyncio.CancelledError:
            for image in images:
                items[image["id"]].update(status="failed", reason="请求已中断，请重试。")
            raise
        finally:
            job["status"] = "ready" if job["template"] else "waiting_template"
            await batch_store.save(job)
        return _public(job)


@router.patch("/{job_id}/items/{item_id}")
async def exclude_item(job_id: str, item_id: str, request: Request) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id)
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
async def finalize_job(job_id: str) -> dict[str, Any]:
    async with _lock(job_id):
        job = await _get(job_id)
        if job["status"] == "completed":
            return _public(job)
        if not job["template"] or not any(item["status"] == "valid" for item in job["items"]):
            raise HTTPException(409, "至少需要一份有效作业才能生成报告。")
        if any(item["status"] in {"pending", "processing"} for item in job["items"]):
            raise HTTPException(409, "仍有图片待处理，请继续上传或排除后生成报告。")
        job.update(status="finalizing", error="")
        try:
            await batch_store.save(job)
            aggregate = aggregate_results(job["template"], job["items"])
            async with MODEL_SLOTS:
                report = await _provider().generate_batch_report(job["template"], aggregate, AnalysisContext(**job["meta"]))
            report["batch_job_id"] = job["id"]
            job = await batch_store.complete(job, report)
        except asyncio.CancelledError:
            persisted = await batch_store.get(job_id)
            if not persisted or persisted["status"] != "completed":
                job.update(status="ready", error="报告生成中断，已完成批改仍保留。")
                await batch_store.save(job)
            raise
        except Exception:
            job.update(status="ready", error="报告生成暂未完成，已保留批改结果，请重试生成。")
            await batch_store.save(job)
        return _public(job)
