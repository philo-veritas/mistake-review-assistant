from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

import auth
import case_store
import main


class AuthApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(case_store, "DB_PATH", Path(self.directory.name) / "auth.db")
        self.db_patch.start()
        auth.create_account("teacher", "teacher-password-1", "teacher")
        auth.create_account("student", "student-password-1", "student")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        self.db_patch.stop()
        self.directory.cleanup()

    async def login(self, username: str, password: str) -> None:
        response = await self.client.post("/api/auth/login", json={"username": username, "password": password})
        self.assertEqual(response.status_code, 200)

    async def test_login_cookie_and_account_type_boundaries(self) -> None:
        self.assertEqual((await self.client.get("/api/cases")).status_code, 401)
        response = await self.client.post("/api/auth/login", json={"username": "teacher", "password": "teacher-password-1"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertEqual((await self.client.post("/api/cases/demo")).status_code, 201)
        await self.login("student", "student-password-1")
        self.assertEqual((await self.client.get("/api/cases")).status_code, 403)
        self.assertEqual((await self.client.get("/api/student/homework")).status_code, 200)

    async def test_logout_invalidates_session(self) -> None:
        await self.login("teacher", "teacher-password-1")
        self.assertEqual((await self.client.get("/api/auth/me")).status_code, 200)
        await self.client.post("/api/auth/logout")
        self.assertEqual((await self.client.get("/api/auth/me")).status_code, 401)


if __name__ == "__main__":
    unittest.main()
