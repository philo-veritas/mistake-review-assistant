from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import auth
import case_store
import main
import student_store
from providers import OpenAIAnalysisProvider

API = "/api/student/stage-review"
SCOPE = {"grade": "六年级", "subject": "数学", "from": "2026-11-10", "to": "2026-11-18"}
GENERATE = {"X-Requested-With": "student-stage-review"}
PASSWORD = "local-stage-password"


class StudentStageReviewTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        db = patch.object(case_store, "DB_PATH", Path(directory.name) / "app.db")
        db.start()
        self.addCleanup(db.stop)
        self.student, self.other, self.teacher = [
            await asyncio.to_thread(auth.create_account, name, PASSWORD, account_type)
            for name, account_type in [("student", "student"), ("another", "student"), ("teacher", "teacher")]
        ]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        await self.login("student")

    async def login(self, username: str) -> None:
        login = await self.client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
        self.assertEqual(login.status_code, 200)

    async def save(
        self, work_id: str, created_at: str, statuses: tuple[str, ...], *,
        owner: dict | None = None, grade: str = "六年级", subject: str = "数学", status: str = "ready",
    ) -> None:
        questions = [
            {"status": verdict, "knowledge_point": "分数除法", "question_content": f"第 {number} 题的题干",
             "student_answer": f"作答 {number}", "reference_answer": None if verdict == "unreadable" else "参考答案",
             "explanation": "作答符合直接相乘的结果"}
            for number, verdict in enumerate(statuses, 1)
        ]
        await student_store.save({
            "id": work_id, "created_at": created_at, "user_id": (owner or self.student)["id"],
            "meta": {"grade": grade, "subject": subject}, "image_count": 3, "status": status,
            "report": {"homework_topic": work_id, "original_questions": questions, "counts": {"correct": 99},
                       "layered_homework": {"illustration_url": "data:image/png;base64,SHOULD_NOT_SEND"}},
        })

    async def seed(self) -> None:
        await self.save("first", "2026-11-09T16:00:00+00:00", ("wrong", "correct", "unreadable"))
        await self.save("middle", "2026-11-13T00:00:00+00:00", ("wrong", "unanswered"), status="illustrating")
        await self.save("last", "2026-11-18T15:59:59+00:00", ("wrong", "wrong", "correct"), status="illustration_failed")

    async def test_summary_counts_eligible_reports_and_uses_full_account_date_range(self) -> None:
        await self.seed()
        await self.save("before", "2026-11-09T15:59:59+00:00", ("correct",))
        await self.save("after", "2026-11-18T16:00:00+00:00", ("correct",))
        await self.save("unreadable", "2026-11-15T00:00:00+00:00", ("unreadable",))
        await self.save("other-grade", "2026-11-16T00:00:00+00:00", ("correct",), grade="初一")
        await self.save("other-subject", "2026-11-16T00:00:00+00:00", ("correct",), subject="英语")
        for index in range(22):
            await self.save(f"other-{index}", "2026-11-18T12:00:00+00:00", ("wrong",), owner=self.other)

        response = await self.client.get(API, params=SCOPE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual([work["id"] for work in data["homework"]], ["last", "middle", "first"])
        stats = data["statistics"]
        self.assertEqual(stats["counts"], {"correct": 2, "wrong": 4, "unanswered": 1, "unreadable": 1})
        self.assertEqual(stats["accuracy"], 2 / 7)
        self.assertEqual(stats["total_questions"], 8)
        self.assertEqual(stats["recurring"][0]["work_count"], 3)
        self.assertEqual(len(stats["recurring"][0]["references"]), 4)
        self.assertNotIn("SHOULD_NOT_SEND", response.text)
        smaller = {**SCOPE, "from": "2026-11-11"}
        self.assertIsNone((await self.client.get(API, params=smaller)).json()["statistics"])
        self.assertEqual((await self.client.post(API, params=smaller, headers=GENERATE)).status_code, 409)
        self.assertEqual((await self.client.get(API, params={**SCOPE, "from": "2026-11-19"})).status_code, 400)
        self.assertEqual((await self.client.post(API, params=SCOPE)).status_code, 403)
        self.client.cookies.clear()
        self.assertEqual((await self.client.get(API, params=SCOPE)).status_code, 401)
        await self.login("teacher")
        self.assertEqual((await self.client.get(API, params=SCOPE)).status_code, 403)

    async def test_model_rejects_invalid_references_and_retry_returns_real_sources(self) -> None:
        await self.seed()
        call_bodies = []
        ids = iter(([1, 100], [1, 4], [1, 2]))

        def respond(request: httpx.Request) -> httpx.Response:
            call_bodies.append(json.loads(request.content))
            diagnosis = {"findings": [{"observation": "两份作业的答案都符合直接相乘。",
                                       "reason_status": "observed", "next_step": "先将除数取倒数再相乘。",
                                       "evidence_ids": next(ids)}]}
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(diagnosis, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 440, "completion_tokens": 65, "total_tokens": 505},
            })

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        with patch("student_stage_review.OpenAIAnalysisProvider", return_value=provider):
            first = await self.client.post(API, params=SCOPE, headers=GENERATE)
            second = await self.client.post(API, params=SCOPE, headers=GENERATE)
            success = await self.client.post(API, params=SCOPE, headers=GENERATE)
        self.assertEqual((first.status_code, second.status_code, success.status_code), (502, 502, 200))
        finding = success.json()["diagnosis"]["findings"][0]
        self.assertEqual(finding["references"], [
            {"work_id": "last", "question_number": 1}, {"work_id": "middle", "question_number": 1},
        ])
        model_input = json.loads(call_bodies[0]["messages"][1]["content"])
        self.assertEqual(len(model_input["evidence"]), 4)
        self.assertEqual(model_input["evidence"][0]["homework_number"], 1)
        self.assertNotIn("SHOULD_NOT_SEND", json.dumps(call_bodies))
        self.assertNotIn(self.student["id"], json.dumps(call_bodies))
        with closing(auth._connect()) as conn:
            usage = conn.execute("SELECT account_id, task_type, total_tokens FROM ai_usage").fetchall()
        self.assertEqual(len(usage), 3)
        self.assertEqual({tuple(row) for row in usage}, {(self.student["id"], "student_stage_review", 505)})

    async def test_concurrent_requests_do_not_duplicate_model_calls(self) -> None:
        await self.seed()
        started, finish = asyncio.Event(), asyncio.Event()

        async def generate(*args: object) -> dict:
            started.set()
            await finish.wait()
            return {"findings": []}

        mock = AsyncMock()
        mock.diagnose_student_stage.side_effect = generate
        with patch("student_stage_review.OpenAIAnalysisProvider", return_value=mock):
            first = asyncio.create_task(self.client.post(API, params=SCOPE, headers=GENERATE))
            try:
                await asyncio.wait_for(started.wait(), 3)
                second = await self.client.post(API, params=SCOPE, headers=GENERATE)
                self.assertEqual(second.status_code, 409)
                result = await self.client.get(API, params=SCOPE)
                self.assertIsNotNone(result.json()["statistics"])
            finally:
                finish.set()
                response = await first
        self.assertEqual(response.json()["diagnosis"], {"findings": []})
        mock.diagnose_student_stage.assert_awaited_once()
