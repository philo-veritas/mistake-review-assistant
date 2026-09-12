"""Validated homework facts and deterministic class statistics."""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
from typing import Annotated, Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app_logging import log_event

from .protocol import AnalysisContext, ProviderResponseError

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
VERDICTS = ("correct", "wrong", "unanswered", "unreadable")
TIER_LABELS = {"A": "学有余力", "B": "中等水平", "C": "基础薄弱"}


class _FactModel(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class TemplateQuestion(_FactModel):
    id: Text
    stem: Text
    options: list[Text]
    knowledge_point: Text
    reference_answer: Text | None
    answer_explanation: str


class HomeworkTemplate(_FactModel):
    homework_topic: Text = Field(max_length=240)
    questions: list[TemplateQuestion] = Field(min_length=1, max_length=60)

    @model_validator(mode="after")
    def unique_questions(self) -> HomeworkTemplate:
        if len({question.id for question in self.questions}) != len(self.questions):
            raise ValueError("template question IDs must be unique")
        return self


class QuestionResult(_FactModel):
    question_id: Text
    status: Literal["correct", "wrong", "unanswered", "unreadable"]
    student_answer: str
    error_reason: str


class SubmissionResult(_FactModel):
    id: Text
    status: Literal["valid", "needs_review", "failed"]
    reason: str
    questions: list[QuestionResult]


class GradingResponse(_FactModel):
    results: list[SubmissionResult]


def _validation_issues(error: ValidationError) -> list[dict[str, Any]]:
    return [
        {"path": list(issue["loc"]), "type": issue["type"]}
        for issue in error.errors(include_input=False, include_context=False, include_url=False)[:20]
    ]


def normalize_template(payload: Mapping[str, Any], context: AnalysisContext) -> dict[str, Any]:
    data = payload.get("template", payload)
    try:
        template = HomeworkTemplate.model_validate(data).model_dump()
    except ValidationError as exc:
        log_event(logging.WARNING, "provider.validation_failed", stage="template", category="schema",
                  issues=_validation_issues(exc))
        raise ProviderResponseError("首张图片无法建立完整题目模板，请更换清晰、完整的作业图片", code="invalid_response") from None
    if context.homework_topic.strip():
        template["homework_topic"] = context.homework_topic.strip()
    log_event(logging.INFO, "provider.validation_completed", stage="template", question_count=len(template["questions"]))
    return template


def normalize_results(
    payload: Mapping[str, Any],
    item_ids: Sequence[str],
    template: Mapping[str, Any],
) -> list[dict[str, Any]]:
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        log_event(logging.WARNING, "provider.validation_failed", stage="grading", category="results_type",
                  results_type=type(raw_results).__name__, expected_count=len(item_ids),
                  known_root_fields=[key for key in ("id", "status", "reason", "questions", "results", "error") if key in payload])
        raise ProviderResponseError("批量批改结果结构无效，请重试本批作业", code="invalid_response")
    indexed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in raw_results:
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            indexed[raw["id"]].append(raw)
    expected = {question["id"]: question for question in template["questions"]}
    results = []
    for item_index, item_id in enumerate(item_ids):
        failure = {"id": item_id, "status": "failed", "reason": "模型未返回唯一、完整的批改结果，请重试", "questions": []}
        matches = indexed[item_id]
        if len(matches) != 1:
            log_event(logging.WARNING, "provider.validation_failed", stage="grading", category="submission_match",
                      item_index=item_index, match_count=len(matches), returned_count=len(raw_results))
            results.append(failure)
            continue
        category = "schema"
        try:
            result = SubmissionResult.model_validate(matches[0]).model_dump()
            if result["status"] == "valid":
                questions = result["questions"]
                if len(questions) != len(expected) or {q["question_id"] for q in questions} != set(expected):
                    category = "question_coverage"
                    raise ValueError("submission must contain every template question once")
                for question in questions:
                    if expected[question["question_id"]]["reference_answer"] is None:
                        question.update(status="unreadable", error_reason="参考答案待确认")
                    elif question["status"] in {"correct", "wrong"} and not question["student_answer"].strip():
                        question.update(status="unreadable", error_reason="未识别到可核对的学生答案")
                    elif question["status"] == "wrong" and not question["error_reason"].strip():
                        question["error_reason"] = "错因待确认"
                if all(question["status"] == "unreadable" for question in questions):
                    result.update(status="needs_review", reason="作业答案无法可靠判断，请核查图片或参考答案", questions=[])
            else:
                if not result["reason"].strip():
                    category = "missing_review_reason"
                    raise ValueError("excluded submissions need an explanation")
                result["questions"] = []
        except (ValidationError, ValueError) as exc:
            log_event(logging.WARNING, "provider.validation_failed", stage="grading", category=category,
                      item_index=item_index, expected_questions=len(expected),
                      issues=_validation_issues(exc) if isinstance(exc, ValidationError) else [])
            result = failure
        results.append(result)
    log_event(logging.INFO, "provider.validation_completed", stage="grading", expected_count=len(item_ids),
              returned_count=len(raw_results), states=dict(Counter(result["status"] for result in results)))
    return results


def aggregate_results(template: Mapping[str, Any], items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Pool answer opportunities, excluding uncertain answers and invalid pages."""
    totals = Counter({verdict: 0 for verdict in VERDICTS})
    states = Counter(item["status"] for item in items)
    by_question = {
        question["id"]: {
            "question_id": question["id"], "stem": question["stem"],
            "knowledge_point": question["knowledge_point"],
            **{verdict: 0 for verdict in VERDICTS}, "typical_errors": [],
        }
        for question in template["questions"]
    }
    by_knowledge: dict[str, Counter] = defaultdict(Counter)
    reasons: dict[str, Counter] = defaultdict(Counter)
    for item in items:
        if item["status"] != "valid":
            continue
        for result in item["questions"]:
            question = by_question[result["question_id"]]
            verdict = result["status"]
            totals[verdict] += 1
            question[verdict] += 1
            point = question["knowledge_point"]
            by_knowledge[point][verdict] += 1
            if verdict in ("wrong", "unanswered"):
                reason = "未作答" if verdict == "unanswered" else (result["error_reason"].strip() or "错因待确认")
                reasons[point][reason] += 1
                if reason not in question["typical_errors"] and len(question["typical_errors"]) < 3:
                    question["typical_errors"].append(reason)
    weak_points = []
    for point, counts in by_knowledge.items():
        errors = counts["wrong"] + counts["unanswered"]
        known = counts["correct"] + errors
        if errors:
            weak_points.append({
                "knowledge_point": point, "error_rate": errors / known,
                "typical_errors": [reason for reason, _ in reasons[point].most_common(3)],
            })
    weak_points.sort(key=lambda point: point["error_rate"], reverse=True)
    known = totals["correct"] + totals["wrong"] + totals["unanswered"]
    summary = {
        "submitted_count": len(items), "valid_count": states["valid"],
        "needs_review_count": states["needs_review"], "failed_count": states["failed"],
        "excluded_count": states["excluded"],
        "pending_count": sum(count for status, count in states.items() if status not in {"valid", "needs_review", "failed", "excluded"}),
        **{f"{verdict}_count": totals[verdict] for verdict in VERDICTS},
        "question_stats": list(by_question.values()),
    }
    return {
        "overall_data_overview": {
            "total_students": states["valid"], "accuracy_rate": totals["correct"] / known if known else None,
            "average_score": None,
            "high_frequency_errors": [
                {"knowledge_point": point["knowledge_point"], "error_rate": point["error_rate"], "common_error_type": "；".join(point["typical_errors"])}
                for point in weak_points
            ],
        },
        "weak_knowledge_points_ranking": weak_points,
        "student_tier_list": {key: {"label": label, "student_count": None} for key, label in TIER_LABELS.items()},
        "batch_summary": summary,
    }
