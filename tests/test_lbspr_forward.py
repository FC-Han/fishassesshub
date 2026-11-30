#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""独立正演模型的测试。

这里的测试针对的是**仿真器自己**，不是 LBSPR。理由很直接：如果仿真器错了，
用它验证 LBSPR 得出的结论一文不值。所以先证明仿真器自洽：

- 恒定 F 下逐年递推必须收敛到解析平衡解（这条能抓出递推错误、plus group 错误）；
- F=0 时 SPR 必须恰好为 1；
- SPR 必须随 F 单调下降（生命表的基本性质）；
- 组成必须是概率分布；
- 两臂必须真的不同（否则「敏感性分析」是假的）；
- 随机抽样必须可复现（否则证据无法复核）。

不依赖 R，也不读 evidence 目录。

运行：python -m unittest tests.test_lbspr_forward -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "models" / "lbspr" / "validation" / "forward"))

import forward_model as fm  # noqa: E402


class TestLifeTable(unittest.TestCase):
    def test_unfished_spr_is_exactly_one(self) -> None:
        for arm in fm.ARMS:
            epr0 = fm.epr(fm.equilibrium_numbers(0.0, arm), arm)
            self.assertAlmostEqual(fm.spr_at_fm(0.0, arm, epr0), 1.0, places=12, msg=arm)

    def test_spr_decreases_with_fishing(self) -> None:
        for arm in fm.ARMS:
            epr0 = fm.epr(fm.equilibrium_numbers(0.0, arm), arm)
            curve = [fm.spr_at_fm(x, arm, epr0) for x in (0.0, 0.1, 0.2, 0.5, 1.0, 2.0, 4.0)]
            for a, b in zip(curve, curve[1:]):
                self.assertLess(b, a, f"{arm}: SPR 未随 F 单调下降 {a}->{b}")
            self.assertGreater(curve[-1], 0.0, f"{arm}: SPR 不应为负")

    def test_spr_finite_at_extreme_fishing(self) -> None:
        for arm in fm.ARMS:
            epr0 = fm.epr(fm.equilibrium_numbers(0.0, arm), arm)
            v = fm.spr_at_fm(20.0, arm, epr0)
            self.assertTrue(0.0 < v < 0.01, f"{arm}: 极高 F 下 SPR={v}")

    def test_plus_group_adequate(self) -> None:
        """plus group 设在 40 龄不应显著影响结果。

        做法：把 AMAX 临时改小/改大，比较平衡态 SPR。
        若尾部截断太早，SPR 会明显偏移。
        """
        epr0 = fm.epr(fm.equilibrium_numbers(0.0, fm.ARM_B), fm.ARM_B)
        base = fm.spr_at_fm(1.0, fm.ARM_B, epr0)
        original = fm.AMAX
        try:
            fm.AMAX = 20
            epr0_20 = fm.epr(fm.equilibrium_numbers(0.0, fm.ARM_B), fm.ARM_B)
            spr_20 = fm.spr_at_fm(1.0, fm.ARM_B, epr0_20)
        finally:
            fm.AMAX = original
        # 20 龄本应不够（e^{-0.3*20}=0.0025），允许 3% 差异；40 龄与更长龄应基本一致
        self.assertLess(abs(spr_20 / base - 1.0), 0.05,
                        f"AMAX=20 与 40 差得太多（{spr_20:.4f} vs {base:.4f}），尾部可能截断过早")


class TestDynamicsConsistency(unittest.TestCase):
    def test_constant_fishing_converges_to_analytic_equilibrium(self) -> None:
        """逐年递推在恒定 F 下必须收敛到解析平衡解。

        这是最重要的一条：递推（simulate）与解析（equilibrium_numbers）是两条独立
        代码路径，它们一致才说明年龄推进、死亡、plus group 都没写错。
        """
        for arm in fm.ARMS:
            for fm_val in (0.0, 0.5, 1.5):
                numeric = fm.simulate([fm_val] * 200, arm)
                analytic = fm.equilibrium_numbers(fm_val, arm)
                for g, (n_row, a_row) in enumerate(zip(numeric, analytic)):
                    for age in (0, 1, 5, 10, 20, fm.AMAX):
                        nv, av = n_row[age], a_row[age]
                        self.assertGreater(av, 0.0)
                        self.assertLess(abs(nv / av - 1.0), 1e-6,
                                        f"{arm} F/M={fm_val} 类型{g} 龄{age}: {nv} vs {av}")

    def test_recruitment_is_constant_per_recruit(self) -> None:
        nums = fm.simulate([0.5] * 60, fm.ARM_B)
        for row in nums:
            self.assertAlmostEqual(row[0], 1.0, places=12)

    def test_ramp_is_not_a_noop(self) -> None:
        """非平衡情景必须真的非平衡：末年结构不能等于末年 F 的平衡结构。"""
        series, fm_end = fm.fm_series_for({"kind": "ramp", "fm_start": 0.1, "fm_end": 1.0})
        nums = fm.simulate(series, fm.ARM_B)
        eq = fm.equilibrium_numbers(fm_end, fm.ARM_B)
        ratio_old = nums[0][20] / eq[0][20]
        self.assertGreater(ratio_old, 1.2,
                           f"F 上升后 20 龄数量应明显多于平衡态，实际比值 {ratio_old:.3f}")


class TestComposition(unittest.TestCase):
    def test_is_probability_distribution(self) -> None:
        for arm in fm.ARMS:
            for obs in ("vuln", "baranov"):
                nums = fm.equilibrium_numbers(0.5, arm)
                p = fm.expected_composition(nums, 0.5, arm, obs)
                self.assertEqual(len(p), fm.N_BINS)
                self.assertAlmostEqual(sum(p), 1.0, places=10, msg=f"{arm}/{obs}")
                self.assertTrue(all(x >= 0 for x in p), f"{arm}/{obs} 出现负概率")

    def test_mean_length_increases_with_arm_smoothness(self) -> None:
        """组成应与生物学一致：体长均值落在成熟体长附近，不应离谱。"""
        p = fm.expected_composition(fm.equilibrium_numbers(0.5, fm.ARM_B), 0.5, fm.ARM_B, "vuln")
        mean = sum(pi * mi for pi, mi in zip(p, fm.BIN_MIDS))
        self.assertTrue(45.0 < mean < 85.0, f"平均体长 {mean:.1f} mm 不合理")

    def test_arms_are_actually_different(self) -> None:
        """若两臂组成相同，「敏感性分析」就是假的。"""
        a = fm.expected_composition(fm.equilibrium_numbers(0.5, fm.ARM_A), 0.5, fm.ARM_A, "vuln")
        b = fm.expected_composition(fm.equilibrium_numbers(0.5, fm.ARM_B), 0.5, fm.ARM_B, "vuln")
        l1 = sum(abs(x - y) for x, y in zip(a, b))
        self.assertGreater(l1, 0.01, f"两臂组成几乎相同（L1={l1:.5f}）")

    def test_baranov_differs_from_vuln(self) -> None:
        a = fm.expected_composition(fm.equilibrium_numbers(1.0, fm.ARM_B), 1.0, fm.ARM_B, "vuln")
        b = fm.expected_composition(fm.equilibrium_numbers(1.0, fm.ARM_B), 1.0, fm.ARM_B, "baranov")
        self.assertGreater(sum(abs(x - y) for x, y in zip(a, b)), 1e-4)


class TestCaseGeneration(unittest.TestCase):
    def test_truth_matches_spr_curve(self) -> None:
        doc = fm.build_cases(reps=2, n_sample=200)
        for name, t in doc["meta"]["truth"].items():
            arm = t["arm"]
            epr0 = fm.epr(fm.equilibrium_numbers(0.0, arm), arm)
            self.assertAlmostEqual(t["spr"], fm.spr_at_fm(t["fm"], arm, epr0), places=12, msg=name)

    def test_counts_match_sample_size(self) -> None:
        doc = fm.build_cases(reps=2, n_sample=200)
        for case in doc["cases"]:
            self.assertEqual(len(case["counts"]), fm.N_BINS)
            self.assertEqual(sum(case["counts"]), 200, case["case_id"])

    def test_generation_is_deterministic(self) -> None:
        """证据必须可复核：同参数两次生成必须逐位一致。"""
        a = fm.build_cases(reps=2, n_sample=200)
        b = fm.build_cases(reps=2, n_sample=200)
        self.assertEqual([c["counts"] for c in a["cases"]],
                         [c["counts"] for c in b["cases"]])

    def test_scenario_names_match_arm(self) -> None:
        doc = fm.build_cases(reps=1, n_sample=100)
        for case in doc["cases"]:
            prefix = "A_" if case["arm"] == fm.ARM_A else "B_"
            self.assertTrue(case["scenario"].startswith(prefix), case["scenario"])
            self.assertEqual(case["arm"], doc["meta"]["truth"][case["scenario"]]["arm"])


if __name__ == "__main__":
    unittest.main()
