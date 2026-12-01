# -*- coding: utf-8 -*-
"""计划层：它是「打算怎么做」的唯一出处，所以状态语义必须钉死。

最要紧的一条：mark 找不到步骤时**不许新增**。事后多一步等于编了一段
没发生过的流程，而这正是「可追溯」最怕的东西。
"""

from __future__ import annotations

import unittest

from agent import planner
from agent.contracts import Ask


class PlannerTest(unittest.TestCase):
    def test_assess_plan_covers_data_to_report(self) -> None:
        plan = planner.build(Ask(kind="assess"), preprocess=True)
        ids = [s["id"] for s in plan]
        # critique 排在 execute 之后、report 之前：核查必须发生在「数已经出来」之后，
        # 而报表要带着核查结论一起出。
        self.assertEqual(ids, ["understand", "preprocess", "inspect", "choose",
                               "execute", "critique", "report"])
        self.assertTrue(all(s["status"] == planner.PENDING for s in plan))

    def test_scan_plan_has_scout_step_only_when_scanning(self) -> None:
        with_scan = planner.build(Ask(kind="scan"), scan=True)
        without = planner.build(Ask(kind="assess"), scan=False)
        self.assertIn("scout", [s["id"] for s in with_scan])
        self.assertNotIn("scout", [s["id"] for s in without])

    def test_dry_run_does_not_delete_execute_step(self) -> None:
        """只出计划也要保留执行步——删掉它，用户就看不出「本来会跑什么」。"""
        plan = planner.build(Ask(kind="assess"), dry_run=True)
        self.assertIn("execute", [s["id"] for s in plan])

    def test_detail_plan_does_not_rerun_model(self) -> None:
        ids = [s["id"] for s in planner.build(Ask(kind="detail"))]
        self.assertEqual(ids, ["understand", "recall", "answer"])

    def test_mark_unknown_step_never_appends(self) -> None:
        plan = planner.build(Ask(kind="catalog"))
        n = len(plan)
        planner.mark(plan, "execute", planner.DONE, "不该发生")
        self.assertEqual(len(plan), n)
        self.assertNotIn("execute", [s["id"] for s in plan])

    def test_finish_turns_pending_into_skipped_with_reason(self) -> None:
        plan = planner.build(Ask(kind="assess"))
        planner.mark(plan, "understand", planner.DONE)
        planner.finish(plan, "前面失败了")
        tail = [s for s in plan if s["id"] != "understand"]
        self.assertTrue(all(s["status"] == planner.SKIPPED for s in tail))
        self.assertTrue(all(s["note"] for s in tail))

    def test_summary_counts_each_status(self) -> None:
        plan = planner.build(Ask(kind="assess"))
        planner.mark(plan, "understand", planner.DONE)
        planner.mark(plan, "execute", planner.FAILED)
        planner.finish(plan)
        text = planner.summary(plan)
        self.assertIn("完成 1", text)
        self.assertIn("失败 1", text)
        self.assertIn("跳过", text)

    def test_plan_text_marks_each_step(self) -> None:
        plan = planner.build(Ask(kind="catalog"))
        planner.mark(plan, "answer", planner.DONE)
        text = planner.to_text(plan)
        self.assertIn("✓", text)
        self.assertIn("接待", text)


if __name__ == "__main__":
    unittest.main()
