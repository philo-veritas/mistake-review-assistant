"""Validated homework facts and deterministic class statistics.

A teacher batch stores one item per uploaded page. Pages are graded
independently; code, not the model, groups them into one submission per
student ID and decides whether every page arrived exactly once.
"""

from __future__ import annotations

from collections import Counter, defaultdict
import logging
import re
import unicodedata
from typing import Annotated, Any, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from app_logging import log_event

from .protocol import AnalysisContext, ProviderResponseError

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
VERDICTS = ("correct", "wrong", "unanswered", "unreadable")
TIER_LABELS = {"A": "学有余力", "B": "中等水平", "C": "基础薄弱"}
QUESTION_TYPES = ("选择题", "判断题", "填空题", "解答题")
SUBMISSION_STATES = ("pending", "processing", "valid", "needs_review", "failed", "excluded")
MAX_PAGES = 6
DEFAULT_TIER_RULE = {"A_min": 0.85, "C_below": 0.6}
_STUDENT_ID = re.compile(r"[0-9A-Za-z_-]{1,32}")


class _FactModel(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class TemplateQuestion(_FactModel):
    id: Text
    question_type: Literal["选择题", "判断题", "填空题", "解答题"]
    page: int = Field(default=1, ge=1, le=MAX_PAGES)
    stem: Text
    options: list[Text]
    knowledge_point: Text
    reference_answer: Text | None
    answer_explanation: str

    @model_validator(mode="after")
    def choice_options(self) -> TemplateQuestion:
        if self.question_type == "选择题" and not 2 <= len(self.options) <= 8:
            raise ValueError("choice questions need two to eight options")
        return self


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
    """One graded page; `id` is the uploaded page item, not the student."""

    id: Text
    status: Literal["valid", "needs_review", "failed"]
    reason: str
    student_id: str = ""
    page: int | None = None
    questions: list[QuestionResult]


class GradingResponse(_FactModel):
    results: list[SubmissionResult]


class PageProbe(_FactModel):
    """Header/footer facts of one page, read before any template exists."""

    id: Text
    student_id: str = ""
    page: int | None = None
    total: int | None = None


class ProbeResponse(_FactModel):
    results: list[PageProbe]


def _validation_issues(error: ValidationError) -> list[dict[str, Any]]:
    return [
        {"path": list(issue["loc"]), "type": issue["type"]}
        for issue in error.errors(include_input=False, include_context=False, include_url=False)[:20]
    ]


def normalize_student_id(value: Any) -> str:
    """Return a canonical student ID, or "" when the header is unusable.

    Full-width digits and a copied "学号：" prefix are common OCR artefacts;
    anything else outside a short alphanumeric ID is treated as unreadable
    rather than guessed.
    """
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    text = unicodedata.normalize("NFKC", str(value))
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"^学号[:：]?", "", text)
    return text if _STUDENT_ID.fullmatch(text) else ""


def normalize_probe_results(payload: Mapping[str, Any], item_ids: Sequence[str]) -> list[dict[str, Any]]:
    """One probe per image; unreadable or implausible values become empty."""
    try:
        response = ProbeResponse.model_validate(payload)
    except ValidationError as exc:
        log_event(logging.WARNING, "batch.probe_invalid", issues=_validation_issues(exc))
        raise ProviderResponseError("学号识别结果格式无效") from None
    if sorted(result.id for result in response.results) != sorted(item_ids):
        raise ProviderResponseError("学号识别结果与图片不一致")
    return [
        {
            "id": result.id,
            "student_id": normalize_student_id(result.student_id),
            "page": result.page if result.page is not None and 1 <= result.page <= MAX_PAGES else None,
            "total": result.total if result.total is not None and 1 <= result.total <= 20 else None,
        }
        for result in response.results
    ]


PROBE_USABLE = ("pending", "failed", "needs_review")


def template_candidates(
    items: Sequence[Mapping[str, Any]], page_count: int, attempts: Sequence[Sequence[str]] = ()
) -> list[list[str]]:
    """Image sets that should cover pages 1..N, earliest completed first.

    One student's N probed pages need no page numbers: the template builder
    orders them itself. Printed page numbers can also combine students.
    Sets that already failed to build a template are skipped.
    """
    order = {item["id"]: index for index, item in enumerate(items)}
    usable = [item for item in items if item["status"] in PROBE_USABLE and item.get("probe")]
    found: list[tuple[int, int, list[str]]] = []
    by_student: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for item in usable:
        if item["probe"]["student_id"]:
            by_student[item["probe"]["student_id"]].append(item)
    for group in by_student.values():
        printed = [item["probe"]["page"] for item in group if item["probe"]["page"]]
        if len(group) == page_count and len(printed) == len(set(printed)):
            ids = [item["id"] for item in group]
            found.append((max(order[i] for i in ids), 0, ids))
    first_by_page: dict[int, str] = {}
    for item in usable:
        number = item["probe"]["page"]
        if number and number <= page_count:
            first_by_page.setdefault(number, item["id"])
    if len(first_by_page) == page_count:
        ids = [first_by_page[number] for number in range(1, page_count + 1)]
        found.append((max(order[i] for i in ids), 1, ids))
    tried = {tuple(sorted(attempt)) for attempt in attempts}
    result: list[list[str]] = []
    for _, _, ids in sorted(found, key=lambda entry: entry[:2]):
        key = tuple(sorted(ids))
        if key not in tried:
            tried.add(key)
            result.append(ids)
    return result


def page_count_warning(items: Sequence[Mapping[str, Any]], page_count: int) -> str:
    """Hint that the teacher's page count disagrees with probed headers."""
    probes = [item["probe"] for item in items if item["status"] != "excluded" and item.get("probe")]
    totals = Counter(probe["total"] for probe in probes if probe["total"])
    if totals:
        total, count = totals.most_common(1)[0]
        if total != page_count and count * 2 > sum(totals.values()):
            return f"页脚显示每份 {total} 页，与填写的 {page_count} 页不一致，请核对每份作业页数。"
    students = Counter(probe["student_id"] for probe in probes if probe["student_id"])
    extra = sum(1 for count in students.values() if count > page_count)
    if extra:
        return f"有 {extra} 名学生识别到的页数多于每份 {page_count} 页，可能是页数填写有误或存在重复页，请核对。"
    return ""


def template_alignment(template: Mapping[str, Any] | None) -> list[dict[str, Any]] | None:
    """Per-question type contract for generated tiers; None for legacy templates."""
    questions = (template or {}).get("questions") or []
    if not questions or any(question.get("question_type") not in QUESTION_TYPES for question in questions):
        return None
    return [
        {
            "template_question_id": question["id"],
            "question_type": question["question_type"],
            "option_count": len(question["options"]) if question["question_type"] == "选择题" else 0,
        }
        for question in questions
    ]


def normalize_template(payload: Mapping[str, Any], context: AnalysisContext, page_count: int = 1) -> dict[str, Any]:
    data = payload.get("template", payload)
    category = "schema"
    try:
        template = HomeworkTemplate.model_validate(data).model_dump()
        if page_count == 1:
            for question in template["questions"]:
                question["page"] = 1
        elif {question["page"] for question in template["questions"]} != set(range(1, page_count + 1)):
            category = "page_coverage"
            raise ValueError("template must cover every page")
    except (ValidationError, ValueError) as exc:
        log_event(logging.WARNING, "provider.validation_failed", stage="template", category=category,
                  page_count=page_count, issues=_validation_issues(exc) if isinstance(exc, ValidationError) else [])
        message = (
            "首张图片无法建立完整题目模板，请更换清晰、完整的作业图片" if page_count == 1
            else f"无法从这 {page_count} 张图片建立覆盖全部页面的题目模板，请确认它们是同一份作业的第 1 至 {page_count} 页"
        )
        raise ProviderResponseError(message, code="invalid_response") from None
    template["page_count"] = page_count
    if context.homework_topic.strip():
        template["homework_topic"] = context.homework_topic.strip()
    log_event(logging.INFO, "provider.validation_completed", stage="template",
              question_count=len(template["questions"]), page_count=page_count)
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
    page_count = template.get("page_count", 1)
    indexed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for raw in raw_results:
        if isinstance(raw, dict) and isinstance(raw.get("id"), str):
            # A numeric ID is a JSON typing slip, not a different student.
            raw = {**raw, "student_id": normalize_student_id(raw.get("student_id"))}
            indexed[raw["id"]].append(raw)
    expected = {question["id"]: question for question in template["questions"]}
    by_page: dict[int, set[str]] = defaultdict(set)
    for question in template["questions"]:
        by_page[question.get("page", 1) if page_count > 1 else 1].add(question["id"])
    results = []
    for item_index, item_id in enumerate(item_ids):
        failure = {"id": item_id, "status": "failed", "reason": "模型未返回唯一、完整的批改结果，请重试",
                   "student_id": "", "page": None, "questions": []}
        matches = indexed[item_id]
        if len(matches) != 1:
            log_event(logging.WARNING, "provider.validation_failed", stage="grading", category="submission_match",
                      item_index=item_index, match_count=len(matches), returned_count=len(raw_results))
            results.append(failure)
            continue
        category = "schema"
        try:
            result = SubmissionResult.model_validate(matches[0]).model_dump()
            if page_count == 1:
                result["page"] = 1
            elif result["page"] is not None and not 1 <= result["page"] <= page_count:
                if result["status"] == "valid":
                    category = "page"
                    raise ValueError("page outside the template")
                result["page"] = None
            if result["status"] == "valid":
                if result["page"] is None:
                    category = "page"
                    raise ValueError("valid pages must identify their page number")
                questions = result["questions"]
                page_ids = by_page[result["page"]]
                if len(questions) != len(page_ids) or {q["question_id"] for q in questions} != page_ids:
                    category = "question_coverage"
                    raise ValueError("page must contain every template question on it once")
                for question in questions:
                    if expected[question["question_id"]]["reference_answer"] is None:
                        question.update(status="unreadable", error_reason="参考答案待确认")
                    elif question["status"] in {"correct", "wrong"} and not question["student_answer"].strip():
                        question.update(status="unreadable", error_reason="未识别到可核对的学生答案")
                    elif question["status"] == "wrong" and not question["error_reason"].strip():
                        question["error_reason"] = "错因待确认"
                # Multi-page homework is judged as a whole once every page is grouped.
                if page_count == 1 and all(question["status"] == "unreadable" for question in questions):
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


def _pages_text(pages: Sequence[int]) -> str:
    return "、".join(str(page) for page in pages)


def build_submissions(
    items: Sequence[Mapping[str, Any]],
    template: Mapping[str, Any] | None,
    page_count: int = 1,
) -> list[dict[str, Any]]:
    """Group page items into student submissions, with merged question results.

    With one page per submission each image remains its own submission, as
    before. With several pages a valid page joins the submission named by its
    student ID; a page that has not been graded has no known owner yet, so it
    is reported only at page level.
    """
    order = {question["id"]: index for index, question in enumerate((template or {}).get("questions") or [])}
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        student_id = item.get("student_id") or ""
        excluded = item["status"] == "excluded"
        if page_count == 1:
            key = f"sid:{student_id}" if student_id and not excluded else f"page:{item['id']}"
        elif excluded:
            continue
        elif student_id:
            key = f"sid:{student_id}"
        elif item["status"] == "valid":
            key = f"page:{item['id']}"
        else:
            continue
        groups.setdefault(key, []).append(item)

    submissions = []
    for key, group in groups.items():
        student_id = group[0].get("student_id") or None if key.startswith("sid:") else None
        pages = sorted(group, key=lambda item: item.get("page") or 0)
        submission: dict[str, Any] = {
            "id": key, "student_id": student_id,
            "item_ids": [item["id"] for item in pages],
            "pages": [item.get("page") for item in pages],
            "status": "valid", "reason": "", "questions": [],
        }
        statuses = {item["status"] for item in group}
        if page_count == 1:
            if len(group) > 1:
                submission.update(status="needs_review", reason=f"学号 {student_id} 出现在 {len(group)} 张图片中，请核查或排除重复图片")
            else:
                item = group[0]
                submission.update(status=item["status"], reason=item.get("reason", ""), questions=list(item.get("questions") or []))
        elif not student_id:
            submission.update(status="needs_review", reason="未识别到页眉学号，请填写本页学号")
        elif "processing" in statuses:
            submission["status"] = "processing"
        elif "pending" in statuses:
            submission["status"] = "pending"
        elif statuses & {"needs_review", "failed"}:
            problem = next(item for item in pages if item["status"] in {"needs_review", "failed"})
            prefix = f"第 {problem['page']} 页：" if problem.get("page") else ""
            submission.update(status="needs_review", reason=prefix + (problem.get("reason") or "本页需要核查"))
        else:
            numbers = [item["page"] for item in pages]
            duplicates = sorted({page for page in numbers if numbers.count(page) > 1})
            missing = [page for page in range(1, page_count + 1) if page not in numbers]
            if duplicates:
                submission.update(status="needs_review", reason=f"第 {_pages_text(duplicates)} 页重复上传，请排除多余图片")
            elif missing:
                submission.update(status="needs_review", reason=f"缺少第 {_pages_text(missing)} 页")
            else:
                merged = [question for item in pages for question in item.get("questions") or []]
                merged.sort(key=lambda question: order.get(question["question_id"], len(order)))
                if merged and all(question["status"] == "unreadable" for question in merged):
                    submission.update(status="needs_review", reason="作业答案无法可靠判断，请核查图片或参考答案")
                else:
                    submission["questions"] = merged
        submissions.append(submission)
    return submissions


def summarize_job(job: Mapping[str, Any]) -> dict[str, Any]:
    """Derived, persisted submission view; question facts stay on page items."""
    submissions = build_submissions(job["items"], job.get("template"), job.get("pages_per_submission", 1))
    counts = Counter(submission["status"] for submission in submissions)
    return {
        "submissions": [{key: value for key, value in submission.items() if key != "questions"} for submission in submissions],
        "submission_counts": {"total": len(submissions), **{state: counts[state] for state in SUBMISSION_STATES}},
    }


def _tier_for(accuracy: float, rule: Mapping[str, float]) -> str:
    if accuracy >= rule["A_min"]:
        return "A"
    if accuracy < rule["C_below"]:
        return "C"
    return "B"


def _id_order(student_id: str) -> tuple[int, str]:
    return (len(student_id), student_id)


def aggregate_results(
    template: Mapping[str, Any],
    submissions: Sequence[Mapping[str, Any]],
    tier_rule: Mapping[str, float] | None = None,
    items: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Pool answer opportunities, excluding uncertain answers and invalid submissions.

    Each valid student is placed in a tier by their own accuracy against the
    teacher's thresholds; unreadable answers are outside every denominator.
    """
    rule = {**DEFAULT_TIER_RULE, **(tier_rule or {})}
    totals = Counter({verdict: 0 for verdict in VERDICTS})
    states = Counter(submission["status"] for submission in submissions)
    by_question = {
        question["id"]: {
            "question_id": question["id"], "stem": question["stem"],
            "knowledge_point": question["knowledge_point"],
            **({"question_type": question["question_type"]} if question.get("question_type") else {}),
            **{verdict: 0 for verdict in VERDICTS}, "typical_errors": [],
        }
        for question in template["questions"]
    }
    by_knowledge: dict[str, Counter] = defaultdict(Counter)
    reasons: dict[str, Counter] = defaultdict(Counter)
    tiers: dict[str, list[str | None]] = {key: [] for key in TIER_LABELS}
    students = []
    for submission in submissions:
        if submission["status"] != "valid":
            continue
        own = Counter()
        for result in submission["questions"]:
            question = by_question[result["question_id"]]
            verdict = result["status"]
            totals[verdict] += 1
            own[verdict] += 1
            question[verdict] += 1
            point = question["knowledge_point"]
            by_knowledge[point][verdict] += 1
            if verdict in ("wrong", "unanswered"):
                reason = "未作答" if verdict == "unanswered" else (result["error_reason"].strip() or "错因待确认")
                reasons[point][reason] += 1
                if reason not in question["typical_errors"] and len(question["typical_errors"]) < 3:
                    question["typical_errors"].append(reason)
        known = own["correct"] + own["wrong"] + own["unanswered"]
        accuracy = own["correct"] / known if known else 0.0
        tier = _tier_for(accuracy, rule)
        tiers[tier].append(submission.get("student_id"))
        students.append({"student_id": submission.get("student_id"), "tier": tier, "accuracy": accuracy,
                         "correct": own["correct"], "known": known})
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
    page_states = Counter(item["status"] for item in items or [])
    attributed = {item_id for submission in submissions for item_id in submission.get("item_ids", [])}
    students.sort(key=lambda student: (student["tier"], _id_order(student["student_id"] or "")))
    summary = {
        "submitted_count": len(submissions), "valid_count": states["valid"],
        "needs_review_count": states["needs_review"], "failed_count": states["failed"],
        "excluded_count": states["excluded"],
        "pending_count": sum(count for status, count in states.items() if status not in {"valid", "needs_review", "failed", "excluded"}),
        **{f"{verdict}_count": totals[verdict] for verdict in VERDICTS},
        "question_stats": list(by_question.values()),
        "pages_per_submission": template.get("page_count", 1),
        "page_count": len(items or []),
        "excluded_page_count": page_states["excluded"],
        "unattributed_page_count": sum(
            1 for item in items or [] if item["status"] != "excluded" and item["id"] not in attributed
        ),
        "tier_rule": rule,
        "students": students,
        "unclassified_students": [
            {"student_id": submission["student_id"], "status": submission["status"], "reason": submission["reason"]}
            for submission in submissions if submission["status"] != "valid" and submission.get("student_id")
        ],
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
        "student_tier_list": {
            key: {
                "label": label, "student_count": len(tiers[key]),
                "student_ids": sorted((sid for sid in tiers[key] if sid), key=_id_order),
            }
            for key, label in TIER_LABELS.items()
        },
        "batch_summary": summary,
    }


def model_evidence(aggregate: Mapping[str, Any]) -> dict[str, Any]:
    """The aggregate without student IDs; generation needs counts, not names."""
    summary = aggregate["batch_summary"]
    return {
        "overall_data_overview": aggregate["overall_data_overview"],
        "weak_knowledge_points_ranking": aggregate["weak_knowledge_points_ranking"],
        "tier_student_counts": {key: tier["student_count"] for key, tier in aggregate["student_tier_list"].items()},
        "tier_rule": summary.get("tier_rule"),
        "question_stats": summary["question_stats"],
    }
