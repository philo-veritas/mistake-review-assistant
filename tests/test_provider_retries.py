from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import ProviderError


class ProviderRetryTests(unittest.IsolatedAsyncioTestCase):
    def provider(self, outcomes: list[httpx.Response | BaseException]) -> OpenAIAnalysisProvider:
        self.requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            result = outcomes.pop(0)
            if isinstance(result, BaseException):
                raise result
            return result

        return OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))

    async def test_transient_failure_retries_only_the_failed_model_request(self) -> None:
        for failure in (
            httpx.Response(503), httpx.Response(502), httpx.Response(504),
            httpx.RemoteProtocolError("connection closed"), httpx.ConnectError("unavailable"),
            httpx.ReadTimeout("timed out"),
        ):
            provider = self.provider([failure, httpx.Response(200, json={
                "choices": [{"message": {"content": '{"results": []}'}}],
            })])
            with self.subTest(failure=type(failure).__name__), \
                    patch("asyncio.sleep", new_callable=AsyncMock) as sleep, \
                    self.assertLogs("mistake_review", level="INFO"):
                result = await provider._request_json([{"role": "user", "content": "test"}], purpose="homework grading")
                self.assertEqual(result, {"results": []})
                self.assertEqual(len(self.requests), 2)
                self.assertEqual(self.requests[0].content, self.requests[1].content)
                sleep.assert_awaited_once_with(1.5)

    async def test_persistent_failure_stops_after_one_retry(self) -> None:
        provider = self.provider([httpx.Response(503), httpx.Response(503)])
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep, \
                self.assertLogs("mistake_review", level="INFO"), self.assertRaises(ProviderError) as caught:
            await provider._request_json([], purpose="homework grading")
        self.assertEqual(caught.exception.status_code, 503)
        self.assertEqual(len(self.requests), 2)
        sleep.assert_awaited_once()

    async def test_nontransient_errors_are_not_retried(self) -> None:
        for failure in (
            httpx.Response(400), httpx.Response(401), httpx.Response(403), httpx.Response(429),
            httpx.Response(200, json={"choices": [{"message": {"content": "broken"}}]}),
            httpx.LocalProtocolError("invalid request"),
        ):
            provider = self.provider([failure])
            with self.subTest(failure=type(failure).__name__), \
                    patch("asyncio.sleep", new_callable=AsyncMock) as sleep, \
                    self.assertLogs("mistake_review", level="INFO"), self.assertRaises(ProviderError):
                await provider._request_json([], purpose="homework grading")
            self.assertEqual(len(self.requests), 1)
            sleep.assert_not_awaited()

    async def test_cancellation_during_backoff_prevents_retry(self) -> None:
        provider = self.provider([httpx.Response(503)])
        with patch("asyncio.sleep", new=AsyncMock(side_effect=asyncio.CancelledError)), \
                self.assertLogs("mistake_review", level="INFO"), self.assertRaises(asyncio.CancelledError):
            await provider._request_json([], purpose="homework grading")
        self.assertEqual(len(self.requests), 1)
