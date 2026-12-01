# -*- coding: utf-8 -*-
"""细节追问：它必须只从「上一轮真实记录」里取数。

这里最要紧的三条：
  1. 没有运行过就直说没有，不能编一段「一般来说诊断项包括…」；
  2. 诊断没过时不摆关键量（摆了就会被引用）；
  3. 分类要保守——「跑一下 spict」不能被当成「问参数」拦下来。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent import detail
from agent.contracts import Choice, DataReport, Outcome, Turn


def _turn(**kw) -> Turn:
    t = Turn(user_text="看看状态")
    t.outcome = kw.pop("outcome", None)
    t.choice = kw.pop("choice", None)
    t.data = kw.pop("data", None)
    return t


class ClassifyTest(unittest.TestCase):
    def test_each_topic_is_recognised(self) -> None:
        cases = {
            "诊断是什么": "diagnostics",
            "这些参数怎么估的": "params",
            "中间结果在哪": "series",
            "生成了哪些文件": "files",
            "为什么选它": "why",
            "这个结论靠谱吗": "limits",
            "怎么读这些数": "reading",
            "跑了多久": "timing",
        }
        for text, topic in cases.items():
            self.assertEqual(detail.classify(text), topic, text)

    def test_new_task_is_not_a_followup(self) -> None:
        """见到动作词就不当追问：宁可去跑模型，也不要拦下来答一段解释。"""
        for text in ("跑一下 spict", "用这份数据看看状态", "换成 cmsy 再跑",
                     "帮我评估一下这份渔获", "整理这份数据"):
            self.assertIsNone(detail.classify(text), text)

    def test_empty_is_not_a_followup(self) -> None:
        self.assertIsNone(detail.classify(""))


class AnswerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "key_quantities.json").write_text("{}", encoding="utf-8")
        (self.tmp / "trajectory.csv").write_text("year,b\n2010,1\n", encoding="utf-8")

    def _mk_outcome(self, **kw) -> Outcome:
        base = dict(ok=True, usable=True, model_id="cmsy", seconds=17.0,
                    run_dir=str(self.tmp),
                    headline=[{"name": "B/Bmsy", "value": 0.79, "lo": 0.4, "hi": 1.1}],
                    diagnostics={"items": {"converged": {"pass": True, "criterion": "内部收敛"}}},
                    raw={"parameters": {"r": {"value": 0.5}}})
        base.update(kw)
        return Outcome(**base)

    def test_no_turn_says_so_instead_of_generic_answer(self) -> None:
        got = detail.answer("diagnostics", None)
        self.assertIn("还没有跑过", got["text"])
        self.assertNotIn("B/Bmsy", got["text"])

    def test_diagnostics_counts_passes(self) -> None:
        out = self._mk_outcome(diagnostics={"items": {
            "converged": {"pass": True, "criterion": "内部收敛"},
            "contrast": {"pass": False, "criterion": "对比度 > 0.2"},
        }})
        got = detail.answer("diagnostics", _turn(outcome=out))
        self.assertIn("1/2 项通过", got["text"])
        self.assertEqual(len(got["rows"]), 2)

    def test_unusable_run_does_not_show_numbers(self) -> None:
        """诊断没过时，任何「关键量」都不许出现在回答里。"""
        out = self._mk_outcome(usable=False)
        got = detail.answer("reading", _turn(outcome=out))
        self.assertNotIn("0.79", got["text"])
        self.assertIn("不列关键量", got["text"])

    def test_missing_parameters_is_stated_not_invented(self) -> None:
        out = self._mk_outcome(raw={})
        got = detail.answer("params", _turn(outcome=out))
        self.assertIn("没有参数估计表", got["text"])
        self.assertEqual(got["rows"], [])

    def test_files_lists_run_dir(self) -> None:
        got = detail.answer("files", _turn(outcome=self._mk_outcome()))
        names = [r["path"] for r in got["rows"]]
        self.assertIn("trajectory.csv", names)
        self.assertIn(str(self.tmp), got["text"])

    def test_series_falls_back_to_files_when_json_has_none(self) -> None:
        got = detail.answer("series", _turn(outcome=self._mk_outcome()))
        self.assertIn("trajectory.csv", got["text"])

    def test_failed_run_reports_raw_error(self) -> None:
        out = self._mk_outcome(ok=False, usable=False, error="退出码 5: R 里没有 lbb 包")
        got = detail.answer("error", _turn(outcome=out))
        self.assertIn("退出码 5", got["text"])

    def test_why_uses_recorded_choice(self) -> None:
        ch = Choice(model_id="cmsy", why="只有 cmsy 满足条件", ok=True,
                    rejected=[{"model_id": "spict", "reason": "缺 10 年指数"}])
        got = detail.answer("why", _turn(outcome=self._mk_outcome(), choice=ch))
        self.assertIn("只有 cmsy", got["text"])
        self.assertIn("spict", got["text"])

    def test_limits_flattens_nested_structure(self) -> None:
        """limitations 是嵌套字典，直接 str() 打印等于把限制藏起来。"""
        out = self._mk_outcome(raw={"limitations": {
            "interval_semantics": {"label": "p025-p975 是可行解分位数，不是置信区间"},
            "run_scope": [{"limitation_id": "L01", "statement": "状态比值由生物量窗口决定"}],
        }})
        got = detail.answer("limits", _turn(outcome=out))
        self.assertIn("可行解分位数", got["text"])
        self.assertIn("生物量窗口", got["text"])
        self.assertNotIn("{'", got["text"])

    def test_data_topic_uses_report(self) -> None:
        d = DataReport(ok=True, items={"catch_series": 30}, summary="渔获 30 年（1986–2015），无指数")
        got = detail.answer("data", _turn(data=d))
        self.assertIn("30 年", got["text"])
        self.assertEqual(got["rows"][0]["name"], "catch_series")


if __name__ == "__main__":
    unittest.main()
