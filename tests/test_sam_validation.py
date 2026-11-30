#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM 的输入守卫必须真的能拦坏输入。

为什么专门给「检查本身」写测试：本项目上一轮踩过「比较列为 0 却报 PASS」——
检查项写在那儿、跑完也返回 pass，但它其实什么都没比。守卫生效与守卫存在是两件事。

这些用例全部来自 2026-11-21 的实测结果，不是凭想象构造的坏输入：
  - fbarRange 反向 → 拟合照常收敛，fbartable 整表为零
  - fbarRange 越界 → TMB/Eigen 断言，R 进程崩溃
  - corFlag=3     → 文档只定义 0/1/2，然 3 被接受且目标函数更低
  - keyLogFpar 维度不符 → 同样是进程崩溃
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_sam as V  # noqa: E402

EVID = ROOT / "models" / "sam" / "validation" / "evidence"

GOOD_USED = {
    "n_years": 53,
    "year_range": [1963, 2015],
    "ages": [1, 6],
    "n_fleets": 3,
    "fleet_types": [0, 2, 2],
    "n_catch_fleets": 1,
    "n_surveys": 2,
    "fbar_range": [2, 4],
    "cor_flag": 2,
    "key_log_fpar_dim": [3, 6],
    "key_var_obs_dim": [3, 6],
}


def make_key(fbar_values: list[float] | None = None) -> dict:
    vals = fbar_values if fbar_values is not None else [0.3, 0.4, 0.39518057402932]
    return {
        "series": {
            "fbar": {"records": [{"year": 2013 + i, "estimate": v,
                                  "low": v * 0.8, "high": v * 1.2}
                                 for i, v in enumerate(vals)]},
            "ssb": {"records": [{"year": 2015, "estimate": 147242.9,
                                 "low": 101111.0, "high": 150655.9}]},
        }
    }


def run_config(used: dict | None = None, key: dict | None = None,
               log: str = "") -> list[str]:
    problems, _ = V.check_config(used or copy.deepcopy(GOOD_USED),
                                 key or make_key(), log)
    return problems


class TestConfigGuardRejectsBadInput(unittest.TestCase):
    def test_good_config_is_clean(self) -> None:
        self.assertEqual(run_config(), [])

    def test_reversed_fbar_range(self) -> None:
        """实测：反向时拟合仍收敛、SSB 不变，但 Fbar 全零——必须拦。"""
        used = copy.deepcopy(GOOD_USED)
        used["fbar_range"] = [4, 2]
        problems = run_config(used, key=make_key([0.0, 0.0, 0.0]))
        self.assertTrue(any("未升序" in p for p in problems), problems)
        self.assertTrue(any("全为零" in p for p in problems), problems)

    def test_fbar_range_out_of_bounds(self) -> None:
        """实测：越界会让 R 进程以 Eigen 断言崩溃，不能等跑完再判。"""
        used = copy.deepcopy(GOOD_USED)
        used["fbar_range"] = [2, 99]
        problems = run_config(used)
        self.assertTrue(any("越出年龄范围" in p for p in problems), problems)

    def test_cor_flag_above_documented_set(self) -> None:
        """实测：corFlag=3 不报错，目标函数反而更低（136.93 vs 145.52）。"""
        used = copy.deepcopy(GOOD_USED)
        used["cor_flag"] = 3
        problems = run_config(used)
        self.assertTrue(any("corFlag" in p for p in problems), problems)

    def test_cor_flag_negative(self) -> None:
        used = copy.deepcopy(GOOD_USED)
        used["cor_flag"] = -1
        self.assertTrue(any("corFlag" in p for p in run_config(used)))

    def test_key_log_fpar_dimension_mismatch(self) -> None:
        """实测：维度不符是进程崩溃，不是 R 错误。"""
        used = copy.deepcopy(GOOD_USED)
        used["key_log_fpar_dim"] = [1, 6]
        problems = run_config(used)
        self.assertTrue(any("keyLogFpar 维度" in p for p in problems), problems)

    def test_fbar_all_zero_without_reversed_range_is_still_flagged(self) -> None:
        """即使 fbarRange 看着正常，Fbar 全零也必须拦——症状比病因更可靠。"""
        problems = run_config(key=make_key([0.0, 0.0, 0.0]))
        self.assertTrue(any("全为零" in p for p in problems), problems)

    def test_initial_values_reset_is_flagged(self) -> None:
        problems = run_config(log="Initial values are not consistent, so running "
                                  "with default init values from defpar()\n")
        self.assertTrue(any("'Initial values" in p or "Initial values" in p
                            for p in problems), problems)

    def test_missing_ages_does_not_crash(self) -> None:
        """没有年龄范围时只做升序判断，不该因为缺信息就抛异常。"""
        used = copy.deepcopy(GOOD_USED)
        used.pop("ages")
        self.assertEqual(run_config(used), [])


@unittest.skipUnless((EVID / "validation_run.json").exists(), "SAM 证据尚未生成")
class TestShippedEvidence(unittest.TestCase):
    """随仓库提交的证据必须自洽，且与 validate_sam.py 里的基线一致。"""

    def setUp(self) -> None:
        self.run = json.loads((EVID / "validation_run.json").read_text(encoding="utf-8"))
        self.key = json.loads((EVID / "official" / "key_quantities.json").read_text(encoding="utf-8"))
        self.used = json.loads((EVID / "official" / "input_used.json").read_text(encoding="utf-8"))

    def test_all_status_flags_true(self) -> None:
        for flag in ("reproducible", "matches_baseline", "diagnostics_ok",
                     "upstream_consistent"):
            self.assertTrue(self.run[flag], f"{flag} 不是 True")

    def test_baseline_matches_shipped_key_quantities(self) -> None:
        """validate_sam.py 里的 EXPECTED 必须与提交的产物一致，否则测试与证据脱节。"""
        s = self.key["series"]
        self.assertAlmostEqual(self.key["objective"], V.EXPECTED["objective"], places=9)
        self.assertAlmostEqual(s["ssb"]["records"][-1]["estimate"],
                               V.EXPECTED["ssb_terminal"], places=6)
        self.assertAlmostEqual(s["fbar"]["records"][-1]["estimate"],
                               V.EXPECTED["fbar_terminal"], places=12)
        self.assertEqual(s["ssb"]["records"][-1]["year"], V.EXPECTED["terminal_year"])
        self.assertEqual(len(s["ssb"]["records"]), V.EXPECTED["n_years"])

    def test_upstream_agreement_within_stated_tolerance(self) -> None:
        up = json.loads((EVID / "official" / "upstream_check.json").read_text(encoding="utf-8"))
        self.assertTrue(up["compared"])
        self.assertLessEqual(up["objective_abs_diff"], V.TOL_OBJECTIVE)
        for name in ("ssb", "fbar", "recruitment"):
            self.assertLessEqual(up[name]["max_rel_diff"], V.TOL_REL, name)

    def test_config_facts_are_clean(self) -> None:
        facts = self.run["config_facts"]
        self.assertFalse(facts["fbar_all_zero"])
        self.assertFalse(facts["initial_values_reset"])
        self.assertIn(facts["cor_flag"], V.ALLOWED_COR_FLAG)

    def test_shipped_input_used_is_self_consistent(self) -> None:
        self.assertEqual(run_config(self.used, self.key), [])

    def test_machine_readable_files_are_ascii(self) -> None:
        """jsonlite 在 C locale 下会把非 ASCII 写成乱码（实测），所以 JSON 必须纯 ASCII。"""
        for name in ("key_quantities.json", "diagnostics.json",
                     "upstream_check.json", "input_used.json"):
            text = (EVID / "official" / name).read_text(encoding="utf-8")
            bad = sorted({ch for ch in text if ord(ch) > 127})
            self.assertFalse(bad, f"{name} 含非 ASCII 字符: {bad[:5]}")


if __name__ == "__main__":
    unittest.main()
