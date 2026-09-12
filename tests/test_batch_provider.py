from __future__ import annotations

import copy
import json
import unittest

import httpx

import case_store
from providers.batch_report import aggregate_results, normalize_results, normalize_template
from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import AnalysisContext, ProviderResponseError


def template_fixture() -> dict:
    return {
        "homework_topic": "分数运算与面积",
        "questions": [
            {"id": "1", "stem": "计算 1/2 + 1/3", "options": [], "knowledge_point": "分数运算", "reference_answer": "5/6", "answer_explanation": "通分后相加"},
            {"id": "2", "stem": "计算 1/2 - 1/3", "options": [], "knowledge_point": "分数运算", "reference_answer": "1/6", "answer_explanation": "通分后相减"},
            {"id": "3", "stem": "边长为 2 的正方形面积是多少", "options": [], "knowledge_point": "正方形面积", "reference_answer": "4", "answer_explanation": "边长乘边长"},
        ],
    }


def submission(item_id: str, verdicts: tuple[str, ...] = ("correct", "wrong", "unanswered")) -> dict:
    return {
        "id": item_id, "status": "valid", "reason": "",
        "questions": [
            {"question_id": str(index), "status": verdict, "student_answer": "5/6" if verdict in {"correct", "wrong"} else "", "error_reason": ""}
            for index, verdict in enumerate(verdicts, 1)
        ],
    }


class BatchFactTests(unittest.TestCase):
    def test_template_rejects_duplicate_missing_and_excess_questions(self) -> None:
        for mutate in (
            lambda template: template["questions"].append(template["questions"][0]),
            lambda template: template.update(questions=[]),
            lambda template: template.update(questions=[{**template["questions"][0], "id": str(i)} for i in range(61)]),
            lambda template: template["questions"][0].pop("stem"),
        ):
            template = template_fixture()
            mutate(template)
            with self.assertRaises(ProviderResponseError):
                normalize_template({"template": template}, AnalysisContext())
        with self.assertRaises(ProviderResponseError):
            normalize_template({"error": "incomplete_or_unreadable_template"}, AnalysisContext())

    def test_malformed_missing_and_duplicate_results_only_fail_affected_images(self) -> None:
        partial = submission("partial")
        partial["questions"].pop()
        duplicate_question = submission("question-duplicate")
        duplicate_question["questions"][1] = copy.deepcopy(duplicate_question["questions"][0])
        payload = {"results": [submission("good"), partial, duplicate_question, submission("duplicate"), submission("duplicate")]}
        results = normalize_results(payload, ["good", "partial", "question-duplicate", "duplicate", "missing"], template_fixture())
        self.assertEqual([result["status"] for result in results], ["valid", "failed", "failed", "failed", "failed"])
        self.assertEqual(results[0]["questions"][1]["error_reason"], "错因待确认")
        self.assertTrue(all(result["questions"] == [] for result in results[1:]))

    def test_unknown_reference_answer_cannot_be_marked_correct_or_wrong(self) -> None:
        template = template_fixture()
        template["questions"][1]["reference_answer"] = None
        result = normalize_results({"results": [submission("one")]}, ["one"], template)[0]
        self.assertEqual(result["status"], "valid")
        self.assertEqual(result["questions"][1]["status"], "unreadable")
        for question in template["questions"]:
            question["reference_answer"] = None
        result = normalize_results({"results": [submission("one")]}, ["one"], template)[0]
        self.assertEqual(result["status"], "needs_review")
        self.assertEqual(result["questions"], [])

    def test_untranscribed_answers_are_not_counted_as_correct_or_wrong(self) -> None:
        raw = submission("one")
        raw["questions"][0]["student_answer"] = ""
        raw["questions"][1]["student_answer"] = "  "
        result = normalize_results({"results": [raw]}, ["one"], template_fixture())[0]
        self.assertEqual([question["status"] for question in result["questions"]], ["unreadable", "unreadable", "unanswered"])

    def test_aggregate_pools_denominators_and_excludes_invalid_pages(self) -> None:
        items = [
            submission("first"), submission("second", ("correct", "unreadable", "correct")),
            {**submission("mismatch"), "status": "needs_review"},
            {**submission("failure"), "status": "failed"},
            {**submission("excluded"), "status": "excluded"},
            {"id": "pending", "status": "pending", "questions": []},
        ]
        report = aggregate_results(template_fixture(), items)
        overall = report["overall_data_overview"]
        self.assertEqual(overall["total_students"], 2)
        self.assertEqual(overall["accuracy_rate"], 3 / 5)
        self.assertIsNone(overall["average_score"])
        self.assertEqual(report["weak_knowledge_points_ranking"][0]["knowledge_point"], "正方形面积")
        self.assertEqual(report["weak_knowledge_points_ranking"][1]["error_rate"], 1 / 3)
        summary = report["batch_summary"]
        self.assertEqual({key: value for key, value in summary.items() if key != "question_stats"}, {
            "submitted_count": 6, "valid_count": 2, "needs_review_count": 1, "failed_count": 1,
            "excluded_count": 1, "pending_count": 1, "correct_count": 3, "wrong_count": 1,
            "unanswered_count": 1, "unreadable_count": 1,
        })
        self.assertEqual(summary["question_stats"][1]["wrong"], 1)
        self.assertEqual(summary["question_stats"][1]["unreadable"], 1)
        self.assertEqual(summary["question_stats"][1]["typical_errors"], ["错因待确认"])
        self.assertTrue(all(tier["student_count"] is None for tier in report["student_tier_list"].values()))

    def test_zero_known_answers_has_no_invented_rate(self) -> None:
        aggregate = aggregate_results(template_fixture(), [])
        self.assertIsNone(aggregate["overall_data_overview"]["accuracy_rate"])
        self.assertEqual(aggregate["overall_data_overview"]["high_frequency_errors"], [])
        self.assertEqual(aggregate["weak_knowledge_points_ranking"], [])


class BatchProviderTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.requests = []
        self.responses = []

        def respond(request: httpx.Request) -> httpx.Response:
            self.requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(self.responses.pop(0))}}]})

        self.provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        self.context = AnalysisContext(class_name="六年级测试班", grade="六年级")

    async def test_template_infers_topic_or_preserves_explicit_topic_and_uses_one_image(self) -> None:
        for context, expected in ((self.context, "分数运算与面积"), (AnalysisContext(homework_topic="期末复习"), "期末复习")):
            self.responses.append({"template": template_fixture()})
            template = await self.provider.build_homework_template({"url": "data:image/png;base64,a"}, context)
            self.assertEqual(template["homework_topic"], expected)
            content = self.requests[-1]["messages"][0]["content"]
            self.assertEqual(sum(part["type"] == "image_url" for part in content), 1)
            self.assertIn("不能把首名学生的手写答案", content[0]["text"])

    async def test_grading_keeps_image_ids_and_isolates_review_pages(self) -> None:
        self.responses.append({"results": [submission("ok"), {"id": "other", "status": "needs_review", "reason": "题干数值与模板不一致", "questions": []}]})
        results = await self.provider.grade_homework_batch(
            [{"id": "ok", "url": "data:image/png;base64,a"}, {"id": "other", "url": "data:image/png;base64,b"}],
            template_fixture(), self.context,
        )
        self.assertEqual([result["status"] for result in results], ["valid", "needs_review"])
        content = self.requests[0]["messages"][0]["content"]
        self.assertEqual(content[1]["text"], "以下作业图片 id=ok")
        self.assertEqual(content[3]["text"], "以下作业图片 id=other")
        self.assertIn("学生手写答案不同是正常情况", content[0]["text"])
        self.assertIn("不能确定原因时填“错因待确认”", content[0]["text"])

    async def test_single_image_prompt_specifies_the_complete_batch_envelope(self) -> None:
        self.responses.append({"results": [submission("1")]})
        await self.provider.grade_homework_batch(
            [{"id": "1", "url": "data:image/png;base64,a"}], template_fixture(), self.context,
        )
        instruction = self.requests[0]["messages"][0]["content"][0]["text"]
        marker = "整个响应对象遵循此 JSON Schema："
        self.assertIn(marker, instruction)
        schema, _ = json.JSONDecoder().raw_decode(instruction.split(marker, 1)[1])
        self.assertEqual(schema["type"], "object")
        self.assertEqual(schema["required"], ["results"])
        self.assertEqual(schema["properties"]["results"]["type"], "array")
        self.assertEqual(schema["properties"]["results"]["items"], {"$ref": "#/$defs/SubmissionResult"})
        self.assertIn("questions", schema["$defs"]["SubmissionResult"]["required"])
        with self.assertRaises(ProviderResponseError):
            normalize_results(submission("1"), ["1"], template_fixture())

    async def test_one_text_only_final_generation_cannot_overwrite_computed_statistics(self) -> None:
        template = template_fixture()
        aggregate = aggregate_results(template, [submission("first")])
        demo = case_store._demo_report()
        self.responses.append({
            "layered_homework": demo["layered_homework"], "teaching_suggestions": demo["teaching_suggestions"],
            "overall_data_overview": {"total_students": 99, "accuracy_rate": 1},
            "student_tier_list": {"A": {"student_count": 99}},
        })
        report = await self.provider.generate_batch_report(template, aggregate, self.context)
        self.assertEqual(len(self.requests), 1)
        self.assertIsInstance(self.requests[0]["messages"][0]["content"], str)
        self.assertEqual(report["class_info"]["homework_topic"], template["homework_topic"])
        self.assertEqual(report["overall_data_overview"], aggregate["overall_data_overview"])
        self.assertEqual(report["student_tier_list"], aggregate["student_tier_list"])
        self.assertEqual(report["batch_summary"], aggregate["batch_summary"])
        self.assertEqual(set(report["layered_homework"]), {"A", "B", "C"})

    async def test_no_valid_submissions_never_calls_final_model(self) -> None:
        template = template_fixture()
        with self.assertRaises(ProviderResponseError):
            await self.provider.generate_batch_report(template, aggregate_results(template, []), self.context)
        self.assertEqual(self.requests, [])


if __name__ == "__main__":
    unittest.main()
