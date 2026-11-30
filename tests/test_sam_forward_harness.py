#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM 正演的契约测试（不依赖 R）。

守的是三类错：

1. **把探针当成实验**。旧探针（forward_feasibility）自证过 `coverage_computed=False`，
   那条契约已随证据一起作废；新证据 `recovery.json` 只允许包含「门」的 6 例，
   不允许出现任何 coverage 字段——一旦出现，说明有人拿它当校准结果引用。
2. **撤回过的结论悄悄回来**。「渔获不携带尺度信息」是在 defpar（初值点）测出来的
   假象（PLAN §5.5），实测拟合点是 +258.4。测试要求 PLAN 保留「作废」标记、
   台账保留「撤回」二字，且证据里不再出现那条敏感性记录。
3. **判定写在人的嘴里**。汇总脚本的覆盖率门槛、二项检验与 Wilson 下界必须能对
   合成数据给出正确判定——否则「门槛写死在代码里」只是句空话。

同时守住台账与证据的一致：validation.yaml 的 status 不能与证据里的实测结果相反。
"""

from __future__ import annotations

import importlib.util
import json
import math
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / "models" / "sam" / "validation" / "evidence" / "forward_harness"
RECOVERY = EVID / "recovery.json"
COVERAGE = EVID / "coverage.json"
OLD_PROBE = ROOT / "models" / "sam" / "validation" / "evidence" / "forward_feasibility" / "probe.json"
PLAN = ROOT / "models" / "sam" / "validation" / "forward" / "PLAN.md"
VAL = ROOT / "models" / "sam" / "validation.yaml"
MODEL = ROOT / "models" / "sam" / "model.yaml"
SUMMARIZER = ROOT / "scripts" / "summarize_sam_coverage.py"

import yaml  # noqa: E402

GATE_RATIO = math.log(1.4)   # PLAN §4.2 R1/R2 的阈值
NOMINAL = 0.9545             # tableit.sam 是 y ± 2 sd


def _load_summarizer():
    spec = importlib.util.spec_from_file_location("summarize_sam_coverage", SUMMARIZER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _case(F, seed, covered=True, pd=True, conv=0, ratio=1.0):
    return {"Fbase": F, "seed": seed, "pd_hess": pd, "convergence": conv,
            "ssb_covered": covered, "fbar_covered": covered,
            "ssb_ratio": ratio, "fbar_ratio": ratio,
            "ssb_terminal": {"sd_log": 0.1}, "fbar_terminal": {"sd_log": 0.1}}


class TestRecoveryEvidence(unittest.TestCase):
    """前置门的证据契约。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not RECOVERY.exists():
            raise unittest.SkipTest("recovery.json 尚未生成")
        cls.doc = json.loads(RECOVERY.read_text(encoding="utf-8"))

    def test_no_coverage_claim(self) -> None:
        """门就是门：这份证据里不许出现 coverage 结论。"""
        self.assertEqual(self.doc["mode"], "recovery")
        for c in self.doc["cases"]:
            self.assertNotIn("ssb_covered", c)

    def test_all_cases_converged_with_hessian(self) -> None:
        for c in self.doc["cases"]:
            self.assertNotIn("error", c)
            self.assertEqual(c["convergence"], 0, c)
            self.assertTrue(c["pd_hess"], c)

    def test_point_estimates_recover_truth(self) -> None:
        for c in self.doc["cases"]:
            for key in ("ssb_ratio", "fbar_ratio"):
                self.assertLess(abs(math.log(c[key])), GATE_RATIO,
                                f"{key} 超出 40%：{c}")

    def test_no_scale_explosion(self) -> None:
        """修正构造后不允许再出现 1e4 倍以上的崩解（旧探针的特征）。"""
        for c in self.doc["cases"]:
            self.assertLess(c["ssb_ratio"], 10.0, c)


class TestRetractionIsPreserved(unittest.TestCase):
    """错误结论必须留痕，而不是删掉了事。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.plan = PLAN.read_text(encoding="utf-8")
        cls.val_text = VAL.read_text(encoding="utf-8")

    def test_plan_marks_the_retracted_inference(self) -> None:
        self.assertIn("作废", self.plan)
        self.assertIn("258.4", self.plan, "撤回必须带上重测的数字，否则只是一句空话")
        self.assertIn("拟合点", self.plan)

    def test_ledger_says_retracted(self) -> None:
        self.assertIn("撤回", self.val_text)

    def test_old_probe_is_not_cited_as_live_evidence(self) -> None:
        val = yaml.safe_load(self.val_text)
        c = {x["check_id"]: x for x in val["checks"]}["forward_harness_feasibility"]
        self.assertNotIn("forward_feasibility/probe.json", c["evidence"])


class TestSummarizerGates(unittest.TestCase):
    """判定必须由代码给出，且对合成数据给出正确结论。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_summarizer()

    def test_wilson_contains_point(self) -> None:
        lo, hi = self.mod.wilson(93, 100)
        self.assertLess(lo, 0.93)
        self.assertGreater(hi, 0.93)
        self.assertLess(lo, 0.90)      # 100 例下 0.93 的下界确实够不到 0.90

    def test_binom_cdf_monotone_and_bounds(self) -> None:
        self.assertAlmostEqual(self.mod.binom_cdf_le(100, 100, 0.9), 1.0, places=9)
        self.assertLess(self.mod.binom_cdf_le(80, 100, NOMINAL),
                        self.mod.binom_cdf_le(95, 100, NOMINAL))

    def test_undercoverage_fails_c1(self) -> None:
        cases = [_case(0.5, i, covered=(i < 80)) for i in range(100)]
        s = self.mod.summarize(cases)
        v = {code: ok for code, _, ok in self.mod.verdicts(s)}
        self.assertFalse(v["C1"])

    def test_nominal_coverage_passes_c1(self) -> None:
        cases = [_case(0.5, i, covered=(i < 95)) for i in range(100)]
        s = self.mod.summarize(cases)
        v = {code: ok for code, _, ok in self.mod.verdicts(s)}
        self.assertTrue(v["C1"])

    def test_pdhess_attrition_fails_c3(self) -> None:
        cases = [_case(0.5, i, pd=(i % 10 != 0)) for i in range(100)]   # 90%
        s = self.mod.summarize(cases)
        v = {code: ok for code, _, ok in self.mod.verdicts(s)}
        self.assertFalse(v["C3"])

    def test_bias_fails_c4(self) -> None:
        cases = [_case(0.5, i, ratio=1.25) for i in range(100)]
        s = self.mod.summarize(cases)
        v = {code: ok for code, _, ok in self.mod.verdicts(s)}
        self.assertFalse(v["C4"])


@unittest.skipUnless(COVERAGE.exists(), "覆盖率证据尚未生成")
class TestCoverageEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads(COVERAGE.read_text(encoding="utf-8"))

    def test_all_replicates_recorded(self) -> None:
        self.assertTrue(self.doc["complete"])
        self.assertEqual(len(self.doc["cases"]), 3 * 100)

    def test_pdhess_rate_reported_not_hidden(self) -> None:
        """pdHess 失败的例必须留在文件里（由汇总脚本剔除并计数），不能删。"""
        bad = [c for c in self.doc["cases"] if c.get("pd_hess") is not True]
        self.assertLessEqual(len(bad), 15, "剔除比例超过 5% 时 C3 应判 fail，不该在证据里被删干净")


class TestLedgerConsistency(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.val = yaml.safe_load(VAL.read_text(encoding="utf-8"))
        cls.model = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
        cls.plan = PLAN.read_text(encoding="utf-8")

    def test_feasibility_check_passes(self) -> None:
        c = {x["check_id"]: x for x in self.val["checks"]}["forward_harness_feasibility"]
        self.assertEqual(c["status"], "pass")
        self.assertFalse(c["gating"])
        self.assertIn("recovery.json", c["evidence"])

    def test_gate_and_coverage_ids_preregistered(self) -> None:
        for cid in ("R1", "R2", "R3", "C1", "C2", "C3", "C4", "C5"):
            self.assertIn(cid, self.plan, f"PLAN 缺少判据 {cid}")
        self.assertIn("0.9545", self.plan)

    def test_status_matches_evidence(self) -> None:
        """台账的状态必须与「拿真实证据跑一遍判据」的结论一致。

        这条防的是最隐蔽的一类漂移：证据变了、结论变了，台账没跟着变
        （或者反过来，台账写 pass 而证据其实判 fail）。
        """
        checks = {x["check_id"]: x for x in self.val["checks"]}
        cov = checks.get("interval_calibration_forward")
        if cov is None or not COVERAGE.exists():
            self.assertEqual(self.val["overall_status"], "l1_software_repro")
            return
        mod = _load_summarizer()
        rows = [c for c in json.loads(COVERAGE.read_text(encoding="utf-8"))["cases"] if c]
        s = mod.summarize(rows)
        failed = [code for code, _, ok in mod.verdicts(s) if not ok]
        self.assertEqual(cov["status"], "fail" if failed else "pass",
                         f"证据判定 {failed or '全部通过'} 与台账 {cov['status']} 不一致")
        if failed:
            self.assertEqual(self.val["overall_status"], "l1_software_repro",
                             "有 gating 判据未过时不得升到 l2")

    def test_limitation_l05_still_documented(self) -> None:
        ids = {l["limitation_id"]: l for l in self.model["known_limitations"]}
        self.assertIn("L05", ids)
        self.assertIn("interval_interpretation", ids["L05"]["affects"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
