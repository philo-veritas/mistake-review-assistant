from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import closing
from datetime import date
from pathlib import Path
from unittest.mock import patch

import httpx

import admin_store
import auth
import batch_store
import case_store
import main
import student_store


class AdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.db_path = Path(self.directory.name) / "admin.db"
        self.db_patch = patch.object(case_store, "DB_PATH", self.db_path)
        self.db_patch.start()
        self.admin = auth.create_account("admin_ops", "admin-test-password", "admin")
        self.teacher = auth.create_account("teacher_1", "teacher-test-password", "teacher")
        self.student = auth.create_account("student_1", "student-test-password", "student")
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost")
        self.headers = {"Origin": "http://localhost", "X-Requested-With": "admin-console"}
        await self.login(self.client, "admin_ops", "admin-test-password")
        self.dates = {"from": "2026-11-01", "to": "2026-11-10"}

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        self.db_patch.stop()
        self.directory.cleanup()

    async def login(self, client: httpx.AsyncClient, username: str, password: str) -> httpx.Response:
        return await client.post("/api/auth/login", json={"username": username, "password": password})

    async def test_authentication_boundaries_and_legacy_test_host(self) -> None:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://localhost") as guest:
            for path in ("/api/admin/accounts", "/api/admin/usage"):
                self.assertEqual((await guest.get(path)).status_code, 401)
            for name, password in (("teacher_1", "teacher-test-password"), ("student_1", "student-test-password")):
                await self.login(guest, name, password)
                self.assertEqual((await guest.get("/api/admin/accounts")).status_code, 403)
                self.assertEqual((await guest.post("/api/admin/accounts", headers=self.headers, json={})).status_code, 403)
        with patch.object(case_store, "DB_PATH", Path(self.directory.name) / "empty.db"):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test") as guest:
                self.assertEqual((await guest.get("/api/admin/accounts")).status_code, 401)
        self.assertEqual((await self.client.get("/api/cases")).status_code, 403)
        self.assertEqual((await self.client.get("/api/student/homework")).status_code, 403)
        self.assertEqual((await self.client.post("/api/run", json={})).status_code, 403)

    async def test_create_normalizes_validates_and_never_returns_secrets(self) -> None:
        body = {"username": "  New.Teacher  ", "password": "new-test-password", "account_type": "teacher"}
        response = await self.client.post("/api/admin/accounts", headers=self.headers, json=body)
        self.assertEqual(response.status_code, 201, response.text)
        account = response.json()["account"]
        self.assertEqual(account["username"], "new.teacher")
        self.assertNotIn("password", response.text)
        self.assertEqual((await self.client.post("/api/admin/accounts", headers=self.headers, json=body)).status_code, 409)
        for invalid in ({**body, "account_type": "admin"}, {**body, "password": "secret"},
                        {**body, "username": "bad space"}, {**body, "extra": "private"}):
            response = await self.client.post("/api/admin/accounts", headers=self.headers, json=invalid)
            self.assertEqual(response.status_code, 400)
            self.assertNotIn("secret", response.text)
        await self.login(self.client, "NEW.TEACHER", "new-test-password")
        self.assertEqual((await self.client.get("/api/cases")).status_code, 200)
        with closing(auth._connect()) as conn:
            events = conn.execute("SELECT actor_id,account_id,action FROM account_admin_events").fetchall()
        self.assertEqual([tuple(row) for row in events], [(self.admin["id"], account["id"], "create")])

    async def test_write_csrf_and_admin_target_protection(self) -> None:
        account_id = self.teacher["id"]
        for method, path, body in (
            ("POST", "/api/admin/accounts", {"username": "newuser", "password": "test-password", "account_type": "teacher"}),
            ("PATCH", f"/api/admin/accounts/{account_id}", {"disabled": True}),
            ("POST", f"/api/admin/accounts/{account_id}/reset-password", {"password": "test-password"}),
        ):
            for headers in ({}, {**self.headers, "Origin": "https://evil.example"}, {"Origin": "http://localhost"}):
                self.assertEqual((await self.client.request(method, path, headers=headers, json=body)).status_code, 403)
        for method, suffix, body in (("PATCH", "", {"disabled": True}),
                                     ("POST", "/reset-password", {"password": "test-password"})):
            for target, status in ((self.admin["id"], 403), ("missing-account", 404)):
                response = await self.client.request(method, f"/api/admin/accounts/{target}{suffix}", headers=self.headers, json=body)
                self.assertEqual(response.status_code, status)
        for body in ({"disabled": "false"}, {"disabled": True, "account_type": "admin"}):
            self.assertEqual((await self.client.patch(f"/api/admin/accounts/{account_id}", headers=self.headers, json=body)).status_code, 400)

    async def test_disable_enable_and_password_reset_revoke_all_sessions(self) -> None:
        account_id = self.teacher["id"]
        tokens = [auth._login_sync("teacher_1", "teacher-test-password")[0] for _ in range(2)]
        await batch_store.create({"homework_topic": "保持历史数据"}, ["one.jpg"], account_id)
        for _ in range(2):
            response = await self.client.patch(f"/api/admin/accounts/{account_id}", headers=self.headers, json={"disabled": True})
            self.assertEqual(response.status_code, 200)
        self.assertTrue(all(auth._current_sync(token) is None for token in tokens))
        self.assertIsNone(auth._login_sync("teacher_1", "teacher-test-password"))
        response = await self.client.post(f"/api/admin/accounts/{account_id}/reset-password", headers=self.headers, json={"password": "replacement-password"})
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(auth._login_sync("teacher_1", "replacement-password"))
        await self.client.patch(f"/api/admin/accounts/{account_id}", headers=self.headers, json={"disabled": False})
        self.assertIsNone(auth._login_sync("teacher_1", "teacher-test-password"))
        self.assertTrue(all(auth._current_sync(token) is None for token in tokens))
        tokens = [auth._login_sync("teacher_1", "replacement-password")[0] for _ in range(2)]
        await self.client.post(f"/api/admin/accounts/{account_id}/reset-password", headers=self.headers, json={"password": "final-password"})
        self.assertTrue(all(auth._current_sync(token) is None for token in tokens))
        self.assertIsNotNone(auth._login_sync("teacher_1", "final-password"))
        with closing(auth._connect()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM analysis_batches").fetchone()[0], 1)
            actions = [row[0] for row in conn.execute("SELECT action FROM account_admin_events ORDER BY id")]
        self.assertEqual(actions, ["disable", "reset_password", "enable", "reset_password"])

    async def test_audit_failure_rolls_back_status_password_and_sessions(self) -> None:
        token = auth._login_sync("teacher_1", "teacher-test-password")[0]
        for change in ({"disabled": True}, {"password": "replacement-password"}):
            with patch.object(auth, "_audit", side_effect=sqlite3.OperationalError("audit write failed")):
                with self.assertRaises(sqlite3.OperationalError):
                    auth.maintain_account(self.teacher["id"], self.admin["id"], **change)
            self.assertIsNotNone(auth._current_sync(token))
            self.assertIsNotNone(auth._login_sync("teacher_1", "teacher-test-password"))
        with patch.object(auth, "_audit", side_effect=sqlite3.OperationalError("audit write failed")):
            with self.assertRaises(sqlite3.OperationalError):
                auth._create_sync("uncommitted", "replacement-password", "student", self.admin["id"])
        self.assertNotIn("uncommitted", [account["username"] for account in auth.list_accounts()])

    async def seed_usage(self) -> None:
        for index, status in enumerate(("completed", "ready", "analyzing", "waiting_template")):
            job = await batch_store.create({"homework_topic": f"主题 {index}", "subject": "数学", "grade": "五年级"}, ["a", "b"], self.teacher["id"])
            job["status"] = status
            job["created_at"] = "2026-11-02T01:00:00+00:00"
            job["items"][0]["status"] = "valid"
            job["items"][0]["questions"] = [{"answer": "PRIVATE_ANSWER"}]
            job["items"][1]["status"] = "needs_review" if index < 3 else "pending"
            await batch_store.save(job)
            with closing(auth._connect()) as conn, conn:
                conn.execute("UPDATE analysis_batches SET created_at=? WHERE id=?", (job["created_at"], job["id"]))
        for stamp, status in (("2026-10-31T16:00:00+00:00", "ready"),
                              ("2026-11-10T15:59:59+00:00", "illustration_failed"),
                              ("2026-11-10T16:00:00+00:00", "ready")):
            work = await student_store.create({"homework_topic": "学生作业"}, 3, self.student["id"])
            work.update(created_at=stamp, status=status, report={"private": "PRIVATE_ANSWER"})
            await student_store.save(work)
            with closing(auth._connect()) as conn, conn:
                conn.execute("UPDATE student_homework SET created_at=? WHERE id=?", (stamp, work["id"]))
        orphan = await batch_store.create({}, ["orphan"], None)
        with closing(auth._connect()) as conn, conn:
            conn.execute("UPDATE analysis_batches SET created_at=? WHERE id=?", ("2026-11-03T00:00:00+00:00", orphan["id"]))
        await case_store.create_demo_case(self.teacher["id"])

    async def test_usage_dates_units_statuses_and_privacy(self) -> None:
        await self.seed_usage()
        response = await self.client.get("/api/admin/usage", params=self.dates)
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(data["summary"], {"active_accounts": 2, "task_count": 6, "completed_count": 2,
                                         "attention_count": 2, "valid_count": 4, "page_count": 6})
        self.assertEqual(data["unassigned_tasks"], 1)
        self.assertEqual(len(data["daily"]), 10)
        self.assertEqual(sum(day["teacher"] + day["student"] for day in data["daily"]), 6)
        detail = await self.client.get(f"/api/admin/accounts/{self.teacher['id']}", params=self.dates)
        self.assertEqual(detail.json()["account"]["task_count"], 4)
        tasks = await self.client.get(f"/api/admin/accounts/{self.teacher['id']}/tasks", params=self.dates)
        self.assertEqual(sorted(task["status"] for task in tasks.json()["tasks"]), ["attention", "completed", "processing", "waiting"])
        self.assertNotIn("PRIVATE_ANSWER", tasks.text + detail.text + response.text)
        self.assertNotIn("password_hash", detail.text)
        data = (await self.client.get("/api/admin/usage", params={**self.dates, "account_type": "student"})).json()
        self.assertEqual(data["summary"]["task_count"], 2)
        for params in ({"from": "2026-12-01", "to": "2026-01-01"}, {"from": "2020-01-01", "to": "2026-01-01"}):
            self.assertEqual((await self.client.get("/api/admin/usage", params=params)).status_code, 400)

    async def test_multi_page_batches_count_students_not_pages(self) -> None:
        job = await batch_store.create({"homework_topic": "两页作业"}, ["1", "2", "3", "4", "5"], self.teacher["id"],
                                       pages_per_submission=2)
        job["created_at"] = "2026-11-02T01:00:00+00:00"
        for item, (student_id, page) in zip(job["items"], (("s1", 1), ("s1", 2), ("s2", 2), ("s2", 1), ("s3", 1))):
            item.update(status="valid", student_id=student_id, page=page)
        await batch_store.save(job)
        with closing(auth._connect()) as conn, conn:
            conn.execute("UPDATE analysis_batches SET created_at=? WHERE id=?", (job["created_at"], job["id"]))
        summary = (await self.client.get("/api/admin/usage", params=self.dates)).json()["summary"]
        self.assertEqual((summary["task_count"], summary["valid_count"], summary["attention_count"]), (1, 2, 1))
        tasks = (await self.client.get(f"/api/admin/accounts/{self.teacher['id']}/tasks", params=self.dates)).json()["tasks"]
        self.assertEqual((tasks[0]["planned"], tasks[0]["valid"], tasks[0]["needs_review"]), (3, 2, 1))

    async def test_pagination_and_global_totals_include_zero_usage(self) -> None:
        with closing(auth._connect()) as conn, conn:
            for index in range(25):
                conn.execute("INSERT INTO accounts SELECT ?,?,password_hash,'student',0,created_at,updated_at FROM accounts WHERE id=?",
                             (f"student-extra-{index}", f"student_extra_{index:02}", self.student["id"]))
        response = await self.client.get("/api/admin/accounts", params={**self.dates, "page": 2})
        data = response.json()
        self.assertEqual(data["total"], 27)
        self.assertEqual(len(data["accounts"]), 7)
        self.assertTrue(all(account["task_count"] == 0 for account in data["accounts"]))
        self.assertEqual(data["totals"]["student"], 26)
        response = await self.client.get("/api/admin/accounts", params={**self.dates, "q": "student_extra_24"})
        self.assertEqual(response.json()["total"], 1)
        response = await self.client.get("/api/admin/accounts", params={**self.dates, "q": "_"})
        self.assertEqual(response.json()["total"], 27)
        for _ in range(25):
            with patch.object(case_store, "_now", return_value="2026-11-02T00:00:00+00:00"):
                work = await student_store.create({}, 2, self.student["id"])
            work["status"] = "ready"
            await student_store.save(work)
        detail = (await self.client.get(f"/api/admin/accounts/{self.student['id']}", params=self.dates)).json()["account"]
        tasks = (await self.client.get(f"/api/admin/accounts/{self.student['id']}/tasks", params={**self.dates, "page": 2})).json()
        self.assertEqual((detail["task_count"], detail["page_count"]), (25, 50))
        self.assertEqual((tasks["total"], len(tasks["tasks"])), (25, 5))
        first = (await self.client.get("/api/admin/accounts", params={**self.dates, "sort": "tasks"})).json()["accounts"][0]
        self.assertEqual(first["id"], self.student["id"])


class AdminMigrationTests(unittest.TestCase):
    def test_login_cannot_mint_an_old_password_session_after_reset(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "race.db"):
            actor = auth.create_account("admin_ops", "admin-password", "admin")
            target = auth.create_account("teacher", "old-password", "teacher")
            started, release = threading.Event(), threading.Event()
            original = auth._verify_password

            def slow_verify(password: str, encoded: str) -> bool:
                started.set()
                self.assertTrue(release.wait(3))
                return original(password, encoded)

            with ThreadPoolExecutor(max_workers=2) as pool, patch.object(auth, "_verify_password", side_effect=slow_verify):
                login = pool.submit(auth._login_sync, "teacher", "old-password")
                self.assertTrue(started.wait(2))
                reset = pool.submit(auth.maintain_account, target["id"], actor["id"], password="new-password")
                try:
                    with self.assertRaises(FutureTimeout):
                        reset.result(timeout=0.1)
                finally:
                    release.set()
                token, _ = login.result(timeout=2)
                reset.result(timeout=2)
            self.assertIsNone(auth._current_sync(token))
            self.assertIsNone(auth._login_sync("teacher", "old-password"))
            self.assertIsNotNone(auth._login_sync("teacher", "new-password"))

    def test_old_accounts_and_sessions_survive_repeat_migration(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "old.db"):
            password_hash = auth._hash_password("old-password")
            with sqlite3.connect(case_store.DB_PATH) as conn:
                conn.executescript("""CREATE TABLE accounts (
                    id TEXT PRIMARY KEY,username TEXT NOT NULL UNIQUE,password_hash TEXT NOT NULL,
                    account_type TEXT NOT NULL CHECK(account_type IN ('teacher', 'student')),
                    disabled INTEGER NOT NULL DEFAULT 0,created_at TEXT NOT NULL,updated_at TEXT NOT NULL);
                    CREATE TABLE auth_sessions (token_hash TEXT PRIMARY KEY,account_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,expires_at TEXT NOT NULL,
                    FOREIGN KEY(account_id) REFERENCES accounts(id) ON DELETE CASCADE);""")
                conn.execute("INSERT INTO accounts VALUES ('old-id','old_teacher',?,'teacher',0,'2026-01-01','2026-01-01')", (password_hash,))
                conn.execute("INSERT INTO auth_sessions VALUES (?,'old-id','2026-01-01','2099-01-01')", (auth._token_hash("old-cookie"),))
            for _ in range(2):
                with closing(auth._connect()) as conn:
                    row = conn.execute("SELECT id,password_hash FROM accounts WHERE username='old_teacher'").fetchone()
                    self.assertEqual(tuple(row), ("old-id", password_hash))
                    self.assertEqual(conn.execute("PRAGMA foreign_key_check").fetchall(), [])
                self.assertEqual(auth._current_sync("old-cookie")["id"], "old-id")
            self.assertIsNotNone(auth._login_sync("old_teacher", "old-password"))
            self.assertEqual(auth.create_account("new_admin", "admin-password", "admin")["account_type"], "admin")

    def test_concurrent_creates_and_status_changes_are_consistent(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.object(case_store, "DB_PATH", Path(directory) / "accounts.db"):
            actor = auth.create_account("admin_ops", "test-password", "admin")
            def create():
                try:
                    return auth._create_sync("same_name", "test-password", "teacher", actor["id"])
                except sqlite3.IntegrityError:
                    return None
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: create(), range(2)))
            account = next(result for result in results if result)
            self.assertEqual(sum(result is not None for result in results), 1)
            with ThreadPoolExecutor(max_workers=2) as pool:
                list(pool.map(lambda _: auth.maintain_account(account["id"], actor["id"], disabled=True), range(2)))
            with closing(auth._connect()) as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM account_admin_events WHERE action='disable'").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
