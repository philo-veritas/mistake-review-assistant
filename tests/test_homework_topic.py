from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import case_store
import main
from providers.openai_provider import OpenAIAnalysisProvider


class HomeworkTopicTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(case_store, "DB_PATH", Path(directory.name) / "test.db")
        database.start()
        self.addCleanup(database.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.requests: list[dict] = []
        image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
        self.images = [{"url": image}, {"url": image}]

        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(json.loads(request.content))
            report = case_store._demo_report()
            report["class_info"]["homework_topic"] = "圆的周长与面积"
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"final_report": report})}}]})

        self.provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))

    async def analyze(self, meta: dict) -> httpx.Response:
        with patch.object(main, "AI_PROVIDER", "openai"), patch.object(main, "_openai_provider", return_value=self.provider):
            return await self.client.post("/api/cases/analyze", json={"images": self.images, "meta": meta})

    async def test_blank_topic_is_inferred_and_persisted_by_one_model_request(self) -> None:
        for supplied_topic in ({}, {"homework_topic": ""}, {"homework_topic": "  "}, {"homework_topic": None}):
            with self.subTest(meta=supplied_topic):
                before = len(self.requests)
                response = await self.analyze({"class_name": "六年级测试班", **supplied_topic})
                self.assertEqual(response.status_code, 201)
                case = response.json()
                self.assertEqual(case["source_mode"], "live")
                self.assertEqual(case["homework_topic"], "圆的周长与面积")
                self.assertEqual(case["report"]["class_info"]["homework_topic"], case["homework_topic"])
                self.assertEqual(case["report"]["report_title"], "六年级测试班 · 圆的周长与面积学情分析")
                stored = (await self.client.get(f"/api/cases/{case['id']}")).json()
                self.assertEqual(stored["homework_topic"], case["homework_topic"])
                summaries = (await self.client.get("/api/cases")).json()["cases"]
                self.assertEqual(next(item for item in summaries if item["id"] == case["id"])["homework_topic"], case["homework_topic"])
                self.assertEqual(len(self.requests), before + 1)
                content = self.requests[-1]["messages"][0]["content"]
                self.assertIn("教师未指定作业主题", content[0]["text"])
                self.assertEqual(sum(part["type"] == "image_url" for part in content), 2)

    async def test_explicit_topic_overrides_model_topic(self) -> None:
        for topic in ("教师指定综合复习", "本次作业"):
            with self.subTest(topic=topic):
                response = await self.analyze({"homework_topic": f" {topic} "})
                self.assertEqual(response.status_code, 201)
                case = response.json()
                self.assertEqual(case["homework_topic"], topic)
                self.assertEqual(case["report"]["class_info"]["homework_topic"], topic)
                prompt = self.requests[-1]["messages"][0]["content"][0]["text"]
                self.assertIn(f"教师指定的作业主题：{topic}", prompt)

    async def test_fallback_does_not_use_demo_topic_as_an_inferred_result(self) -> None:
        with patch.object(main, "DEMO_FALLBACK_ENABLED", True), patch.object(
            main, "_analyze_images", new=AsyncMock(return_value=(None, "unavailable"))
        ):
            response = await self.client.post("/api/cases/analyze", json={"images": self.images, "meta": {}})
        self.assertEqual(response.status_code, 201)
        case = response.json()
        self.assertEqual(case["source_mode"], "demo_fallback")
        self.assertEqual(case["homework_topic"], "本次作业")
        self.assertEqual(case["report"]["class_info"]["homework_topic"], "本次作业")
        self.assertTrue(case["fallback"])


if __name__ == "__main__":
    unittest.main()
