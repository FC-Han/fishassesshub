# -*- coding: utf-8 -*-
"""纠错角色的测试。

这个角色最容易出的错是「说了等于没说」：判据不痛不痒、或者把阻断项降级成提示。
所以这里不测措辞，只测**分级是否守得住**——什么时候必须说「不能用」。
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, field
from typing import Any

from agent import critic
from agent.contracts import DataReport, Outcome, Turn


def mk_turn(outcome: Outcome | None = None, data: DataReport | None = None,
            preprocess: dict | None = None) -> Turn:
    t = Turn(user_text="看看这片渔业")
    t.outcome = outcome
    t.data = data
    t.preprocess = preprocess
    return t


def mk_outcome(**kw: Any) -> Outcome:
    base = dict(ok=True, usable=True, model_id="demo", seconds=5.0,
                result_kind="stock_assessment", headline=[], failed_checks=[])
    base.update(kw)
    return Outcome(**base)


class TestResultChecks(unittest.TestCase):
    def test_failed_diagnostics_block_the_numbers(self) -> None:
        """诊断未过时必须判 block。这是本项目最忌讳的一种错：数在那儿、但不可引用。"""
        t = mk_turn(mk_outcome(usable=False,
                               failed_checks=[{"check": "index_r2", "passed": False}],
                               headline=[{"name": "B/Bmsy", "value": 1.99}]))
        c = critic.critique(t)
        self.assertEqual(c["verdict"], "not_usable")
        self.assertTrue(any(f["rule"] == "RS02" and f["severity"] == "block"
                            for f in c["findings"]))

    def test_no_headline_quality_checks_when_numbers_are_hidden(self) -> None:
        """诊断未过时不再评价「这些数好不好」——这些数根本没展示。

        RS04 说的是「4 个关键量都没有区间」，可用户一个关键量都看不到。
        实测截图里，三条这样的警告把「诊断未过」这个真原因挤出了屏幕。
        """
        t = mk_turn(mk_outcome(usable=False,
                               failed_checks=[{"check": "converged", "passed": False}],
                               headline=[{"name": "B/Bmsy", "value": 1.99},
                                         {"name": "F/Fmsy", "value": 0.4}]))
        rules = [f["rule"] for f in critic.critique(t)["findings"]]
        self.assertIn("RS02", rules, "诊断未过本身必须报")
        for r in ("RS04", "RS05", "RS06"):
            self.assertNotIn(r, rules, f"数字没展示时不该出现 {r}")

    def test_headline_checks_still_run_when_usable(self) -> None:
        """可引用的结果照旧要查区间——这条守卫不能顺手把正常检查也关掉。"""
        t = mk_turn(mk_outcome(usable=True,
                               headline=[{"name": "B/Bmsy", "value": 1.99}]))
        rules = [f["rule"] for f in critic.critique(t)["findings"]]
        self.assertIn("RS04", rules)

    def test_software_repro_cannot_answer_resource_status(self) -> None:
        """只跑示例的结果，永远不能说成「你的资源处于什么状态」。"""
        t = mk_turn(mk_outcome(result_kind="software_repro",
                               headline=[{"name": "B/Bmsy", "value": 1.2}]))
        c = critic.critique(t)
        self.assertIn("RS03", [f["rule"] for f in c["findings"]])
        self.assertEqual(c["verdict"], "not_usable")

    def test_toolbox_run_says_self_check_not_broken(self) -> None:
        """工具箱里的东西（mizer / flr）跑示例是它的正常状态。

        旧措辞「这是软件复现结果，不是对你数据的评估」读起来像「它本该评估却失败了」，
        实际是「它永远不评估」。两种都要 block，但必须让用户知道该期待什么。
        """
        t = mk_turn(mk_outcome(model_id="mizer", result_kind="software_repro",
                               headline=[{"name": "n_species", "value": 12}]))
        c = critic.critique(t)
        f = next(x for x in c["findings"] if x["rule"] == "RS03")
        self.assertEqual(f["severity"], "block")     # 引用性必须照旧挡住
        self.assertIn("工具箱", f["title"])
        self.assertTrue(f["evidence"]["in_toolbox"])

    def test_assessment_model_repro_keeps_old_wording(self) -> None:
        """评估模型只跑示例，是「这一轮没喂数据」，不是「它属于工具箱」。"""
        t = mk_turn(mk_outcome(model_id="spict", result_kind="software_repro",
                               headline=[{"name": "B/Bmsy", "value": 1.2}]))
        c = critic.critique(t)
        f = next(x for x in c["findings"] if x["rule"] == "RS03")
        self.assertNotIn("工具箱", f["title"])
        self.assertFalse(f["evidence"]["in_toolbox"])

    def test_run_failure_is_block(self) -> None:
        t = mk_turn(mk_outcome(ok=False, error="退出码 1"))
        c = critic.critique(t)
        self.assertEqual(c["verdict"], "not_usable")
        self.assertIn("RS01", [f["rule"] for f in c["findings"]])

    def test_missing_interval_is_a_warning_not_a_block(self) -> None:
        """没有区间要提醒，但不至于否决——点估计本身仍然是有信息的。"""
        t = mk_turn(mk_outcome(headline=[{"name": "B/Bmsy", "value": 1.1},
                                         {"name": "F/Fmsy", "value": 0.8}]))
        c = critic.critique(t)
        self.assertEqual(c["verdict"], "usable_with_caveats")
        f = next(x for x in c["findings"] if x["rule"] == "RS04")
        self.assertEqual(f["severity"], "warn")

    def test_with_interval_passes_cleanly(self) -> None:
        t = mk_turn(mk_outcome(headline=[
            {"name": "B/Bmsy", "value": 1.1, "lo": 0.9, "hi": 1.4},
            {"name": "F/Fmsy", "value": 0.8, "lo": 0.6, "hi": 1.0},
        ]))
        c = critic.critique(t)
        self.assertEqual(c["verdict"], "usable")

    def test_contradictory_status_and_pressure(self) -> None:
        """B/Bmsy 与 F/Fmsy 同时 >1 是「短期可能、长期可疑」的组合，必须点出来。"""
        t = mk_turn(mk_outcome(headline=[
            {"name": "B/Bmsy", "value": 1.4, "lo": 1.1, "hi": 1.7},
            {"name": "F/Fmsy", "value": 1.5, "lo": 1.2, "hi": 1.9},
        ]))
        c = critic.critique(t)
        self.assertIn("RS06", [f["rule"] for f in c["findings"]])

    def test_huge_interval_is_called_out(self) -> None:
        t = mk_turn(mk_outcome(headline=[
            {"name": "F/Fmsy", "value": 0.88, "lo": 0.24, "hi": 2.47},
        ]))
        c = critic.critique(t)
        self.assertIn("RS05", [f["rule"] for f in c["findings"]])

    def test_upper_bound_of_ratio_uses_value_not_lo(self) -> None:
        """区间 [0.9, 0.95] 的比值只有 1.06，不能因为 lo>0 就算成数量级。"""
        t = mk_turn(mk_outcome(headline=[{"name": "X", "value": 0.92, "lo": 0.9, "hi": 0.95}]))
        c = critic.critique(t)
        self.assertNotIn("RS05", [f["rule"] for f in c["findings"]])


class TestInputChecks(unittest.TestCase):
    def test_short_series_warns(self) -> None:
        t = mk_turn(mk_outcome(headline=[{"name": "B/Bmsy", "value": 1.0, "lo": 0.8, "hi": 1.2}]),
                    data=DataReport(ok=True, catch_years=[2015, 2016, 2017], catch_span=3))
        c = critic.critique(t)
        self.assertIn("IN01", [f["rule"] for f in c["findings"]])

    def test_gap_years_are_listed(self) -> None:
        t = mk_turn(mk_outcome(headline=[{"name": "B/Bmsy", "value": 1.0, "lo": 0.8, "hi": 1.2}]),
                    data=DataReport(ok=True, catch_years=[2010, 2011, 2013], catch_span=4))
        c = critic.critique(t)
        f = next(x for x in c["findings"] if x["rule"] == "IN02")
        self.assertEqual(f["evidence"]["gaps"], [2012])

    def test_no_overlap_between_index_and_catch(self) -> None:
        t = mk_turn(mk_outcome(headline=[{"name": "B/Bmsy", "value": 1.0, "lo": 0.8, "hi": 1.2}]),
                    data=DataReport(ok=True, catch_years=list(range(1990, 2001)),
                                    index_years=list(range(1950, 1960)),
                                    catch_span=11, index_span=10))
        c = critic.critique(t)
        self.assertIn("IN04", [f["rule"] for f in c["findings"]])


class TestVerdictAndScope(unittest.TestCase):
    def test_no_run_is_not_a_clean_bill(self) -> None:
        """没执行模型时不能说「核查未发现问题」——那是给空结论盖章。"""
        c = critic.critique(mk_turn(None))
        self.assertEqual(c["verdict"], "not_run")
        self.assertNotIn("未发现问题", c["summary"])

    def test_cross_model_disagreement_is_flagged(self) -> None:
        prev = mk_turn(mk_outcome(model_id="cmsy",
                                  headline=[{"name": "B/Bmsy", "value": 0.6, "lo": 0.4, "hi": 0.9}]))
        cur = mk_turn(mk_outcome(model_id="jabba",
                                 headline=[{"name": "B/Bmsy", "value": 1.4, "lo": 1.1, "hi": 1.7}]))
        c = critic.critique(cur, prev=prev)
        self.assertIn("RS08", [f["rule"] for f in c["findings"]])

    def test_findings_sorted_by_severity(self) -> None:
        t = mk_turn(mk_outcome(usable=False, result_kind="stock_repro",
                               headline=[{"name": "X", "value": 1.0}]),
                    data=DataReport(ok=True, catch_years=[2020], catch_span=1))
        c = critic.critique(t)
        sev = [x["severity"] for x in c["findings"]]
        self.assertEqual(sev, sorted(sev, key=lambda x: {"block": 0, "warn": 1, "info": 2}[x]))


if __name__ == "__main__":
    unittest.main()
