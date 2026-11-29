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

import batch_analysis
import case_store
import main
import pdf_export
from providers import AnalysisContext, OpenAIAnalysisProvider
from providers.practice_report import (
    baseline_from_batch,
    build_practice_submissions,
    normalize_practice_results,
    practice_analysis,
)
from providers.protocol import ProviderError

# Three questions, two knowledge points: q1 and q2 test addition, q3 subtraction.
TEMPLATE = {
    "homework_topic": "整数加减法",
    "page_count": 1,
    "questions": [
        {"id": "q1", "question_type": "填空题", "page": 1, "stem": "1 + 2 = ?", "options": [],
         "knowledge_point": "整数加法", "reference_answer": "3", "answer_explanation": "略"},
        {"id": "q2", "question_type": "选择题", "page": 1, "stem": "2 + 2 = ?", "options": ["3", "4", "5"],
         "knowledge_point": "整数加法", "reference_answer": "B", "answer_explanation": "略"},
        {"id": "q3", "question_type": "填空题", "page": 1, "stem": "3 - 1 = ?", "options": [],
         "knowledge_point": "整数减法", "reference_answer": "2", "answer_explanation": "略"},
    ],
}
# Original homework: S1 3/3 -> A, S2 2/3 -> B, S3 1/3 -> C.
ORIGINAL = {"S1": ("correct", "correct", "correct"), "S2": ("correct", "correct", "wrong"),
            "S3": ("wrong", "wrong", "correct")}


def variants(template: dict, tier: str) -> list[dict]:
    return [
        {"question_type": q["question_type"], "question_content": f"{tier} 层：{q['stem']}",
         "options": [f"{tier}{i}" for i in range(len(q["options"]))], "answer": "略", "analysis": "略",
         "knowledge_point": q["knowledge_point"], "difficulty": 3}
        for q in template["questions"]
    ]


def practice_page(item_id: str, student_id: str, tier: str, verdicts: dict[int, str], page: int = 1) -> dict:
    return {"id": item_id, "status": "valid", "reason": "", "student_id": student_id, "tier": tier, "page": page,
            "questions": [{"question_id": f"{tier}{number}", "status": verdict, "student_answer": "略",
                           "error_reason": "计算错误" if verdict == "wrong" else ""}
                          for number, verdict in verdicts.items()]}


class PracticeApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for target, value in ((case_store, Path(directory.name) / "test.db"),):
            started = patch.object(target, "DB_PATH", value)
            started.start()
            self.addCleanup(started.stop)
        slots = patch.object(batch_analysis, "MODEL_SLOTS", asyncio.Semaphore(2))
        slots.start()
        self.addCleanup(slots.stop)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.client.aclose)
        self.image = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\npractice").decode()
        self.pages: dict[str, dict] = {}
        self.provider = AsyncMock()
        self.provider.build_homework_template.return_value = copy.deepcopy(TEMPLATE)
        self.provider.grade_homework_batch.side_effect = self.grade_original
        self.provider.generate_tier_questions.side_effect = lambda tier, template, aggregate, context: variants(template, tier)
        self.provider.generate_teaching_suggestions.return_value = ["复盘计算步骤。"]
        self.provider.grade_practice_batch.side_effect = self.grade_practice
        provider = patch.object(batch_analysis, "_provider", return_value=self.provider)
        provider.start()
        self.addCleanup(provider.stop)

    async def grade_original(self, images, template, context):
        names = {"1": "S1", "2": "S2", "3": "S3"}
        return [{"id": image["id"], "status": "valid", "reason": "", "student_id": names[image["id"]], "page": 1,
                 "questions": [{"question_id": f"q{i}", "status": verdict, "student_answer": "略",
                                "error_reason": "计算错误" if verdict == "wrong" else ""}
                               for i, verdict in enumerate(ORIGINAL[names[image["id"]]], 1)]}
                for image in images]

    async def grade_practice(self, images, key, context):
        return [copy.deepcopy(self.pages[image["id"]]) for image in images]

    async def make_case(self) -> str:
        created = await self.client.post("/api/analysis-jobs", json={
            "meta": {"class_name": "六年级测试班"}, "files": [{"name": f"{i}.png"} for i in range(1, 4)]})
        job = created.json()
        for item_id in ("1", "2", "3"):
            response = await self.client.post(f"/api/analysis-jobs/{job['id']}/batch",
                                              json={"items": [{"id": item_id, "url": self.image}]})
            self.assertEqual(response.status_code, 200, response.text)
        finished = await self.client.post(f"/api/analysis-jobs/{job['id']}/finalize")
        self.assertEqual(finished.json()["status"], "completed", finished.text)
        return finished.json()["case_id"]

    async def approve(self, case_id: str) -> dict:
        report = (await self.client.get(f"/api/cases/{case_id}")).json()["report"]
        for tier in report["layered_homework"].values():
            for question in tier["questions"]:
                question["approved"] = True
        response = await self.client.patch(f"/api/cases/{case_id}", json={"report": report, "status": "approved"})
        self.assertEqual(response.status_code, 200, response.text)
        return report

    async def upload(self, case_id: str, names: list[str]) -> dict:
        response = await self.client.post(f"/api/cases/{case_id}/practice-jobs",
                                          json={"files": [{"name": name} for name in names]})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    async def grade(self, job: dict, *ids: str) -> dict:
        response = await self.client.post(f"/api/practice-jobs/{job['id']}/batch",
                                          json={"items": [{"id": item_id, "url": self.image} for item_id in ids]})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    async def test_unapproved_or_unaligned_cases_reject_practice(self) -> None:
        case_id = await self.make_case()
        state = (await self.client.get(f"/api/cases/{case_id}/practice")).json()
        self.assertFalse(state["eligible"])
        self.assertIn("审核通过", state["reason"])
        response = await self.client.post(f"/api/cases/{case_id}/practice-jobs", json={"files": [{"name": "a.png"}]})
        self.assertEqual(response.status_code, 409)
        demo = (await self.client.post("/api/cases/demo")).json()
        demo_state = (await self.client.get(f"/api/cases/{demo['id']}/practice")).json()
        self.assertIn("逐题对应", demo_state["reason"])

    async def test_returned_pages_group_by_student_and_report_mastery_changes(self) -> None:
        case_id = await self.make_case()
        await self.approve(case_id)
        job = await self.upload(case_id, ["1.png", "2.png", "3.png", "4.png", "5.png"])
        self.pages = {
            "1": practice_page("1", "S1", "A", {1: "correct", 2: "correct", 3: "wrong"}),
            # S2 did B over two pages, uploaded out of order.
            "2": practice_page("2", "Ｓ2", "B", {3: "correct"}, page=2),
            "3": practice_page("3", "S2", "B", {1: "correct", 2: "correct"}),
            # S3 is tier C on the roster, but this page is the A sheet.
            "4": practice_page("4", "S3", "A", {1: "wrong", 2: "wrong", 3: "wrong"}),
            "5": practice_page("5", "", "C", {1: "wrong", 2: "correct", 3: "correct"}),
        }
        with self.assertLogs("mistake_review", level="INFO") as captured:
            job = await self.grade(job, "1", "2", "3", "4")
            job = await self.grade(job, "5")
        for private in ("S1", "S2", "S3"):
            self.assertNotIn(private, "\n".join(captured.output))
        reasons = {s["student_id"] or s["id"]: s["reason"] for s in job["submissions"] if s["status"] != "valid"}
        self.assertIn("名单为 C 层", reasons["S3"])
        self.assertIn("未识别到页眉学号", reasons["page:5"])
        self.assertEqual(job["submission_counts"]["valid"], 2)

        # A valid page of a complete student cannot be dropped.
        refused = await self.client.patch(f"/api/practice-jobs/{job['id']}/items/1", json={"action": "exclude"})
        self.assertEqual(refused.status_code, 409)
        await self.client.patch(f"/api/practice-jobs/{job['id']}/items/5",
                                json={"action": "assign_student", "student_id": "S3"})
        mixed = (await self.client.get(f"/api/practice-jobs/{job['id']}")).json()
        self.assertIn("层级不一致", next(s for s in mixed["submissions"] if s["student_id"] == "S3")["reason"])
        fixed = await self.client.patch(f"/api/practice-jobs/{job['id']}/items/4", json={"action": "exclude"})
        self.assertEqual(fixed.json()["submission_counts"], {**fixed.json()["submission_counts"], "valid": 3, "total": 3})

        state = (await self.client.get(f"/api/cases/{case_id}/practice")).json()
        analysis = state["analysis"]
        self.assertEqual((analysis["roster_count"], analysis["returned_count"], analysis["not_returned"]), (3, 3, []))
        students = {student["student_id"]: student for student in analysis["students"]}
        self.assertEqual((students["S2"]["accuracy"], students["S2"]["suggestion"], students["S2"]["suggested_tier"]),
                         (1.0, "up", "A"))
        subtraction = next(row for row in students["S2"]["knowledge_points"] if row["knowledge_point"] == "整数减法")
        self.assertEqual((subtraction["level"], subtraction["baseline"]["level"], subtraction["change"]),
                         ("mastered", "weak", "up"))
        self.assertEqual((students["S1"]["suggestion"], students["S3"]["tier"]), ("keep", "C"))
        addition = next(row for row in analysis["knowledge_points"] if row["knowledge_point"] == "整数加法")
        self.assertEqual(addition["levels"], {"mastered": 2, "partial": 1, "weak": 0, "unknown": 0})
        self.assertEqual(addition["changes"], {"up": 1, "same": 2, "down": 0, "none": 0})

        # The grading key carries questions and answers only.
        key = self.provider.grade_practice_batch.await_args.args[1]
        self.assertNotIn("S1", json.dumps(key, ensure_ascii=False))

        # A later upload replaces only that student's earlier result.
        late = await self.upload(case_id, ["late.png"])
        self.pages = {"1": practice_page("1", "S1", "A", {1: "correct", 2: "correct", 3: "correct"})}
        await self.grade(late, "1")
        refreshed = (await self.client.get(f"/api/cases/{case_id}/practice")).json()
        self.assertEqual(len(refreshed["jobs"]), 2)
        self.assertEqual({s["student_id"]: s["accuracy"] for s in refreshed["analysis"]["students"]}["S1"], 1.0)
        self.assertEqual(refreshed["analysis"]["returned_count"], 3)

    async def test_grading_failure_is_retryable_and_answer_key_is_a_snapshot(self) -> None:
        case_id = await self.make_case()
        report = await self.approve(case_id)
        job = await self.upload(case_id, ["1.png"])
        answer = job["key"]["tiers"]["A"][0]["answer"]
        report["layered_homework"]["A"]["questions"][0].update(answer="已修改", approved=True)
        await self.client.patch(f"/api/cases/{case_id}", json={"report": report, "status": "approved"})
        self.provider.grade_practice_batch.side_effect = ProviderError("upstream", code="timeout")
        failed = await self.grade(job, "1")
        self.assertEqual(failed["items"][0]["status"], "failed")
        self.assertEqual(failed["items"][0]["reason"], "模型响应超时，请重试本批作业。")
        self.provider.grade_practice_batch.side_effect = self.grade_practice
        self.pages = {"1": practice_page("1", "S1", "A", {1: "correct", 2: "correct", 3: "correct"})}
        retried = await self.grade(job, "1")
        self.assertEqual(retried["submission_counts"]["valid"], 1)
        self.assertEqual(self.provider.grade_practice_batch.await_args.args[1]["tiers"]["A"][0]["answer"], answer)

    async def test_tier_sheet_pdf_needs_approval_and_prints_student_id_header(self) -> None:
        case_id = await self.make_case()
        body = {"html": "<p>x</p>", "include_answers": False, "tier": "A"}
        with patch.object(pdf_export, "render_pdf", AsyncMock(return_value=b"%PDF-1.7\n")) as render:
            refused = await self.client.post(f"/api/cases/{case_id}/pdf", json=body)
            self.assertEqual(refused.status_code, 409)
            await self.approve(case_id)
            response = await self.client.post(f"/api/cases/{case_id}/pdf", json=body)
            self.assertEqual(response.status_code, 200)
            header = render.await_args.args[2]
            self.assertIn("学号", header)
            self.assertIn("A 层练习", header)
            self.assertIn("pageNumber", header)
            for invalid in ({**body, "tier": "D"}, {**body, "include_answers": True}):
                self.assertEqual((await self.client.post(f"/api/cases/{case_id}/pdf", json=invalid)).status_code, 400)


KEY = {"tiers": {tier: [{"id": f"{tier}{n}", "number": n, "question_type": "填空题", "question_content": f"{tier}{n}",
                         "options": [], "answer": "1", "knowledge_point": "加法" if n < 3 else "减法",
                         "source_question_id": f"q{n}"} for n in (1, 2, 3)] for tier in "ABC"},
       "knowledge_points": ["加法", "减法"]}


class PracticeReportTests(unittest.TestCase):
    def test_pages_need_a_tier_and_questions_of_that_tier_once(self) -> None:
        payload = {"results": [
            practice_page("ok", "s1", "A", {1: "correct"}),
            practice_page("wrong-tier", "s2", "A", {1: "correct"}) | {"questions": [
                {"question_id": "B1", "status": "correct", "student_answer": "1", "error_reason": ""}]},
            practice_page("no-tier", "s3", "", {}),
            {"id": "review", "status": "needs_review", "reason": "页面裁切", "questions": [], "tier": "C"},
        ]}
        results = normalize_practice_results(payload, ["ok", "wrong-tier", "no-tier", "review", "missing"], KEY)
        self.assertEqual([r["status"] for r in results], ["valid", "failed", "failed", "needs_review", "failed"])

    def test_grouping_reports_duplicate_and_missing_questions(self) -> None:
        items = [
            {**practice_page("1", "s1", "A", {1: "correct", 2: "correct"})},
            {**practice_page("2", "s1", "A", {2: "correct"})},
            {**practice_page("3", "s2", "B", {1: "correct"})},
            {"id": "4", "status": "pending", "student_id": "", "questions": []},
        ]
        submissions = {s["student_id"]: s for s in build_practice_submissions(items, KEY, {"s1": "A", "s2": "B"})}
        self.assertIn("第 2 题重复", submissions["s1"]["reason"])
        self.assertIn("缺少第 2、3 题", submissions["s2"]["reason"])
        self.assertEqual(len(submissions), 2)

    def test_unreadable_answers_are_left_out_and_unroster_students_have_no_baseline(self) -> None:
        job = {"id": "j", "created_at": "1", "key": KEY, "roster": {}, "items": [
            practice_page("1", "s9", "C", {1: "unreadable", 2: "correct", 3: "unreadable"})]}
        analysis = practice_analysis([job], baseline_from_batch(None), {}, None)
        student = analysis["students"][0]
        self.assertEqual((student["known"], student["in_roster"], student["baseline_accuracy"]), (1, False, None))
        self.assertEqual([row["knowledge_point"] for row in student["knowledge_points"]], ["加法"])
        self.assertEqual(student["knowledge_points"][0]["change"], "none")


class PracticeProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_sends_answer_key_without_knowledge_mapping(self) -> None:
        requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            body = {"results": [practice_page("p1", "s1", "B", {1: "correct", 2: "wrong"})]}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(body)}}]})

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        results = await provider.grade_practice_batch([{"id": "p1", "url": "data:image/png;base64,a"}], KEY,
                                                      AnalysisContext(grade="六年级"))
        self.assertEqual(results[0]["tier"], "B")
        self.assertEqual([q["status"] for q in results[0]["questions"]], ["correct", "wrong"])
        text = requests[0]["messages"][0]["content"][0]["text"]
        self.assertIn("答案表", text)
        self.assertIn("\"B3\"", text)
        self.assertNotIn("knowledge_point", text.split("答案表")[1])
        self.assertNotIn("source_question_id", text)


if __name__ == "__main__":
    unittest.main()
