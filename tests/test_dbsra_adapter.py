#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA 适配器测试。

分两块：
1. 输入校验 —— 每条规则都要能拦住坏输入，同时要有一条反证（好输入必须放行），
   否则「全拦」也能让所有断言通过。
2. 产物提取 —— 直接拿归档的真实证据（models/dbsra/validation/evidence/official/）
   构造 RunArtifact，不跑 R。这样测试不依赖本机能否执行 fishmethods，
   但它测的仍是真产物，不是手搓的夹具。

运行：python -m unittest tests.test_dbsra_adapter -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.dbsra_adapter import DbsraAdapter, DbsraInput  # noqa: E402
from core.assessment_adapter import RunArtifact  # noqa: E402

OFFICIAL = ROOT / "models" / "dbsra" / "validation" / "evidence" / "official"

# cowcod 的形状：109 年、整数年、渔获在 0.x~326 之间。
YEARS = list(range(1900, 2009))


def good(**over) -> DbsraInput:
    """一份能通过全部校验的输入。所有坏输入用例都在它的基础上改一处。"""
    base = dict(
        year=YEARS,
        catch=[100.0 + i % 7 for i in range(len(YEARS))],
        agemat=11,
        refyr=2009,
        depletion_prior={"dist": "beta", "low": 0.01, "up": 0.99, "mean": 0.1, "sd": 0.1},
        natural_mortality={"dist": "lnorm", "low": 0.001, "up": 1, "mean": -2.9, "sd": 0.4},
        k_bounds={"low": 100, "up": 15000},
        nsims=2000,
        seed=20260101,
    )
    base.update(over)
    return DbsraInput(**base)


class AdapterFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        # autodiscover=False + rscript=None：不碰 R，校验逻辑与解释器无关
        self.ad = DbsraAdapter(self.tmp.name, rscript=None, autodiscover=False)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def blocking(self, data: DbsraInput) -> list[str]:
        return [i.rule_id for i in self.ad.validate_input(data) if i.severity == "block"]

    def warns(self, data: DbsraInput) -> list[str]:
        return [i.rule_id for i in self.ad.validate_input(data) if i.severity == "warn"]


class ValidateInputTest(AdapterFixture):
    def test_good_input_passes(self) -> None:
        """反证：好输入必须零阻断。没有这条，「全拦」也能让下面所有用例通过。"""
        self.assertEqual(self.blocking(good()), [], f"好输入被判阻断: {self.ad.validate_input(good())}")
        self.assertNotIn("E_DEPLETION_PRIOR_ABSENT", self.warns(good()))

    # ---------------- 结构 ----------------
    def test_length_mismatch_blocks(self) -> None:
        self.assertIn("E_LENGTH_MISMATCH", self.blocking(good(catch=[1.0] * 10)))

    def test_empty_input_blocks(self) -> None:
        self.assertIn("E_EMPTY_INPUT", self.blocking(good(year=[], catch=[])))

    # ---------------- 年份（R03 的同类问题） ----------------
    def test_year_gap_blocks(self) -> None:
        years = [y for y in YEARS if y not in (1950, 1951)]
        data = good(year=years, catch=[100.0] * len(years))
        self.assertIn("E_YEAR_GAP", self.blocking(data), "断档会被当成相邻年，必须拦")

    def test_duplicate_year_blocks(self) -> None:
        years = YEARS[:-1] + [YEARS[-2]]
        data = good(year=years, catch=[100.0] * len(years))
        self.assertIn("E_YEAR_DUP", self.blocking(data))

    def test_non_integer_year_blocks(self) -> None:
        years = [float(y) for y in YEARS]
        data = good(year=years, catch=[100.0] * len(years))
        self.assertIn("E_YEAR_NOT_INT", self.blocking(data))

    # ---------------- 渔获 ----------------
    def test_missing_catch_blocks(self) -> None:
        catch = [100.0] * len(YEARS)
        catch[5] = None
        self.assertIn("E_CATCH_MISSING", self.blocking(good(catch=catch)))

    def test_negative_catch_blocks(self) -> None:
        catch = [100.0] * len(YEARS)
        catch[3] = -1.0
        self.assertIn("E_CATCH_INVALID", self.blocking(good(catch=catch)))

    def test_all_zero_catch_blocks(self) -> None:
        self.assertIn("E_CATCH_ALL_ZERO", self.blocking(good(catch=[0.0] * len(YEARS))))

    def test_short_series_is_warning_not_block(self) -> None:
        """短序列能跑，只是结论几乎完全由先验决定——所以是 warn。"""
        data = good(year=YEARS[:15], catch=[100.0] * 15)
        self.assertIn("E_SERIES_SHORT", self.warns(data))
        self.assertNotIn("E_SERIES_SHORT", self.blocking(data))

    # ---------------- agemat（R05） ----------------
    def test_missing_agemat_blocks(self) -> None:
        """R05：传 NULL 不报错但静默去掉滞后项（OFL +8%）。所以必须阻断。"""
        self.assertIn("E_AGEMAT_MISSING", self.blocking(good(agemat=None)))

    def test_negative_agemat_blocks(self) -> None:
        self.assertIn("E_AGEMAT_INVALID", self.blocking(good(agemat=-1)))

    def test_agemat_longer_than_series_blocks(self) -> None:
        self.assertIn("E_AGEMAT_TOO_LARGE", self.blocking(good(agemat=200)))

    # ---------------- refyr（R03） ----------------
    def test_refyr_before_first_year_blocks(self) -> None:
        self.assertIn("E_REFYR_OUT_OF_RANGE", self.blocking(good(refyr=1899)))

    def test_refyr_beyond_max_plus_one_blocks(self) -> None:
        self.assertIn("E_REFYR_OUT_OF_RANGE", self.blocking(good(refyr=2010)))

    def test_refyr_at_max_plus_one_passes(self) -> None:
        self.assertNotIn("E_REFYR_OUT_OF_RANGE", self.blocking(good(refyr=2009)))
        self.assertNotIn("E_REFYR_OUT_OF_RANGE", self.blocking(good(refyr=2008)))

    def test_missing_refyr_defaults_with_info(self) -> None:
        issues = self.ad.validate_input(good(refyr=None))
        info = [i for i in issues if i.rule_id == "I_REFYR_DEFAULTED"]
        self.assertEqual(len(info), 1, "缺 refyr 应按序列末端处理并明确告知")
        self.assertEqual(info[0].severity, "info")

    # ---------------- k 的界（R04） ----------------
    def test_k_upper_below_max_catch_blocks(self) -> None:
        data = good(k_bounds={"low": 100, "up": 50})
        self.assertIn("E_K_UPPER_BELOW_MAX_CATCH", self.blocking(data))

    def test_k_bounds_inverted_blocks(self) -> None:
        self.assertIn("E_K_BOUNDS_INVERTED", self.blocking(good(k_bounds={"low": 9000, "up": 100})))

    def test_k_lower_non_positive_blocks(self) -> None:
        self.assertIn("E_K_LOWER_INVALID", self.blocking(good(k_bounds={"low": 0, "up": 15000})))

    def test_k_unknown_field_blocks(self) -> None:
        """写错字段名会被静默忽略，等于界没设——必须拦。"""
        self.assertIn("E_K_UNKNOWN_FIELD", self.blocking(good(k_bounds={"low": 100, "upp": 15000})))

    # ---------------- 先验（R02 / R07 的上游） ----------------
    def test_missing_depletion_prior_warns_not_blocks(self) -> None:
        """R02：缺耗竭先验不阻断（模型能跑），但必须 warn——它会让 OFL 大 3.25 倍。"""
        data = good(depletion_prior=None)
        self.assertIn("E_DEPLETION_PRIOR_ABSENT", self.warns(data))
        self.assertNotIn("E_DEPLETION_PRIOR_ABSENT", self.blocking(data))

    def test_depletion_out_of_unit_range_blocks(self) -> None:
        data = good(depletion_prior={"dist": "beta", "mean": 0.1, "sd": 0.1, "low": 0.01, "up": 1.5})
        self.assertIn("E_DEPLETION_RANGE", self.blocking(data))

    def test_prior_unknown_field_blocks(self) -> None:
        data = good(depletion_prior={"dist": "beta", "low": 0.01, "up": 0.99,
                                     "mean": 0.1, "sd": 0.1, "refye": 2009})
        self.assertIn("E_PRIOR_UNKNOWN_FIELD", self.blocking(data))

    def test_prior_bad_distribution_blocks(self) -> None:
        data = good(natural_mortality={"dist": "lognormal", "mean": -2.9, "sd": 0.4})
        self.assertIn("E_PRIOR_BAD_DIST", self.blocking(data))

    def test_prior_inverted_range_blocks(self) -> None:
        data = good(fmsym={"dist": "lnorm", "low": 2, "up": 0.1, "mean": -0.223, "sd": 0.2})
        self.assertIn("E_PRIOR_EMPTY_RANGE", self.blocking(data))

    def test_zero_sd_prior_warns(self) -> None:
        """sd=0 把先验退化成点估计，能跑但等于换了一个模型。"""
        data = good(natural_mortality={"dist": "lnorm", "low": 0.001, "up": 1, "mean": -2.9, "sd": 0})
        self.assertIn("E_PRIOR_ZERO_SD", self.warns(data))

    # ---------------- 模拟设置（R06） ----------------
    def test_seed_must_be_int(self) -> None:
        self.assertIn("E_SEED_MISSING", self.blocking(good(seed=None)))

    def test_small_nsims_warns(self) -> None:
        self.assertIn("E_NSIMS_SMALL", self.warns(good(nsims=50)))


class ExtractResultsTest(unittest.TestCase):
    """用归档的真实产物，不跑 R。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ad = DbsraAdapter(self.tmp.name, rscript=None, autodiscover=False)
        self.artifact = RunArtifact("test-trace", OFFICIAL, 0, 0.0)
        self.res = self.ad.extract_results(self.artifact)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_passes_output_schema(self) -> None:
        import jsonschema
        schema = json.loads((ROOT / "schemas" / "output.schema.json").read_text(encoding="utf-8"))
        errs = list(jsonschema.Draft7Validator(schema).iter_errors(self.res))
        self.assertEqual(errs, [], f"真实产物未过输出契约: {[e.message for e in errs]}")

    def test_matches_archived_key_quantities(self) -> None:
        key = json.loads((OFFICIAL / "key_quantities.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(self.res["quantities"]["management"]["OFL"]["value"],
                               key["OFL"]["median"], places=6)

    def test_interval_is_prior_quantile_not_confidence(self) -> None:
        """R07：没有似然就没有覆盖率，语义只能是先验分位数。"""
        pol = self.res["limitations"]["interval_semantics"]
        self.assertEqual(pol["semantics"], "prior_quantile")
        self.assertFalse(pol["calibrated"])
        self.assertTrue(any("置信" in s for s in self.res["limitations"]["must_not_say"]))

    def test_acceptance_is_reported(self) -> None:
        """R08：接受率是结论的一部分，不能只放在诊断附件里。"""
        acc = self.res["acceptance"]
        key = json.loads((OFFICIAL / "key_quantities.json").read_text(encoding="utf-8"))["_meta"]
        self.assertEqual(acc["n_accepted"], key["n_accepted"])
        self.assertAlmostEqual(acc["accept_rate"], key["accept_rate"], places=6)
        self.assertIn("不是中性筛子", acc["note"])

    def test_limitations_point_at_real_fields(self) -> None:
        """接上台账才发现 dbsra 的限制一条都没指向数字；这里锁住修正后的结果。"""
        run_scope = {x["limitation_id"]: x for x in self.res["limitations"]["run_scope"]}
        self.assertIn("L01", run_scope)
        self.assertIn("/quantities/management/OFL", run_scope["L01"]["affected_fields"],
                      "L01（先验决定结论）必须挂在 OFL 上")

    def test_every_limitation_lands_exactly_once(self) -> None:
        ledger_ids = {l.limitation_id for l in self.ad._ledger.limitations}
        placed = ([x["limitation_id"] for x in self.res["limitations"]["run_scope"]]
                  + [x["limitation_id"] for x in self.res["limitations"]["model_scope"]])
        self.assertEqual(sorted(placed), sorted(ledger_ids), "有局限既没进 run_scope 也没进 model_scope")
        self.assertEqual(len(placed), len(set(placed)), "同一条局限被放进了两个作用域")

    def test_data_source_is_recorded(self) -> None:
        """溯源必须能回答「这份产物是拿哪份数据跑的」。"""
        self.assertIn("data_source", self.res["provenance"])
        self.assertIsNotNone(self.res["provenance"]["data_source"])
        self.assertIsNotNone(self.res["provenance"]["seed"])


class DiagnoseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ad = DbsraAdapter(self.tmp.name, rscript=None, autodiscover=False)
        self.artifact = RunArtifact("test-trace", OFFICIAL, 0, 0.0)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_archived_evidence_is_usable(self) -> None:
        diag = self.ad.diagnose(self.artifact)
        self.assertEqual(diag["failed_items"], [], f"归档证据未通过诊断: {diag['items']}")
        self.assertTrue(diag["usable"])

    def test_boundary_share_uses_ratio_not_max(self) -> None:
        """判据是「贴界样本比例」，不是「max(K) 是否等于 k.up」。

        第一版按最大值判，结果 k.up=15000 与 32554 都判失败——因为 K 反解的可行域上界
        就是 k.up，极少样本落在边界上时 max(K) 必然等于它。这个诊断项因此变成永远失败。
        """
        diag = self.ad.diagnose(self.artifact)
        item = diag["items"]["k_boundary_share"]
        self.assertIn("share_at_bound", item["value"])
        self.assertLessEqual(item["value"]["share_at_bound"], 0.01)
        self.assertTrue(item["pass"])

    def test_diagnose_does_not_claim_scientific_validity(self) -> None:
        """能跑完不等于结论接近真值，这段话必须出现在结论里。"""
        diag = self.ad.diagnose(self.artifact)
        self.assertIn("先验", diag["note"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
