#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WHAM 的台账 / 证据 / 适配器契约测试（不依赖 R 运行）。

守的是这一轮实测出来的六条「不报错只出错」，以及台账与证据的一致性：

1. **标量与向量混用**：rep$Fbar 是 n_years×3 的矩阵，当向量读会得到 132 个值；
2. **按名字取标准误**：sdrep$sd 全部无名，取出来是长度 0 而不是报错；
3. **拿错参数向量**：last.par.best 处的目标函数值是 opt$par 的 3 倍；
4. **把没区间说成有区间**：Recruitment 没有 ADREPORT，产物里必须是 null；
5. **同名不同名义**：WHAM 用 1.96、SAM 用 2，跨模型比宽度前要换算；
6. **台账与证据脱节**：validation.yaml 的 expected 值必须与证据文件逐项对得上。

第 6 条是本文件的主线：`status: pass` 是人的判断，而 expected 里的数字可以被机器核对。
两者不一致时，说明台账在描述一次不存在的运行。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / "models" / "wham" / "validation" / "evidence" / "official"
KEY = EVID / "key_quantities.json"
DIAG = EVID / "diagnostics.json"
UPSTREAM = EVID / "upstream_check.json"
VAL = ROOT / "models" / "wham" / "validation.yaml"
MODEL = ROOT / "models" / "wham" / "model.yaml"
REG = ROOT / "registry" / "models.yaml"
PROFILE = ROOT / "library" / "selection" / "profiles" / "age_structured.yaml"
R_SCRIPT = ROOT / "models" / "wham" / "reference" / "wham_fit.R"
ADAPTER = ROOT / "adapters" / "wham_adapter.py"

import yaml  # noqa: E402


class WhamEvidenceTest(unittest.TestCase):
    """证据文件自身的形状与数值。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.key = json.loads(KEY.read_text(encoding="utf-8"))
        cls.diag = json.loads(DIAG.read_text(encoding="utf-8"))
        cls.up = json.loads(UPSTREAM.read_text(encoding="utf-8"))

    def test_objective_recomputed_matches(self) -> None:
        """目标函数必须能用 opt$par 复算回来。

        差得远说明取的是 last.par.best（实测会差 3 倍，7774.5 vs 2495.99）。
        这条是全文件最该守的：它一旦失效，后面所有「与上游一致」都没有意义。
        """
        self.assertEqual(self.diag["objective_abs_diff"], 0.0)
        self.assertAlmostEqual(
            self.diag["objective"], self.diag["objective_recomputed"], places=9
        )

    def test_converged_with_usable_hessian(self) -> None:
        self.assertEqual(self.diag["convergence"], 0)
        self.assertTrue(self.diag["pd_hess"])
        self.assertLess(self.diag["gradient_max_abs"], 1e-8)

    def test_newton_flag_recorded_but_not_treated_as_failure(self) -> None:
        """newton 失败是官方示例也会出现的现象，必须被记录而不能当成失败。

        如果哪天证据里 newton_converged 变成 True 就没这条意义了；
        真正要守的是「它存在且被单独报告」——所以断言字段存在即可。
        """
        self.assertIn("newton_converged", self.diag)
        self.assertIsInstance(self.diag["newton_converged"], bool)

    def test_fbar_matrix_shape_recorded(self) -> None:
        """Fbar 是矩阵不是向量：44 年 × 3 列，且三列相同。"""
        self.assertEqual(self.diag["fbar_matrix_columns"], 3)
        self.assertTrue(self.diag["fbar_columns_identical"])
        fbar = self.key["series"]["fbar"]["records"]
        self.assertEqual(len(fbar), self.diag["n_years"])

    def test_series_lengths_equal_years(self) -> None:
        n = self.diag["n_years"]
        for name in ("ssb", "fbar", "recruitment", "catch"):
            self.assertIn(name, self.key["series"], f"{name} 缺失")
            self.assertEqual(len(self.key["series"][name]["records"]), n, name)

    def test_recruitment_has_no_interval(self) -> None:
        """Recruitment 没有 ADREPORT，区间必须是 null。

        填点估计当零宽度区间是最恶劣的一种「看起来有 uncertainty」。
        """
        last = self.key["series"]["recruitment"]["records"][-1]
        self.assertIsNone(last["low"])
        self.assertIsNone(last["high"])
        self.assertIn("no ADREPORT", self.diag["recruitment_note"])

    def test_ssb_and_fbar_have_intervals(self) -> None:
        for name in ("ssb", "fbar"):
            last = self.key["series"][name]["records"][-1]
            self.assertIsNotNone(last["low"], name)
            self.assertIsNotNone(last["high"], name)
            self.assertLess(last["low"], last["estimate"], name)
            self.assertLess(last["estimate"], last["high"], name)

    def test_upstream_aic_matched(self) -> None:
        """与上游 vignette 存档的 m1 是同一个解。"""
        self.assertTrue(self.up["compared"])
        self.assertLessEqual(self.up["aic_abs_diff"], 0.05)
        # AIC = 2*(objective + n_fixed_params)，这个恒等式解释了对上的原因
        expected = 2 * (self.diag["objective"] + self.diag["n_fixed_params"])
        self.assertAlmostEqual(self.up["our_aic"], expected, places=6)


class WhamLedgerTest(unittest.TestCase):
    """台账与证据必须说同一件事。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.val = yaml.safe_load(VAL.read_text(encoding="utf-8"))
        cls.model = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
        cls.key = json.loads(KEY.read_text(encoding="utf-8"))
        cls.diag = json.loads(DIAG.read_text(encoding="utf-8"))

    def test_reference_example_matches_evidence(self) -> None:
        exp = {e["metric"]: e["value"] for e in self.val["reference_example"]["expected"]}
        self.assertAlmostEqual(exp["objective"], self.diag["objective"], places=6)
        self.assertAlmostEqual(exp["aic"], self.diag["aic"], places=6)
        self.assertEqual(exp["n_fixed_params"], self.diag["n_fixed_params"])
        ssb_last = self.key["series"]["ssb"]["records"][-1]["estimate"]
        self.assertAlmostEqual(exp["ssb_terminal_2016"], ssb_last, places=6)
        fbar_last = self.key["series"]["fbar"]["records"][-1]["estimate"]
        self.assertAlmostEqual(exp["fbar_terminal_2016"], fbar_last, places=9)

    def test_overall_status_is_l1_while_forward_pending(self) -> None:
        """L2 的门槛项还是 pending，就不能是 l2。"""
        checks = {c["check_id"]: c for c in self.val["checks"]}
        fwd = checks["forward_interval_calibration"]
        self.assertEqual(fwd["status"], "pending")
        self.assertTrue(fwd["gating"])
        self.assertEqual(self.val["overall_status"], "l1_software_repro")

    def test_every_gating_check_passed_except_forward(self) -> None:
        for c in self.val["checks"]:
            if c["gating"] and c["status"] != "pending":
                self.assertEqual(c["status"], "pass", c["check_id"])

    def test_rules_reference_existing_files(self) -> None:
        """每条规则的 machine_check 至少要指向一个真实存在的路径。

        写法形如 `models/wham/reference/wham_fit.R（说明文字）` 或
        `adapters/x.py::test_y`，所以不能用 split("/") 硬切——用正则抓「看起来像
        仓库内路径」的第一段，避免把中文括号一起当成文件名（第一版就是这么错的）。
        """
        import re

        pat = re.compile(r"([A-Za-z0-9_./-]+\.(?:py|R|yaml|json|md))")
        for rule in self.model["applicability_rules"]:
            mc = rule["machine_check"]
            self.assertTrue(mc, rule["rule_id"])
            hits = pat.findall(mc)
            self.assertTrue(hits, f"{rule['rule_id']} 的 machine_check 不含任何可识别的文件路径")
            existing = [h for h in hits if (ROOT / h).exists()]
            self.assertTrue(
                existing,
                f"{rule['rule_id']} 指向的文件都不存在：{hits}",
            )

    def test_limitation_tokens_are_from_vocabulary(self) -> None:
        """known_limitations 的 affects 必须在受控词表内。

        不在词表里的 token 会被 LimitationLedger 静默丢掉（它能 load 成功，
        但那条限制不会出现在产物里）——那等于写了等于没写。
        """
        import sys
        sys.path.insert(0, str(ROOT))
        from core.limitations import FIELD_TOKENS, MODEL_CLAIM_TOKENS, OUTPUT_USE_TOKENS

        allowed = set(FIELD_TOKENS) | set(OUTPUT_USE_TOKENS) | set(MODEL_CLAIM_TOKENS)
        for lim in self.model["known_limitations"]:
            for tok in lim["affects"]:
                self.assertIn(tok, allowed, f"{lim['limitation_id']} 的 {tok} 不在词表")

    def test_interval_policy_registered(self) -> None:
        import sys
        sys.path.insert(0, str(ROOT))
        from core.limitations import INTERVAL_POLICIES

        self.assertIn("wham", INTERVAL_POLICIES)
        pol = INTERVAL_POLICIES["wham"]
        self.assertEqual(pol.semantics, "confidence")
        self.assertFalse(pol.calibrated, "没做覆盖率校准就不能标 calibrated")


class WhamSelectionTest(unittest.TestCase):
    def test_profile_is_tested_here(self) -> None:
        doc = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
        prof = next(p for p in doc["profiles"] if p["model_id"] == "wham")
        self.assertEqual(prof["provenance"], "tested_here")
        self.assertEqual(prof["confidence"], "high")
        self.assertIn("models/wham/validation.yaml", prof["evidence"])

    def test_registry_matches(self) -> None:
        doc = yaml.safe_load(REG.read_text(encoding="utf-8"))
        models = doc["models"] if isinstance(doc, dict) and "models" in doc else doc
        m = next(x for x in models if x["model_id"] == "wham")
        self.assertEqual(m["execution_status"], "runs_example")
        self.assertEqual(m["validation_status"], "l1_software_repro")
        self.assertFalse(m["agent_ready"])
        self.assertEqual(m["execution"]["status"], "tested")
        self.assertTrue((ROOT / m["execution"]["adapter"]).exists())
        self.assertTrue((ROOT / m["execution"]["entrypoint"]).exists())

    def test_version_pin_is_honest_about_missing_commit(self) -> None:
        """没有 commit 就必须写成 tarball-sha256，不能编一个 sha 冒充。"""
        doc = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
        pin = doc["version_pin"]
        self.assertTrue(pin["commit"].startswith("tarball-sha256:"))
        self.assertEqual(len(pin["commit"].split(":", 1)[1]), 64)


class WhamAdapterInputTest(unittest.TestCase):
    """适配器在启动 R 之前必须拦住的四类输入。"""

    @classmethod
    def setUpClass(cls) -> None:
        import sys
        sys.path.insert(0, str(ROOT))
        from adapters.wham_adapter import WhamAdapter, WhamInput

        cls.input = WhamInput
        cls.adapter = WhamAdapter(ROOT / ".scratch" / "wham_test_runs")

    def codes(self, data) -> set[str]:
        return {i.rule_id for i in self.adapter.validate_input(data)}

    def test_official_ok(self) -> None:
        self.assertEqual(self.codes(self.input(official=True)), set())

    def test_directory_rejected(self) -> None:
        """SAM 的输入是目录，WHAM 是单个文件——这条最容易顺着习惯踩。"""
        d = ROOT / "models" / "wham"
        self.assertIn("E_INPUT_IS_DIR", self.codes(self.input(official=False, dat_path=str(d))))

    def test_rdata_rejected(self) -> None:
        p = ROOT / ".scratch" / "fake.RData"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x")
        try:
            self.assertIn("E_WRONG_FORMAT", self.codes(self.input(official=False, dat_path=str(p))))
        finally:
            p.unlink(missing_ok=True)

    def test_missing_file_rejected(self) -> None:
        p = ROOT / ".scratch" / "nope.dat"
        self.assertIn("E_FILE_MISSING", self.codes(self.input(official=False, dat_path=str(p))))

    def test_empty_file_rejected(self) -> None:
        p = ROOT / ".scratch" / "empty.dat"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
        try:
            self.assertIn("E_FILE_EMPTY", self.codes(self.input(official=False, dat_path=str(p))))
        finally:
            p.unlink(missing_ok=True)

    def test_ambiguous_input_rejected(self) -> None:
        p = ROOT / ".scratch" / "x.dat"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
        try:
            self.assertIn("E_INPUT_AMBIGUOUS",
                          self.codes(self.input(official=True, dat_path=str(p))))
        finally:
            p.unlink(missing_ok=True)


class WhamAdapterDiagnosisTest(unittest.TestCase):
    """诊断判据本身要能给出正确结论，而不是恒真。"""

    @classmethod
    def setUpClass(cls) -> None:
        import sys
        sys.path.insert(0, str(ROOT))
        from adapters.wham_adapter import WhamAdapter

        cls.WhamAdapter = WhamAdapter

    def _diag_with(self, **over) -> dict:
        import tempfile

        from core.assessment_adapter import RunArtifact

        base = {
            "model_id": "wham", "convergence": 0, "convergence_message": "",
            "objective": 2354.0, "objective_abs_diff": 0.0,
            "gradient_max_abs": 1e-12, "pd_hess": True, "sdrep_present": True,
            "newton_converged": False, "aic": 4840.5,
            "upstream_compared": True, "upstream_expected_aic": 4840.5,
            "recruitment_note": "",
        }
        base.update(over)
        tmp = Path(tempfile.mkdtemp())
        (tmp / "diagnostics.json").write_text(json.dumps(base), encoding="utf-8")
        return RunArtifact("t", tmp, 0, 0.1)

    def test_pass_case(self) -> None:
        ad = self.WhamAdapter(ROOT / ".scratch" / "wham_test_runs")
        self.assertEqual(ad.diagnose(self._diag_with())["verdict"], "pass")

    def test_newton_failure_alone_does_not_fail(self) -> None:
        """官方 m1 实测 newton 也失败——它不能单独判失败。"""
        ad = self.WhamAdapter(ROOT / ".scratch" / "wham_test_runs")
        self.assertEqual(ad.diagnose(self._diag_with(newton_converged=False))["verdict"], "pass")

    def test_bad_gradient_fails(self) -> None:
        ad = self.WhamAdapter(ROOT / ".scratch" / "wham_test_runs")
        self.assertEqual(ad.diagnose(self._diag_with(gradient_max_abs=1e-2))["verdict"], "fail")

    def test_non_pd_hessian_fails(self) -> None:
        ad = self.WhamAdapter(ROOT / ".scratch" / "wham_test_runs")
        self.assertEqual(ad.diagnose(self._diag_with(pd_hess=False))["verdict"], "fail")

    def test_parameter_vector_mismatch_fails(self) -> None:
        ad = self.WhamAdapter(ROOT / ".scratch" / "wham_test_runs")
        self.assertEqual(ad.diagnose(self._diag_with(objective_abs_diff=100.0))["verdict"], "fail")

    def test_user_data_without_upstream_does_not_fail(self) -> None:
        """用户数据下没有上游可比，这条不能把每次用户运行都判失败。"""
        ad = self.WhamAdapter(ROOT / ".scratch" / "wham_test_runs")
        art = self._diag_with(upstream_compared=False, upstream_expected_aic=None)
        self.assertEqual(ad.diagnose(art)["verdict"], "pass")


class WhamSourceContractTest(unittest.TestCase):
    """R 脚本里必须保留的几个关键写法。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.src = R_SCRIPT.read_text(encoding="utf-8")

    def test_uses_qnorm_not_two_sd(self) -> None:
        self.assertIn("qnorm(0.975)", self.src)
        self.assertNotIn("2 * ssb_sd", self.src)

    def test_uses_opt_par_not_last_par_best(self) -> None:
        self.assertIn("m$fn(m$opt$par)", self.src)

    def test_ci_from_summary_report(self) -> None:
        self.assertIn('summary(m$sdrep, "report")', self.src)
        # 反向断言：不允许出现「按名字从 sd 取」的写法
        self.assertNotIn("names(m$sdrep$sd) ==", self.src)

    def test_year_axis_built_from_year1(self) -> None:
        self.assertIn("year1", self.src)
        self.assertIn("asap3[[1]]$dat", self.src)

    def test_selectivity_pinned_to_vignette(self) -> None:
        self.assertIn("selectivity_m1", self.src)
        self.assertIn('rep("age-specific", 3)', self.src)


if __name__ == "__main__":
    unittest.main()
