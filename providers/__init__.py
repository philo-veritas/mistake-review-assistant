"""AI provider interfaces used by the teacher workbench.

The application depends on the small protocol exported here rather than on a
vendor specific HTTP API.  Providers return parsed, structured dictionaries;
presentation code can then render Markdown, HTML or printable material.
"""

from .protocol import (
    AnalysisContext,
    AnalysisProvider,
    ProviderConfigurationError,
    ProviderError,
    ProviderResponseError,
    StudentAnalysis,
    TeacherAnalysis,
)
from .openai_provider import OpenAIAnalysisProvider

__all__ = [
    "AnalysisContext",
    "AnalysisProvider",
    "OpenAIAnalysisProvider",
    "ProviderError",
    "ProviderConfigurationError",
    "ProviderResponseError",
    "StudentAnalysis",
    "TeacherAnalysis",
]
