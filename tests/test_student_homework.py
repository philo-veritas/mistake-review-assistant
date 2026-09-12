from __future__ import annotations

import asyncio
import base64
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

import case_store
import main
import pdf_export
import student_api
import student_store
from providers import AnalysisContext, OpenAIAnalysisProvider
from providers.protocol import ProviderError, ProviderResponseError
from providers.student_report import normalize_student_report

PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII="
UPLOAD = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\noriginal-upload").decode()


def sample_report(*, images: bool = True) -> dict:
    question = {
        "question_type": "解答题", "question_content": "一个长方形长 8 厘米，宽 3 厘米，面积是多少？",
        "options": [], "answer": "24 平方厘米", "analysis": "长方形面积等于长乘宽，8×3=24。",
        "knowledge_point": "长方形面积", "difficulty": 3,
        "illustration_required": images, "illustration_prompt": "白底长方形示意图，长边水平，短边竖直，边长比例为 8:3，不标答案。" if images else "",
    }
    return {
        "homework_topic": "长方形面积", "summary": "你需要区分长方形的周长和面积。",
        "original_questions": [{"question_content": question["question_content"], "student_answer": "22 平方厘米",
                                "reference_answer": "24 平方厘米", "status": "wrong", "knowledge_point": "长方形面积",
                                "explanation": "作业中使用了 (8+3)×2，这是周长公式。"}],
        "learning_suggestions": ["先确认要求的是周长还是面积，再选择公式。"],
        "layered_homework": {tier: {"questions": [{**question, "illustration_required": images and tier == "A",
                                                   "illustration_prompt": question["illustration_prompt"] if tier == "A" else ""}]} for tier in "ABC"},
    }


class StudentReportTests(unittest.IsolatedAsyncioTestCase):
    def test_context_counts_and_review_fields_are_trusted(self) -> None:
        raw = sample_report()
        raw["counts"] = {"wrong": 99}
        question = raw["layered_homework"]["A"]["questions"][0]
        question.update(approved=True, illustration_url="https://untrusted.example/picture.png")
        normalized = normalize_student_report(raw, AnalysisContext(homework_topic="我的主题"))
        self.assertEqual(normalized["homework_topic"], "我的主题")
        self.assertEqual(normalized["class_info"]["homework_topic"], "我的主题")
        self.assertEqual(normalized["counts"], {"wrong": 1, "correct": 0, "unanswered": 0, "unreadable": 0})
        question = normalized["layered_homework"]["A"]["questions"][0]
        self.assertNotIn("approved", question)
        self.assertNotIn("illustration_url", question)
        self.assertEqual(question["illustration_status"], "pending")

    def test_invalid_analysis_and_missing_image_description_are_rejected(self) -> None:
        invalid = [{"error": "unreadable_homework"}, {**sample_report(), "original_questions": []}]
        no_prompt = sample_report()
        no_prompt["layered_homework"]["A"]["questions"][0]["illustration_prompt"] = ""
        invalid.append(no_prompt)
        no_answer = sample_report()
        no_answer["original_questions"][0]["reference_answer"] = None
        invalid.append(no_answer)
        no_options = sample_report()
        no_options["layered_homework"]["B"]["questions"][0]["question_type"] = "选择题"
        invalid.append(no_options)
        for payload in invalid:
            with self.subTest(payload=payload), self.assertRaises(ProviderResponseError):
                normalize_student_report(payload, AnalysisContext())

    async def test_provider_treats_multiple_pages_as_one_student(self) -> None:
        calls = []

        def respond(request: httpx.Request) -> httpx.Response:
            calls.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(sample_report(), ensure_ascii=False)}}]})

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        result = await provider.analyze_student_homework([{"url": UPLOAD}, {"url": UPLOAD}], AnalysisContext())
        self.assertEqual(len(calls), 1)
        content = calls[0]["messages"][0]["content"]
        self.assertEqual(sum(part["type"] == "image_url" for part in content), 2)
        self.assertIn("同一份作业的不同页", content[0]["text"])
        self.assertIn("illustration_required", content[0]["text"])
        self.assertNotIn("overall_data_overview", result)


class StudentApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.db_patch = patch.object(case_store, "DB_PATH", Path(self.directory.name) / "app.db")
        self.db_patch.start()
        self.provider = AsyncMock()
        self.provider.analyze_student_homework.return_value = normalize_student_report(sample_report(), AnalysisContext())
        self.provider.generate_image.return_value = {"b64_json": PNG}
        self.provider_patch = patch.object(student_api, "_provider", return_value=self.provider)
        self.provider_patch.start()
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        self.provider_patch.stop()
        self.db_patch.stop()
        self.directory.cleanup()

    async def create(self, **extra) -> dict:
        response = await self.client.post("/api/student/homework", json={"meta": {"grade": "六年级"}, "files": [{"url": UPLOAD}], **extra})
        self.assertEqual(response.status_code, 202)
        return await student_store.get(response.json()["id"])

    async def test_analyzes_and_automatically_illustrates_without_teacher_cases(self) -> None:
        work = await self.create()
        self.assertEqual(work["status"], "ready")
        self.provider.analyze_student_homework.assert_awaited_once()
        self.provider.generate_image.assert_awaited_once()
        self.assertEqual(work["report"]["layered_homework"]["A"]["questions"][0]["illustration_status"], "ready")
        self.assertEqual(await case_store.list_cases(), [])
        self.assertIsNone(await case_store.get_case(work["id"]))
        self.assertNotIn(UPLOAD, json.dumps(work))
        listing = (await self.client.get("/api/student/homework")).json()["homework"]
        self.assertEqual(listing[0]["id"], work["id"])
        self.assertNotIn("report", listing[0])

    async def test_text_only_practice_does_not_call_image_model(self) -> None:
        self.provider.analyze_student_homework.return_value = normalize_student_report(sample_report(images=False), AnalysisContext())
        work = await self.create()
        self.assertEqual(work["status"], "ready")
        self.provider.generate_image.assert_not_awaited()

    async def test_oversize_invalid_and_too_many_images_do_not_reach_model(self) -> None:
        for files, status in [([], 400), ([{"url": UPLOAD}] * 7, 400), ([{"url": "https://example.com/a.png"}], 400),
                              ([{"url": "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"x" * 1_000_000).decode()}], 413)]:
            response = await self.client.post("/api/student/homework", json={"files": files})
            self.assertEqual(response.status_code, status)
        self.provider.analyze_student_homework.assert_not_awaited()
        self.assertEqual(await student_store.list_work(), [])

    async def test_failed_analysis_retries_same_record_without_demo(self) -> None:
        report = normalize_student_report(sample_report(images=False), AnalysisContext())
        self.provider.analyze_student_homework.side_effect = [ProviderError("sensitive upstream detail"), report]
        failed = await self.create()
        self.assertEqual(failed["status"], "failed")
        self.assertNotIn("sensitive", json.dumps(failed))
        ready = await self.create(retry_id=failed["id"])
        self.assertEqual(ready["id"], failed["id"])
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(len(await student_store.list_work()), 1)
        response = await self.client.post("/api/student/homework", json={"files": [{"url": UPLOAD}], "retry_id": ready["id"]})
        self.assertEqual(response.status_code, 409)

    async def test_image_failure_retries_only_missing_images_and_blocks_pdf(self) -> None:
        raw = sample_report()
        raw["layered_homework"]["B"]["questions"] = copy.deepcopy(raw["layered_homework"]["A"]["questions"])
        self.provider.analyze_student_homework.return_value = normalize_student_report(raw, AnalysisContext())
        self.provider.generate_image.side_effect = [ProviderError("image failed"), {"b64_json": PNG}, {"b64_json": PNG}]
        failed = await self.create()
        self.assertEqual(failed["status"], "illustration_failed")
        good_image = failed["report"]["layered_homework"]["B"]["questions"][0]["illustration_url"]
        blocked = await self.client.post(f"/api/student/homework/{failed['id']}/pdf", json={"html": "<p>x</p>", "include_answers": False})
        self.assertEqual(blocked.status_code, 409)
        response = await self.client.post(f"/api/student/homework/{failed['id']}/retry-illustrations")
        self.assertEqual(response.status_code, 202)
        ready = await student_store.get(failed["id"])
        self.assertEqual(ready["status"], "ready")
        self.assertEqual(ready["report"]["layered_homework"]["B"]["questions"][0]["illustration_url"], good_image)
        self.assertEqual(self.provider.generate_image.await_count, 3)
        self.provider.analyze_student_homework.assert_awaited_once()

    async def test_progress_is_readable_and_duplicate_generation_is_rejected(self) -> None:
        started, finish = asyncio.Event(), asyncio.Event()

        async def generate(*args, **kwargs):
            started.set()
            await finish.wait()
            return {"b64_json": PNG}

        self.provider.generate_image.side_effect = generate
        creation = asyncio.create_task(self.create())
        try:
            await asyncio.wait_for(started.wait(), 2)
            listing = await student_store.list_work()
            work_id = listing[0]["id"]
            current = (await self.client.get(f"/api/student/homework/{work_id}")).json()
            self.assertEqual(current["status"], "illustrating")
            self.assertEqual(current["report"]["layered_homework"]["A"]["questions"][0]["illustration_status"], "generating")
            duplicate = await self.client.post(f"/api/student/homework/{work_id}/retry-illustrations")
            self.assertEqual(duplicate.status_code, 409)
        finally:
            finish.set()
            await creation

    async def test_remote_image_is_embedded_before_becoming_ready(self) -> None:
        self.provider.generate_image.return_value = {"url": "https://images.example.com/expiring.png"}
        with patch.object(student_api, "_fetch_image", AsyncMock(return_value=(base64.b64decode(PNG), "image/png"))) as fetch:
            work = await self.create()
        self.assertEqual(work["status"], "ready")
        self.assertEqual(work["report"]["layered_homework"]["A"]["questions"][0]["illustration_url"], "data:image/png;base64," + PNG)
        fetch.assert_awaited_once()

    async def test_invalid_image_result_is_retryable(self) -> None:
        for result in ({"url": "javascript:alert(1)"}, {"b64_json": "invalid!"}, {"b64_json": base64.b64encode(b"not an image").decode()}):
            self.provider.generate_image.return_value = result
            self.provider.analyze_student_homework.return_value = normalize_student_report(sample_report(), AnalysisContext())
            work = await self.create()
            self.assertEqual(work["status"], "illustration_failed")

    async def test_restart_recovers_only_interrupted_work(self) -> None:
        ready = await self.create()
        illustrating = copy.deepcopy(ready)
        illustrating["id"] = "interrupted-images"
        illustrating["status"] = "illustrating"
        question = illustrating["report"]["layered_homework"]["A"]["questions"][0]
        question.pop("illustration_url")
        question["illustration_status"] = "generating"
        await student_store.save(illustrating)
        analyzing = await student_store.create({"subject": "数学", "grade": "六年级", "homework_topic": ""}, 1)
        await student_store.recover_interrupted()
        self.assertEqual((await student_store.get(ready["id"]))["status"], "ready")
        self.assertEqual((await student_store.get(illustrating["id"]))["status"], "illustration_failed")
        self.assertEqual((await student_store.get(analyzing["id"]))["status"], "failed")

    async def test_student_pdf_uses_separate_record_without_review(self) -> None:
        work = await self.create()
        with patch.object(pdf_export, "render_pdf", AsyncMock(return_value=b"%PDF-1.7\n")) as render:
            for answers in (False, True):
                response = await self.client.post(f"/api/student/homework/{work['id']}/pdf", json={"html": "<p>个人练习</p>", "include_answers": answers})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.headers["content-type"], "application/pdf")
        self.assertEqual(render.await_count, 2)
        self.assertEqual((await student_store.get(work["id"]))["status"], "ready")


if __name__ == "__main__":
    unittest.main()
