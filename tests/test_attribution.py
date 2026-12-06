# -*- coding: utf-8 -*-
"""归因四层的判据。

为什么这些要测
--------------
这一层的作用是把「模型跑不出正确结果」拆成「我们比错了 / 我们漏了数据 /
模型有偏 / 数据不够」。它一旦失效，最坏的结果不是报错，而是**给出一个替人
开脱的结论**：把所有偏差都说成「数据不够」，于是没人去修那张漏了行的映射表；
或者反过来，把口径不一致说成「模型估偏」，于是有人去改一个本来正确的模型。

所以每条判据的边界都要钉死，尤其「没测」与「测了通过」必须分开：
· 没有真值 → definition 是 unknown，不是 ok；
· 没跑 selftest → selftest 是 unknown，不是 ok；
· 跑失败 → 还是 unknown，不是 ok。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent import attribution as A


def _report(**kw):
    """一份最小报告。默认是「跑通了、数据进去了」的形态。"""
    base = {
        "data": {"n_year": 40, "n_index": 40, "n_comp_rows": 480},
        "fit": {"dep_series": [0.8, 0.5, 0.231619], "n_catch_rows": 50},
        "assumptions": [{"key": "M", "source": "user"},
                        {"key": "unit", "source": "default"}],
        "sensitivity": [],
    }
    for k, v in kw.items():
        base[k] = v
    return base


def _truth(dep=0.1269, ssb=200417754.4, b0=1579164914.2, **kw):
    d = {"dep": dep, "ssb": ssb, "B0": b0}
    d.update(kw)
    return d


class DefinitionLayerTest(unittest.TestCase):
    def test_self_consistent_truth_is_ok(self):
        """真值 dep = SSB/B0 成立时，两侧是同一个量，可以直接比。"""
        L = A.definition_layer(_truth(), 0.2316)
        self.assertEqual(L.state, "ok")
        self.assertEqual(L.blame, "none")

    def test_truth_using_ssb_max_as_denominator_is_flagged(self):
        """分母取 max(SSB) 而不是 B0 时，真值自己就不自洽。

        实测来源：一份去掉 plus group 的模拟数据，`ssb_max` 1.152e9、`B0` 1.579e9，
        它报的耗竭率 0.1649 只有除以 `ssb_max` 才对得上（除以 B0 是 0.1203）。
        同一份数据在两个口径下差 37%，恰好能把「差 1.3 倍」读成「差 1.8 倍」。
        """
        bad = {"dep": 0.1649, "ssb": 190024603.5, "B0": 1579164914.2}
        L = A.definition_layer(bad, 0.216)
        self.assertEqual(L.state, "bad")
        self.assertEqual(L.blame, "ours")
        self.assertIn("分母", L.evidence)
        self.assertLess(L.detail["implied"], 0.13)      # 0.1203

    def test_no_truth_is_unknown_not_ok(self):
        """没真值不等于口径没问题——只是这条判据用不上。"""
        L = A.definition_layer(None, 0.23)
        self.assertEqual(L.state, "unknown")
        self.assertIn("不适用", L.evidence)

    def test_missing_denominator_is_unknown(self):
        L = A.definition_layer({"dep": 0.12, "ssb": 2.0e8}, 0.23)
        self.assertEqual(L.state, "unknown")
        self.assertIn("分母", L.evidence)


class WiringLayerTest(unittest.TestCase):
    def test_index_given_but_not_read_is_bad(self):
        """给了指数点、报告里 n_index=0：数据没进去，后面所有讨论都没意义。"""
        r = _report(data={"n_year": 40, "n_index": 0, "n_comp_rows": 480})
        L = A.wiring_layer(r, {"n_index": 40})
        self.assertEqual(L.state, "bad")
        self.assertEqual(L.blame, "ours")
        self.assertIn("n_index=0", L.evidence)

    def test_param_given_but_source_default_is_bad(self):
        """用户给了值、假设表里还写着 default ——「能填但不生效」的直接证据。"""
        r = _report(assumptions=[{"key": "srv_sel_a50", "source": "default"}])
        L = A.wiring_layer(r, {"params": ["srv_sel_a50"]})
        self.assertEqual(L.state, "bad")
        self.assertIn("srv_sel_a50", L.evidence)

    def test_all_in_is_ok(self):
        L = A.wiring_layer(_report(), {"n_index": 40, "params": ["M"]})
        self.assertEqual(L.state, "ok")
        self.assertEqual(L.blame, "none")


class SelftestLayerTest(unittest.TestCase):
    def test_small_bias_is_ok(self):
        r = _report(selftest={"nsim": 8, "n_ok": 8, "om_dep": 0.2316,
                              "sim_dep": [0.193, 0.159, 0.236, 0.215],
                              "bias": -0.097, "spread": 0.517})
        L = A.selftest_layer(r)
        self.assertEqual(L.state, "ok")
        self.assertEqual(L.blame, "none")

    def test_large_bias_is_model_blame(self):
        r = _report(selftest={"nsim": 8, "n_ok": 8, "om_dep": 0.30,
                              "sim_dep": [0.1, 0.12], "bias": -0.45,
                              "spread": 0.2})
        L = A.selftest_layer(r)
        self.assertEqual(L.state, "bad")
        self.assertEqual(L.blame, "model")
        self.assertIn("估计器", L.evidence)

    def test_missing_selftest_is_unknown(self):
        """没跑自洽闭环时，「模型有偏」既不能证实也不能排除。"""
        L = A.selftest_layer(_report())
        self.assertEqual(L.state, "unknown")
        self.assertIn("没有提供", L.evidence)

    def test_error_is_unknown(self):
        L = A.selftest_layer(_report(selftest={"nsim": 8, "error": "boom"}))
        self.assertEqual(L.state, "unknown")


class ResolutionLayerTest(unittest.TestCase):
    def test_wide_span_is_data_blame(self):
        r = _report(sensitivity=[
            {"key": "init", "zh": "初始状态", "max_rel_change": 0.537},
            {"key": "srv_sel", "zh": "调查选择性", "max_rel_change": 0.131},
        ])
        L = A.resolution_layer(r, gap=0.82)
        self.assertEqual(L.state, "suspect")
        self.assertEqual(L.blame, "data")
        self.assertAlmostEqual(L.detail["spread"], 0.537, places=4)

    def test_gap_within_resolution(self):
        r = _report(sensitivity=[{"key": "s", "zh": "x", "max_rel_change": 0.6}])
        L = A.resolution_layer(r, gap=0.2)
        self.assertIn("分辨率之内", L.evidence)

    def test_gap_far_beyond_resolution_is_called_out(self):
        """差距是分辨率的 1.6 倍时，不能只说「数据不够」——还要说有一段没解释。"""
        r = _report(sensitivity=[{"key": "s", "zh": "x", "max_rel_change": 0.5}])
        L = A.resolution_layer(r, gap=0.82)
        self.assertIn("超出分辨率", L.evidence)
        self.assertAlmostEqual(L.detail["gap_over_spread"], 1.64, places=2)

    def test_no_evidence_is_unknown(self):
        self.assertEqual(A.resolution_layer(_report()).state, "unknown")


class AssessTest(unittest.TestCase):
    def test_ours_first(self):
        """口径坏了就别谈模型：顺序原则要落成代码，否则归因会被后面的层带跑。"""
        bad = {"dep": 0.1649, "ssb": 190024603.5, "B0": 1579164914.2}
        a = A.assess(_report(), truth=bad)
        self.assertEqual(a.blame, "ours")
        self.assertIn("统一口径", a.verdict)

    def test_model_blame_when_selftest_biased(self):
        r = _report(selftest={"nsim": 5, "n_ok": 5, "om_dep": 0.3,
                              "sim_dep": [0.1, 0.12], "bias": -0.5, "spread": 0.18})
        a = A.assess(r, truth=_truth())
        self.assertEqual(a.blame, "model")

    def test_data_blame_with_unexplained_tail(self):
        """全过、但差距 82% 而分辨率 54%：主因数据，但要写出未解释的残差。"""
        r = _report(
            selftest={"nsim": 6, "n_ok": 6, "om_dep": 0.2316,
                      "sim_dep": [0.159, 0.267], "bias": -0.097, "spread": 0.517},
            sensitivity=[{"key": "init", "zh": "初始状态", "max_rel_change": 0.537}])
        a = A.assess(r, truth=_truth(), files={"n_index": 40, "params": ["M"]})
        self.assertEqual(a.blame, "data")
        self.assertIn("不是模型算错", a.verdict)
        self.assertIn("结构没对上", a.verdict)
        self.assertAlmostEqual(a.gap, (0.231619 - 0.1269) / 0.1269, places=4)

    def test_gap_but_no_layer_blames(self):
        """四层都干净、差距却超线：必须承认「未解释」，不许硬塞进某一层。"""
        r = _report(
            selftest={"nsim": 4, "n_ok": 4, "om_dep": 0.2,
                      "sim_dep": [0.19, 0.21], "bias": 0.0, "spread": 0.05},
            sensitivity=[{"key": "s", "zh": "x", "max_rel_change": 0.05}])
        a = A.assess(r, truth=_truth(), files={"n_index": 40, "params": ["M"]})
        self.assertEqual(a.blame, "mixed")
        self.assertIn("未解释", a.verdict)

    def test_clean_run_says_nothing_wrong(self):
        r = _report(
            fit={"dep_series": [0.5, 0.2, 0.1265], "n_catch_rows": 50},
            selftest={"nsim": 4, "n_ok": 4, "om_dep": 0.127,
                      "sim_dep": [0.126, 0.128], "bias": 0.0, "spread": 0.02},
            sensitivity=[{"key": "s", "zh": "x", "max_rel_change": 0.02}])
        a = A.assess(r, truth=_truth(), files={"n_index": 40, "params": ["M"]})
        self.assertEqual(a.blame, "none")


class RealReportTest(unittest.TestCase):
    """用真实跑出来的报告过一遍：它必须复现我们手工查到的结论。"""

    PATH = Path("out/_attr/selftest/rceattle_report.json")

    def test_real_rceattle_report(self):
        if not self.PATH.exists():
            self.skipTest("没有落盘的实测报告")
        raw = json.loads(self.PATH.read_text(encoding="utf-8"))
        a = A.assess(raw, truth=_truth(),
                     files={"n_index": 40, "params": ["M", "srv_sel_a50"]})
        self.assertEqual(a.layers[0].state, "ok")       # 口径一致
        self.assertEqual(a.layers[1].state, "ok")       # 数据都进去了
        self.assertEqual(a.layers[2].state, "ok")       # 自洽：bias -9.7%
        self.assertEqual(a.layers[3].state, "suspect")  # 分辨率 ±52%
        self.assertEqual(a.blame, "data")
        self.assertIn("结构没对上", a.verdict)


if __name__ == "__main__":
    unittest.main()
