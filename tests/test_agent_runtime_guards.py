# -*- coding: utf-8 -*-
"""运行时守卫：诊断不过怎么办、同一份结果审几次、兜底答复说不说数。

这些不是「提示词该写得更清楚」的问题，而是**必须由代码保证**的行为：
规划器每次都会按「形态最贴」重选同一个模型，靠提示词拦不住；汇报智能体
调用失败时，兜底答复要不要给数，也不该取决于它这次有没有成功。
"""

from __future__ import annotations

import unittest
from unittest import mock

from agent.agents.base import State
from agent.agents.runtime import AgentRuntime, _headline_sentence, _with_swap_note


def _ran(model: str, *, usable: bool, ok: bool = True, failed: list | None = None) -> dict:
    return {"ok": ok, "usable": usable, "model_id": model, "trace_id": f"t-{model}",
            "failed_checks": failed or [{"check": "convergence"}, {"check": "sd_finite"}]}


def _sel(model: str, alts: list[str]) -> dict:
    return {"model_id": model, "why": "", "evidence": [],
            "alternatives": [{"model_id": a, "why": ""} for a in alts],
            "candidates": [model] + alts}


class RetryGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rt = AgentRuntime()

    def test_usable_result_is_not_retried(self) -> None:
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=True))
        self.assertFalse(self.rt._maybe_retry(st))
        self.assertEqual(st.alt_tries, 0)

    def test_crashed_run_is_not_retried(self) -> None:
        """跑崩了换模型没用——那是缺参数或入口问题，不是模型选错。"""
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False, ok=False))
        self.assertFalse(self.rt._maybe_retry(st))

    def test_failed_diagnostics_switches_model_once(self) -> None:
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False))
        self.assertTrue(self.rt._maybe_retry(st))
        # 换模型时旧结论必须清空，否则下一轮参数/审核会读到上一份结果
        self.assertIsNone(st.outcome)
        self.assertIsNone(st.critique)
        self.assertEqual(st.selection["model_id"], "")
        self.assertIn("spict", st.tried_models)
        self.assertIn("spict", st.selection["_retry_from"])

    def test_retries_at_most_once(self) -> None:
        """降两次就成了「试到某个能出数为止」，那是 p-hacking。"""
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False))
        self.assertTrue(self.rt._maybe_retry(st))
        st.selection = _sel("jabba", ["cmsy"])
        st.outcome = _ran("jabba", usable=False)
        self.assertFalse(self.rt._maybe_retry(st))

    def test_no_alternative_is_reported_not_silent(self) -> None:
        st = State(user_text="x", selection=_sel("spict", []),
                   outcome=_ran("spict", usable=False))
        self.assertFalse(self.rt._maybe_retry(st))
        self.assertTrue(any(h.get("action") == "no_alternative" for h in st.history))

    def test_already_tried_alternative_is_skipped(self) -> None:
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False), tried_models=["jabba"])
        self.assertFalse(self.rt._maybe_retry(st))


class CritiqueIdempotentTest(unittest.TestCase):
    def test_same_result_is_not_reviewed_twice(self) -> None:
        """同一份执行结果只审一次。

        实测：规划器看到 usable=False 会以为「还没审」，连派 4 次 critic，
        四次模型调用写下的结论一字不差，最后靠 loop_guard 收场。
        """
        rt = AgentRuntime()
        st = State(user_text="x", selection=_sel("spict", []),
                   outcome=_ran("spict", usable=False),
                   critique={"verdict": "not_usable"}, critiqued="t-spict")
        with mock.patch.object(rt.critic, "think") as think:
            rt._critique(st, "")
        think.assert_not_called()
        self.assertTrue(any(h.get("action") == "skip" for h in st.history))


class HeadlineSentenceTest(unittest.TestCase):
    def test_reports_value_with_interval(self) -> None:
        s = _headline_sentence({"headline": [
            {"name": "B/Bmsy", "value": 1.68643675, "lo": 1.2233, "hi": 2.09748}]})
        self.assertIn("B/Bmsy=1.69", s)
        self.assertIn("1.22–2.1", s)

    def test_empty_when_nothing_to_say(self) -> None:
        self.assertEqual(_headline_sentence({}), "")
        self.assertEqual(_headline_sentence({"headline": [{"name": "x", "value": None}]}), "")


class SwapNoteTest(unittest.TestCase):
    def test_question_is_prefixed_with_why_model_changed(self) -> None:
        st = State(user_text="x", alt_tries=1)
        st.note("选型", "retry_alternative", "", {"from": "spict", "to": ["jabba"],
                                                 "failed": ["convergence", "sd_finite"]})
        out = _with_swap_note(st, "jabba 需要 r 先验")
        self.assertTrue(out.startswith("先说一句：spict 先跑过"))
        self.assertIn("没正常收敛", out)      # 不能直接甩 convergence 给用户
        self.assertIn("已换成 jabba", out)
        self.assertTrue(out.endswith("jabba 需要 r 先验"))

    def test_no_swap_leaves_question_alone(self) -> None:
        st = State(user_text="x")
        self.assertEqual(_with_swap_note(st, "原始问题"), "原始问题")


if __name__ == "__main__":
    unittest.main()
