"""Validated personal homework results, separate from classroom statistics."""
from __future__ import annotations

import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .protocol import AnalysisContext, ProviderResponseError
from .teacher_report import Question, Text
from app_logging import log_event


class OriginalQuestion(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    question_content: Text
    student_answer: str
    reference_answer: Text | None
    status: Literal["correct", "wrong", "unanswered", "unreadable"]
    knowledge_point: Text
    explanation: Text

    @model_validator(mode="after")
    def reliable_answer(self) -> OriginalQuestion:
        if self.status != "unreadable" and self.reference_answer is None:
            raise ValueError("a graded question needs a reference answer")
        return self


class PracticeQuestion(Question):
    illustration_required: bool
    illustration_prompt: str = Field(max_length=1200)

    @model_validator(mode="after")
    def image_description(self) -> PracticeQuestion:
        if self.illustration_required and not self.illustration_prompt.strip():
            raise ValueError("a required illustration needs a description")
        return self


class PracticeTier(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    questions: list[PracticeQuestion] = Field(min_length=1, max_length=3)


class PracticeTiers(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    A: PracticeTier
    B: PracticeTier
    C: PracticeTier


class StudentReport(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    homework_topic: Text = Field(max_length=240)
    summary: Text
    original_questions: list[OriginalQuestion] = Field(min_length=1, max_length=60)
    learning_suggestions: list[Text] = Field(min_length=1, max_length=6)
    layered_homework: PracticeTiers


class StageFinding(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    observation: Text = Field(max_length=400)
    reason_status: Literal["observed", "uncertain"]
    next_step: Text = Field(max_length=400)
    evidence_ids: list[int] = Field(min_length=2, max_length=5)


class StudentStageDiagnosis(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    findings: list[StageFinding] = Field(max_length=3)


def normalize_student_report(payload: dict[str, Any], context: AnalysisContext) -> dict[str, Any]:
    raw = payload.get("report", payload)
    try:
        report = StudentReport.model_validate(raw).model_dump()
    except ValidationError as exc:
        log_event(logging.WARNING, "provider.validation_failed", stage="student_homework", category="schema",
                  issues=[{"path": list(issue["loc"]), "type": issue["type"]} for issue in exc.errors(include_input=False)[:8]])
        raise ProviderResponseError("作业分析结果不完整，请重新分析。") from None
    report["homework_topic"] = context.homework_topic.strip() or report["homework_topic"]
    report["class_info"] = {
        "subject": context.subject, "grade": context.grade,
        "homework_topic": report["homework_topic"],
    }
    report["counts"] = {
        key: sum(question["status"] == key for question in report["original_questions"])
        for key in ("correct", "wrong", "unanswered", "unreadable")
    }
    for tier, label in {"A": "学有余力", "B": "中等水平", "C": "基础薄弱"}.items():
        layer = report["layered_homework"][tier]
        layer["label"] = label
        for index, question in enumerate(layer["questions"], 1):
            question.pop("approved", None)
            question.pop("teacher_edited", None)
            question["question_number"] = index
            question["illustration_status"] = "pending" if question["illustration_required"] else "not_needed"
    return report
