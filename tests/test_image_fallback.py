from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import case_store
import main
from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import ProviderError, ProviderResponseError


class ImageFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        environment = patch.dict(os.environ, {
            "AI_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "private-analysis-key",
            "TUZI_API_KEY": "private-primary-key", "VOLCENGINE_API_KEY": "private-fallback-key",
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        dotenv = patch("providers.openai_provider.load_dotenv")
        dotenv.start()
        self.addCleanup(dotenv.stop)
        self.requests = []

    def provider(self, outcomes: list) -> OpenAIAnalysisProvider:
        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            outcome = outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome

        return OpenAIAnalysisProvider(transport=httpx.MockTransport(respond))

    @staticmethod
    def success() -> httpx.Response:
        return httpx.Response(200, json={"data": [{"url": "https://example.com/image.png?private-signed-token"}]})

    async def test_primary_success_never_calls_fallback(self) -> None:
        result = await self.provider([self.success()]).generate_image("private-prompt")
        self.assertTrue(result["url"].startswith("https://"))
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].url.host, "api.tu-zi.com")
        self.assertEqual(self.requests[0].headers["authorization"], "Bearer private-primary-key")
        self.assertEqual(json.loads(self.requests[0].content)["model"], "gpt-image-2.5")

    async def test_failures_use_seedream_parameters_and_separate_credentials(self) -> None:
        for failure in (
            httpx.Response(503, text="private-upstream-body"), httpx.Response(401), httpx.Response(429),
            httpx.ReadTimeout("private-network-details"), httpx.RemoteProtocolError("private-network-details"),
            httpx.Response(200, text="not JSON"), httpx.Response(200, json={"data": []}),
            httpx.Response(200, json={"data": [{"url": ""}]}),
            httpx.Response(200, json={"data": [{"url": "javascript:private"}]}),
        ):
            with self.subTest(failure=type(failure).__name__):
                self.requests = []
                with self.assertLogs("mistake_review", level="INFO") as captured:
                    result = await self.provider([failure, self.success()]).generate_image(" private-prompt ")
                self.assertEqual(len(self.requests), 2)
                fallback = self.requests[1]
                self.assertEqual(str(fallback.url), "https://ark.cn-beijing.volces.com/api/v3/images/generations")
                self.assertEqual(fallback.headers["authorization"], "Bearer private-fallback-key")
                self.assertEqual(json.loads(fallback.content), {
                    "model": "doubao-seedream-5-0-260128", "prompt": "private-prompt",
                    "sequential_image_generation": "disabled", "response_format": "url",
                    "size": "2K", "stream": False, "watermark": True,
                })
                self.assertIn("url", result)
                events = [json.loads(record.getMessage()) for record in captured.records]
                self.assertEqual(len({event["call_id"] for event in events}), 1)
                self.assertEqual(sum(event["event"] == "image.fallback" for event in events), 1)
                self.assertNotIn("private", "\n".join(captured.output))

    async def test_missing_primary_key_can_use_configured_fallback(self) -> None:
        os.environ["TUZI_API_KEY"] = ""
        with self.assertLogs("mistake_review", level="INFO"):
            await self.provider([self.success()]).generate_image("test")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.requests[0].url.host, "ark.cn-beijing.volces.com")

    async def test_missing_fallback_key_preserves_primary_error(self) -> None:
        os.environ["VOLCENGINE_API_KEY"] = ""
        with self.assertLogs("mistake_review", level="INFO"), self.assertRaises(ProviderError) as caught:
            await self.provider([httpx.Response(503)]).generate_image("test")
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(len(self.requests), 1)

    async def test_both_services_failing_stop_after_two_requests(self) -> None:
        with self.assertLogs("mistake_review", level="INFO"), self.assertRaises(ProviderError) as caught:
            await self.provider([httpx.Response(503), httpx.Response(500, text="private-response")]).generate_image("test")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(caught.exception.status_code, 500)
        self.assertNotIn("private", str(caught.exception))

    async def test_invalid_input_and_cancellation_do_not_trigger_fallback(self) -> None:
        provider = self.provider([])
        with self.assertRaises(ProviderResponseError):
            await provider.generate_image(" ")
        self.assertEqual(self.requests, [])
        with self.assertRaises(asyncio.CancelledError):
            await self.provider([asyncio.CancelledError()]).generate_image("test")
        self.assertEqual(len(self.requests), 1)

    async def test_inline_primary_image_is_preserved_without_fallback(self) -> None:
        result = await self.provider([httpx.Response(200, json={
            "data": [{"url": "", "b64_json": "aGVsbG8="}],
        })]).generate_image("test")
        self.assertEqual(result, {"b64_json": "aGVsbG8="})
        self.assertEqual(len(self.requests), 1)
        inline_url = "data:image/png;base64,aGVsbG8="
        result = await self.provider([httpx.Response(200, json={"data": [{"url": inline_url}]})]).generate_image("test")
        self.assertEqual(result["url"], inline_url)
        self.assertEqual(len(self.requests), 2)

    async def test_all_failed_endpoint_preserves_existing_image(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "test.db"):
            case = await case_store.create_demo_case()
            existing = await case_store.attach_question_illustration(case["id"], "A", 0, "https://example.com/existing.png")
            provider = self.provider([httpx.Response(503), httpx.Response(500)])
            with patch.object(main, "_openai_provider", return_value=provider), self.assertLogs("mistake_review", level="INFO"):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
                    response = await client.post(f"/api/cases/{case['id']}/questions/A/0/illustration", json={})
            self.assertEqual(response.status_code, 502)
            self.assertEqual((await case_store.get_case(case["id"]))["report"], existing["report"])

    async def test_fallback_endpoint_preserves_concurrent_edits_and_requires_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "test.db"):
            case = await case_store.create_demo_case()

            async def respond(request: httpx.Request) -> httpx.Response:
                if request.url.host == "api.tu-zi.com":
                    return httpx.Response(503)
                latest = await case_store.get_case(case["id"])
                latest["report"]["layered_homework"]["A"]["questions"][0].update(
                    question_content="教师修订的题干", approved=True,
                )
                await case_store.update_case(case["id"], latest["report"])
                await case_store.attach_question_illustration(case["id"], "B", 0, "https://example.com/other.png")
                return self.success()

            provider = OpenAIAnalysisProvider(transport=httpx.MockTransport(respond))
            with patch.object(main, "_openai_provider", return_value=provider), self.assertLogs("mistake_review", level="INFO"):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
                    response = await client.post(f"/api/cases/{case['id']}/questions/A/0/illustration", json={})
            self.assertEqual(response.status_code, 200)
            saved = await case_store.get_case(case["id"])
            layers = saved["report"]["layered_homework"]
            self.assertEqual(layers["A"]["questions"][0]["question_content"], "教师修订的题干")
            self.assertEqual(layers["A"]["questions"][0]["illustration_url"], response.json()["illustration_url"])
            self.assertFalse(layers["A"]["questions"][0]["approved"])
            self.assertEqual(layers["B"]["questions"][0]["illustration_url"], "https://example.com/other.png")
