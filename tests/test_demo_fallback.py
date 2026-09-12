from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import case_store
import main


class DemoFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_failure_returns_labelled_sanitised_case(self) -> None:
        original_db_path = case_store.DB_PATH
        case_store.DB_PATH = Path(tempfile.mkdtemp()) / "fallback.db"
        try:
            image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
            body = {
                "images": [{"url": image}],
                "meta": {
                    "class_name": "演示班",
                    "subject": "数学",
                    "grade": "六年级",
                    "homework_topic": "分数乘除法",
                },
            }
            transport = httpx.ASGITransport(app=main.app)
            with patch.object(main, "_analyze_images", new=AsyncMock(return_value=(None, "provider detail"))):
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post("/api/cases/analyze", json=body)

            self.assertEqual(response.status_code, 201)
            payload = response.json()
            self.assertTrue(payload["fallback"])
            self.assertEqual(payload["source_mode"], "demo_fallback")
            self.assertEqual(payload["class_name"], "演示班")
            self.assertEqual(payload["report"]["class_info"]["class_name"], "演示班")
            self.assertEqual(payload["report"]["overall_data_overview"]["total_students"], 1)
            self.assertNotIn("provider detail", response.text)
            self.assertEqual(response.headers["x-analysis-source"], "demo-fallback")
        finally:
            case_store.DB_PATH = original_db_path

    async def test_fallback_can_be_disabled_without_leaking_provider_error(self) -> None:
        image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()
        body = {"images": [{"url": image}], "meta": {}}
        transport = httpx.ASGITransport(app=main.app)
        with patch.object(main, "DEMO_FALLBACK_ENABLED", False), patch.object(
            main, "_analyze_images", new=AsyncMock(return_value=(None, "provider detail"))
        ):
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.post("/api/cases/analyze", json=body)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"error": "分析服务暂时不可用，请稍后重试。"})


if __name__ == "__main__":
    unittest.main()
