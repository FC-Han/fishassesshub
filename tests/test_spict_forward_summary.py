#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""正演覆盖率汇总与偏差方向分析的契约测试（不依赖 R）。

守着两个 2026-11-23 实测踩出来的坑：

  1. **分母必须按 `pdHess` 剔，不能按「区间是否为 NA」剔。**
     PULSE 的 17 例 pdHess=FALSE 里，14 例仍吐出了数值区间（非正定矩阵伪逆的产物）。
     第一版按 NA 筛，97 例进了分母，B/Bmsy 与 F/Fmsy 的覆盖率同时算错。
     数值存在 ≠ 区间有效。

  2. **z 的 reach 取「较近一侧」伸距，不是 (hi−lo)/2。**
     log 参数在自然尺度上左右不等长，用对称半宽会把「宽到装得下」误判成「覆盖」。
     与 analyze_spict_attribution.py 第 215–221 行必须是同一套定义，否则两处结论无法对照。
"""

from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import analyze_forward_bias as fwd_bias  # noqa: E402
import summarize_forward_coverage as sumcov  # noqa: E402

COLUMNS = ("rep", "obj", "conv", "pdHess", "max_grad", "cov_cond",
           "B_true", "B_est", "B_lo", "B_hi", "B_in",
           "F_true", "F_est", "F_lo", "F_hi", "F_in")


def make_row(pdhess="TRUE", cond=25.0, b=(1.0, 1.02, 0.9, 1.15), f=(0.6, 0.61, 0.5, 0.75),
             b_in="1", f_in="1", conv=0):
    """b / f 是 (truth, est, lo, hi)。区间字段写成 NA 用 None。"""
    row = {k: "" for k in COLUMNS}
    row.update(rep="r1", obj="-100.0", conv=str(conv), pdHess=pdhess,
               max_grad="1e-5", cov_cond=str(cond))
    for pre, (t, e, lo, hi) in (("B", b), ("F", f)):
        row[f"{pre}_true"] = "NA" if t is None else str(t)
        row[f"{pre}_est"] = "NA" if e is None else str(e)
        row[f"{pre}_lo"] = "NA" if lo is None else str(lo)
        row[f"{pre}_hi"] = "NA" if hi is None else str(hi)
    row["B_in"], row["F_in"] = b_in, f_in
    return row


class TestDenominatorIsPdHess(unittest.TestCase):
    def test_nonpositive_hess_rows_excluded_even_when_interval_exists(self) -> None:
        """pdHess=FALSE 但区间有数值的行必须剔除——这正是 PULSE 的 14/17。"""
        rows = [make_row() for _ in range(10)]
        rows += [make_row(pdhess="FALSE", cond=-2.6) for _ in range(5)]
        s = sumcov.summarize(rows)
        self.assertEqual(s["n"], 15)
        self.assertEqual(s["n_hess_ok"], 10)
        self.assertEqual(s["n_excluded_nonpdhess"], 5)
        self.assertEqual(s["n_interval_B"], 10)
        # 10/10 覆盖，若把 5 例非正定也算进去分母会变成 15
        self.assertAlmostEqual(s["B_coverage"], 1.0)

    def test_nonpositive_hess_with_passing_flag_does_not_inflate_coverage(self) -> None:
        """非正定的行常「看起来通过」（IN），计入分子会虚高，计入分母会虚低。"""
        good = [make_row(b_in="0", f_in="0") for _ in range(4)]   # 全漏
        bad = [make_row(pdhess="FALSE", cond=-1.0, b_in="1", f_in="1") for _ in range(6)]
        s = sumcov.summarize(good + bad)
        self.assertEqual(s["n_hess_ok"], 4)
        self.assertAlmostEqual(s["B_coverage"], 0.0)
        # 若错误地按「区间非 NA」筛，分母会是 10、覆盖率 0.6
        self.assertNotAlmostEqual(s["B_coverage"], 0.6)

    def test_contradiction_flagged_when_pdhess_true_but_negative_condition(self) -> None:
        """两个判据必须一致；不一致时不能拿任何一个当分母，得报出来。"""
        rows = [make_row(), make_row(pdhess="TRUE", cond=-3.0)]
        s = sumcov.summarize(rows)
        self.assertEqual(s["hess_cond_contradiction"], 1)

    def test_no_contradiction_in_clean_data(self) -> None:
        s = sumcov.summarize([make_row() for _ in range(5)])
        self.assertEqual(s["hess_cond_contradiction"], 0)

    def test_all_rows_invalid_gives_nan_not_zero(self) -> None:
        """全被剔除时覆盖率是 nan，不是 0——0 会被读成「全漏」。"""
        s = sumcov.summarize([make_row(pdhess="FALSE", cond=-1.0) for _ in range(3)])
        self.assertTrue(math.isnan(s["B_coverage"]))
        self.assertTrue(math.isnan(s["F_coverage"]))


class TestZAndDirection(unittest.TestCase):
    def test_z_uses_nearer_side_not_symmetric_halfwidth(self) -> None:
        """est 高于 truth 时 reach 取下侧伸距 dl = est − lo。"""
        # truth 1.0, est 1.10, lo 1.02, hi 1.18：dl=0.08, du=0.08，两侧同长，z=1.25
        st = fwd_bias.one_param([make_row(b=(1.0, 1.10, 1.02, 1.18))],
                                "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(st["n_miss"], 1)
        self.assertAlmostEqual(st["z_p50"], 0.10 / 0.08, places=9)

        # 不对称：dl=0.05（est 1.10, lo 1.05），du=0.90（hi 2.00）
        # 用对称半宽 (hi-lo)/2 = 0.475 会得到 z=0.21（判成「很靠内」），
        # 用近侧 dl=0.05 得到 z=2.0（真值已在下界外，必须算漏）
        st2 = fwd_bias.one_param([make_row(b=(1.0, 1.10, 1.05, 2.00), b_in="0")],
                                 "B_est", "B_lo", "B_hi", "B_true")
        self.assertAlmostEqual(st2["z_p50"], 0.10 / 0.05, places=9)

    def test_direction_signs(self) -> None:
        """truth 高于上界 = 模型低估；truth 低于下界 = 模型高估。"""
        under = fwd_bias.one_param([make_row(b=(1.0, 0.90, 0.82, 0.95), b_in="0")],
                                   "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(under["miss_under"], 1)
        self.assertEqual(under["miss_over"], 0)
        over = fwd_bias.one_param([make_row(b=(1.0, 1.10, 1.02, 1.18), b_in="0")],
                                  "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(over["miss_over"], 1)
        self.assertEqual(over["miss_under"], 0)

    def test_single_sided_needs_min_sample(self) -> None:
        """漏 2 例全同向不算单向：MIN_MISSES = 5 的用意。"""
        rows = [make_row(b=(1.0, 1.10, 1.02, 1.18), b_in="0") for _ in range(2)]
        rows += [make_row() for _ in range(8)]
        st = fwd_bias.one_param(rows, "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(st["n_miss"], 2)
        self.assertEqual(st["direction"], "insufficient")

    def test_all_six_on_one_side_is_directional(self) -> None:
        rows = [make_row(b=(1.0, 1.10, 1.02, 1.18), b_in="0") for _ in range(6)]
        rows += [make_row() for _ in range(4)]
        st = fwd_bias.one_param(rows, "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(st["direction"], "over")

    def test_split_sides_is_dispersion_not_direction(self) -> None:
        """两侧各半 → 缺口来自离散度，不能写成「系统性高估」。"""
        up = [make_row(b=(1.0, 1.10, 1.02, 1.18), b_in="0") for _ in range(4)]
        down = [make_row(b=(1.0, 0.90, 0.82, 0.95), b_in="0") for _ in range(4)]
        st = fwd_bias.one_param(up + down + [make_row() for _ in range(2)],
                                "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(st["direction"], "dispersion")

    def test_na_interval_rows_skipped_not_counted_as_miss(self) -> None:
        rows = [make_row(b=(1.0, None, None, None), b_in="NA")]
        st = fwd_bias.one_param(rows, "B_est", "B_lo", "B_hi", "B_true")
        self.assertEqual(st["n_valid"], 0)
        self.assertEqual(st["n_missing"], 1)


class TestPartMerge(unittest.TestCase):
    """分片结果的合并：4 片并行跑（sdf 自由时单例 3–5 分钟，串行要 8 小时）。"""

    def test_parts_are_merged_and_sorted(self) -> None:
        import csv as _csv
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            base = d / "coverage_fixed_sdffree.csv"
            # 交错分片的产物：rep 顺序是乱的
            for k, reps in ((1, ["rep0003", "rep0001"]), (2, ["rep0004", "rep0002"])):
                p = d / f"coverage_fixed_sdffree_part{k}of2.csv"
                with p.open("w", encoding="utf-8", newline="") as fh:
                    w = _csv.DictWriter(fh, fieldnames=list(COLUMNS))
                    w.writeheader()
                    for r in reps:
                        row = make_row()
                        row["rep"] = r
                        w.writerow(row)
            rows, source = sumcov.resolve_arm(base)
        self.assertEqual([r["rep"] for r in rows],
                         ["rep0001", "rep0002", "rep0003", "rep0004"])
        self.assertTrue(source.startswith("merged:"))
        self.assertIn("part1of2", source)

    def test_falls_back_to_single_file(self) -> None:
        import csv as _csv
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "coverage_fixed.csv"
            with base.open("w", encoding="utf-8", newline="") as fh:
                w = _csv.DictWriter(fh, fieldnames=list(COLUMNS))
                w.writeheader()
                w.writerow(make_row())
            rows, source = sumcov.resolve_arm(base)
        self.assertEqual(len(rows), 1)
        self.assertEqual(source, "coverage_fixed.csv")


if __name__ == "__main__":
    unittest.main(verbosity=2)
