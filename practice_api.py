"""Returned tier practice: upload graded pages and read per-student mastery.

A practice job snapshots the case's approved A/B/C questions as its answer
key. Uploads reuse the batch flow's limits, lock and the two shared model
slots; the mastery analysis is computed by code from every upload of a case.
"""
from __future__ import annotations

import asyncio
import logging
from time import monotonic
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

import ai_usage
import auth
import batch_analysis
import batch_store
import case_store
import practice_store
from app_logging import exception_details, log_event
from providers import AnalysisContext
from providers.batch_report import DEFAULT_TIER_RULE, normalize_student_id
from providers.practice_report import (
    baseline_from_batch,
    practice_analysis,
    practice_eligibility,
    practice_key,
    practice_roster,
)
from providers.protocol import ProviderError

router = APIRouter()
teacher = Depends(auth.require_type("teacher"))


async def _case(case_id: str, user_id: str) -> dict[str, Any]:
    case = await case_store.get_case(case_id, user_id)
    if case is None:
        raise HTTPException(404, "案例不存在。")
    return case


async def _job(job_id: str, user_id: str) -> dict[str, Any]:
    job = await practice_store.get(job_id, user_id)
    if job is None:
        raise HTTPException(404, "练习回传任务不存在。")
    return job


def _meta(report: dict[str, Any]) -> dict[str, str]:
    info = report.get("class_info") or {}
    defaults = {"class_name": "班级", "subject": "数学", "grade": "六年级", "homework_topic": ""}
    return {key: str(info.get(key) or default)[:240] for key, default in defaults.items()}


def _job_summary(job: dict[str, Any]) -> dict[str, Any]:
    public = batch_analysis._with_counts(job)
    return {key: public[key] for key in ("id", "created_at", "status", "counts", "submission_counts")}


@router.get("/api/cases/{case_id}/practice")
async def case_practice(case_id: str, user: dict[str, Any] = teacher) -> dict[str, Any]:
    case = await _case(case_id, user["id"])
    report = case["report"]
    reason = practice_eligibility(report)
    jobs = await practice_store.list_for_case(case_id, user["id"])
    analysis = None
    if jobs:
        batch_job = await batch_store.get(report.get("batch_job_id") or "", user["id"])
        tier_rule = (report.get("batch_summary") or {}).get("tier_rule") or DEFAULT_TIER_RULE
        analysis = practice_analysis(jobs, baseline_from_batch(batch_job), practice_roster(report), tier_rule)
    return {"eligible": reason is None, "reason": reason or "",
            "jobs": [_job_summary(job) for job in reversed(jobs)], "analysis": analysis}


@router.post("/api/cases/{case_id}/practice-jobs", status_code=201)
async def create_practice_job(case_id: str, request: Request, user: dict[str, Any] = teacher) -> dict[str, Any]:
    data = await batch_analysis._body(request, batch_analysis.MAX_MANIFEST_BYTES)
    files = data.get("files")
    names = [file.get("name") if isinstance(file, dict) else None for file in files] if isinstance(files, list) else []
    if not 1 <= len(names) <= batch_analysis.MAX_FILES or any(
        not isinstance(name, str) or not name.strip() or len(name) > 240 for name in names
    ):
        raise HTTPException(400, f"请选择 1 至 {batch_analysis.MAX_FILES} 张练习图片。")
    case = await _case(case_id, user["id"])
    report = case["report"]
    reason = practice_eligibility(report)
    if reason:
        raise HTTPException(409, reason)
    batch_job = await batch_store.get(report["batch_job_id"], user["id"])
    if not batch_job or not batch_job.get("template"):
        raise HTTPException(409, "原批量任务不存在，无法对照原作业分析掌握情况。")
    try:
        key = practice_key(report, batch_job["template"])
    except (KeyError, ValueError):
        raise HTTPException(409, "分层题目与原作业不再一一对应，请刷新案例后重试。") from None
    job = await practice_store.create(
        case_id, user["id"], meta=_meta(report), key=key, roster=practice_roster(report),
        tier_rule=(report.get("batch_summary") or {}).get("tier_rule") or DEFAULT_TIER_RULE, names=names,
    )
    log_event(logging.INFO, "practice.created", job_id=job["id"], case_id=case_id, image_count=len(names))
    return batch_analysis._with_counts(job)


@router.get("/api/practice-jobs/{job_id}")
async def get_practice_job(job_id: str, user: dict[str, Any] = teacher) -> dict[str, Any]:
    return batch_analysis._with_counts(await _job(job_id, user["id"]))


@router.post("/api/practice-jobs/{job_id}/batch")
async def grade_practice(job_id: str, request: Request, user: dict[str, Any] = teacher) -> dict[str, Any]:
    async with batch_analysis._lock("practice:" + job_id):
        job = await _job(job_id, user["id"])
        data = await batch_analysis._body(request)
        supplied = data.get("items")
        if not isinstance(supplied, list) or not 1 <= len(supplied) <= batch_analysis.MAX_BATCH_SIZE:
            raise HTTPException(400, f"每批请发送 1 至 {batch_analysis.MAX_BATCH_SIZE} 张图片。")
        items = {item["id"]: item for item in job["items"]}
        images: list[dict[str, str]] = []
        for entry in supplied:
            item_id = entry.get("id") if isinstance(entry, dict) else None
            if not isinstance(item_id, str) or item_id not in items or item_id in {i["id"] for i in images}:
                raise HTTPException(400, "图片编号无效或重复。")
            name = entry.get("name", items[item_id]["name"])
            if not isinstance(name, str) or not name.strip() or len(name) > 240:
                raise HTTPException(400, "图片文件名无效。")
            images.append({"id": item_id, "url": batch_analysis._image(entry.get("url")), "file_type": "image", "name": name})
        if all(items[image["id"]]["status"] == "valid" for image in images):
            return batch_analysis._with_counts(job)
        if any(items[image["id"]]["status"] not in {"pending", "failed", "needs_review"} for image in images):
            raise HTTPException(409, "本批包含已完成或已排除的图片，请刷新进度。")
        for image in images:
            items[image["id"]].update(status="processing", reason="", questions=[], name=image["name"],
                                      student_id="", tier="", page=None, student_id_edited=False)
        job.update(status="analyzing", error="")
        item_ids = [image["id"] for image in images]
        started = monotonic()
        stage = "save_progress"
        log_event(logging.INFO, "practice.started", job_id=job_id, item_ids=item_ids, image_count=len(images))
        try:
            await practice_store.save(job)
            stage = "grading"
            provider = batch_analysis._provider()
            async with batch_analysis.MODEL_SLOTS:
                with ai_usage.scope(task_type="teacher_practice", task_id=job_id):
                    results = await provider.grade_practice_batch(images, job["key"], AnalysisContext(**job["meta"]))
            stage = "apply_results"
            for result in results:
                items[result["id"]].update({**result, "student_id": normalize_student_id(result.get("student_id"))})
        except ProviderError as exc:
            log_event(logging.WARNING, "practice.failed", job_id=job_id, item_ids=item_ids, stage=stage,
                      **exception_details(exc))
            reason = batch_analysis._failure_reason(exc, template_ready=True)
            for image in images:
                items[image["id"]].update(status="failed", reason=reason)
        except Exception as exc:
            log_event(logging.ERROR, "practice.failed", job_id=job_id, item_ids=item_ids, stage=stage,
                      **exception_details(exc))
            for image in images:
                items[image["id"]].update(status="failed", reason="分析服务暂不可用，请重试。")
        except asyncio.CancelledError:
            log_event(logging.WARNING, "practice.cancelled", job_id=job_id, item_ids=item_ids, stage=stage)
            for image in images:
                items[image["id"]].update(status="failed", reason="请求已中断，请重试。")
            raise
        finally:
            job["status"] = "ready"
            await practice_store.save(job)
            log_event(logging.INFO, "practice.finished", job_id=job_id, item_ids=item_ids,
                      elapsed_ms=round((monotonic() - started) * 1000),
                      statuses={item_id: items[item_id]["status"] for item_id in item_ids})
        return batch_analysis._with_counts(job)


@router.patch("/api/practice-jobs/{job_id}/items/{item_id}")
async def update_practice_item(job_id: str, item_id: str, request: Request, user: dict[str, Any] = teacher) -> dict[str, Any]:
    async with batch_analysis._lock("practice:" + job_id):
        job = await _job(job_id, user["id"])
        data = await batch_analysis._body(request, 1024)
        action = data.get("action")
        if action not in {"exclude", "assign_student"}:
            raise HTTPException(400, "无效操作。")
        item = next((item for item in job["items"] if item["id"] == item_id), None)
        if item is None:
            raise HTTPException(404, "图片不存在。")
        if item["status"] == "processing":
            raise HTTPException(409, "该图片正在处理。")
        if action == "exclude":
            # A graded page may be dropped only while its student's practice is unusable.
            if item["status"] == "valid":
                submission = next((s for s in job["submissions"] if item_id in s["item_ids"]), None)
                if submission is None or submission["status"] == "valid":
                    raise HTTPException(409, "该学生的练习已完整，不能排除其中的页面。")
            item.update(status="excluded", reason="教师已排除，不计入统计。", questions=[])
        else:
            if item["status"] != "valid":
                raise HTTPException(409, "只能为已完成批改的页面填写学号。")
            student_id = normalize_student_id(data.get("student_id"))
            if not student_id:
                raise HTTPException(400, "学号只能包含 1 至 32 位数字、字母、下划线或连字符。")
            item.update(student_id=student_id, student_id_edited=True)
        await practice_store.save(job)
        return batch_analysis._with_counts(job)
