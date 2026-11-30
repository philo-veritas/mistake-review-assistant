from __future__ import annotations

import asyncio
import base64
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import batch_analysis
import batch_store
import case_store
import main
from providers.protocol import ProviderError, ProviderResponseError


TEMPLATE = {
    "homework_topic": "整数加减法",
    "page_count": 1,
    "questions": [
        {"id": "q1", "question_type": "填空题", "page": 1, "stem": "1 + 2 = ?", "options": [], "knowledge_point": "整数加法",
         "reference_answer": "3", "answer_explanation": "1 加 2 得 3。"},
        {"id": "q2", "question_type": "填空题", "page": 1, "stem": "3 - 1 = ?", "options": [], "knowledge_point": "整数减法",
         "reference_answer": "2", "answer_explanation": "3 减 1 得 2。"},
    ],
}

# Two pages: a choice question on page 1, a fill-in question on page 2.
TWO_PAGE_TEMPLATE = {
    "homework_topic": "整数加减法",
    "page_count": 2,
    "questions": [
        {"id": "q1", "question_type": "选择题", "page": 1, "stem": "1 + 2 = ?", "options": ["2", "3", "4"],
         "knowledge_point": "整数加法", "reference_answer": "B", "answer_explanation": "1 加 2 得 3。"},
        {"id": "q2", "question_type": "填空题", "page": 2, "stem": "3 - 1 = ?", "options": [],
         "knowledge_point": "整数减法", "reference_answer": "2", "answer_explanation": "3 减 1 得 2。"},
    ],
}


def variants(template: dict, tier: str) -> list[dict]:
    return [
        {"question_type": question["question_type"], "question_content": f"{tier} 层变式：{question['stem']}",
         "options": [f"选项{i}" for i in range(len(question["options"]))] if question["question_type"] == "选择题" else [],
         "answer": "略", "analysis": "略", "knowledge_point": question["knowledge_point"], "difficulty": 3}
        for question in template["questions"]
    ]


def page(item_id: str, student_id: str, page_number: int, verdict: str = "correct", *,
         template: dict = TWO_PAGE_TEMPLATE) -> dict:
    return {
        "id": item_id, "status": "valid", "reason": "", "student_id": student_id, "page": page_number,
        "questions": [
            {"question_id": question["id"], "status": verdict, "student_answer": "3",
             "error_reason": "运算符号看错" if verdict == "wrong" else ""}
            for question in template["questions"] if question["page"] == page_number
        ],
    }


def result(item_id: str, *verdicts: str, status: str = "valid", reason: str = "") -> dict:
    return {
        "id": item_id, "status": status, "reason": reason,
        "questions": [
            {"question_id": f"q{i}", "status": verdict, "student_answer": "3",
             "error_reason": "运算符号看错" if verdict == "wrong" else ""}
            for i, verdict in enumerate(verdicts or ("correct", "correct"), 1)
        ] if status == "valid" else [],
    }


class BatchApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / "test.db"
        database_patch = patch.object(case_store, "DB_PATH", self.database)
        database_patch.start()
        self.addCleanup(database_patch.stop)
        slots_patch = patch.object(batch_analysis, "MODEL_SLOTS", asyncio.Semaphore(2))
        slots_patch.start()
        self.addCleanup(slots_patch.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\noriginal-upload").decode()
        self.replacement = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nreplacement-upload").decode()
        self.outcomes: dict[str, dict] = {}
        self.provider = AsyncMock()
        self.provider.build_homework_template.return_value = copy.deepcopy(TEMPLATE)
        self.provider.grade_homework_batch.side_effect = self.grade
        self.provider.generate_batch_report.side_effect = self.report
        self.provider.generate_tier_questions.side_effect = lambda tier, template, aggregate, context: variants(template, tier)
        self.provider.generate_teaching_suggestions.return_value = ["先复盘计算步骤。"]
        provider_patch = patch.object(batch_analysis, "_provider", return_value=self.provider)
        provider_patch.start()
        self.addCleanup(provider_patch.stop)

    async def grade(self, images: list[dict], template: dict, context) -> list[dict]:
        return [copy.deepcopy(self.outcomes.get(image["id"], result(image["id"]))) for image in images]

    async def report(self, template: dict, aggregate: dict, context) -> dict:
        report = case_store._demo_report()
        report.update(copy.deepcopy(aggregate))
        report["class_info"] = {
            "class_name": context.class_name, "subject": context.subject,
            "grade": context.grade, "homework_topic": context.homework_topic,
        }
        report["report_title"] = f"{context.class_name} · {context.homework_topic}学情分析"
        return report

    async def grade_pages(self, images: list[dict], template: dict, context) -> list[dict]:
        return [copy.deepcopy(self.outcomes[image["id"]]) for image in images]

    def report_calls(self) -> int:
        return (self.provider.generate_tier_questions.await_count + self.provider.generate_teaching_suggestions.await_count
                + self.provider.generate_batch_report.await_count)

    async def create(self, count: int = 3, topic: str = "", **options) -> dict:
        response = await self.client.post("/api/analysis-jobs", json={
            "meta": {"class_name": "六年级测试班", "homework_topic": topic},
            "files": [{"name": f"作业-{i}.png"} for i in range(1, count + 1)],
            **options,
        })
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def submit(self, job: dict, *ids: str, image: str | None = None) -> httpx.Response:
        return await self.client.post(f"/api/analysis-jobs/{job['id']}/batch", json={
            "items": [{"id": item_id, "url": image or self.image} for item_id in ids],
        })

    async def fetch(self, job: dict) -> dict:
        response = await self.client.get(f"/api/analysis-jobs/{job['id']}")
        self.assertEqual(response.status_code, 200)
        return response.json()

    async def finalize(self, job: dict) -> httpx.Response:
        return await self.client.post(f"/api/analysis-jobs/{job['id']}/finalize")

    async def exclude(self, job: dict, item_id: str) -> httpx.Response:
        return await self.client.patch(f"/api/analysis-jobs/{job['id']}/items/{item_id}", json={"action": "exclude"})

    async def test_failure_logs_correlate_job_stage_and_request_without_content(self) -> None:
        job = await self.create(2)
        self.provider.grade_homework_batch.side_effect = ProviderError(
            "secret-key and private-homework upstream body", code="timeout"
        )
        with self.assertLogs("mistake_review", level="INFO") as captured:
            response = await self.submit(job, "1")
        self.assertEqual(response.json()["items"][0]["reason"], "模型响应超时，请重试本批作业。")
        self.assertIsNotNone(response.json()["template"])
        events = [json.loads(record.getMessage()) for record in captured.records]
        self.assertTrue(all(event["request_id"] == response.headers["x-request-id"] for event in events))
        failure = next(event for event in events if event["event"] == "batch.failed")
        self.assertEqual(failure["job_id"], job["id"])
        self.assertEqual(failure["item_ids"], ["1"])
        self.assertEqual(failure["stage"], "grading")
        self.assertEqual(failure["error_code"], "timeout")
        for private in ("secret-key", "private-homework", self.image, "六年级测试班", "作业-1.png"):
            self.assertNotIn(private, "\n".join(captured.output))
        with self.assertLogs("mistake_review", level="INFO") as captured_retry:
            retry = await self.submit(job, "1")
        self.assertNotEqual(response.headers["x-request-id"], retry.headers["x-request-id"])
        self.assertTrue(all(json.loads(record.getMessage())["request_id"] == retry.headers["x-request-id"]
                            for record in captured_retry.records))

    async def test_upstream_failures_have_distinct_actionable_reasons(self) -> None:
        for exception, text in (
            (ProviderError("private", code="network_error"), "连接模型服务时中断"),
            (ProviderError("private", code="upstream_http", status_code=503), "HTTP 503"),
            (ProviderError("private", code="http_error", status_code=401), "鉴权失败"),
            (ProviderError("private", code="http_error", status_code=429), "限流或额度受限"),
            (ProviderResponseError("private", code="truncated_response"), "输出被截断"),
        ):
            with self.subTest(code=exception.code, status_code=exception.status_code):
                job = await self.create(1)
                self.provider.grade_homework_batch.side_effect = exception
                with self.assertLogs("mistake_review", level="INFO"):
                    response = await self.submit(job, "1")
                self.assertEqual(response.json()["items"][0]["status"], "failed")
                self.assertIn(text, response.json()["items"][0]["reason"])

    async def test_internal_failures_log_stack_locations_without_exception_values(self) -> None:
        job = await self.create(1)
        self.provider.grade_homework_batch.side_effect = RuntimeError("private-homework")
        with self.assertLogs("mistake_review", level="INFO") as captured:
            response = await self.submit(job, "1")
        events = [json.loads(record.getMessage()) for record in captured.records]
        failure = next(event for event in events if event["event"] == "batch.failed")
        self.assertEqual(failure["error_type"], "RuntimeError")
        self.assertTrue(any(frame["file"] == "batch_analysis.py" for frame in failure["stack"]))
        self.assertNotIn("private-homework", "\n".join(captured.output))
        self.assertEqual(response.json()["items"][0]["status"], "failed")

    def stored_job_count(self) -> int:
        with sqlite3.connect(self.database) as connection:
            return connection.execute("SELECT COUNT(*) FROM analysis_batches").fetchone()[0]

    async def test_large_manifests_are_metadata_only_and_enforce_caps(self) -> None:
        for count in (40, batch_analysis.MAX_FILES):
            job = await self.create(count)
            self.assertEqual(job["counts"]["pending"], count)
            self.assertEqual(job["counts"]["total"], count)
            self.assertEqual(len({item["id"] for item in job["items"]}), count)
        for count in (0, batch_analysis.MAX_FILES + 1):
            response = await self.client.post("/api/analysis-jobs", json={
                "meta": {"class_name": "测试班"}, "files": [{"name": "作业.png"}] * count,
            })
            self.assertEqual(response.status_code, 400)
        self.provider.build_homework_template.assert_not_awaited()
        self.assertEqual(self.stored_job_count(), 2)

    async def test_first_image_establishes_template_and_is_counted_exactly_once(self) -> None:
        job = await self.create(2)
        rejected = await self.submit(job, "1", "2")
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual((await self.fetch(job))["counts"]["pending"], 2)
        first = await self.submit(job, "1")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["counts"]["valid"], 1)
        self.assertEqual(first.json()["meta"]["homework_topic"], TEMPLATE["homework_topic"])
        self.assertEqual((await self.submit(job, "1")).status_code, 200)
        self.provider.build_homework_template.assert_awaited_once()
        self.provider.grade_homework_batch.assert_awaited_once()
        await self.submit(job, "2")
        completed = (await self.finalize(job)).json()
        case = await case_store.get_case(completed["case_id"])
        self.assertEqual(case["report"]["overall_data_overview"]["total_students"], 2)
        self.assertEqual(case["report"]["batch_summary"]["correct_count"], 4)
        self.assertEqual(case["homework_topic"], TEMPLATE["homework_topic"])

    async def test_template_failure_can_replace_first_image_without_demo_case(self) -> None:
        job = await self.create(1)
        self.provider.build_homework_template.side_effect = ProviderResponseError("unreadable")
        failed = (await self.submit(job, "1")).json()
        self.assertEqual(failed["status"], "waiting_template")
        self.assertEqual(failed["items"][0]["status"], "needs_review")
        self.assertIsNone(failed["template"])
        self.assertEqual((await self.finalize(job)).status_code, 409)
        self.assertEqual(await case_store.list_cases(), [])
        self.provider.grade_homework_batch.assert_not_awaited()
        self.provider.build_homework_template.side_effect = None
        replaced = (await self.submit(job, "1", image=self.replacement)).json()
        self.assertEqual(replaced["counts"]["valid"], 1)
        self.assertEqual(self.provider.build_homework_template.await_args.args[0][0]["url"], self.replacement)

    async def test_excluding_bad_first_image_uses_next_image_as_template(self) -> None:
        job = await self.create(2, topic="教师指定主题")
        self.provider.build_homework_template.side_effect = ProviderResponseError("incomplete")
        await self.submit(job, "1")
        self.assertEqual((await self.exclude(job, "1")).status_code, 200)
        self.provider.build_homework_template.side_effect = None
        processed = (await self.submit(job, "2")).json()
        self.assertEqual(processed["counts"]["excluded"], 1)
        self.assertEqual(processed["counts"]["valid"], 1)
        self.assertEqual(self.provider.build_homework_template.await_args.args[0][0]["id"], "2")
        completed = (await self.finalize(job)).json()
        case = await case_store.get_case(completed["case_id"])
        self.assertEqual(case["homework_topic"], "教师指定主题")
        self.assertEqual(case["report"]["overall_data_overview"]["total_students"], 1)

    async def test_mixed_results_keep_successes_and_retry_only_failed_submission(self) -> None:
        job = await self.create(4)
        self.outcomes = {
            "1": result("1", "correct", "unreadable"),
            "2": result("2", "wrong", "unanswered"),
            "3": result("3", status="needs_review", reason="题目内容与模板不一致"),
            "4": result("4", status="failed", reason="识别未完成"),
        }
        await self.submit(job, "1")
        mixed = (await self.submit(job, "2", "3", "4")).json()
        self.assertEqual(mixed["counts"]["valid"], 2)
        self.assertEqual(mixed["counts"]["needs_review"], 1)
        self.assertEqual(mixed["counts"]["failed"], 1)
        accepted = copy.deepcopy(mixed["items"][:2])
        self.assertEqual((await self.submit(job, "2", "4")).status_code, 409)
        self.outcomes["4"] = result("4", "correct", "wrong")
        retried = (await self.submit(job, "4")).json()
        self.assertEqual(retried["items"][:2], accepted)
        self.assertEqual([image["id"] for image in self.provider.grade_homework_batch.await_args.args[0]], ["4"])
        self.provider.build_homework_template.assert_awaited_once()
        completed = (await self.finalize(job)).json()
        case = await case_store.get_case(completed["case_id"])
        overview = case["report"]["overall_data_overview"]
        self.assertEqual(overview["total_students"], 3)
        self.assertEqual(overview["accuracy_rate"], 2 / 5)
        summary = case["report"]["batch_summary"]
        self.assertEqual(summary["submitted_count"], 4)
        self.assertEqual(summary["needs_review_count"], 1)
        self.assertEqual(summary["unreadable_count"], 1)
        self.assertEqual(summary["unanswered_count"], 1)
        # Accuracy 1/1, 0/2 and 1/2 against the default 85% / 60% thresholds.
        tiers = case["report"]["student_tier_list"]
        self.assertEqual({key: tier["student_count"] for key, tier in tiers.items()}, {"A": 1, "B": 0, "C": 2})
        self.assertEqual(self.provider.generate_tier_questions.await_count, 3)
        self.provider.generate_teaching_suggestions.assert_awaited_once()
        self.provider.generate_batch_report.assert_not_awaited()

    async def test_batch_service_failure_preserves_previous_facts(self) -> None:
        job = await self.create(3)
        await self.submit(job, "1")
        first = (await self.fetch(job))["items"][0]
        self.provider.grade_homework_batch.side_effect = RuntimeError("provider unavailable")
        failed = (await self.submit(job, "2", "3")).json()
        self.assertEqual(failed["counts"]["failed"], 2)
        self.assertEqual(failed["items"][0], first)
        self.assertEqual(await case_store.list_cases(), [])
        self.provider.grade_homework_batch.side_effect = self.grade
        recovered = (await self.submit(job, "2")).json()
        self.assertEqual(recovered["counts"]["valid"], 2)
        self.assertEqual(recovered["counts"]["failed"], 1)

    async def test_finalize_rejects_pending_or_no_valid_submissions(self) -> None:
        job = await self.create(2)
        self.assertEqual((await self.finalize(job)).status_code, 409)
        await self.submit(job, "1")
        self.assertEqual((await self.finalize(job)).status_code, 409)
        self.assertEqual(self.report_calls(), 0)
        self.assertEqual(await case_store.list_cases(), [])
        await self.exclude(job, "2")
        self.assertEqual((await self.finalize(job)).json()["status"], "completed")
        empty = await self.create(1)
        self.outcomes["1"] = result("1", status="needs_review", reason="图片不是作业")
        await self.submit(empty, "1")
        self.assertIsNotNone((await self.fetch(empty))["template"])
        self.assertEqual((await self.finalize(empty)).status_code, 409)
        self.assertEqual(len(await case_store.list_cases()), 1)

    async def test_finalize_failure_retains_facts_and_retries_create_one_case(self) -> None:
        job = await self.create(1)
        await self.submit(job, "1")
        facts = (await self.fetch(job))["items"]
        self.provider.generate_teaching_suggestions.side_effect = ProviderResponseError("invalid report")
        failed = (await self.finalize(job)).json()
        self.assertEqual(failed["status"], "ready")
        self.assertTrue(failed["error"])
        self.assertEqual(failed["items"], facts)
        self.assertEqual(await case_store.list_cases(), [])
        self.provider.generate_teaching_suggestions.side_effect = None
        completed = (await self.finalize(job)).json()
        repeated = (await self.finalize(job)).json()
        self.assertEqual(repeated["case_id"], completed["case_id"])
        self.assertEqual(len(await case_store.list_cases()), 1)
        self.assertEqual(self.provider.generate_teaching_suggestions.await_count, 2)
        self.assertEqual(self.provider.generate_tier_questions.await_count, 3)
        self.provider.grade_homework_batch.assert_awaited_once()
        self.assertEqual((await self.submit(job, "1")).status_code, 409)
        self.assertEqual((await self.exclude(job, "1")).status_code, 409)

    async def test_overlapping_requests_for_one_job_are_rejected(self) -> None:
        job = await self.create(1)
        started, release = asyncio.Event(), asyncio.Event()

        async def delayed_grade(images, template, context):
            started.set()
            await release.wait()
            return await self.grade(images, template, context)

        self.provider.grade_homework_batch.side_effect = delayed_grade
        task = asyncio.create_task(self.submit(job, "1"))
        try:
            await asyncio.wait_for(started.wait(), 2)
            processing = await self.fetch(job)
            self.assertEqual(processing["counts"]["processing"], 1)
            self.assertEqual((await self.submit(job, "1")).status_code, 409)
            self.assertEqual((await self.finalize(job)).status_code, 409)
            self.assertEqual((await self.exclude(job, "1")).status_code, 409)
        finally:
            release.set()
            response = await task
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["counts"]["valid"], 1)

    async def test_cancellation_after_first_progress_write_recovers_items(self) -> None:
        job = await self.create(1)
        save = batch_store.save

        async def cancel_once(current):
            await save(current)
            if current["status"] == "analyzing":
                raise asyncio.CancelledError

        with patch.object(batch_store, "save", side_effect=cancel_once):
            with self.assertRaises(asyncio.CancelledError):
                await self.submit(job, "1")
        recovered = await self.fetch(job)
        self.assertEqual(recovered["items"][0]["status"], "failed")
        self.assertEqual((await self.submit(job, "1")).json()["counts"]["valid"], 1)

    async def test_cancellation_after_case_commit_preserves_completion(self) -> None:
        job = await self.create(1)
        await self.submit(job, "1")
        complete = batch_store.complete

        async def cancel_after_commit(current, report):
            await complete(current, report)
            raise asyncio.CancelledError

        with patch.object(batch_store, "complete", side_effect=cancel_after_commit):
            with self.assertRaises(asyncio.CancelledError):
                await self.finalize(job)
        recovered = await self.fetch(job)
        self.assertEqual(recovered["status"], "completed")
        self.assertIsNotNone(await case_store.get_case(recovered["case_id"]))
        self.assertEqual((await self.finalize(job)).json()["case_id"], recovered["case_id"])
        self.assertEqual(self.report_calls(), 4)

    async def test_model_concurrency_is_limited_to_two_across_jobs(self) -> None:
        jobs = [await self.create(2) for _ in range(3)]
        for job in jobs:
            await self.submit(job, "1")
        two_started, release = asyncio.Event(), asyncio.Event()
        active = maximum = calls = 0

        async def delayed_grade(images, template, context):
            nonlocal active, maximum, calls
            active += 1
            calls += 1
            maximum = max(maximum, active)
            if active == 2:
                two_started.set()
            try:
                await release.wait()
                return await self.grade(images, template, context)
            finally:
                active -= 1

        self.provider.grade_homework_batch.side_effect = delayed_grade
        tasks = [asyncio.create_task(self.submit(job, "2")) for job in jobs]
        try:
            await asyncio.wait_for(two_started.wait(), 2)
            await asyncio.sleep(0.03)
            self.assertEqual(calls, 2)
        finally:
            release.set()
            responses = await asyncio.gather(*tasks)
        self.assertEqual(maximum, 2)
        self.assertEqual(calls, 3)
        self.assertTrue(all(response.json()["counts"]["valid"] == 2 for response in responses))

    async def test_restart_marks_processing_interrupted_and_preserves_completed_facts(self) -> None:
        job = await self.create(2)
        await self.submit(job, "1")
        stored = await batch_store.get(job["id"])
        accepted = copy.deepcopy(stored["items"][0])
        stored["items"][1]["status"] = "processing"
        stored["status"] = "analyzing"
        await batch_store.save(stored)
        await batch_store.recover_interrupted()
        recovered = await self.fetch(job)
        self.assertEqual(recovered["status"], "ready")
        self.assertEqual(recovered["items"][0], accepted)
        self.assertEqual(recovered["items"][1]["status"], "failed")
        self.assertIn("重启", recovered["items"][1]["reason"])
        stored = await batch_store.get(job["id"])
        stored["status"] = "finalizing"
        await batch_store.save(stored)
        await batch_store.recover_interrupted()
        self.assertEqual((await self.fetch(job))["status"], "ready")
        self.assertEqual(await case_store.list_cases(), [])

    async def test_uploaded_image_data_is_absent_from_persisted_jobs_and_reports(self) -> None:
        job = await self.create(2)
        await self.submit(job, "1")
        await self.submit(job, "2")
        completed = (await self.finalize(job)).json()
        with sqlite3.connect(self.database) as connection:
            job_json = connection.execute("SELECT job_json FROM analysis_batches WHERE id=?", (job["id"],)).fetchone()[0]
            report_json = connection.execute("SELECT report_json FROM analysis_cases WHERE id=?", (completed["case_id"],)).fetchone()[0]
        for persisted in (job_json, report_json, json.dumps(completed)):
            self.assertNotIn(self.image, persisted)
            self.assertNotIn("data:image", persisted)
            self.assertNotIn('"url"', persisted)
        self.assertEqual(json.loads(job_json)["items"][0]["name"], "作业-1.png")

    async def test_invalid_batch_and_streamed_body_limits_do_not_mutate_job(self) -> None:
        job = await self.create(6)
        endpoint = f"/api/analysis-jobs/{job['id']}/batch"
        invalid_batches = [
            [],
            [{"id": "missing", "url": self.image}],
            [{"id": "1", "url": self.image}, {"id": "1", "url": self.image}],
            [{"id": str(i), "url": self.image} for i in range(1, 6)],
            [{"id": "1", "url": "data:image/png;base64,bm90LWFuLWltYWdl"}],
            [{"id": "1", "url": self.image}, {"id": "2", "url": "https://example.com/image.png"}],
        ]
        for items in invalid_batches:
            response = await self.client.post(endpoint, json={"items": items})
            self.assertEqual(response.status_code, 400, response.text)
            self.assertEqual(await self.fetch(job), job)
        response = await self.client.patch(f"/api/analysis-jobs/{job['id']}/items/missing", json={"action": "exclude"})
        self.assertEqual(response.status_code, 404)

        async def oversized_body():
            yield b'{"items":'
            yield b" " * batch_analysis.MAX_BODY_BYTES

        response = await self.client.post(endpoint, content=oversized_body(), headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 413)
        self.assertEqual(await self.fetch(job), job)
        response = await self.client.post("/api/analysis-jobs", content=b" " * (batch_analysis.MAX_MANIFEST_BYTES + 1))
        self.assertEqual(response.status_code, 413)
        self.assertEqual(self.stored_job_count(), 1)
        self.provider.build_homework_template.assert_not_awaited()
        self.provider.grade_homework_batch.assert_not_awaited()

    async def test_single_image_accepts_exactly_one_mb_of_decoded_bytes(self) -> None:
        job = await self.create(1)
        signature = b"\x89PNG\r\n\x1a\n"
        payload = signature + b"a" * (batch_analysis.MAX_IMAGE_BYTES - len(signature))
        image = "data:image/png;base64," + base64.b64encode(payload).decode()
        self.assertGreater(len(image), batch_analysis.MAX_IMAGE_BYTES)

        response = await self.submit(job, "1", image=image)

        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["counts"]["valid"], 1)
        self.provider.build_homework_template.assert_awaited_once()
        self.provider.grade_homework_batch.assert_awaited_once()

    async def test_oversized_single_image_leaves_job_unchanged_without_model_calls(self) -> None:
        job = await self.create(1)
        signature = b"\x89PNG\r\n\x1a\n"
        payload = signature + b"a" * (batch_analysis.MAX_IMAGE_BYTES + 1 - len(signature))
        image = "data:image/png;base64," + base64.b64encode(payload).decode()

        response = await self.submit(job, "1", image=image)

        self.assertEqual(response.status_code, 413, response.text)
        self.assertIn("1 MB", response.json()["detail"])
        self.assertEqual(await self.fetch(job), job)
        self.provider.build_homework_template.assert_not_awaited()
        self.provider.grade_homework_batch.assert_not_awaited()

    async def test_oversized_image_rejects_whole_batch_before_mutating_any_item(self) -> None:
        job = await self.create(3)
        await self.submit(job, "1")
        before = await self.fetch(job)
        self.provider.reset_mock()
        signature = b"\xff\xd8\xff"
        payload = signature + b"a" * (batch_analysis.MAX_IMAGE_BYTES + 1 - len(signature))
        image = "data:image/jpeg;base64," + base64.b64encode(payload).decode()

        response = await self.client.post(f"/api/analysis-jobs/{job['id']}/batch", json={
            "items": [
                {"id": "2", "url": self.image, "name": "replacement.png"},
                {"id": "3", "url": image},
            ],
        })

        self.assertEqual(response.status_code, 413, response.text)
        self.assertEqual(await self.fetch(job), before)
        self.provider.build_homework_template.assert_not_awaited()
        self.provider.grade_homework_batch.assert_not_awaited()


    async def test_legacy_template_without_types_keeps_single_report_call(self) -> None:
        legacy = copy.deepcopy(TEMPLATE)
        for question in legacy["questions"]:
            question.pop("question_type")
        self.provider.build_homework_template.return_value = legacy
        job = await self.create(1)
        await self.submit(job, "1")
        completed = (await self.finalize(job)).json()
        self.assertEqual(completed["status"], "completed")
        self.provider.generate_batch_report.assert_awaited_once()
        self.provider.generate_tier_questions.assert_not_awaited()

    async def test_create_validates_pages_and_tier_thresholds(self) -> None:
        for options in (
            {"pages_per_submission": 0}, {"pages_per_submission": 7}, {"pages_per_submission": "2"},
            {"pages_per_submission": True}, {"pages_per_submission": 4},
            {"tier_rule": {"A_min": 0.5, "C_below": 0.6}}, {"tier_rule": {"A_min": 1.2, "C_below": 0.6}},
            {"tier_rule": {"A_min": 0.9, "C_below": 0}}, {"tier_rule": {"A_min": True, "C_below": 0.6}},
            {"tier_rule": {"A_min": 0.9}}, {"tier_rule": [0.9, 0.6]},
        ):
            with self.subTest(options=options):
                response = await self.client.post("/api/analysis-jobs", json={
                    "meta": {"class_name": "测试班"}, "files": [{"name": "作业.png"}] * 3, **options,
                })
                self.assertEqual(response.status_code, 400, response.text)
        job = await self.create(4, pages_per_submission=2, tier_rule={"A_min": 0.9, "C_below": 0.5})
        self.assertEqual(self.stored_job_count(), 1)
        self.assertEqual(job["pages_per_submission"], 2)
        self.assertEqual(job["tier_rule"], {"A_min": 0.9, "C_below": 0.5})
        self.assertEqual(job["submission_counts"]["total"], 0)

    async def test_multi_page_pages_are_grouped_by_header_student_id_in_any_order(self) -> None:
        self.provider.build_homework_template.return_value = copy.deepcopy(TWO_PAGE_TEMPLATE)
        self.provider.grade_homework_batch.side_effect = self.grade_pages
        job = await self.create(6, pages_per_submission=2)
        self.assertEqual((await self.submit(job, "1")).status_code, 400)
        self.outcomes = {
            "1": page("1", "2024001", 1), "2": page("2", "2024001", 2, "wrong"),
            "3": page("3", "2024002", 2), "4": page("4", "2024002", 1),
            "5": page("5", "２０２４００３", 1, "wrong"), "6": page("6", "2024003", 2, "wrong"),
        }
        first = (await self.submit(job, "1", "2")).json()
        images, _, page_count = self.provider.build_homework_template.await_args.args
        self.assertEqual([image["id"] for image in images], ["1", "2"])
        self.assertEqual(page_count, 2)
        self.assertEqual(first["submission_counts"]["valid"], 1)
        self.assertEqual(first["submissions"][0]["student_id"], "2024001")
        await self.submit(job, "3", "4", "5", "6")
        graded = await self.fetch(job)
        self.assertEqual(graded["counts"]["valid"], 6)
        self.assertEqual(graded["submission_counts"], {"total": 3, "pending": 0, "processing": 0, "valid": 3,
                                                       "needs_review": 0, "failed": 0, "excluded": 0})
        self.assertEqual({s["student_id"]: s["item_ids"] for s in graded["submissions"]},
                         {"2024001": ["1", "2"], "2024002": ["4", "3"], "2024003": ["5", "6"]})
        completed = (await self.finalize(job)).json()
        report = (await case_store.get_case(completed["case_id"]))["report"]
        self.assertEqual(report["overall_data_overview"]["total_students"], 3)
        tiers = report["student_tier_list"]
        self.assertEqual(tiers["A"]["student_ids"], ["2024002"])
        self.assertEqual(tiers["B"]["student_ids"], [])
        self.assertEqual(tiers["C"]["student_ids"], ["2024001", "2024003"])
        self.assertEqual([tiers[key]["student_count"] for key in "ABC"], [1, 0, 2])
        summary = report["batch_summary"]
        self.assertEqual((summary["page_count"], summary["valid_count"], summary["pages_per_submission"]), (6, 3, 2))
        for key in "ABC":
            questions = report["layered_homework"][key]["questions"]
            self.assertEqual([q["question_type"] for q in questions], ["选择题", "填空题"])
            self.assertEqual(len(questions[0]["options"]), 3)
        self.assertEqual(report["question_alignment"][0], {"template_question_id": "q1", "question_type": "选择题", "option_count": 3})
        evidence = self.provider.generate_tier_questions.await_args.args[2]
        self.assertIn("2024001", json.dumps(evidence))  # the aggregate itself keeps IDs; the provider strips them

    async def test_duplicate_missing_and_unreadable_ids_need_review_until_teacher_fixes_them(self) -> None:
        self.provider.build_homework_template.return_value = copy.deepcopy(TWO_PAGE_TEMPLATE)
        self.provider.grade_homework_batch.side_effect = self.grade_pages
        job = await self.create(6, pages_per_submission=2)
        self.outcomes = {
            "1": page("1", "s1", 1), "2": page("2", "s1", 2),
            "3": page("3", "s2", 1), "4": page("4", "s2", 1), "5": page("5", "", 2),
            "6": {"id": "6", "status": "needs_review", "reason": "图片不清晰", "student_id": "s3", "page": 1, "questions": []},
        }
        await self.submit(job, "1", "2")
        await self.submit(job, "3", "4", "5", "6")
        graded = await self.fetch(job)
        by_key = {s["id"]: s for s in graded["submissions"]}
        self.assertEqual(by_key["sid:s1"]["status"], "valid")
        self.assertEqual(by_key["sid:s2"]["status"], "needs_review")
        self.assertIn("第 1 页重复", by_key["sid:s2"]["reason"])
        self.assertIn("未识别到页眉学号", by_key["page:5"]["reason"])
        self.assertIn("第 1 页：图片不清晰", by_key["sid:s3"]["reason"])
        self.assertEqual((await self.exclude(job, "1")).status_code, 409)
        self.assertEqual((await self.exclude(job, "4")).status_code, 200)
        self.assertIn("缺少第 2 页", {s["id"]: s for s in (await self.fetch(job))["submissions"]}["sid:s2"]["reason"])
        def assign(item_id: str, value: str):
            return self.client.patch(f"/api/analysis-jobs/{job['id']}/items/{item_id}",
                                     json={"action": "assign_student", "student_id": value})
        self.assertEqual((await assign("5", "s2 ？")).status_code, 400)
        self.assertEqual((await assign("6", "s3")).status_code, 409)
        fixed = (await assign("5", " ｓ2 ")).json()
        self.assertEqual(fixed["items"][4]["student_id"], "s2")
        self.assertTrue(fixed["items"][4]["student_id_edited"])
        self.assertEqual(fixed["submission_counts"]["valid"], 2)
        self.assertEqual(fixed["submission_counts"]["needs_review"], 1)
        completed = (await self.finalize(job)).json()
        report = (await case_store.get_case(completed["case_id"]))["report"]
        self.assertEqual(report["overall_data_overview"]["total_students"], 2)
        self.assertEqual(report["batch_summary"]["unclassified_students"],
                         [{"student_id": "s3", "status": "needs_review", "reason": "第 1 页：图片不清晰"}])
        self.assertEqual(report["batch_summary"]["excluded_page_count"], 1)

    async def test_failed_tier_is_regenerated_alone_and_edits_discard_stale_drafts(self) -> None:
        job = await self.create(2)
        await self.submit(job, "1")
        calls: list[str] = []

        async def flaky(tier, template, aggregate, context):
            calls.append(tier)
            if tier == "B" and calls.count("B") == 1:
                raise ProviderResponseError("分层练习与原作业不一致：题量应为 2 题", code="invalid_response")
            return variants(template, tier)

        self.provider.generate_tier_questions.side_effect = flaky
        await self.submit(job, "2")
        with self.assertLogs("mistake_review", level="INFO"):
            failed = (await self.finalize(job)).json()
        self.assertEqual(failed["status"], "ready")
        self.assertIn("已生成的层级", failed["error"])
        self.assertEqual(sorted((await batch_store.get(job["id"]))["report_drafts"]), ["A", "C", "suggestions"])
        completed = (await self.finalize(job)).json()
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(sorted(calls), ["A", "B", "B", "C"])
        self.provider.generate_teaching_suggestions.assert_awaited_once()
        self.assertNotIn("report_drafts", await batch_store.get(job["id"]))

    async def test_aligned_case_rejects_edits_that_change_question_types(self) -> None:
        job = await self.create(1)
        await self.submit(job, "1")
        case_id = (await self.finalize(job)).json()["case_id"]
        report = (await case_store.get_case(case_id))["report"]
        edited = copy.deepcopy(report)
        edited["layered_homework"]["A"]["questions"][0]["question_content"] = "教师改写的题干"
        response = await self.client.patch(f"/api/cases/{case_id}", json={"report": edited})
        self.assertEqual(response.status_code, 200, response.text)
        for mutate in (
            lambda r: r["layered_homework"]["B"]["questions"][0].update(question_type="解答题"),
            lambda r: r["layered_homework"]["C"]["questions"].pop(),
            lambda r: r.pop("question_alignment") and r["layered_homework"]["A"]["questions"].append(
                r["layered_homework"]["A"]["questions"][0]),
        ):
            changed = copy.deepcopy(report)
            mutate(changed)
            response = await self.client.patch(f"/api/cases/{case_id}", json={"report": changed})
            self.assertEqual(response.status_code, 400, response.text)
        stored = (await case_store.get_case(case_id))["report"]
        self.assertEqual(stored["layered_homework"]["A"]["questions"][0]["question_content"], "教师改写的题干")
        self.assertEqual(len(stored["layered_homework"]["C"]["questions"]), 2)

    async def probe(self, job: dict, *ids: str) -> httpx.Response:
        return await self.client.post(f"/api/analysis-jobs/{job['id']}/probe", json={
            "items": [{"id": item_id, "url": self.image} for item_id in ids],
        })

    async def test_unordered_upload_probes_ids_and_retries_next_complete_student(self) -> None:
        self.provider.build_homework_template.return_value = copy.deepcopy(TWO_PAGE_TEMPLATE)
        self.provider.grade_homework_batch.side_effect = self.grade_pages
        headers = {"1": "S1", "2": "S2", "3": "S3", "4": "S2", "5": "S1", "6": "S3"}
        self.provider.probe_pages.side_effect = lambda images, page_count: [
            {"id": image["id"], "student_id": headers[image["id"]], "page": None, "total": None} for image in images
        ]
        job = await self.create(6, pages_per_submission=2, upload_mode="unordered")
        self.assertEqual((job["upload_mode"], job["template_candidates"]), ("unordered", []))
        probed = (await self.probe(job, "1", "2", "3")).json()
        self.assertEqual(probed["template_candidates"], [])
        probed = (await self.probe(job, "4", "5", "6")).json()
        self.assertEqual(probed["template_candidates"], [["2", "4"], ["1", "5"], ["3", "6"]])
        self.assertEqual(self.provider.probe_pages.await_args.args[1], 2)
        self.provider.build_homework_template.side_effect = ProviderResponseError("incomplete")
        failed = (await self.submit(job, "2", "4")).json()
        self.assertEqual([failed["items"][i]["status"] for i in (1, 3)], ["pending", "pending"])
        self.assertIn("其他学生", failed["items"][1]["reason"])
        self.assertEqual(failed["template_candidates"], [["1", "5"], ["3", "6"]])
        self.provider.build_homework_template.side_effect = None
        self.outcomes = {i: page(i, headers[i], 1 if i in "123" else 2) for i in headers}
        built = (await self.submit(job, "5", "1")).json()
        self.assertEqual(built["template_item_ids"], ["5", "1"])
        self.assertEqual(built["template_candidates"], [])
        await self.submit(job, "2", "3", "4", "6")
        graded = await self.fetch(job)
        self.assertEqual(graded["submission_counts"]["valid"], 3)
        self.assertEqual((await self.probe(job, "2")).status_code, 409)
        stored = json.dumps(graded, ensure_ascii=False)
        self.assertNotIn(self.image.split(",")[1], stored)

    async def test_probe_validates_mode_size_and_reports_failures(self) -> None:
        ordered = await self.create(4, pages_per_submission=2)
        self.assertEqual(ordered["upload_mode"], "ordered")
        self.assertEqual((await self.probe(ordered, "1")).status_code, 409)
        single = await self.create(2, upload_mode="unordered")
        self.assertEqual(single["upload_mode"], "ordered")
        bad = await self.client.post("/api/analysis-jobs", json={
            "meta": {"class_name": "班"}, "files": [{"name": "a.png"}, {"name": "b.png"}],
            "pages_per_submission": 2, "upload_mode": "random"})
        self.assertEqual(bad.status_code, 400)
        job = await self.create(8, pages_per_submission=2, upload_mode="unordered")
        self.assertEqual((await self.probe(job, *[str(i) for i in range(1, 8)])).status_code, 400)
        self.provider.probe_pages.side_effect = ProviderError("down", code="timeout")
        failed = await self.probe(job, "1")
        self.assertEqual(failed.status_code, 502)
        self.assertIn("超时", failed.json()["detail"])
        self.assertNotIn("probe", (await self.fetch(job))["items"][0])
        # Teacher-picked pages may build the template in either mode.
        self.provider.build_homework_template.return_value = copy.deepcopy(TWO_PAGE_TEMPLATE)
        self.provider.grade_homework_batch.side_effect = self.grade_pages
        self.outcomes = {"3": page("3", "S1", 1), "8": page("8", "S1", 2)}
        built = (await self.submit(job, "3", "8")).json()
        self.assertEqual(built["template_item_ids"], ["3", "8"])

    def test_template_candidates_use_printed_pages_and_skip_duplicates(self) -> None:
        from providers.batch_report import page_count_warning, template_candidates

        def item(item_id, sid, number=None, total=None, status="pending"):
            return {"id": item_id, "status": status, "probe": {"student_id": sid, "page": number, "total": total}}

        items = [item("1", "A", 2), item("2", "B", 1), item("3", "A", 2), item("4", "C", 1), item("5", "", 3)]
        self.assertEqual(template_candidates(items, 3), [["2", "1", "5"]])
        self.assertEqual(template_candidates(items, 3, [["1", "2", "5"]]), [])
        self.assertEqual(template_candidates(items, 2), [["2", "1"]])  # A has a duplicated page 2
        excluded = [item("1", "A"), item("2", "A", status="excluded"), item("3", "A")]
        self.assertEqual(template_candidates(excluded, 2), [["1", "3"]])
        self.assertTrue(page_count_warning([item("1", "A", 1, 3), item("2", "B", 2, 3)], 2).startswith("页脚显示每份 3 页"))
        self.assertIn("1 名学生", page_count_warning([item(str(i), "A") for i in range(3)], 2))
        self.assertEqual(page_count_warning([item("1", "A", 1, 2), item("2", "A", 2, 2)], 2), "")

    async def test_probe_prompt_reads_only_header_identity(self) -> None:
        from providers import OpenAIAnalysisProvider
        requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            body = {"results": [{"id": "1", "student_id": "学号：２０２４", "page": 2, "total": 99}]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}]})

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        results = await provider.probe_pages([{"id": "1", "url": "data:image/png;base64,a"}], 2)
        self.assertEqual(results, [{"id": "1", "student_id": "2024", "page": 2, "total": None}])
        text = requests[0]["messages"][0]["content"][0]["text"]
        self.assertIn("不批改", text)
        self.assertIn("不得猜测", text)


if __name__ == "__main__":
    unittest.main()
