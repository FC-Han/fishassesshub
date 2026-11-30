#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA 的输入守卫与恒等式检查必须真的能拦坏输入。

为什么专门给「检查本身」写测试：本项目上一轮踩过「可比列为 0 却报 PASS」。
守卫生效与守卫存在是两件事。

用例全部来自 2026-11-21 本机实测，不是凭想象构造：
  - refyr 早于最早年份 → dbsra 报 "invalid function value in 'optimize'"（指向优化器，不指向下标）
  - refyr=None         → "argument is of length zero"（文档写 refyr 默认 NULL，真传就崩）
  - k$up 缺省（按文档默认调用）→ 同上，在参数合并阶段就崩
  - agemat=None        → 不报错，静默变成无滞后产量函数，结果差一倍
  - btk=unif(0,1)      → 不报错，OFL 中位数放大到文档先验的 3 倍以上
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import validate_dbsra as V  # noqa: E402

EVID = ROOT / "models" / "dbsra" / "validation" / "evidence"

GOOD = {
    "year": list(range(1900, 2009)),
    "catch": [1.0] * 109,
    "nsims": 2000,
    "agemat": 11,
    "refyr": 2009,
    "btk": {"dist": "beta", "low": 0.01, "up": 0.99, "mean": 0.1, "sd": 0.1, "refyr": 2009},
    "k": {"low": 100, "up": 15000, "tol": 0.01, "permax": 1000},
}


def issues(spec: dict | None = None) -> list[dict]:
    return V.check_inputs(spec if spec is not None else copy.deepcopy(GOOD))


def codes(spec: dict | None = None) -> set[str]:
    return {i["code"] for i in issues(spec)}


def blocks(spec: dict | None = None) -> list[dict]:
    return V.gate(issues(spec))[0]


class TestGuardRejectsBadInput(unittest.TestCase):
    def test_good_input_is_clean(self) -> None:
        self.assertEqual(issues(), [])

    def test_refyr_before_first_year(self) -> None:
        """实测：报 'invalid function value in optimize'，错误信息误导。"""
        spec = copy.deepcopy(GOOD)
        spec["refyr"] = 1899
        spec["btk"]["refyr"] = 1899
        self.assertIn("E_REFYR_OUT_OF_RANGE", codes(spec))

    def test_refyr_none(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["refyr"] = None
        self.assertIn("E_REFYR_MISSING", codes(spec))

    def test_refyr_max_plus_one_allowed(self) -> None:
        """"max(year)+1" 是文档示例的写法，必须放行（映射到序列末端那一格）。"""
        spec = copy.deepcopy(GOOD)
        self.assertEqual(spec["refyr"], max(spec["year"]) + 1)
        self.assertEqual(issues(spec), [])

    def test_agemat_none_is_blocked(self) -> None:
        """实测：agemat=NULL 不报错，静默变成无滞后模型。"""
        spec = copy.deepcopy(GOOD)
        spec["agemat"] = None
        self.assertIn("E_AGEMAT_MISSING", codes(spec))

    def test_agemat_larger_than_series(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["agemat"] = 200
        self.assertIn("E_AGEMAT_TOO_LARGE", codes(spec))

    def test_k_up_missing(self) -> None:
        """实测：按文档签名默认调用会在 `if (kdef$up != k$up)` 处崩溃。"""
        spec = copy.deepcopy(GOOD)
        spec["k"] = {"low": 100, "up": None, "tol": 0.01, "permax": 1000}
        self.assertIn("E_K_UPPER_REQUIRED", codes(spec))

    def test_k_block_missing_entirely(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec.pop("k")
        self.assertIn("E_K_BOUNDS_MISSING", codes(spec))

    def test_k_upper_below_max_catch(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["catch"] = [1.0] * 108 + [50000.0]
        spec["k"]["up"] = 15000
        self.assertIn("E_K_UPPER_BOUND", codes(spec))

    def test_nsims_too_small(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["nsims"] = 20
        self.assertIn("E_NSIMS_TOO_SMALL", codes(spec))

    def test_depletion_prior_missing(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec.pop("btk")
        self.assertIn("E_DEPLETION_PRIOR_MISSING", codes(spec))

    def test_length_mismatch(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["catch"] = spec["catch"][:-1]
        self.assertIn("E_LENGTH_MISMATCH", codes(spec))

    def test_catch_na(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["catch"][5] = None
        self.assertIn("E_CATCH_NA", codes(spec))

    def test_duplicate_year(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["year"][10] = spec["year"][9]
        self.assertIn("E_YEAR_DUPLICATE", codes(spec))

    def test_unsorted_year(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["year"] = list(reversed(spec["year"]))
        self.assertIn("E_YEAR_UNSORTED", codes(spec))


class TestGuardFlagsWithoutBlocking(unittest.TestCase):
    def test_uniform_depletion_prior_is_flagged_not_blocked(self) -> None:
        """unif(0,1) 能跑，但等于没有先验——必须打标，不能当正常输入。"""
        spec = copy.deepcopy(GOOD)
        spec["btk"] = {"dist": "unif", "low": 0, "up": 1, "mean": 0, "sd": 0, "refyr": 2009}
        b, f = V.gate(issues(spec))
        self.assertEqual(b, [])
        self.assertIn("E_DEPLETION_PRIOR_ABSENT", {i["code"] for i in f})

    def test_narrow_beta_is_not_flagged(self) -> None:
        spec = copy.deepcopy(GOOD)
        b, f = V.gate(issues(spec))
        self.assertEqual((b, f), ([], []))

    def test_year_gap_is_flagged(self) -> None:
        spec = copy.deepcopy(GOOD)
        spec["year"] = spec["year"][:50] + spec["year"][51:]
        spec["catch"] = spec["catch"][:50] + spec["catch"][51:]
        self.assertIn("E_YEAR_GAP", codes(spec))


def fake_rows(n: int = 3, **over) -> list[dict]:
    """构造一组满足全部恒等式的接受样本，用于反证检查本身有效。"""
    rows = []
    for i in range(n):
        r = {"ll": 1.0, "FmsyM": 0.8, "BtK": 0.1 + 0.01 * i, "BmsyK": 0.4,
             "M": 0.055, "K": 6000.0, "Fmsy": 0.8 * 0.055, "Umsy": 0.04,
             "MSY": 100.0, "Bmsy": 6000.0 * 0.4, "BT1": 6000.0 * (0.1 + 0.01 * i),
             "n": 1.2, "g": 5.0, "B1K": 0.5}
        r["Brefyr"] = r["BT1"]
        r["OFLT1"] = r["Umsy"] * r["BT1"]
        r.update(over)
        rows.append(r)
    return rows


class TestIdentityCheckIsNotVacuous(unittest.TestCase):
    def test_clean_rows_pass(self) -> None:
        out = V.check_identities(fake_rows())
        self.assertTrue(out["ok"], out)

    def test_swapped_of_column_is_caught(self) -> None:
        """把 OFLT1 换成 BT1（末列与 OFL 列混用）必须被抓。"""
        rows = fake_rows()
        for r in rows:
            r["OFLT1"] = r["BT1"]
        out = V.check_identities(rows)
        self.assertFalse(out["ok"])
        self.assertFalse(out["checks"]["OFL_eq_Umsy_times_BT1"]["pass"])

    def test_wrong_BmsyK_column_is_caught(self) -> None:
        rows = fake_rows()
        for r in rows:
            r["Bmsy"] = r["K"] * r["B1K"]
        out = V.check_identities(rows)
        self.assertFalse(out["checks"]["Bmsy_eq_K_times_BmsyK"]["pass"])

    def test_depletion_mismatch_is_caught(self) -> None:
        rows = fake_rows()
        for r in rows:
            r["Brefyr"] = r["K"] * (r["BtK"] + 0.1)
        out = V.check_identities(rows)
        self.assertFalse(out["checks"]["Brefyr_depletion_vs_BtK"]["pass"])

    def test_empty_sample_fails_loudly(self) -> None:
        out = V.check_identities([])
        self.assertFalse(out["ok"])
        self.assertIn("reason", out)


class TestPriorEchoDetectsSilentSubstitution(unittest.TestCase):
    def base(self) -> dict:
        return {
            "priors": {
                "btk": {"dist": "beta", "low": 0.01, "up": 0.99, "mean": 0.1, "sd": 0.1, "refyr": 2009},
                "fmsym": {"dist": "lnorm", "low": 0.1, "up": 2, "mean": -0.223, "sd": 0.2},
                "bmsyk": {"dist": "beta", "low": 0.05, "up": 0.95, "mean": 0.4, "sd": 0.05},
                "M": {"dist": "lnorm", "low": 0.001, "up": 1, "mean": -2.9, "sd": 0.4},
                "b1k": {"dist": "unif", "low": 0, "up": 1, "mean": 0, "sd": 0},
            },
            "echo_initial": {
                "Fmsy/M": {"Distr": "lnorm", "Lower": "0.1", "Upper": "2", "Mean": "-0.223", "SD": "0.2"},
                "Br/K": {"Distr": "beta", "Lower": "0.01", "Upper": "0.99", "Mean": "0.1", "SD": "0.1"},
                "Bmsy/K": {"Distr": "beta", "Lower": "0.05", "Upper": "0.95", "Mean": "0.4", "SD": "0.05"},
                "M": {"Distr": "lnorm", "Lower": "0.001", "Upper": "1", "Mean": "-2.9", "SD": "0.4"},
                "refyr": {"Distr": None, "Lower": "2009", "Upper": None, "Mean": None, "SD": None},
                "B1/K": {"Distr": "unif", "Lower": "0", "Upper": "1", "Mean": "0", "SD": "0"},
            },
        }

    def test_clean_echo_passes(self) -> None:
        self.assertTrue(V.check_prior_echo(self.base())["ok"])

    def test_mean_substitution_is_caught(self) -> None:
        used = self.base()
        used["echo_initial"]["Br/K"]["Mean"] = "0.5"
        out = V.check_prior_echo(used)
        self.assertFalse(out["ok"])
        self.assertTrue(any(m["field"] == "mean" for m in out["mismatches"]))

    def test_dist_substitution_is_caught(self) -> None:
        """写错字段名会让 dbsra 静默用默认 unif，而不是报错。"""
        used = self.base()
        used["echo_initial"]["Br/K"]["Distr"] = "unif"
        out = V.check_prior_echo(used)
        self.assertFalse(out["ok"])

    def test_refyr_substitution_is_caught(self) -> None:
        used = self.base()
        used["echo_initial"]["refyr"]["Lower"] = "2008"
        out = V.check_prior_echo(used)
        self.assertFalse(out["ok"])

    def test_missing_row_is_caught(self) -> None:
        used = self.base()
        used["echo_initial"].pop("M")
        self.assertFalse(V.check_prior_echo(used)["ok"])


@unittest.skipUnless((EVID / "validation_run.json").exists(), "DB-SRA 证据尚未生成")
class TestShippedEvidence(unittest.TestCase):
    def setUp(self) -> None:
        self.run = json.loads((EVID / "validation_run.json").read_text(encoding="utf-8"))
        self.key = json.loads((EVID / "official" / "key_quantities.json").read_text(encoding="utf-8"))
        self.used = json.loads((EVID / "official" / "input_used.json").read_text(encoding="utf-8"))

    def test_result_is_pass(self) -> None:
        self.assertEqual(self.run["result"], "pass")

    def test_all_five_outputs_byte_identical(self) -> None:
        for name, info in self.run["reproducible"].items():
            self.assertTrue(info["identical"], name)

    def test_identities_all_pass(self) -> None:
        self.assertTrue(self.run["identities"]["ok"])
        for name, c in self.run["identities"]["checks"].items():
            self.assertTrue(c["pass"], name)

    def test_prior_echo_clean(self) -> None:
        self.assertTrue(self.run["prior_echo"]["ok"], self.run["prior_echo"])

    def test_prefix_consistency(self) -> None:
        pc = self.run["prefix_consistency"]
        self.assertIsNotNone(pc, "前缀一致性没跑")
        self.assertTrue(pc["ok"])
        self.assertEqual(pc["max_abs_diff"], 0.0)

    def test_side_effect_rows_match_sim_count(self) -> None:
        side = self.run["side_effects"]
        self.assertTrue(side["ok"])
        self.assertEqual(side["biotraj_rows"], side["expected_rows"])

    def test_shipped_input_reproduces_clean_echo(self) -> None:
        self.assertTrue(V.check_prior_echo(self.used)["ok"])

    def test_official_priors_match_script_constants(self) -> None:
        """validate_dbsra.py 里的 OFFICIAL_PRIORS 必须与提交的产物一致。"""
        p = self.used["priors"]
        self.assertEqual(p["btk"]["mean"], V.OFFICIAL_PRIORS["btk"]["mean"])
        self.assertEqual(p["btk"]["refyr"], V.OFFICIAL_PRIORS["btk"]["refyr"])
        self.assertEqual(p["M"]["mean"], V.OFFICIAL_PRIORS["M"]["mean"])
        self.assertEqual(self.used["agemat"], V.OFFICIAL_PRIORS["agemat"])

    def test_machine_readable_files_are_ascii(self) -> None:
        for name in ("key_quantities.json", "diagnostics.json", "input_used.json"):
            text = (EVID / "official" / name).read_text(encoding="utf-8")
            bad = sorted({ch for ch in text if ord(ch) > 127})
            self.assertFalse(bad, f"{name} 含非 ASCII 字符: {bad[:5]}")

    def test_accept_rate_is_reported_and_plausible(self) -> None:
        meta = self.key["_meta"]
        self.assertGreater(meta["n_accepted"], 100)
        self.assertTrue(0.0 < meta["accept_rate"] < 1.0)


if __name__ == "__main__":
    unittest.main()
