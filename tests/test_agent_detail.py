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


class UnusableReasonTest(unittest.TestCase):
    """「跑通但判不可用」的那批模型，追问必须能说出差在哪一条。

    以前只读 diagnostics.items（CLI 路径的形状），脚本类模型把结论写在
    failed_checks / diagnostics.checks 里，于是追问会得到「这一轮没有诊断项」——
    而答复刚刚才说「诊断未通过」。前后矛盾比不答更糟。
    """

    @staticmethod
    def _out(**kw) -> Outcome:
        o = Outcome(ok=True, usable=False, model_id="lbspr")
        for k, v in kw.items():
            setattr(o, k, v)
        return o

    def test_checks_dict_shape_is_read(self) -> None:
        o = self._out(diagnostics={"checks": {
            "boundary": {"pass": False, "criterion": "0.01<SPR<0.999", "value": 0.0},
            "converged": {"pass": True}}})
        got = detail.answer("diagnostics", _turn(outcome=o))
        self.assertEqual(len(got["rows"]), 2)
        self.assertIn("boundary", got["text"])

    def test_checks_list_shape_is_read(self) -> None:
        """rpath 把 checks 写成 list，只按 dict 处理会直接翻车。"""
        o = self._out(diagnostics={"checks": [
            {"name": "mass_balance", "pass": False, "criterion": "|EE|<1"}]})
        got = detail.answer("diagnostics", _turn(outcome=o))
        self.assertEqual(len(got["rows"]), 1)
        self.assertIn("mass_balance", got["text"])

    def test_failed_checks_only_is_still_answerable(self) -> None:
        o = self._out(failed_checks=[{"check": "spike"},
                                     {"check": "boundary", "value": 0.0, "criterion": "<0.999"}])
        got = detail.answer("why_unusable", _turn(outcome=o))
        self.assertIn("spike", got["text"])
        self.assertIn("实测 0", got["text"])

    def test_reason_is_shown_when_value_looks_fine(self) -> None:
        """boundary 的 value 是最大 SPR，fail 的原因却可能是 FM 顶到上界。

        只给 value 不给 reason，用户会拿着 0.61 去对「SPR 该在 0.01~0.999」
        这条判据，然后困惑：明明在区间里，为什么说没过。
        """
        o = self._out(failed_checks=[{
            "check": "boundary", "value": 0.6114,
            "criterion": "0.01 < SPR < 0.999 and 1e-6 < FM < maxFM*0.999",
            "reason": "FM at maxFM bound"}])
        got = detail.answer("why_unusable", _turn(outcome=o))
        self.assertIn("0.6114", got["text"])
        self.assertIn("FM at maxFM bound", got["text"])

    def test_no_detail_does_not_invent_a_reason(self) -> None:
        """没有逐条诊断就说「不知道」，不编一个听起来合理的理由。"""
        got = detail.answer("why_unusable", _turn(outcome=self._out()))
        self.assertIn("不知道为什么", got["text"])

    def test_usable_outcome_says_it_passed(self) -> None:
        o = Outcome(ok=True, usable=True, model_id="cmsy")
        o.diagnostics = {"items": {"converged": {"pass": True}}}
        got = detail.answer("why_unusable", _turn(outcome=o))
        self.assertIn("可以引用", got["text"])

    def test_not_run_at_all_is_a_different_answer(self) -> None:
        o = Outcome(ok=False, model_id="x", error="缺渔获")
        got = detail.answer("why_unusable", _turn(outcome=o))
        self.assertIn("没跑起来", got["text"])

    def test_specific_phrasings_route_here(self) -> None:
        for text in ("为什么不能用", "哪一项没过", "诊断为什么没过", "差在哪"):
            self.assertEqual(detail.classify(text), "why_unusable", text)


class NextStepTest(unittest.TestCase):
    """「补什么能过」的建议：只在实际出现对应信号时给，且不能贴错对象。

    这组测试守着两条实际踩过的坑：
      · rceattle 的诊断文字里本来就带一句「改用组成 + 2 参数 logistic 后
        消失并收敛」，用它当收敛关键词，会把收敛建议贴到一个跟收敛无关的模型上；
      · 失败项为空时不能凭模型名给建议（那等于编）。
    """

    def test_aspic_gets_contrast_and_bound(self) -> None:
        got = detail._next_steps([{"check": "parameters_at_bound"},
                                  {"check": "converged"},
                                  {"check": "contrast"}])
        self.assertGreaterEqual(len(got), 2)
        self.assertIn("contrast index", got[0])
        self.assertIn("贴界", got[1])

    def test_singular_convergence_gets_optimizer_tip(self) -> None:
        # 措辞跟着判定改过一次。原来这条说「优化器没走到顶点，把选择性收成
        # 2 参数 logistic」——实测那份模拟数据上它走满 364 步、目标函数降了
        # 99.2%，码 1 只是末期 Hessian 秩亏。按旧话术去「修」会把一个拟合得
        # 很好的结果改坏，所以这条提示现在要求先看降幅，再看是不是真的定不住。
        got = detail._next_steps([{
            "check": "优化器未正常收敛（convergence=1）：singular convergence (7)"}])
        self.assertEqual(len(got), 1)
        self.assertIn("降幅", got[0])
        self.assertIn("Hessian", got[0])

    def test_advice_text_mentioning_convergence_does_not_trigger(self) -> None:
        # rceattle 的真实失败文本：既有 at a configured bound，也有一句
        # 「…改用组成 + 2 参数 logistic 后消失并收敛」。后者是药方不是病因。
        got = detail._next_steps([
            {"check": "有参数贴在上界/下界（36 parameter(s) at a configured bound: log_F）"},
            {"check": "数字-at-age 触到 0.001 地板：补年龄组成（comp.csv）通常能让它消失 —— "
                      "实测改用组成 + 2 参数 logistic 选择性后消失并收敛。"},
        ])
        self.assertTrue(any("截断在 0.001" in g for g in got))
        self.assertTrue(any("贴界" in g for g in got))
        for g in got:
            self.assertNotIn("优化器没走到顶点", g)

    def test_no_fails_gives_no_advice(self) -> None:
        self.assertEqual(detail._next_steps([]), [])

    def test_advice_is_capped(self) -> None:
        got = detail._next_steps([
            {"check": "contrast"}, {"check": "数字-at-age 地板"},
            {"check": "parameters_at_bound"}, {"check": "singular convergence"},
        ], limit=2)
        self.assertEqual(len(got), 2)


if __name__ == "__main__":
    unittest.main()
