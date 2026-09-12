from __future__ import annotations

import base64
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


if __name__ == "__main__":
    unittest.main()
