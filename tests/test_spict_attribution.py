#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""覆盖率归因分解的测试。

针对的是 scripts/analyze_spict_attribution.py 里的三个诊断量，不是 SPiCT 本身。
理由：这份分析要用来改 validation.yaml 的结论，如果分解逻辑错了，改出来的结论
就是错的。第一版真错过一次——把自然尺度上的不对称区间当成对称区间，用 (ul-ll)/2
当半宽，于是在覆盖率 0.857 的参数上报出 k*=1.00（"宽度本来就对"）。所以这里把
那条边界条件钉死：

- k=1 时的重算覆盖率必须与逐条 ci 完全一致（不对称区间的最强约束）；
- 全部覆盖时 k* 必须为 1.00；
- 区间整体缩一半时 k* 必须为 2.00；
- 纯系统偏差时，归中覆盖率必须回到 1、且 k* 不被偏差误导成 2；
- 双侧精确二项检验与 Wilson 的基本性质。

运行：python -m unittest tests.test_spict_attribution -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import analyze_spict_attribution as A  # noqa: E402


def make_row(rep: int, est: float, ll: float, ul: float, truth: float,
             param: str = "logFmsy", arm: str = "A", nobs: int = 15) -> dict:
    return {
        "arm": arm, "rep": rep, "nobs": nobs, "param": param,
        "ci": float(ll < truth < ul), "ciw": ul - ll,
        "err": (est - truth) / truth,
        "ll": ll, "est": est, "ul": ul, "truth": truth, "conv": "0",
    }


class TestAsymmetricCoverage(unittest.TestCase):
    def test_k1_reproduces_coverage_exactly(self) -> None:
        """不对称区间：k=1 的重算覆盖率必须等于逐条 ci 的比例。"""
        rows = [
            make_row(1, est=1.20, ll=0.90, ul=1.60, truth=1.00),   # 覆盖
            make_row(2, est=1.20, ll=1.10, ul=1.90, truth=1.00),   # 真值在下界外
            make_row(3, est=0.80, ll=0.50, ul=1.05, truth=1.00),   # 覆盖
            make_row(4, est=0.75, ll=0.30, ul=0.78, truth=1.00),   # 真值在上界外
        ]
        expect = sum(r["ci"] for r in rows) / len(rows)
        self.assertAlmostEqual(A.coverage_scaled(rows, 1.0), expect, places=12)
        self.assertAlmostEqual(expect, 0.5, places=12)

    def test_asymmetry_would_break_symmetric_halfwidth(self) -> None:
        """若误用 (ul-ll)/2 当半宽，这条会被判成覆盖；正确判据判为未覆盖。"""
        r = make_row(1, est=1.20, ll=0.90, ul=1.30, truth=1.35)
        # d=-0.15，上侧伸距 du=0.10 -> 未覆盖（真值在上界外）
        self.assertEqual(r["ci"], 0.0)
        self.assertAlmostEqual(A.coverage_scaled([r], 1.0), 0.0, places=12)
        # 对称半宽 (1.30-0.90)/2=0.20 > |d|=0.15 -> 会误判成「覆盖」，这就是第一版的错
        self.assertAlmostEqual((r["ul"] - r["ll"]) / 2, 0.20, places=12)

    def test_k_star_is_one_when_all_covered(self) -> None:
        rows = [make_row(i, est=1.0, ll=0.5, ul=1.5, truth=1.0) for i in range(1, 21)]
        self.assertEqual(A.k_star(rows), 1.0)

    def test_k_star_scales_with_shortfall(self) -> None:
        """缺口 2.25 倍宽度 -> k* 约 2.25；伸距再减半 -> k* 约 4.5。

        严格不等号会让 k* 比理论值多一个步长（0.01），所以用区间断言。
        """
        rows = [make_row(i, est=1.0, ll=0.0, ul=1.2, truth=1.45) for i in range(1, 21)]
        self.assertEqual(A.coverage_scaled(rows, 2.2), 0.0)
        self.assertEqual(A.coverage_scaled(rows, 2.3), 1.0)
        self.assertAlmostEqual(A.k_star(rows), 2.26, delta=0.02)
        halved = [dict(r, ll=0.5, ul=1.1) for r in rows]
        self.assertAlmostEqual(A.k_star(halved), 4.51, delta=0.02)

    def test_k_star_none_when_unreachable(self) -> None:
        """真值永远在区间外，k* 不能硬凑出一个数。"""
        rows = [make_row(i, est=1.0, ll=0.99, ul=1.01, truth=100.0) for i in range(1, 11)]
        self.assertIsNone(A.k_star(rows))


class TestBiasDecomposition(unittest.TestCase):
    def test_pure_bias_recentring_restores_coverage(self) -> None:
        """所有 replicate 同比例高估 20%，宽度固定 -> 归中后必须全覆盖。"""
        rows = []
        for i in range(1, 21):
            est = 1.20
            rows.append(make_row(i, est=est, ll=1.10, ul=1.30, truth=1.00))
        sec = A.decompose(rows, "A", 15)["logFmsy"]
        self.assertEqual(sec["coverage"], 0.0)
        self.assertEqual(sec["oracle_recentred_coverage"], 1.0)
        # 缺口 0.95 全部由偏差解释；宽度在归中后反而「过剩」-> 宽度份额为负
        self.assertAlmostEqual(sec["gap_total"], 0.95, places=12)
        self.assertAlmostEqual(sec["gap_bias_component"], 1.0, places=12)
        self.assertAlmostEqual(sec["gap_width_component"], -0.05, places=12)
        # 高估 20% 时真值落在下界之外（不是上界），漏的方向随偏差符号走
        self.assertEqual(sec["truth_above_ul"], 0)
        self.assertEqual(sec["truth_below_ll"], 20)

    def test_width_only_shortfall_keeps_recentred_low(self) -> None:
        """宽度真的不够时，归中救不回来：偏差份额必须是 0。"""
        rows = []
        for i in range(1, 21):
            est = 1.0 + (0.5 if i % 2 else -0.5)
            rows.append(make_row(i, est=est, ll=est - 0.1, ul=est + 0.1, truth=1.00))
        sec = A.decompose(rows, "A", 15)["logFmsy"]
        self.assertEqual(sec["coverage"], 0.0)
        self.assertEqual(sec["oracle_recentred_coverage"], 0.0)
        self.assertEqual(sec["truth_above_ul"] + sec["truth_below_ll"], 20)
        self.assertAlmostEqual(sec["gap_bias_component"], 0.0, places=12)
        self.assertAlmostEqual(sec["gap_width_component"], 0.95, places=12)

    def test_decompose_skips_degenerate_intervals(self) -> None:
        rows = [make_row(1, est=1.0, ll=1.0, ul=1.0, truth=1.0)]
        self.assertEqual(A.decompose(rows, "A", 15)["logFmsy"]["n"], 0)


class TestStatistics(unittest.TestCase):
    def test_wilson_bounds(self) -> None:
        lo, hi = A.wilson(0, 10)
        self.assertEqual(lo, 0.0)
        self.assertGreater(hi, 0.2)
        lo, hi = A.wilson(10, 10)
        self.assertEqual(hi, 1.0)

    def test_wilson_contains_nominal_near_half(self) -> None:
        lo, hi = A.wilson(48, 50)
        self.assertTrue(lo <= 0.95 <= hi)

    def test_mcnemar_symmetric_is_one(self) -> None:
        self.assertAlmostEqual(A.binom_two_sided(5, 5), 1.0, places=12)
        self.assertAlmostEqual(A.binom_two_sided(0, 0), 1.0, places=12)

    def test_mcnemar_detects_direction(self) -> None:
        self.assertLess(A.binom_two_sided(0, 10), 0.01)
        self.assertLess(A.binom_two_sided(1, 15), 0.01)

    def test_robust_sd_ignores_single_outlier_scale(self) -> None:
        """MAD 版 sd 不应被一个巨大离群值拉到与 sd 同量级。"""
        xs = [0.0] * 19 + [1000.0]
        self.assertEqual(A.robust_sd(xs), 0.0)

    def test_quantile_endpoints(self) -> None:
        xs = [1.0, 2.0, 3.0, 4.0]
        self.assertAlmostEqual(A.quantile(xs, 0.0), 1.0, places=12)
        self.assertAlmostEqual(A.quantile(xs, 1.0), 4.0, places=12)
        self.assertAlmostEqual(A.quantile(xs, 0.5), 2.5, places=12)



EVID = ROOT / "models" / "spict" / "validation" / "evidence" / "attribution"


@unittest.skipUnless((EVID / "decomposition.json").exists(), "归因证据尚未生成")
class TestShippedEvidence(unittest.TestCase):
    """随仓库提交的归因证据必须自洽。

    理由：这份证据要支撑 validation.yaml 里的一条结论。如果哪天有人重跑驱动、
    换了 seed 或改了臂，而 A 臂不再等于已发表基线，结论就断了——但所有文件依然
    「有数据」，不会报错。所以把三个自检做成测试，让断链变成红。
    """

    def setUp(self) -> None:
        import json
        self.dec = json.loads((EVID / "decomposition.json").read_text(encoding="utf-8"))
        self.att = json.loads((EVID / "attribution.json").read_text(encoding="utf-8"))

    def test_required_files_present(self) -> None:
        for name in ("attribution_raw.csv", "attribution.json", "decomposition.json",
                     "decomposition.md", "attribution_summary.txt", "README.md"):
            self.assertTrue((EVID / name).exists(), f"缺少 {name}")

    def test_arm_a_reproduces_published_baseline(self) -> None:
        chk = self.dec["arm_a_equals_published_baseline"]
        self.assertEqual(chk["status"], "ok")
        self.assertEqual(chk["rows_differing"], 0)
        self.assertGreaterEqual(chk["rows_compared"], 700)

    def test_k1_equals_official_coverage(self) -> None:
        self.assertEqual(self.dec["k1_equals_coverage_selfcheck"]["mismatched_params"], 0)

    def test_driver_coverage_selfcheck(self) -> None:
        self.assertEqual(self.att["coverage_selfcheck_mismatches"], 0)
        self.assertGreaterEqual(self.att["coverage_selfcheck_rows"], 2000)

    def test_all_arms_and_levels_present(self) -> None:
        self.assertEqual(self.att["arms"], ["A", "B", "C", "D"])
        self.assertEqual(self.att["nobs_levels"], [15, 60])
        for arm in ("A", "B", "C", "D"):
            for nb in ("15", "60"):
                self.assertIn(nb, self.dec["decomposition"][arm], f"{arm}/{nb} 缺分解")
                self.assertIn(nb, self.att["results"][arm], f"{arm}/{nb} 缺聚合")

    def test_arm_definition_is_what_it_claims(self) -> None:
        """臂定义必须与 PLAN 一致：只有 D 与生成过程同构。"""
        defs = self.att["arm_definitions"]
        self.assertEqual(defs["A"]["stabilise"], 1)
        self.assertEqual(defs["A"]["n_priors_active"], 3)
        self.assertEqual(defs["B"]["stabilise"], 0)
        self.assertEqual(defs["C"]["n_priors_active"], 0)
        self.assertEqual(defs["C"]["stabilise"], 1)
        self.assertEqual(defs["D"]["stabilise"], 0)
        self.assertTrue(defs["D"]["consistent_with_generator"])
        self.assertFalse(defs["A"]["consistent_with_generator"])

    def test_machine_readable_files_are_ascii(self) -> None:
        for name in ("attribution.json", "decomposition.json"):
            text = (EVID / name).read_text(encoding="utf-8")
            bad = [ch for ch in text if ord(ch) > 127]
            self.assertFalse(bad, f"{name} 含 {len(bad)} 个非 ASCII 字符")


if __name__ == "__main__":
    unittest.main()
