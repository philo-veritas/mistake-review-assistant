from __future__ import annotations

import base64
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import case_store
import main


class IllustrationEndpointTests(unittest.IsolatedAsyncioTestCase):
    async def test_generates_and_persists_question_illustration(self) -> None:
        original = case_store.DB_PATH
        case_store.DB_PATH = Path(tempfile.mkdtemp()) / "illustration.db"
        try:
            case = await case_store.create_demo_case()
            image = "data:image/png;base64," + base64.b64encode(b"png").decode()
            transport = httpx.ASGITransport(app=main.app)
            provider = AsyncMock()
            provider.generate_image.return_value = {"b64_json": base64.b64encode(b"generated").decode()}
            with patch.object(main, "_openai_provider", return_value=provider):
                async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                    response = await client.post(
                        f"/api/cases/{case['id']}/questions/A/0/illustration",
                        json={},
                    )
            self.assertEqual(response.status_code, 200)
            payload = response.json()
            self.assertTrue(payload["illustration_url"].startswith("data:image/png;base64,"))
            saved = await case_store.get_case(case["id"])
            self.assertIn("illustration_url", saved["report"]["layered_homework"]["A"]["questions"][0])
            provider.generate_image.assert_awaited_once()
        finally:
            case_store.DB_PATH = original

    async def test_invalid_question_position_is_rejected(self) -> None:
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.post("/api/cases/missing/questions/D/0/illustration")
        self.assertEqual(response.status_code, 400)

    async def test_generation_preserves_edits_and_another_illustration(self) -> None:
        original = case_store.DB_PATH
        case_store.DB_PATH = Path(tempfile.mkdtemp()) / "illustration.db"
        try:
            case = await case_store.create_demo_case()
            started = asyncio.Event()
            finish = asyncio.Event()

            async def generate_image(*args, **kwargs):
                started.set()
                await finish.wait()
                return {"url": "https://example.com/a.png"}

            provider = AsyncMock()
            provider.generate_image.side_effect = generate_image
            with patch.object(main, "_openai_provider", return_value=provider):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=main.app), base_url="http://test"
                ) as client:
                    generation = asyncio.create_task(client.post(
                        f"/api/cases/{case['id']}/questions/A/0/illustration", json={}
                    ))
                    await started.wait()
                    report = case["report"]
                    report["layered_homework"]["A"]["questions"][0]["question_content"] = "教师修改后的题干"
                    await case_store.update_case(case["id"], report)
                    await case_store.attach_question_illustration(
                        case["id"], "B", 0, "https://example.com/b.png"
                    )
                    finish.set()
                    response = await generation
            self.assertEqual(response.status_code, 200)
            saved = await case_store.get_case(case["id"])
            homework = saved["report"]["layered_homework"]
            self.assertEqual(homework["A"]["questions"][0]["question_content"], "教师修改后的题干")
            self.assertEqual(homework["A"]["questions"][0]["illustration_url"], "https://example.com/a.png")
            self.assertEqual(homework["B"]["questions"][0]["illustration_url"], "https://example.com/b.png")
        finally:
            case_store.DB_PATH = original

    async def test_late_report_save_preserves_image_and_requires_review(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "test.db"):
            case = await case_store.create_demo_case()
            report = case["report"]
            for layer in report["layered_homework"].values():
                for question in layer["questions"]:
                    question["approved"] = True
            await case_store.update_case(case["id"], report, "approved")
            generated = await case_store.attach_question_illustration(
                case["id"], "A", 0, "https://example.com/new.png"
            )
            self.assertFalse(generated["report"]["layered_homework"]["A"]["questions"][0]["approved"])
            report["layered_homework"]["B"]["questions"][0]["answer"] = "教师修订答案"
            saved = await case_store.update_case(case["id"], report, "approved")
            homework = saved["report"]["layered_homework"]
            self.assertEqual(homework["A"]["questions"][0]["illustration_url"], "https://example.com/new.png")
            self.assertFalse(homework["A"]["questions"][0]["approved"])
            self.assertEqual(homework["B"]["questions"][0]["answer"], "教师修订答案")
            self.assertEqual(saved["status"], "reviewing")

    async def test_remove_image_is_persisted_without_losing_question_edits(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "test.db"):
            case = await case_store.create_demo_case()
            generated = await case_store.attach_question_illustration(
                case["id"], "A", 0, "https://example.com/image.png"
            )
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as client:
                response = await client.delete(f"/api/cases/{case['id']}/questions/A/0/illustration")
            self.assertEqual(response.status_code, 200)
            stale_report = generated["report"]
            stale_report["layered_homework"]["B"]["questions"][0]["answer"] = "修改"
            saved = await case_store.update_case(case["id"], stale_report)
            self.assertNotIn("illustration_url", saved["report"]["layered_homework"]["A"]["questions"][0])
            self.assertEqual(saved["report"]["layered_homework"]["B"]["questions"][0]["answer"], "修改")


if __name__ == "__main__":
    unittest.main()
