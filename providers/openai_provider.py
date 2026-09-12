"""OpenAI-compatible implementation of :class:`AnalysisProvider`.

The implementation intentionally uses ``httpx`` directly.  This keeps the
runtime small and leaves the rest of the application independent of the
OpenAI SDK. Student responses retain their ``report`` envelope. Teacher reports
are validated against the workbench contract before they reach storage.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

import httpx
from dotenv import load_dotenv

from .protocol import (
    AnalysisContext,
    ProviderConfigurationError,
    ProviderError,
    ProviderResponseError,
    StudentAnalysis,
    TeacherAnalysis,
)
from .teacher_report import normalize_teacher_report, teacher_report_schema


class OpenAIAnalysisProvider:
    """Call an OpenAI-compatible vision chat endpoint and parse JSON results."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model: str | None = None,
        endpoint: str | None = None,
        image_model: str | None = None,
        image_endpoint: str | None = None,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        load_dotenv(Path(__file__).resolve().parent.parent / ".env")
        self.api_key = api_key if api_key is not None else (
            os.getenv("TUZI_API_KEY") or os.getenv("OPENAI_API_KEY", "")
        )
        self.model = model or os.getenv("OPENAI_ANALYSIS_MODEL", "deepseek-v4.1-flash")
        # Image generation uses a separate model and endpoint.  Keeping these
        # settings independent allows the inexpensive vision model to remain
        # the default for analysis while enabling optional illustrations.
        self.image_model = image_model or os.getenv("OPENAI_IMAGE_MODEL", "gpt-image-2.5")
        image_base = os.getenv("TUZI_API_BASE", "https://api.tu-zi.com/v1").rstrip("/")
        self.image_endpoint = image_endpoint or os.getenv(
            "OPENAI_IMAGE_URL", f"{image_base}/images/generations"
        )
        self.endpoint = endpoint or os.getenv(
            "OPENAI_CHAT_URL",
            f"{image_base}/chat/completions",
        )
        self.timeout = timeout or float(os.getenv("OPENAI_TIMEOUT_SECONDS", "120"))
        # Optional transport keeps the provider easy to test with
        # ``httpx.MockTransport`` without making network calls.
        self.transport = transport

    async def analyze_student(
        self,
        images: Sequence[Mapping[str, str]],
        context: AnalysisContext | None = None,
    ) -> StudentAnalysis:
        self._validate_images(images)
        ctx = context or AnalysisContext()
        payload = await self._request_json(
            self._student_messages(images, ctx),
            purpose="student analysis",
        )
        report = payload.get("report") if isinstance(payload.get("report"), dict) else payload
        return StudentAnalysis(report=dict(report), raw=payload)

    async def analyze_teacher(
        self,
        images: Sequence[Mapping[str, str]],
        context: AnalysisContext | None = None,
    ) -> TeacherAnalysis:
        self._validate_images(images)
        ctx = context or AnalysisContext()
        payload = await self._request_json(
            self._teacher_messages(images, ctx),
            purpose="teacher analysis",
        )
        report = (
            payload.get("final_report")
            if isinstance(payload.get("final_report"), dict)
            else payload
        )
        normalized = normalize_teacher_report(report, ctx, len(images))
        return TeacherAnalysis(final_report=normalized, raw=payload)

    async def generate_image(
        self,
        prompt: str,
        *,
        size: str = "1024x1024",
        quality: str = "low",
    ) -> dict[str, Any]:
        """Generate one optional illustration through an OpenAI-compatible API.

        The image endpoint may return either a hosted ``url`` or inline
        ``b64_json`` data.  The first item is returned unchanged (including
        optional fields such as ``revised_prompt``) so callers can choose how
        to persist or display the asset.
        """
        if not isinstance(prompt, str) or not prompt.strip():
            raise ProviderResponseError("图片生成提示词不能为空")
        if not isinstance(size, str) or not size.strip():
            raise ProviderResponseError("图片尺寸无效")
        if not isinstance(quality, str) or not quality.strip():
            raise ProviderResponseError("图片质量参数无效")
        if not self.api_key:
            raise ProviderConfigurationError(
                "TUZI_API_KEY is not configured; set it in the server environment "
                "before generating an illustration."
            )
        body = {
            "model": self.image_model,
            "prompt": prompt.strip(),
            "size": size,
            "quality": quality,
            "n": 1,
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.post(self.image_endpoint, headers=headers, json=body)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise ProviderError(f"OpenAI image generation request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:500]
            raise ProviderError(
                f"OpenAI image generation returned HTTP {response.status_code}: {detail}"
            )
        try:
            envelope = response.json()
        except (ValueError, TypeError) as exc:
            raise ProviderResponseError("OpenAI image generation returned invalid JSON") from exc
        data = envelope.get("data") if isinstance(envelope, dict) else None
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise ProviderResponseError("OpenAI image generation response has no image data")
        item = dict(data[0])
        if not isinstance(item.get("url"), str) and not isinstance(item.get("b64_json"), str):
            raise ProviderResponseError("OpenAI image generation response has no url or b64_json")
        return item

    async def _request_json(self, messages: list[dict[str, Any]], *, purpose: str) -> dict[str, Any]:
        if not self.api_key:
            raise ProviderConfigurationError(
                "TUZI_API_KEY is not configured; set it in the server environment "
                "before using the configured vision model."
            )
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
                response = await client.post(self.endpoint, headers=headers, json=body)
        except (httpx.HTTPError, TimeoutError) as exc:
            raise ProviderError(f"OpenAI {purpose} request failed: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:500]
            raise ProviderError(f"OpenAI {purpose} returned HTTP {response.status_code}: {detail}")
        try:
            envelope = response.json()
            content = envelope["choices"][0]["message"]["content"]
            if isinstance(content, list):
                content = "".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
            if not isinstance(content, str):
                raise TypeError("message content is not text")
            parsed = json.loads(self._strip_code_fence(content))
        except (ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
            raise ProviderResponseError(f"OpenAI {purpose} returned invalid JSON") from exc
        if not isinstance(parsed, dict):
            raise ProviderResponseError(f"OpenAI {purpose} JSON root must be an object")
        return parsed

    @staticmethod
    def _validate_images(images: Sequence[Mapping[str, str]]) -> None:
        if not images or not any(isinstance(image, Mapping) and image.get("url") for image in images):
            raise ProviderResponseError("至少需要一张有效图片")

    @staticmethod
    def _strip_code_fence(content: str) -> str:
        text = content.strip()
        if text.startswith("```") and text.endswith("```"):
            text = text[3:-3].strip()
            if text.lower().startswith("json"):
                text = text[4:].lstrip()
        return text

    @staticmethod
    def _image_parts(images: Sequence[Mapping[str, str]]) -> list[dict[str, Any]]:
        parts: list[dict[str, Any]] = []
        for image in images:
            url = image.get("url", "")
            if url:
                parts.append({"type": "image_url", "image_url": {"url": url}})
        return parts

    def _student_messages(self, images: Sequence[Mapping[str, str]], ctx: AnalysisContext) -> list[dict[str, Any]]:
        instruction = (
            "你是一名小学教师助手。请分析上传的学生错题图片，返回严格 JSON 对象，不要 Markdown。"
            "对象应包含 report 字段；report 至少包含 original_question、knowledge_point、error_reason、"
            "learning_suggestions、similar_questions。similar_questions 为题目对象数组，每题包含题型、题干、"
            "可选项、答案和解析。"
            f"学科：{ctx.subject}；年级：{ctx.grade}。"
        )
        return [{"role": "user", "content": [{"type": "text", "text": instruction}, *self._image_parts(images)]}]

    def _teacher_messages(self, images: Sequence[Mapping[str, str]], ctx: AnalysisContext) -> list[dict[str, Any]]:
        schema = json.dumps(teacher_report_schema(), ensure_ascii=False, separators=(",", ":"))
        topic_instruction = (
            f"教师指定的作业主题：{ctx.homework_topic.strip()}。class_info.homework_topic 必须保留这一主题。"
            if ctx.homework_topic.strip()
            else "教师未指定作业主题。请从全部上传作业的标题、题干与知识点提取简短、具体的共同主题，"
            "写入 class_info.homework_topic，通常为 4 到 20 字，不超过 240 字。"
            "多张作业主题不同时概括为综合主题，不要只采用第一张图片的标题。"
            "不要从班级或年级猜测主题；图片内容可辨认但无法确定主题时填写“本次作业”。"
        )
        instruction = (
            "你是一名教师备课助手。请分析这批作业图片，返回严格 JSON 对象，不要 Markdown。"
            f"共 {len(images)} 张图片，一张图片代表一份学生作业。"
            '若任一图片无法可靠识别作业内容，返回 {"error":"unreadable_homework"}，不要伪造分析或统计。'
            "A 层代表学有余力（拓展挑战），B 层代表中等水平（巩固提升），C 层代表基础薄弱（夯实基础）。"
            "百分率字段使用 0 到 1 之间的小数；证据不足时 accuracy_rate/error_rate 必须为 null，"
            "无法确定平均分或分层人数时 average_score/student_count 也必须为 null。"
            "薄弱知识点与错因必须来自可辨认的作业证据；没有发现错误时对应数组为空。"
            "对象应包含 final_report 字段，包含 overall_data_overview、weak_knowledge_points_ranking、"
            "student_tier_list、layered_homework、teaching_suggestions。layered_homework 提供 A、B、C 三层，"
            "每层 questions 必须有 1 到 3 道题；每题包含 question_type、question_content、options、answer、"
            "analysis、knowledge_point、difficulty，difficulty 为 1 到 5；选择题必须正好提供四个选项。"
            "非选择题 options 必须为空数组，所有题干、选项、答案、解析和知识点均不得为空。"
            f"班级：{ctx.class_name}；学科：{ctx.subject}；年级：{ctx.grade}。"
            f"{topic_instruction}"
            f"final_report 字段内部须遵循以下 JSON Schema：{schema}"
        )
        return [{"role": "user", "content": [{"type": "text", "text": instruction}, *self._image_parts(images)]}]
