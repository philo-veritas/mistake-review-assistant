"""Aggregate a student's saved grading results and diagnose recurring mistakes."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from itertools import islice, zip_longest
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import ValidationError

import ai_usage
import auth
import student_store
from app_logging import log_event
from batch_analysis import MODEL_SLOTS
from providers import AnalysisContext, OpenAIAnalysisProvider, ProviderError
from providers.protocol import ProviderConfigurationError, ProviderResponseError
from providers.student_report import StudentStageDiagnosis

router = APIRouter(prefix="/api/student/stage-review")
require_student = auth.require_type("student")
MINIMUM = 3
STATUSES = ("correct", "wrong", "unanswered", "unreadable")
LOCAL_TIME = timezone(timedelta(hours=8))
_generating: set[str] = set()
WrongQuestions = list[list[tuple[dict[str, Any], dict[str, Any]]]]


@dataclass(frozen=True)
class ReviewScope:
    grade: str
    subject: str
    start: date
    end: date


def review_scope(
    grade: str = Query(min_length=1, max_length=80),
    subject: str = Query(min_length=1, max_length=80),
    start: date = Query(alias="from"),
    end: date = Query(alias="to"),
) -> ReviewScope:
    if start > end or start == date.min:
        raise HTTPException(400, "请选择有效的开始和结束日期。")
    return ReviewScope(grade, subject, start, end)


def _account_id(user: dict[str, Any]) -> str:
    if not user["id"]:
        raise HTTPException(401, "请先登录学生账号。")
    return user["id"]


async def _snapshot(account_id: str, scope: ReviewScope) -> tuple[dict[str, Any], WrongQuestions]:
    start = datetime.combine(scope.start, time.min, LOCAL_TIME).astimezone(timezone.utc)
    end = datetime.combine(scope.end, time.max, LOCAL_TIME).astimezone(timezone.utc)
    works = await student_store.list_stage_work(
        account_id, scope.grade, scope.subject, start.isoformat(), end.isoformat(),
    )
    records = []
    counts = dict.fromkeys(STATUSES, 0)
    wrong_by_work = []
    wrong_by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for work in works:
        questions = work["questions"]
        if not any(question["status"] in STATUSES[:3] for question in questions):
            continue
        records.append({"id": work["id"], "title": work["title"], "created_at": work["created_at"],
                        "question_count": len(questions)})
        errors = []
        for number, question in enumerate(questions, 1):
            counts[question["status"]] += 1
            if question["status"] != "wrong":
                continue
            reference = {"work_id": work["id"], "question_number": number}
            wrong_by_topic[question["knowledge_point"].strip()].append(reference)
            errors.append((reference, question))
        if errors:
            wrong_by_work.append(errors)
    summary: dict[str, Any] = {"minimum": MINIMUM, "homework": records, "statistics": None}
    if len(records) >= MINIMUM:
        recurring = []
        for topic, references in wrong_by_topic.items():
            work_count = len({reference["work_id"] for reference in references})
            if work_count >= 2:
                recurring.append({"knowledge_point": topic, "work_count": work_count, "references": references})
        recurring.sort(key=lambda item: (-item["work_count"], -len(item["references"]), item["knowledge_point"]))
        gradable = counts["correct"] + counts["wrong"] + counts["unanswered"]
        summary["statistics"] = {
            "counts": counts, "total_questions": gradable + counts["unreadable"], "gradable": gradable,
            "accuracy": counts["correct"] / gradable, "recurring": recurring,
            "can_diagnose": len(wrong_by_work) >= 2,
        }
    return summary, wrong_by_work


def _diagnosis_input(
    wrong_by_work: WrongQuestions,
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    evidence = []
    references = {}
    # Round-robin so a long worksheet cannot consume the evidence budget by itself.
    questions = (item for row in zip_longest(*wrong_by_work) for item in row if item is not None)
    work_numbers = {}
    for evidence_id, (reference, question) in enumerate(islice(questions, 36), 1):
        work_number = work_numbers.setdefault(reference["work_id"], len(work_numbers) + 1)
        evidence.append({
            "id": evidence_id, "homework_number": work_number, "question_number": reference["question_number"],
            "knowledge_point": question["knowledge_point"][:160], "question": question["question_content"][:900],
            "student_answer": question["student_answer"][:360], "reference_answer": question["reference_answer"][:360],
            "explanation": question["explanation"][:600],
        })
        references[evidence_id] = reference
    return evidence, references


def _validate_diagnosis(payload: dict[str, Any], references: dict[int, dict[str, Any]]) -> dict[str, Any]:
    try:
        result = StudentStageDiagnosis.model_validate(payload)
    except ValidationError:
        raise ProviderResponseError("阶段诊断结构无效。", code="invalid_response") from None
    findings = []
    for finding in result.findings:
        ids = set(finding.evidence_ids)
        if (len(ids) != len(finding.evidence_ids) or not ids <= references.keys()
                or len({references[item]["work_id"] for item in ids}) < 2):
            raise ProviderResponseError("阶段诊断引用无效。", code="invalid_reference")
        findings.append({**finding.model_dump(exclude={"evidence_ids"}),
                         "references": [references[item] for item in finding.evidence_ids]})
    return {"findings": findings}


@router.get("")
async def get_stage_review(
    response: Response, scope: ReviewScope = Depends(review_scope), user: dict[str, Any] = Depends(require_student),
) -> dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    summary, _ = await _snapshot(_account_id(user), scope)
    return summary


@router.post("")
async def generate_stage_review(
    request: Request, response: Response,
    scope: ReviewScope = Depends(review_scope), user: dict[str, Any] = Depends(require_student),
) -> dict[str, Any]:
    account_id = _account_id(user)
    if request.headers.get("x-requested-with") != "student-stage-review":
        raise HTTPException(403, "请从学生作业本生成 AI 复盘。")
    if account_id in _generating:
        raise HTTPException(409, "已有 AI 复盘正在生成，请稍后查看或重试。")
    _generating.add(account_id)
    response.headers["Cache-Control"] = "no-store"
    try:
        summary, wrong_by_work = await _snapshot(account_id, scope)
        if summary["statistics"] is None:
            raise HTTPException(409, f"所选范围内至少需要 {MINIMUM} 份有效作业。")
        if not summary["statistics"]["can_diagnose"]:
            return {"summary": summary, "diagnosis": {"findings": []}}
        evidence, references = _diagnosis_input(wrong_by_work)
        async with asyncio.timeout(300), MODEL_SLOTS:
            with ai_usage.scope(account_id=account_id, account_type="student", task_type="student_stage_review"):
                payload = await OpenAIAnalysisProvider().diagnose_student_stage(
                    evidence, AnalysisContext(grade=scope.grade, subject=scope.subject),
                )
        return {"summary": summary, "diagnosis": _validate_diagnosis(payload, references)}
    except ProviderConfigurationError:
        raise HTTPException(503, "阶段复盘模型尚未配置。") from None
    except (ProviderError, TimeoutError) as exc:
        log_event(logging.WARNING, "student_stage_review.failed", code=getattr(exc, "code", "timeout"))
        raise HTTPException(502, "AI 复盘生成失败，请稍后重试。") from None
    finally:
        _generating.remove(account_id)
