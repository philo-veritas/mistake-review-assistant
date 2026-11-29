from __future__ import annotations

import copy
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from providers.batch_report import normalize_results, normalize_template
from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import AnalysisContext, ProviderError, ProviderResponseError


PRIVATE_TEXT = "PRIVATE_HOMEWORK_AND_ANSWER"
PRIVATE_KEY = "PRIVATE_API_KEY"


def template() -> dict:
    return {
        "homework_topic": PRIVATE_TEXT,
        "questions": [{
            "id": "1", "question_type": "填空题", "stem": PRIVATE_TEXT, "options": [], "knowledge_point": PRIVATE_TEXT,
            "reference_answer": PRIVATE_TEXT, "answer_explanation": PRIVATE_TEXT,
        }],
    }


def submission() -> dict:
    return {
        "id": "1", "status": "valid", "reason": "",
        "questions": [{
            "question_id": "1", "status": "correct", "student_answer": PRIVATE_TEXT, "error_reason": "",
        }],
    }


class ProviderDiagnosticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.events = []

        def record(level: int, event: str, **fields: object) -> None:
            self.events.append({"level": level, "event": event, **fields})

        self.addCleanup(patch.stopall)
        patch("providers.openai_provider.log_event", side_effect=record).start()
        patch("providers.batch_report.log_event", side_effect=record).start()
        patch("asyncio.sleep", new_callable=AsyncMock).start()

    def assert_private(self, *extra: object) -> None:
        output = json.dumps([self.events, *map(str, extra)])
        for value in (PRIVATE_TEXT, PRIVATE_KEY, "data:image", "base64"):
            self.assertNotIn(value, output)

    async def request(self, response: httpx.Response | Exception) -> dict:
        def respond(request: httpx.Request) -> httpx.Response:
            if isinstance(response, Exception):
                raise response
            return response

        provider = OpenAIAnalysisProvider(api_key=PRIVATE_KEY, model="test-model", transport=httpx.MockTransport(respond))
        return await provider._request_json([{
            "role": "user", "content": [
                {"type": "text", "text": PRIVATE_TEXT},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,PRIVATE_IMAGE"}},
            ],
        }], purpose="homework grading")

    async def test_success_logs_metadata_without_material_or_credentials(self) -> None:
        payload = {"results": [submission()]}
        response = httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(payload)}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 31, "total_tokens": 151, "private": PRIVATE_TEXT},
        }, headers={"x-request-id": "req_123-abc"})
        self.assertEqual(await self.request(response), payload)
        start, done = self.events
        self.assertEqual(start["call_id"], done["call_id"])
        self.assertEqual(start["image_count"], 1)
        self.assertGreater(start["request_bytes"], 0)
        self.assertEqual(done["response_bytes"], len(response.content))
        self.assertEqual(done["finish_reason"], "stop")
        self.assertEqual(done["upstream_request_id"], "req_123-abc")
        self.assertEqual(done["usage"], {"prompt_tokens": 120, "completion_tokens": 31, "total_tokens": 151})
        self.assert_private()

    async def test_untrusted_metadata_is_filtered(self) -> None:
        await self.request(httpx.Response(200, json={
            "choices": [{"finish_reason": PRIVATE_TEXT, "message": {"content": "{}"}}],
            "usage": {"prompt_tokens": PRIVATE_TEXT, "completion_tokens": True, "total_tokens": -1},
        }, headers={"x-request-id": "data:image/png;base64,PRIVATE_IMAGE"}))
        self.assertEqual(self.events[-1]["finish_reason"], "unknown")
        self.assertEqual(self.events[-1]["usage"], {})
        self.assertNotIn("upstream_request_id", self.events[-1])
        self.assert_private()

    async def test_timeout_network_and_http_are_distinct_and_redacted(self) -> None:
        for failure, code, status in (
            (httpx.ReadTimeout(PRIVATE_TEXT), "timeout", None),
            (httpx.ConnectError(PRIVATE_TEXT), "network_error", None),
            (httpx.Response(429, json={"error": PRIVATE_TEXT}), "upstream_http", 429),
        ):
            with self.subTest(code=code), self.assertRaises(ProviderError) as caught:
                await self.request(failure)
            self.assertEqual(caught.exception.code, code)
            self.assertEqual(caught.exception.status_code, status)
            self.assertEqual(self.events[-1]["code"], code)
            self.assert_private(caught.exception)

    async def test_invalid_envelopes_never_escape_as_internal_exceptions(self) -> None:
        for envelope in (
            None, [], {}, {"choices": []}, {"choices": [None]}, {"choices": ["unexpected"]},
            {"choices": [{"message": None}]}, {"choices": [{"message": PRIVATE_TEXT}]},
            {"choices": [{"message": {"content": {"private": PRIVATE_TEXT}}}]},
        ):
            with self.subTest(envelope_type=type(envelope).__name__), self.assertRaises(ProviderResponseError) as caught:
                await self.request(httpx.Response(200, content=json.dumps(envelope)))
            self.assertEqual(caught.exception.code, "invalid_response")
            self.assertIn(self.events[-1]["category"], {"envelope", "content_type"})
            self.assert_private(caught.exception)

    async def test_invalid_json_logs_position_without_json_source(self) -> None:
        content = '{"private": "' + PRIVATE_TEXT + '",\n"results":['
        with self.assertRaises(ProviderResponseError) as caught:
            await self.request(httpx.Response(200, json={"choices": [{"message": {"content": content}}]}))
        failure = self.events[-1]
        self.assertEqual(failure["category"], "invalid_json")
        self.assertEqual(failure["json_line"], 2)
        self.assertGreater(failure["json_column"], 0)
        self.assert_private(caught.exception)

    async def test_truncated_and_reasoning_only_responses_have_explicit_codes(self) -> None:
        for content in ('{"results":[', None, "{}"):
            with self.subTest(content_type=type(content).__name__), self.assertRaises(ProviderResponseError) as caught:
                await self.request(httpx.Response(200, json={"choices": [{
                    "finish_reason": "length", "message": {"content": content, "reasoning_content": PRIVATE_TEXT},
                }]}))
            self.assertEqual(caught.exception.code, "truncated_response")
            self.assertEqual(self.events[-1]["finish_reason"], "length")
            self.assert_private(caught.exception)

    async def test_nonobject_json_and_nonjson_http_response_are_rejected(self) -> None:
        for response, category in (
            (httpx.Response(200, json={"choices": [{"message": {"content": "[]"}}]}), "root"),
            (httpx.Response(200, text=PRIVATE_TEXT), "envelope_json"),
        ):
            with self.subTest(category=category), self.assertRaises(ProviderResponseError) as caught:
                await self.request(response)
            self.assertEqual(self.events[-1]["category"], category)
            self.assert_private(caught.exception)

    async def test_text_parts_and_fenced_json_remain_supported(self) -> None:
        for content in ([{"type": "text", "text": "{}"}], "```json\n{}\n```"):
            result = await self.request(httpx.Response(200, json={"choices": [{"message": {"content": content}}]}))
            self.assertEqual(result, {})

    def test_template_validation_logs_only_field_paths_and_error_types(self) -> None:
        raw = template()
        raw["questions"][0]["reference_answer"] = {"private": PRIVATE_TEXT}
        with self.assertRaises(ProviderResponseError) as caught:
            normalize_template({"template": raw}, AnalysisContext())
        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertEqual(self.events[-1]["issues"], [{"path": ["questions", 0, "reference_answer"], "type": "string_type"}])
        self.assert_private(caught.exception)

    def test_grading_validation_preserves_strict_per_image_failures(self) -> None:
        malformed = submission()
        malformed["questions"][0]["student_answer"] = {"private": PRIVATE_TEXT}
        missing = copy.deepcopy(submission())
        missing["id"] = "2"
        missing["questions"] = []
        good = {**submission(), "id": "3"}
        results = normalize_results({"results": [malformed, missing, good]}, ["1", "2", "3", "4"], template())
        self.assertEqual([result["status"] for result in results], ["failed", "failed", "valid", "failed"])
        failures = [event for event in self.events if event["event"] == "provider.validation_failed"]
        self.assertEqual([event["category"] for event in failures], ["schema", "question_coverage", "submission_match"])
        self.assertEqual(failures[0]["issues"], [{"path": ["questions", 0, "student_answer"], "type": "string_type"}])
        self.assert_private()

    def test_missing_results_root_is_diagnosed_without_echoing_payload(self) -> None:
        with self.assertRaises(ProviderResponseError) as caught:
            normalize_results({PRIVATE_TEXT: PRIVATE_TEXT}, ["1"], template())
        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertEqual(self.events[-1]["category"], "results_type")
        self.assert_private(caught.exception)


if __name__ == "__main__":
    unittest.main()
