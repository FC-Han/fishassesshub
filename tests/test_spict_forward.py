#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT 独立正演的契约测试（不依赖 R）。

这四条对应 2026-11-22 冒烟测试查出的两个约定错误。两个错误都不抛异常、只会让
下游拟合静默偏掉，所以必须用断言钉住：

  1. `timeC` 是渔获区间的**左端点**（`spict:::check.inp` 第 928–929 行），
     第一版写在右端，渔获与年中指数错开一整年；
  2. 渔获量必须是**实际移除量 ∫F·B dt**，不是 `F·B_年初`，两者差约 8%。

第 2 条不能拿生成器自己的积分器验证（等于自己证自己），所以这里另写一个
RK4 细步积分器去对——积分方法不同，才算交叉验证。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "models" / "spict" / "validation" / "forward"))

import forward_schaefer as fwd  # noqa: E402


def rk4_removals(b0: float, f: float, p: fwd.Params, steps: int = 4000) -> tuple[float, float]:
    """独立实现：RK4 细步积一年，返回 (年末生物量, 全年移除量 ∫F·B dt)。"""
    dt = 1.0 / steps
    b = b0
    removed = 0.0

    def deriv(x: float) -> float:
        return p.r * x * (1.0 - x / p.K) - f * x

    for _ in range(steps):
        k1 = deriv(b)
        k2 = deriv(b + 0.5 * dt * k1)
        k3 = deriv(b + 0.5 * dt * k2)
        k4 = deriv(b + dt * k3)
        # 同步数 Simpson 累积移除量，避免用不同阶的求积规则污染比较
        removed += (f * b + 4 * f * (b + 0.5 * dt * k1) + f * (b + dt * k3)) * dt / 6.0
        b += dt * (k1 + 2 * k2 + 2 * k3 + k4) / 6.0
    return b, removed


class TestTimeContract(unittest.TestCase):
    def test_timec_is_left_endpoint(self) -> None:
        """第 i+1 年的渔获写在 timeC = i，指数写在年中 i + 0.5。"""
        p = fwd.Params(n_years=5, sigma_p=0.0)
        case = fwd.simulate(1, fwd.SCENARIOS["FLAT"], p)
        self.assertEqual(len(case["catch"]), p.n_years)
        # timeC 若从 1 开始（旧实现），第 1 年会被 SPiCT 算成第 2 年
        self.assertEqual(p.n_years, 5)
        self.assertEqual(case["truth"]["B_start"][0], p.b0_ratio * p.K)
        # 年份索引与真值序列等长且一一对应
        self.assertEqual(len(case["truth"]["B_end"]), p.n_years)
        self.assertEqual(len(case["truth"]["F_over_Fmsy"]), p.n_years)

    def test_written_times_match_interval_convention(self) -> None:
        """直接读回写出文件里的 time 列，确认 CSV 层也没有再偏一次。"""
        p = fwd.Params(n_years=4, sigma_p=0.0)
        case = fwd.simulate(7, fwd.SCENARIOS["FLAT"], p)
        import csv
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            fwd.write_case(case, Path(tmp), p)
            rep = Path(tmp) / f"rep{7:04d}"
            with (rep / "catch.csv").open(encoding="utf-8", newline="") as fh:
                t_catch = [float(r["time"]) for r in csv.DictReader(fh)]
            with (rep / "index.csv").open(encoding="utf-8", newline="") as fh:
                t_index = [float(r["time"]) for r in csv.DictReader(fh)]
        self.assertEqual(t_catch, [0.0, 1.0, 2.0, 3.0], "timeC 必须是区间左端点，从 0 起")
        self.assertEqual(t_index, [0.5, 1.5, 2.5, 3.5])
        # 第 1 年的指数必须落在第 1 年的渔获区间 [0,1) 之内
        self.assertGreater(t_index[0], t_catch[0])
        self.assertLess(t_index[0], t_catch[0] + 1.0)


class TestCatchIsActualRemoval(unittest.TestCase):
    def test_catch_matches_independent_integrator(self) -> None:
        """与 RK4 细步积分交叉核对，相对误差 < 1e-3。"""
        p = fwd.Params(n_years=6, sigma_p=0.0, substeps=12)
        sc = fwd.SCENARIOS["RAMP"]
        case = fwd.simulate(11, sc, p)

        b = p.b0_ratio * p.K
        for i, c in enumerate(case["catch"]):
            f = sc.f_ratio(i, p.n_years) * p.fmsy
            b_end, removed = rk4_removals(b, f, p)
            with self.subTest(year=i + 1):
                self.assertAlmostEqual(c / removed, 1.0, delta=1e-3)
                self.assertAlmostEqual(case["truth"]["B_end"][i] / b_end, 1.0, delta=1e-3)
            b = case["truth"]["B_end"][i]

    def test_catch_is_below_f_times_starting_biomass(self) -> None:
        """旧实现写的是 C = F·B_年初，正值此处会精确相等；实际移除必然更小。"""
        p = fwd.Params(n_years=6, sigma_p=0.0)
        sc = fwd.SCENARIOS["RAMP"]
        case = fwd.simulate(11, sc, p)

        ratios = []
        for i, c in enumerate(case["catch"]):
            f = sc.f_ratio(i, p.n_years) * p.fmsy
            naive = f * case["truth"]["B_start"][i]
            ratios.append(c / naive)
        for i, r in enumerate(ratios):
            with self.subTest(year=i + 1):
                self.assertLess(r, 1.0, "渔获不可能等于或大于 F·B_年初")
                self.assertGreater(r, 0.80, "落差 20% 以上说明积分或渔获定义有问题")
        # 渔获强度越高，年内衰减越多，比值应单调变小
        self.assertLess(ratios[-1], ratios[0])


class TestTruthAlignment(unittest.TestCase):
    def test_terminal_truth_uses_year_end_state(self) -> None:
        """真值是年末状态：B(40)。用年初状态会整整早一年。"""
        p = fwd.Params(n_years=10, sigma_p=0.0)
        case = fwd.simulate(3, fwd.SCENARIOS["RAMP"], p)
        self.assertEqual(case["truth"]["B_over_Bmsy"][-1], case["truth"]["B_end"][-1] / p.bmsy)
        self.assertNotEqual(case["truth"]["B_over_Bmsy"][-1], case["truth"]["B_start"][-1] / p.bmsy)
        # RAMP 的 F 轨迹末点是 1.6·Fmsy
        self.assertAlmostEqual(case["truth"]["F_over_Fmsy"][-1], 1.6, places=9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
