from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, patch

import httpx

import main


class ApiRunFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_teacher_legacy_route_does_not_expose_validation_error(self) -> None:
        body = {
            "role": "teacher",
            "images": [{"url": "data:image/png;base64,iVBORw0KGgo="}],
            "meta": {"class_name": "测试班", "subject": "数学", "grade": "六年级"},
        }
        with patch.object(main, "_analyze_images", new=AsyncMock(return_value=(None, "教师分析报告结构无效，请重新分析"))):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
                response = await client.post("/api/run", json=body)
        self.assertEqual(response.status_code, 200)
        content = response.json()["messages"][0]["content"]
        self.assertIn("已载入演示报告", content)
        self.assertNotIn("教师分析报告结构无效，请重新分析", content)
        self.assertIn("测试班", content)


if __name__ == "__main__":
    unittest.main()
