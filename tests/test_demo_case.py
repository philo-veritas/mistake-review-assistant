from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import case_store


class DemoCaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(case_store, "DB_PATH", Path(directory.name) / "test.db")
        database.start()
        self.addCleanup(database.stop)

    async def test_repeated_calls_return_the_same_demo(self) -> None:
        first = await case_store.create_demo_case()
        second = await case_store.create_demo_case()

        self.assertEqual(second["id"], first["id"])
        self.assertEqual(second["source_mode"], "demo")
        self.assertEqual(len(await case_store.list_cases()), 1)

    async def test_concurrent_calls_create_only_one_demo(self) -> None:
        cases = await asyncio.gather(*(case_store.create_demo_case() for _ in range(12)))

        self.assertEqual(len({case["id"] for case in cases}), 1)
        self.assertTrue(all(case["source_mode"] == "demo" for case in cases))
        self.assertEqual(len(await case_store.list_cases()), 1)

    async def test_reuses_newest_legacy_demo_with_insertion_order_breaking_ties(self) -> None:
        for case_id, created_at in (
            ("demo-earlier", "2026-09-10T08:00:00+00:00"),
            ("demo-newer", "2026-09-11T08:00:00+00:00"),
            ("demo-newest-tie", "2026-09-11T08:00:00+00:00"),
        ):
            with patch.object(case_store, "_now", return_value=created_at):
                await asyncio.to_thread(case_store._save_sync, case_id, case_store._demo_report())

        selected = await case_store.create_demo_case()

        self.assertEqual(selected["id"], "demo-newest-tie")
        self.assertEqual(
            {case["id"] for case in await case_store.list_cases()},
            {"demo-earlier", "demo-newer", "demo-newest-tie"},
        )

    async def test_reopening_preserves_saved_edits_approval_image_and_metadata(self) -> None:
        with patch.object(case_store, "_now", return_value="2026-09-10T08:00:00+00:00"):
            created = await case_store.create_demo_case()
        illustrated = await case_store.attach_question_illustration(
            created["id"], "A", 0, "https://example.com/illustration.png"
        )
        report = illustrated["report"]
        question = report["layered_homework"]["A"]["questions"][0]
        question["question_content"] = "教师修改后的题目"
        question["teacher_edited"] = True
        for layer in report["layered_homework"].values():
            for item in layer["questions"]:
                item["approved"] = True
        saved = await case_store.update_case(created["id"], report, "exported")

        reopened = await case_store.create_demo_case()

        self.assertEqual(saved["status"], "exported")
        self.assertEqual(reopened, saved)
        self.assertEqual(reopened["created_at"], "2026-09-10T08:00:00+00:00")
        self.assertEqual(reopened["source_mode"], "demo")
        self.assertEqual(len(await case_store.list_cases()), 1)

    async def test_live_and_fallback_cases_are_not_reused_as_demo(self) -> None:
        live = await case_store.create_case(case_store._demo_report(), {}, source_mode="live")
        fallback = await case_store.create_case(case_store._demo_report(), {}, source_mode="demo_fallback")

        demo = await case_store.create_demo_case()
        reopened = await case_store.create_demo_case()

        self.assertEqual(demo["source_mode"], "demo")
        self.assertNotIn(demo["id"], {live["id"], fallback["id"]})
        self.assertEqual(reopened["id"], demo["id"])
        self.assertEqual(len(await case_store.list_cases()), 3)


if __name__ == "__main__":
    unittest.main()
