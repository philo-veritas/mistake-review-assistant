"""Vendor-neutral contracts for image based teaching analysis."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol, Sequence


class ProviderError(RuntimeError):
    """Base class for errors that can be shown by the application layer."""

    def __init__(self, message: str, *, code: str = "provider_error", status_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


class ProviderConfigurationError(ProviderError):
    """The provider is not configured (for example, an API key is missing)."""


class ProviderResponseError(ProviderError):
    """The upstream provider returned an unusable response."""


@dataclass(frozen=True)
class AnalysisContext:
    """Optional classroom context supplied to an analysis request."""

    subject: str = "数学"
    grade: str = "小学"
    class_name: str = "本班"
    homework_topic: str = ""


@dataclass(frozen=True)
class StudentAnalysis:
    """Structured result for one student's wrong-question analysis."""

    report: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TeacherAnalysis:
    """Structured result for a class-level and tiered homework analysis."""

    final_report: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)


class AnalysisProvider(Protocol):
    """Common interface implemented by Coze, OpenAI, or a local mock."""

    async def analyze_student(
        self,
        images: Sequence[Mapping[str, str]],
        context: AnalysisContext | None = None,
    ) -> StudentAnalysis:
        ...

    async def analyze_teacher(
        self,
        images: Sequence[Mapping[str, str]],
        context: AnalysisContext | None = None,
    ) -> TeacherAnalysis:
        ...
