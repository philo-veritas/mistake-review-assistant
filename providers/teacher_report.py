"""The structured report shared by model responses and the teacher workbench."""

from __future__ import annotations

from dataclasses import asdict
from typing import Annotated, Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .protocol import AnalysisContext, ProviderResponseError

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Rate = Annotated[float, Field(ge=0, le=1)]


class _ReportModel(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)


class ClassInfo(_ReportModel):
    class_name: Text
    subject: Text
    grade: Text
    homework_topic: Text = Field(max_length=240)


class FrequentError(_ReportModel):
    knowledge_point: Text
    error_rate: Rate | None = None
    common_error_type: Text


class WeakPoint(_ReportModel):
    knowledge_point: Text
    error_rate: Rate | None = None
    typical_errors: list[Text] = Field(min_length=1)


class OverallData(_ReportModel):
    total_students: int = Field(ge=0)
    accuracy_rate: Rate | None = None
    average_score: float | None = Field(default=None, ge=0)
    high_frequency_errors: list[FrequentError]


class TierSummary(_ReportModel):
    student_count: int | None = Field(default=None, ge=0)
    label: Text


class StudentTiers(_ReportModel):
    A: TierSummary
    B: TierSummary
    C: TierSummary


class Question(_ReportModel):
    question_number: int | None = Field(default=None, ge=1)
    question_type: Literal["选择题", "填空题", "解答题"]
    question_content: Text
    options: list[Text]
    answer: Text
    analysis: Text
    knowledge_point: Text
    difficulty: int = Field(ge=1, le=5)
    approved: bool = False
    teacher_edited: bool = False

    @model_validator(mode="after")
    def validate_options(self) -> Question:
        if self.question_type == "选择题" and len(self.options) != 4:
            raise ValueError("choice questions require four options")
        if self.question_type != "选择题" and self.options:
            raise ValueError("non-choice questions must have no options")
        return self


class TierHomework(_ReportModel):
    label: Text
    questions: list[Question] = Field(min_length=1, max_length=3)


class LayeredHomework(_ReportModel):
    A: TierHomework
    B: TierHomework
    C: TierHomework


class TeacherReport(_ReportModel):
    report_title: Text
    class_info: ClassInfo
    overall_data_overview: OverallData
    weak_knowledge_points_ranking: list[WeakPoint]
    student_tier_list: StudentTiers
    layered_homework: LayeredHomework
    teaching_suggestions: list[Text] = Field(min_length=1)


def teacher_report_schema() -> dict[str, Any]:
    return TeacherReport.model_json_schema()


def normalize_teacher_report(
    report: Mapping[str, Any],
    context: AnalysisContext | Mapping[str, Any] | None,
    image_count: int,
) -> dict[str, Any]:
    """Validate generated content, then apply trusted context and review state."""
    if not isinstance(report, Mapping) or not isinstance(image_count, int) or image_count < 1:
        raise ProviderResponseError("教师分析报告结构无效，请重新分析")
    ctx = asdict(context) if isinstance(context, AnalysisContext) else {**asdict(AnalysisContext()), **(context or {})}
    topic = ctx.get("homework_topic")
    if isinstance(topic, str):
        topic = topic.strip()
    if not topic:
        class_info = report.get("class_info")
        inferred = class_info.get("homework_topic") if isinstance(class_info, Mapping) else None
        topic = inferred.strip() if isinstance(inferred, str) else ""
        if not topic or len(topic) > 240:
            topic = "本次作业"
    ctx["homework_topic"] = topic
    data = dict(report)
    data["class_info"] = ctx
    data["report_title"] = f"{ctx['class_name']} · {ctx['homework_topic']}学情分析"
    if isinstance(data.get("overall_data_overview"), Mapping):
        data["overall_data_overview"] = {**data["overall_data_overview"], "total_students": image_count}
    try:
        data = TeacherReport.model_validate(data).model_dump()
    except ValidationError:
        raise ProviderResponseError("教师分析报告结构无效，请重新分析") from None

    labels = {"A": "学有余力", "B": "中等水平", "C": "基础薄弱"}
    for key, label in labels.items():
        data["student_tier_list"][key]["label"] = label
        data["layered_homework"][key]["label"] = label
        for number, question in enumerate(data["layered_homework"][key]["questions"], 1):
            question.update(question_number=number, approved=False, teacher_edited=False)
    return data
