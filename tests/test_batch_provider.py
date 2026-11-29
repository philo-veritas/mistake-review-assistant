from __future__ import annotations

import copy
import json
import unittest

import httpx

import case_store
from providers.batch_report import (
    aggregate_results,
    build_submissions,
    normalize_results,
    normalize_student_id,
    normalize_template,
    template_alignment,
)
from providers.openai_provider import OpenAIAnalysisProvider, assemble_aligned_report
from providers.protocol import AnalysisContext, ProviderResponseError


def template_fixture() -> dict:
    return {
        "homework_topic": "分数运算与面积",
        "questions": [
            {"id": "1", "question_type": "填空题", "stem": "计算 1/2 + 1/3", "options": [], "knowledge_point": "分数运算", "reference_answer": "5/6", "answer_explanation": "通分后相加"},
            {"id": "2", "question_type": "填空题", "stem": "计算 1/2 - 1/3", "options": [], "knowledge_point": "分数运算", "reference_answer": "1/6", "answer_explanation": "通分后相减"},
            {"id": "3", "question_type": "选择题", "stem": "边长为 2 的正方形面积是多少", "options": ["2", "4", "8"], "knowledge_point": "正方形面积", "reference_answer": "B", "answer_explanation": "边长乘边长"},
        ],
    }


def two_page_template() -> dict:
    template = normalize_template({"template": {**template_fixture(), "questions": [
        {**question, "page": 1 if question["id"] != "3" else 2} for question in template_fixture()["questions"]
    ]}}, AnalysisContext(), 2)
    return template


def tier_questions(template: dict) -> list[dict]:
    return [
        {"question_type": q["question_type"], "question_content": "变式：" + q["stem"],
         "options": ["甲", "乙", "丙"] if q["question_type"] == "选择题" else [],
         "answer": "略", "analysis": "略", "knowledge_point": q["knowledge_point"], "difficulty": 3}
        for q in template["questions"]
    ]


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
        counts = {key: value for key, value in summary.items() if key.endswith("_count") and "page" not in key}
        self.assertEqual(counts, {
            "submitted_count": 6, "valid_count": 2, "needs_review_count": 1, "failed_count": 1,
            "excluded_count": 1, "pending_count": 1, "correct_count": 3, "wrong_count": 1,
            "unanswered_count": 1, "unreadable_count": 1,
        })
        self.assertEqual(summary["question_stats"][1]["wrong"], 1)
        self.assertEqual(summary["question_stats"][1]["unreadable"], 1)
        self.assertEqual(summary["question_stats"][1]["typical_errors"], ["错因待确认"])
        # 1/3 and 2/2 known answers correct; unreadable is outside the denominator.
        self.assertEqual({key: tier["student_count"] for key, tier in report["student_tier_list"].items()}, {"A": 1, "B": 0, "C": 1})

    def test_zero_known_answers_has_no_invented_rate(self) -> None:
        aggregate = aggregate_results(template_fixture(), [])
        self.assertIsNone(aggregate["overall_data_overview"]["accuracy_rate"])
        self.assertEqual(aggregate["overall_data_overview"]["high_frequency_errors"], [])
        self.assertEqual(aggregate["weak_knowledge_points_ranking"], [])


    def test_template_types_pages_and_choice_options_are_validated(self) -> None:
        template = normalize_template({"template": template_fixture()}, AnalysisContext())
        self.assertEqual({q["page"] for q in template["questions"]}, {1})
        self.assertEqual(template["page_count"], 1)
        self.assertEqual([a["option_count"] for a in template_alignment(template)], [0, 0, 3])
        for mutate in (
            lambda t: t["questions"][0].pop("question_type"),
            lambda t: t["questions"][0].update(question_type="计算题"),
            lambda t: t["questions"][2].update(options=["4"]),
        ):
            broken = template_fixture()
            mutate(broken)
            with self.assertRaises(ProviderResponseError):
                normalize_template({"template": broken}, AnalysisContext())
        self.assertEqual(two_page_template()["page_count"], 2)
        one_page = template_fixture()
        with self.assertRaises(ProviderResponseError) as caught:
            normalize_template({"template": one_page}, AnalysisContext(), 2)
        self.assertIn("第 1 至 2 页", str(caught.exception))
        self.assertIsNone(template_alignment({"questions": [{"id": "1", "options": []}]}))

    def test_student_ids_are_canonical_or_empty(self) -> None:
        for raw, expected in (("2024001", "2024001"), ("２０２４ ００１", "2024001"), (2024001, "2024001"),
                              ("学号：A-01", "A-01"), ("张三", ""), (None, ""), (True, ""), ("1" * 33, "")):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_student_id(raw), expected)

    def test_multi_page_results_contain_only_their_page_questions(self) -> None:
        template = two_page_template()
        page_one = {"id": "a", "status": "valid", "reason": "", "student_id": 7, "page": 1, "questions": submission("a")["questions"][:2]}
        page_two = {"id": "b", "status": "valid", "reason": "", "student_id": "s7", "page": 2, "questions": submission("b")["questions"][2:]}
        wrong_page = {**page_two, "id": "c", "page": 1}
        out_of_range = {**page_two, "id": "d", "page": 3}
        missing_page = {**page_two, "id": "e", "page": None}
        review = {"id": "f", "status": "needs_review", "reason": "不清晰", "student_id": "s8", "page": 9, "questions": []}
        results = normalize_results({"results": [page_one, page_two, wrong_page, out_of_range, missing_page, review]},
                                    ["a", "b", "c", "d", "e", "f"], template)
        self.assertEqual([r["status"] for r in results], ["valid", "valid", "failed", "failed", "failed", "needs_review"])
        self.assertEqual((results[0]["student_id"], results[0]["page"]), ("7", 1))
        self.assertEqual((results[5]["student_id"], results[5]["page"]), ("s8", None))
        # One unreadable-only page is judged later, with the rest of the submission.
        page_two["questions"][0]["student_answer"] = ""
        self.assertEqual(normalize_results({"results": [page_two]}, ["b"], template)[0]["status"], "valid")

    def test_pages_group_into_submissions_and_report_gaps(self) -> None:
        template = two_page_template()

        def page(item_id, student_id, number, status="valid", verdict="correct"):
            questions = [q for q in submission(item_id, (verdict,) * 3)["questions"] if (q["question_id"] != "3") == (number == 1)]
            return {"id": item_id, "status": status, "reason": "" if status == "valid" else "不清晰",
                    "student_id": student_id, "page": number, "questions": questions if status == "valid" else []}

        items = [
            page("1", "s1", 2), page("2", "s1", 1),
            page("3", "s2", 1), page("4", "s2", 1), page("5", "s2", 2),
            page("6", "s3", 1),
            page("7", "", 2),
            page("8", "s4", 1, "needs_review"), page("9", "s4", 2),
            {"id": "10", "status": "failed", "reason": "超时", "student_id": "", "page": None, "questions": []},
            {"id": "11", "status": "pending", "reason": "", "student_id": "", "page": None, "questions": []},
            {**page("12", "s1", 1), "status": "excluded"},
            page("13", "s5", 1, verdict="unreadable"), page("14", "s5", 2, verdict="unreadable"),
        ]
        groups = {s["id"]: s for s in build_submissions(items, template, 2)}
        self.assertEqual(set(groups), {"sid:s1", "sid:s2", "sid:s3", "page:7", "sid:s4", "sid:s5"})
        self.assertEqual(groups["sid:s1"]["status"], "valid")
        self.assertEqual(groups["sid:s1"]["item_ids"], ["2", "1"])
        self.assertEqual([q["question_id"] for q in groups["sid:s1"]["questions"]], ["1", "2", "3"])
        self.assertEqual(groups["sid:s2"]["reason"], "第 1 页重复上传，请排除多余图片")
        self.assertEqual(groups["sid:s3"]["reason"], "缺少第 2 页")
        self.assertIn("未识别到页眉学号", groups["page:7"]["reason"])
        self.assertEqual(groups["sid:s4"]["reason"], "第 1 页：不清晰")
        self.assertIn("无法可靠判断", groups["sid:s5"]["reason"])
        aggregate = aggregate_results(template, list(groups.values()), None, items)
        summary = aggregate["batch_summary"]
        self.assertEqual((summary["valid_count"], summary["page_count"], summary["excluded_page_count"],
                          summary["unattributed_page_count"]), (1, 14, 1, 2))
        self.assertEqual([s["student_id"] for s in summary["unclassified_students"]], ["s2", "s3", "s4", "s5"])

    def test_one_page_submissions_keep_legacy_semantics_and_flag_repeated_ids(self) -> None:
        items = [
            {**submission("1"), "student_id": "s1"}, {**submission("2"), "student_id": "s1"},
            {**submission("3"), "student_id": ""}, {"id": "4", "status": "excluded", "student_id": "s1", "questions": []},
        ]
        groups = build_submissions(items, template_fixture(), 1)
        self.assertEqual([(s["id"], s["status"]) for s in groups],
                         [("sid:s1", "needs_review"), ("page:3", "valid"), ("page:4", "excluded")])
        self.assertIn("出现在 2 张图片中", groups[0]["reason"])

    def test_tier_thresholds_are_inclusive_for_a_and_exclusive_for_c(self) -> None:
        template = {"questions": [{"id": str(i), "stem": "题", "knowledge_point": "点"} for i in range(20)]}

        def student(student_id, correct, unreadable=0):
            verdicts = ["correct"] * correct + ["unreadable"] * unreadable
            verdicts += ["wrong"] * (20 - len(verdicts))
            return {"id": student_id, "student_id": student_id, "status": "valid", "questions": [
                {"question_id": str(i), "status": verdict, "error_reason": ""} for i, verdict in enumerate(verdicts)]}

        students = [student("a", 17), student("b", 16), student("c", 12), student("d", 11), student("e", 10, 8)]
        tiers = aggregate_results(template, students)["student_tier_list"]
        self.assertEqual({key: tier["student_ids"] for key, tier in tiers.items()}, {"A": ["a"], "B": ["b", "c", "e"], "C": ["d"]})
        custom = aggregate_results(template, students, {"A_min": 0.8, "C_below": 0.8})["student_tier_list"]
        self.assertEqual({key: tier["student_count"] for key, tier in custom.items()}, {"A": 3, "B": 0, "C": 2})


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
            template = await self.provider.build_homework_template([{"url": "data:image/png;base64,a"}], context)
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


    async def test_multi_page_template_sends_every_page_and_requires_coverage(self) -> None:
        self.responses.append({"template": two_page_template()})
        images = [{"url": "data:image/png;base64,a"}, {"url": "data:image/png;base64,b"}]
        template = await self.provider.build_homework_template(images, self.context, 2)
        self.assertEqual(template["page_count"], 2)
        content = self.requests[0]["messages"][0]["content"]
        self.assertEqual(sum(part["type"] == "image_url" for part in content), 2)
        self.assertIn("第 1 至 2 页", content[0]["text"])
        with self.assertRaises(ProviderResponseError):
            await self.provider.build_homework_template(images[:1], self.context, 2)

    async def test_multi_page_grading_asks_for_header_id_and_page(self) -> None:
        template = two_page_template()
        self.responses.append({"results": [{"id": "1", "status": "valid", "reason": "", "student_id": "２０２４",
                                            "page": 2, "questions": submission("1")["questions"][2:]}]})
        results = await self.provider.grade_homework_batch([{"id": "1", "url": "data:image/png;base64,a"}], template, self.context)
        self.assertEqual((results[0]["status"], results[0]["student_id"], results[0]["page"]), ("valid", "2024", 2))
        text = self.requests[0]["messages"][0]["content"][0]["text"]
        self.assertIn("学号", text)
        self.assertIn("每份作业共 2 页", text)

    async def test_each_tier_mirrors_original_types_and_never_sees_student_ids(self) -> None:
        template = normalize_template({"template": template_fixture()}, AnalysisContext())
        items = [{**submission("1"), "student_id": "PRIVATE-ID"}]
        aggregate = aggregate_results(template, build_submissions(items, template, 1), None, items)
        good = tier_questions(template)
        self.responses.extend([{"questions": good}, {"questions": good[:2]},
                               {"questions": [*good[:2], {**good[2], "options": ["甲", "乙", "丙", "丁"]}]},
                               {"questions": [{**good[0], "question_type": "解答题"}, *good[1:]]}])
        questions = await self.provider.generate_tier_questions("C", template, aggregate, self.context)
        self.assertEqual([q["question_type"] for q in questions], ["填空题", "填空题", "选择题"])
        for _ in range(3):
            with self.assertRaises(ProviderResponseError):
                await self.provider.generate_tier_questions("A", template, aggregate, self.context)
        prompt = self.requests[0]["messages"][0]["content"]
        self.assertIn("必须恰好 3 题", prompt)
        self.assertIn("基础薄弱", prompt)
        self.assertNotIn("PRIVATE-ID", prompt)
        self.responses.append({"teaching_suggestions": [" 先讲通分 ", "再练面积"]})
        suggestions = await self.provider.generate_teaching_suggestions(template, aggregate, self.context)
        self.assertEqual(suggestions, ["先讲通分", "再练面积"])
        self.assertNotIn("PRIVATE-ID", self.requests[-1]["messages"][0]["content"])
        report = assemble_aligned_report(template, aggregate, self.context, {key: good for key in "ABC"}, suggestions)
        self.assertEqual(report["student_tier_list"]["C"]["student_ids"], ["PRIVATE-ID"])
        self.assertEqual(report["question_alignment"], template_alignment(template))
        self.assertEqual(len(report["layered_homework"]["B"]["questions"]), 3)


if __name__ == "__main__":
    unittest.main()
