from __future__ import annotations

import copy
import json
import unittest

import httpx

from case_store import _demo_report
from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import AnalysisContext, ProviderResponseError
from providers.teacher_report import normalize_teacher_report, teacher_report_schema


class TeacherReportTests(unittest.TestCase):
    def setUp(self) -> None:
        self.report = _demo_report()
        self.context = AnalysisContext(
            class_name="六年级三班", subject="数学", grade="六年级", homework_topic="分数"
        )

    def normalize(self) -> dict:
        return normalize_teacher_report(self.report, self.context, 6)

    def test_invalid_root_and_missing_tier_rejected(self) -> None:
        with self.assertRaises(ProviderResponseError):
            normalize_teacher_report([], self.context, 6)
        for key in ("student_tier_list", "layered_homework"):
            invalid = copy.deepcopy(self.report)
            invalid[key].pop("C")
            with self.subTest(key=key), self.assertRaises(ProviderResponseError):
                normalize_teacher_report(invalid, self.context, 6)

    def test_each_required_question_field_is_validated(self) -> None:
        for field in ("question_type", "question_content", "options", "answer", "analysis", "knowledge_point", "difficulty"):
            invalid = copy.deepcopy(self.report)
            del invalid["layered_homework"]["B"]["questions"][0][field]
            with self.subTest(field=field), self.assertRaises(ProviderResponseError):
                normalize_teacher_report(invalid, self.context, 6)

    def test_choice_requires_four_nonempty_options(self) -> None:
        question = self.report["layered_homework"]["B"]["questions"][0]
        for options in (["A", "B"], ["A", "B", "C", " "], [], ["A", "B", "C", "D", "E"]):
            question["options"] = options
            with self.subTest(options=options), self.assertRaises(ProviderResponseError):
                self.normalize()

    def test_empty_text_and_invalid_difficulty_rejected(self) -> None:
        for field, value in (("answer", " "), ("question_content", ""), ("analysis", ""), ("knowledge_point", ""), ("difficulty", 0), ("difficulty", 6), ("difficulty", "3"), ("question_type", "未知题型")):
            invalid = copy.deepcopy(self.report)
            invalid["layered_homework"]["A"]["questions"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ProviderResponseError):
                normalize_teacher_report(invalid, self.context, 6)

    def test_context_count_and_review_state_are_trusted(self) -> None:
        self.report["class_info"] = {"class_name": "错误班级"}
        self.report["layered_homework"]["A"]["questions"][0].update(approved=True, teacher_edited=True)
        original = copy.deepcopy(self.report)
        result = self.normalize()
        self.assertEqual(result["class_info"], {"class_name": "六年级三班", "subject": "数学", "grade": "六年级", "homework_topic": "分数"})
        self.assertEqual(result["report_title"], "六年级三班 · 分数学情分析")
        self.assertEqual(result["overall_data_overview"]["total_students"], 6)
        for key, label in {"A": "学有余力", "B": "中等水平", "C": "基础薄弱"}.items():
            self.assertEqual(result["student_tier_list"][key]["label"], label)
            self.assertEqual(result["layered_homework"][key]["label"], label)
            for question in result["layered_homework"][key]["questions"]:
                self.assertFalse(question["approved"])
                self.assertFalse(question["teacher_edited"])
        self.assertEqual(self.report, original)

    def test_each_tier_requires_one_to_three_questions(self) -> None:
        question = self.report["layered_homework"]["A"]["questions"][0]
        for count in (0, 4):
            self.report["layered_homework"]["A"]["questions"] = [question] * count
            with self.subTest(count=count), self.assertRaises(ProviderResponseError):
                self.normalize()

    def test_topic_is_inferred_only_when_teacher_leaves_it_blank(self) -> None:
        self.report["class_info"].update(homework_topic="  分数乘除法  ", class_name="模型猜测的班级")
        context = AnalysisContext(class_name="教师指定班级", homework_topic=" ")
        result = normalize_teacher_report(self.report, context, 2)
        self.assertEqual(result["class_info"]["homework_topic"], "分数乘除法")
        self.assertEqual(result["class_info"]["class_name"], "教师指定班级")
        self.assertEqual(result["report_title"], "教师指定班级 · 分数乘除法学情分析")
        self.assertEqual(normalize_teacher_report(result, context, 2), result)
        manual = normalize_teacher_report(self.report, self.context, 2)
        self.assertEqual(manual["class_info"]["homework_topic"], "分数")

    def test_missing_or_invalid_inferred_topic_keeps_a_generic_topic(self) -> None:
        for topic in (None, "", " ", ["分数"], "题" * 241):
            with self.subTest(topic=topic):
                self.report["class_info"]["homework_topic"] = topic
                result = normalize_teacher_report(self.report, AnalysisContext(), 1)
                self.assertEqual(result["class_info"]["homework_topic"], "本次作业")

    def test_unknown_statistics_remain_null_and_bad_rates_rejected(self) -> None:
        self.report["overall_data_overview"]["accuracy_rate"] = None
        self.report["weak_knowledge_points_ranking"][0]["error_rate"] = None
        self.report["student_tier_list"]["A"]["student_count"] = None
        result = self.normalize()
        self.assertIsNone(result["overall_data_overview"]["accuracy_rate"])
        self.assertIsNone(result["weak_knowledge_points_ranking"][0]["error_rate"])
        self.assertIsNone(result["student_tier_list"]["A"]["student_count"])
        for value in (1.5, -0.1, "38%"):
            self.report["weak_knowledge_points_ranking"][0]["error_rate"] = value
            with self.subTest(value=value), self.assertRaises(ProviderResponseError):
                self.normalize()

    def test_error_is_generic_and_extra_fields_are_ignored(self) -> None:
        self.report["private_payload"] = "PRIVATE_RAW_RESPONSE"
        result = self.normalize()
        self.assertNotIn("private_payload", result)
        self.report["layered_homework"] = "PRIVATE_RAW_RESPONSE"
        with self.assertRaises(ProviderResponseError) as caught:
            self.normalize()
        self.assertNotIn("PRIVATE_RAW_RESPONSE", str(caught.exception))

    def test_nullable_statistics_may_be_omitted(self) -> None:
        report = copy.deepcopy(self.report)
        report["overall_data_overview"].pop("accuracy_rate")
        report["overall_data_overview"]["high_frequency_errors"][0].pop("error_rate")
        report["weak_knowledge_points_ranking"][0].pop("error_rate")
        result = normalize_teacher_report(report, self.context, 6)
        self.assertIsNone(result["overall_data_overview"]["accuracy_rate"])
        self.assertIsNone(result["overall_data_overview"]["high_frequency_errors"][0]["error_rate"])
        self.assertIsNone(result["weak_knowledge_points_ranking"][0]["error_rate"])

    def aligned(self, count: int = 5) -> tuple[dict, list[dict]]:
        alignment = [{"template_question_id": str(i), "question_type": "填空题", "option_count": 0} for i in range(count)]
        alignment[0] = {"template_question_id": "0", "question_type": "选择题", "option_count": 3}
        alignment[1] = {"template_question_id": "1", "question_type": "判断题", "option_count": 0}
        base = {"question_content": "题干", "answer": "答案", "analysis": "解析", "knowledge_point": "分数", "difficulty": 3}
        questions = [{**base, "question_type": a["question_type"], "options": ["甲", "乙", "丙"] if a["option_count"] else []}
                     for a in alignment]
        for key in "ABC":
            self.report["layered_homework"][key]["questions"] = copy.deepcopy(questions)
        return self.report, alignment

    def test_aligned_tiers_mirror_original_count_types_and_option_counts(self) -> None:
        report, alignment = self.aligned()
        result = normalize_teacher_report(report, self.context, 6, alignment)
        self.assertEqual([len(result["layered_homework"][key]["questions"]) for key in "ABC"], [5, 5, 5])
        self.assertEqual(result["layered_homework"]["C"]["questions"][4]["question_number"], 5)
        for mutate in (
            lambda r: r["layered_homework"]["B"]["questions"].pop(),
            lambda r: r["layered_homework"]["A"]["questions"][1].update(question_type="填空题"),
            lambda r: r["layered_homework"]["C"]["questions"][0].update(options=["甲", "乙", "丙", "丁"]),
            lambda r: r["layered_homework"]["C"]["questions"][1].update(options=["对", "错"]),
        ):
            broken = copy.deepcopy(report)
            mutate(broken)
            with self.assertRaises(ProviderResponseError):
                normalize_teacher_report(broken, self.context, 6, alignment)
        with self.assertRaises(ProviderResponseError):
            normalize_teacher_report(report, self.context, 6)  # legacy contract still caps tiers at 3

    def test_schema_expresses_fixed_tiers_and_question_fields(self) -> None:
        schema = teacher_report_schema()
        self.assertEqual(schema["$defs"]["LayeredHomework"]["required"], ["A", "B", "C"])
        self.assertIn("options", schema["$defs"]["Question"]["required"])
        self.assertEqual(schema["$defs"]["TierHomework"]["properties"]["questions"]["maxItems"], 3)


class TeacherProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_provider_normalizes_response_and_sends_contract(self) -> None:
        report = _demo_report()
        report["layered_homework"]["A"]["questions"][0]["approved"] = True
        requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"final_report": report})}}]})

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        result = await provider.analyze_teacher([{"url": "data:image/png;base64,TEST"}], AnalysisContext(class_name="测试班"))
        self.assertEqual(result.final_report["class_info"]["class_name"], "测试班")
        self.assertEqual(result.final_report["overall_data_overview"]["total_students"], 1)
        self.assertFalse(result.final_report["layered_homework"]["A"]["questions"][0]["approved"])
        prompt = requests[0]["messages"][0]["content"][0]["text"]
        self.assertIn('"LayeredHomework"', prompt)
        self.assertIn("unreadable_homework", prompt)
        self.assertIn("学有余力", prompt)

    async def test_unreadable_response_is_rejected(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"error":"unreadable_homework"}'}}]})

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        with self.assertRaises(ProviderResponseError):
            await provider.analyze_teacher([{"url": "data:image/png;base64,TEST"}])


if __name__ == "__main__":
    unittest.main()
