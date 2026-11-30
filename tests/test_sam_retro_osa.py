#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM 回顾性 + OSA 证据文件的契约测试（不依赖 R）。

这里守的是**规则**，不是结论：判据写在 `models/sam/validation/PLAN_retro_osa.md`，
结果由 `models/sam/validation/retro_osa.R` 产出。测试允许 pass 也允许 fail，
但不允许出现「数值不过线而 status 写 pass」——那是把「测出来不合格」改成「不写了」。

同时守两条容易在重构中丢失的性质：
  1. `mohn_recompute_max_abs_diff` 必须存在且接近 0。它是「不信任 mohn() 也能复核」的
     唯一凭据；丢了它，rho 就只能靠相信第三方函数。
  2. 判据字段（门槛值）必须和 PLAN 里写的一致。门槛被改动而不留痕，等于判据可以被
     事后调——这正是「判据跑前定死」要防的。
"""

from __future__ import annotations

import csv
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / "models" / "sam" / "validation" / "evidence" / "retro_osa"
JSON_PATH = EVID / "retro_osa.json"

# 与 retro_osa.R 顶部常量、PLAN_retro_osa.md §1 必须一致
PLAN_GATE = {
    "mohn_max": 0.20,
    "t_max": 2.0,
    "sd_range": (0.7, 1.5),
    "lag1_max": 0.4,
    "box_lag": 5,
    "box_p_min": 0.01,
}
RECOMPUTE_TOL = 1e-8


@unittest.skipUnless(JSON_PATH.exists(), "retro_osa 证据尚未生成")
class TestRetroOsaEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads(JSON_PATH.read_text(encoding="utf-8"))

    def test_gates_match_the_plan(self) -> None:
        g = self.doc["settings"]
        self.assertAlmostEqual(g["mohn_max"], PLAN_GATE["mohn_max"], places=9)
        self.assertAlmostEqual(g["t_max"], PLAN_GATE["t_max"], places=9)
        self.assertAlmostEqual(g["sd_range"][0], PLAN_GATE["sd_range"][0], places=9)
        self.assertAlmostEqual(g["sd_range"][1], PLAN_GATE["sd_range"][1], places=9)
        self.assertAlmostEqual(g["lag1_max"], PLAN_GATE["lag1_max"], places=9)
        self.assertEqual(g["box_lag"], PLAN_GATE["box_lag"])
        self.assertAlmostEqual(g["box_p_min"], PLAN_GATE["box_p_min"], places=9)

    def test_mohn_pass_is_consistent_with_values(self) -> None:
        """status 必须由数值推出，不能独立填写。"""
        rho = self.doc["mohn_rho"]
        self.assertEqual(len(rho), 3, "R / SSB / Fbar 三个量都要在")
        derived = all(abs(v) <= PLAN_GATE["mohn_max"] for v in rho.values())
        self.assertEqual(self.doc["mohn_pass"], derived)

    def test_osa_pass_is_consistent_with_values(self) -> None:
        for s in self.doc["osa"]:
            derived = (
                abs(s["t_abs"]) < PLAN_GATE["t_max"]
                and PLAN_GATE["sd_range"][0] <= s["sd"] <= PLAN_GATE["sd_range"][1]
                and abs(s["lag1"]) < PLAN_GATE["lag1_max"]
                and s["box_p"] > PLAN_GATE["box_p_min"]
            )
            self.assertEqual(s["pass"], derived, f"fleet {s['fleet']} 的 pass 与数值不符")
        self.assertEqual(self.doc["osa_pass"], all(s["pass"] for s in self.doc["osa"]))

    def test_status_equals_conjunction(self) -> None:
        """总体 status 必须是「两项皆过」的直接结果，不能有一项不过却写 pass。"""
        expect = "pass" if (self.doc["mohn_pass"] and self.doc["osa_pass"]) else "fail"
        self.assertEqual(self.doc["status"], expect)

    def test_recompute_selfcheck_exists_and_is_tight(self) -> None:
        """rho 有独立重算且与 mohn() 一致——这是不依赖第三方函数的凭据。"""
        self.assertIn("mohn_recompute_max_abs_diff", self.doc)
        self.assertLessEqual(self.doc["mohn_recompute_max_abs_diff"], RECOMPUTE_TOL)

    def test_residual_dump_matches_declared_observation_count(self) -> None:
        p = EVID / "osa_residuals.csv"
        self.assertTrue(p.exists(), "逐条残差必须落盘，否则复核只能靠重跑")
        with p.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        n_obs = sum(s["n"] for s in self.doc["osa"])
        self.assertEqual(len(rows), n_obs)
        self.assertEqual({int(r["fleet"]) for r in rows},
                         {int(s["fleet"]) for s in self.doc["osa"]})
        for r in rows:
            float(r["residual"])  # 不允许出现非数值

    def test_fit_converged_before_interpreting_bias(self) -> None:
        """回顾性结论只有在全长拟合先成立时才值得解释。"""
        fit = self.doc["fit"]
        self.assertEqual(fit["convergence"], 0)
        self.assertTrue(fit["pdHess"])
        self.assertLess(max(fit["max_abs_gradient"], 0.0), 1e-6)


if __name__ == "__main__":
    unittest.main(verbosity=2)
