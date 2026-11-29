"""Returned tier practice: page validation, per-student grouping and mastery.

The teacher prints one tier's practice sheet per student. Each returned page
carries a handwritten student ID and a printed tier label. Pages are graded
independently against an answer-key snapshot; code groups them by student,
checks that every question of the tier arrived exactly once, and compares
knowledge-point accuracy with the student's original homework.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
from typing import Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app_logging import log_event

from .batch_report import (
    DEFAULT_TIER_RULE,
    SUBMISSION_STATES,
    TIER_LABELS,
    QuestionResult,
    _id_order,
    _validation_issues,
    build_submissions,
    normalize_student_id,
)
from .protocol import ProviderResponseError

TIERS = ("A", "B", "C")
# Mastery is judged per knowledge point from the questions a student did.
MASTERED_MIN = 0.8
PARTIAL_MIN = 0.5
# A knowledge-point accuracy change smaller than this is treated as unchanged.
CHANGE_MIN = 0.2


class _FactModel(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class PracticePage(_FactModel):
    """One graded practice page; `id` is the uploaded page item."""

    id: str = Field(min_length=1)
    status: Literal["valid", "needs_review", "failed"]
    reason: str
    student_id: str = ""
    tier: Literal["A", "B", "C", ""] = ""
    page: int | None = None
    questions: list[QuestionResult]


class PracticeGradingResponse(_FactModel):
    results: list[PracticePage]


def practice_eligibility(report: Mapping[str, Any]) -> str | None:
    """Return why a case cannot take returned practice, or None when it can."""
    if not report.get("question_alignment") or not report.get("batch_job_id"):
        return "仅支持按学号分层、题目与原作业逐题对应的批量案例。"
    if not (report.get("batch_summary") or {}).get("students"):
        return "该案例没有学生分层名单，无法按学号回传练习。"
    tiers = report.get("layered_homework") or {}
    if any(not question.get("approved") for tier in TIERS for question in (tiers.get(tier) or {}).get("questions", [])):
        return "A/B/C 三层题目需全部审核通过后，才能回传练习；答案以审核后的版本为准。"
    return None


def practice_key(report: Mapping[str, Any], template: Mapping[str, Any]) -> dict[str, Any]:
    """Snapshot the approved tiers; later case edits must not change grading."""
    alignment = report["question_alignment"]
    source = {question["id"]: question for question in template["questions"]}
    tiers: dict[str, list[dict[str, Any]]] = {}
    for tier in TIERS:
        questions = report["layered_homework"][tier]["questions"]
        if len(questions) != len(alignment):
            raise ValueError("tier questions no longer match the original homework")
        tiers[tier] = [
            {
                "id": f"{tier}{index}",
                "number": index,
                "question_type": question["question_type"],
                "question_content": question["question_content"],
                "options": list(question.get("options") or []),
                "answer": question.get("answer", ""),
                # Group by the original question's knowledge point so practice
                # and baseline compare the same thing even if a tier was edited.
                "knowledge_point": source[contract["template_question_id"]]["knowledge_point"],
                "source_question_id": contract["template_question_id"],
            }
            for index, (question, contract) in enumerate(zip(questions, alignment), 1)
        ]
    return {"tiers": tiers, "knowledge_points": list(dict.fromkeys(q["knowledge_point"] for q in template["questions"]))}


def practice_roster(report: Mapping[str, Any]) -> dict[str, str]:
    return {
        student["student_id"]: student["tier"]
        for student in (report.get("batch_summary") or {}).get("students", [])
        if student.get("student_id") and student.get("tier") in TIERS
    }


def model_key(key: Mapping[str, Any]) -> dict[str, Any]:
    """The answer key sent for grading: questions only, no knowledge mapping or IDs."""
    return {
        tier: [
            {field: question[field] for field in ("id", "number", "question_type", "question_content", "options", "answer")}
            for question in questions
        ]
        for tier, questions in key["tiers"].items()
    }


def normalize_practice_results(
    payload: Mapping[str, Any], item_ids: Sequence[str], key: Mapping[str, Any],
) -> list[dict[str, Any]]:
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        log_event(logging.WARNING, "provider.validation_failed", stage="practice_grading", category="results_type",
                  results_type=type(raw_results).__name__, expected_count=len(item_ids))
        raise ProviderResponseError("练习批改结果结构无效，请重试本批图片", code="invalid_response")
    indexed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in raw_results:
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            indexed[raw["id"]].append({**raw, "student_id": normalize_student_id(raw.get("student_id"))})
    tier_ids = {tier: {question["id"] for question in questions} for tier, questions in key["tiers"].items()}
    results = []
    for item_index, item_id in enumerate(item_ids):
        failure = {"id": item_id, "status": "failed", "reason": "模型未返回唯一、完整的批改结果，请重试",
                   "student_id": "", "tier": "", "page": None, "questions": []}
        matches = indexed[item_id]
        if len(matches) != 1:
            log_event(logging.WARNING, "provider.validation_failed", stage="practice_grading",
                      category="submission_match", item_index=item_index, match_count=len(matches))
            results.append(failure)
            continue
        category = "schema"
        try:
            result = PracticePage.model_validate(matches[0]).model_dump()
            if result["page"] is not None and not 1 <= result["page"] <= 20:
                result["page"] = None
            if result["status"] == "valid":
                ids = [question["question_id"] for question in result["questions"]]
                if not result["tier"]:
                    category = "tier"
                    raise ValueError("valid pages must identify their tier")
                if not ids or len(set(ids)) != len(ids) or not set(ids) <= tier_ids[result["tier"]]:
                    category = "question_coverage"
                    raise ValueError("page questions must belong to its tier once")
                for question in result["questions"]:
                    if question["status"] in {"correct", "wrong"} and not question["student_answer"].strip():
                        question.update(status="unreadable", error_reason="未识别到可核对的学生答案")
                    elif question["status"] == "wrong" and not question["error_reason"].strip():
                        question["error_reason"] = "错因待确认"
            else:
                if not result["reason"].strip():
                    category = "missing_review_reason"
                    raise ValueError("review pages need an explanation")
                result["questions"] = []
        except (ValidationError, ValueError) as exc:
            log_event(logging.WARNING, "provider.validation_failed", stage="practice_grading", category=category,
                      item_index=item_index,
                      issues=_validation_issues(exc) if isinstance(exc, ValidationError) else [])
            result = failure
        results.append(result)
    log_event(logging.INFO, "provider.validation_completed", stage="practice_grading", expected_count=len(item_ids),
              returned_count=len(raw_results), states=dict(Counter(result["status"] for result in results)))
    return results


def _numbers(ids: Sequence[str]) -> str:
    shown = "、".join(question_id[1:] for question_id in ids[:6])
    return shown + ("等" if len(ids) > 6 else "")


def build_practice_submissions(
    items: Sequence[Mapping[str, Any]], key: Mapping[str, Any], roster: Mapping[str, str],
) -> list[dict[str, Any]]:
    """Group graded pages by student ID; only a complete, consistent tier is valid."""
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        if item["status"] == "excluded":
            continue
        student_id = item.get("student_id") or ""
        if student_id and item["status"] in {"valid", "needs_review"}:
            groups.setdefault("sid:" + student_id, []).append(item)
        elif item["status"] == "valid":
            groups["page:" + item["id"]] = [item]
        # Ungraded or failed pages carry no ID yet and belong to nobody.
    submissions = []
    for group_key, pages in groups.items():
        student_id = pages[0].get("student_id", "") if group_key.startswith("sid:") else ""
        submission: dict[str, Any] = {
            "id": group_key, "student_id": student_id, "tier": "", "roster_tier": roster.get(student_id, ""),
            "in_roster": student_id in roster, "item_ids": [page["id"] for page in pages],
            "status": "needs_review", "reason": "", "questions": [],
        }
        submissions.append(submission)
        if not student_id:
            submission["reason"] = "未识别到页眉学号，请填写本页学号"
            continue
        flagged = next((page for page in pages if page["status"] != "valid"), None)
        if flagged:
            submission["reason"] = flagged.get("reason") or "存在待核查页面"
            continue
        tiers = sorted({page["tier"] for page in pages})
        if len(tiers) > 1:
            submission["reason"] = f"各页层级不一致（{'、'.join(tiers)} 层），请核对学号"
            continue
        tier = submission["tier"] = tiers[0]
        if submission["roster_tier"] and submission["roster_tier"] != tier:
            submission["reason"] = f"名单为 {submission['roster_tier']} 层，作答的是 {tier} 层练习，请核对学号"
            continue
        answered = Counter(question["question_id"] for page in pages for question in page["questions"])
        expected = [question["id"] for question in key["tiers"][tier]]
        duplicated = [question_id for question_id in expected if answered[question_id] > 1]
        missing = [question_id for question_id in expected if not answered[question_id]]
        if duplicated:
            submission["reason"] = f"第 {_numbers(duplicated)} 题重复出现，请排除重复页面"
        elif missing:
            submission["reason"] = f"缺少第 {_numbers(missing)} 题，可能缺页"
        else:
            by_id = {question["question_id"]: question for page in pages for question in page["questions"]}
            submission.update(status="valid", questions=[by_id[question_id] for question_id in expected])
    return submissions


def summarize_practice_job(job: Mapping[str, Any]) -> dict[str, Any]:
    submissions = build_practice_submissions(job["items"], job["key"], job["roster"])
    counts = Counter(submission["status"] for submission in submissions)
    return {
        "submissions": [{k: v for k, v in submission.items() if k != "questions"} for submission in submissions],
        "submission_counts": {"total": len(submissions), **{state: counts[state] for state in SUBMISSION_STATES}},
    }


def _tally(pairs: Sequence[tuple[str, str]]) -> dict[str, list[int]]:
    """Map knowledge point to [correct, known]; unreadable answers are left out."""
    tally: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for knowledge_point, status in pairs:
        if status == "unreadable":
            continue
        tally[knowledge_point][1] += 1
        tally[knowledge_point][0] += status == "correct"
    return tally


def _level(correct: int, known: int) -> str:
    if not known:
        return "unknown"
    rate = correct / known
    return "mastered" if rate >= MASTERED_MIN else "partial" if rate >= PARTIAL_MIN else "weak"


def _change(now: Sequence[int], before: Sequence[int] | None) -> str:
    if not before or not before[1] or not now[1]:
        return "none"
    delta = now[0] / now[1] - before[0] / before[1]
    return "up" if delta >= CHANGE_MIN else "down" if delta <= -CHANGE_MIN else "same"


def baseline_from_batch(job: Mapping[str, Any] | None) -> dict[str, dict[str, list[int]]]:
    """Per-student knowledge-point counts from the original homework."""
    if not job or not job.get("template"):
        return {}
    knowledge = {question["id"]: question["knowledge_point"] for question in job["template"]["questions"]}
    baseline = {}
    for submission in build_submissions(job["items"], job["template"], job.get("pages_per_submission", 1)):
        if submission["status"] == "valid" and submission.get("student_id"):
            baseline[submission["student_id"]] = dict(_tally([
                (knowledge[question["question_id"]], question["status"]) for question in submission["questions"]
            ]))
    return baseline


def _suggestion(tier: str, accuracy: float | None, rule: Mapping[str, float]) -> tuple[str, str]:
    order = ["C", "B", "A"]
    position = order.index(tier)
    if accuracy is not None and accuracy >= rule["A_min"] and tier != "A":
        return "up", order[position + 1]
    if accuracy is not None and accuracy < rule["C_below"] and tier != "C":
        return "down", order[position - 1]
    return "keep", tier


def practice_analysis(
    jobs: Sequence[Mapping[str, Any]],
    baseline: Mapping[str, Mapping[str, Sequence[int]]],
    roster: Mapping[str, str],
    tier_rule: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Combine every returned upload; a later upload replaces a student's earlier one."""
    rule = {**DEFAULT_TIER_RULE, **(tier_rule or {})}
    latest: dict[str, tuple[Mapping[str, Any], dict[str, Any]]] = {}
    pending: dict[str, dict[str, Any]] = {}
    for job in sorted(jobs, key=lambda job: job["created_at"]):
        for submission in build_practice_submissions(job["items"], job["key"], job["roster"]):
            if submission["status"] == "valid":
                latest[submission["student_id"]] = (job, submission)
            elif submission["status"] == "needs_review":
                pending[submission["student_id"] or f"{job['id']}:{submission['id']}"] = {
                    "student_id": submission["student_id"], "reason": submission["reason"], "job_id": job["id"],
                }
    issues = [issue for issue_key, issue in pending.items() if issue_key not in latest]
    knowledge_order: list[str] = []
    students = []
    for student_id in sorted(latest, key=_id_order):
        job, submission = latest[student_id]
        questions = {question["id"]: question for question in job["key"]["tiers"][submission["tier"]]}
        for point in job["key"]["knowledge_points"]:
            if point not in knowledge_order:
                knowledge_order.append(point)
        tally = _tally([(questions[result["question_id"]]["knowledge_point"], result["status"])
                        for result in submission["questions"]])
        before = baseline.get(student_id, {})
        correct = sum(value[0] for value in tally.values())
        known = sum(value[1] for value in tally.values())
        before_correct = sum(value[0] for value in before.values())
        before_known = sum(value[1] for value in before.values())
        accuracy = correct / known if known else None
        suggestion, suggested_tier = _suggestion(submission["tier"], accuracy, rule)
        students.append({
            "student_id": student_id,
            "tier": submission["tier"],
            "in_roster": submission["in_roster"],
            "correct": correct,
            "known": known,
            "accuracy": round(accuracy, 4) if accuracy is not None else None,
            "baseline_accuracy": round(before_correct / before_known, 4) if before_known else None,
            "suggestion": suggestion,
            "suggested_tier": suggested_tier,
            "knowledge_points": [
                {
                    "knowledge_point": point,
                    "correct": tally[point][0],
                    "known": tally[point][1],
                    "level": _level(*tally[point]),
                    "baseline": ({"correct": before[point][0], "known": before[point][1],
                                  "level": _level(*before[point])} if point in before else None),
                    "change": _change(tally[point], before.get(point)),
                }
                for point in knowledge_order if point in tally
            ],
        })
    points = []
    for point in knowledge_order:
        rows = [(student, row) for student in students for row in student["knowledge_points"]
                if row["knowledge_point"] == point]
        levels = Counter(row["level"] for _, row in rows)
        changes = Counter(row["change"] for _, row in rows)
        points.append({
            "knowledge_point": point,
            "student_count": len(rows),
            "levels": {level: levels[level] for level in ("mastered", "partial", "weak", "unknown")},
            "changes": {change: changes[change] for change in ("up", "same", "down", "none")},
            "weak_students": [student["student_id"] for student, row in rows if row["level"] == "weak"],
        })
    return {
        "thresholds": {"mastered": MASTERED_MIN, "partial": PARTIAL_MIN, "change": CHANGE_MIN},
        "tier_rule": rule,
        "tier_labels": TIER_LABELS,
        "roster_count": len(roster),
        "returned_count": len(students),
        "not_returned": sorted((sid for sid in roster if sid not in latest), key=_id_order),
        "issues": issues,
        "students": students,
        "knowledge_points": points,
    }
