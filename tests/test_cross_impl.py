#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跨实现比对（SAM vs WHAM 同数据）的契约测试（不依赖 R 运行）。

守的是这一轮踩出来的四条，每一条都是「不报错只出错」：

1. **判决与数值混用**：pdHess=FALSE 时四个判据仍能算出漂亮的数（本例 C1=0.918、
   C4=0.839 都过线），若 verdict 不写明 inconclusive，下游会把这些数当成一致性结论。
   本文件断言：pdHess 为假时 verdict 必须是 `inconclusive_pdHess` 且 `diagnostic_only` 为真。
2. **秩相关骗人**：C1 过 0.92 而 C2（差分符号一致率）只有 0.53。只报秩相关等于报了一个
   看起来一致、实际转折年全错的故事。本文件断言两者都在结果里，不允许只留一个。
3. **判据阈值两处不同步**：PLAN 里的阈值与脚本里的常量必须一致，否则「跑前定死」失效。
   本文件从 PLAN 的 markdown 表格里读阈值，与 comparison.json 里的 criteria 比对。
4. **转换器把丢数据写成通过**：convert_check.json 的 lossy_items 必须显式列出已知损失，
   且 ok 为真时 checks 里不允许有失败项。

不依赖 R：只读已落盘的 JSON/MD。需要重跑 R 的部分在 test_cross_impl_convert.py 之外
（本轮不引入，因为跑一次转换约 8 秒、一次拟合约 20 秒，放进单测会拖慢全量回归）。
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "models" / "wham" / "validation" / "PLAN_cross_impl_sam.md"
# 证据放在 models/.../evidence/cross_impl/ 而不是 runs/：runs/ 被 .gitignore 覆盖，
# 是「这次跑成什么样」的现场；证据是「跑出来的结论长什么样」，必须随仓库走。
# 两者分开，才不会出现「干净 checkout 上测试全红」或者「测试读的是别人机器上的残留」。
EVID = ROOT / "models" / "wham" / "validation" / "evidence" / "cross_impl"
CMP = EVID / "comparison.json"
CHK = EVID / "convert_check.json"
WHAM_DIAG = EVID / "wham_diagnostics.json"
NOTES = ROOT / "library" / "notes" / "cross-impl-sam-wham.md"


def load(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


class TestPlanCriteriaAreFrozen(unittest.TestCase):
    """判据阈值必须与 PLAN 一致——「跑前定死」靠这个守住。"""

    def test_plan_declares_four_criteria(self):
        text = PLAN.read_text(encoding="utf-8")
        for cid in ("C1", "C2", "C3", "C4"):
            self.assertIn(f"**{cid}**", text, f"PLAN 里缺判据 {cid}")

    def test_thresholds_match_script(self):
        text = PLAN.read_text(encoding="utf-8")
        # 从 markdown 表格行里抠阈值：| **C1** | … | ≥ 0.90 | … |
        found = {}
        for line in text.splitlines():
            m = re.match(r"\|\s*\*\*(C[1-4])\*\*\s*\|(.+)\|", line)
            if not m:
                continue
            cells = [c.strip() for c in m.group(2).split("|")]
            for cell in cells:
                num = re.match(r"^(≥|≤|>=|<=)\s*([0-9.]+)$", cell)
                if num:
                    found[m.group(1)] = float(num.group(2))
        self.assertEqual(set(found), {"C1", "C2", "C3", "C4"}, f"PLAN 里没解析到全部阈值: {found}")
        cmp = load(CMP)
        for cid, thr in found.items():
            self.assertAlmostEqual(
                cmp["criteria"][cid]["threshold"], thr, places=9,
                msg=f"{cid} 的阈值：PLAN={thr} 与 comparison.json="
                    f"{cmp['criteria'][cid]['threshold']} 不一致——判据被事后改过")

    def test_plan_declares_f2_handling(self):
        """§5.1 是这一轮补的处置规则，缺了就等于失败时没有约定。"""
        text = PLAN.read_text(encoding="utf-8")
        self.assertIn("## 5.1", text)
        self.assertIn("inconclusive_pdHess", text)


class TestVerdictDiscipline(unittest.TestCase):
    """判决与数值必须分开，否则漂亮的 C1 会伪装成结论。"""

    def test_verdict_present_and_known(self):
        cmp = load(CMP)
        self.assertIn(cmp["verdict"],
                      {"consistent", "level_not_comparable", "inconsistent", "inconclusive_pdHess"})

    def test_pdhess_false_forces_inconclusive(self):
        diag = load(WHAM_DIAG)
        cmp = load(CMP)
        if diag.get("pd_hess") is False:
            self.assertEqual(cmp["verdict"], "inconclusive_pdHess",
                             "pdHess 为假却给了非 inconclusive 的判决")
            self.assertTrue(cmp["diagnostic_only"],
                            "pdHess 为假时 diagnostic_only 必须为真")
            self.assertIn("F2", cmp["reason"])

    def test_both_rank_and_sign_are_reported(self):
        """秩相关过线而差分符号不过线，是这个案例最关键的信息，不许只留一个。"""
        cmp = load(CMP)
        self.assertIn("spearman_ssb", cmp["metrics"])
        self.assertIn("sign_agreement_ssb_diff", cmp["metrics"])
        self.assertGreater(cmp["metrics"]["spearman_ssb"], 0.9)
        self.assertLess(cmp["metrics"]["sign_agreement_ssb_diff"], 0.7)

    def test_all_four_criteria_have_values(self):
        cmp = load(CMP)
        for cid in ("C1", "C2", "C3", "C4"):
            self.assertIn(cid, cmp["criteria"])
            self.assertIn("value", cmp["criteria"][cid])
            self.assertIn("passed", cmp["criteria"][cid])

    def test_between_20_and_60_years_compared(self):
        cmp = load(CMP)
        self.assertGreaterEqual(cmp["n_years"], 20)
        self.assertLessEqual(cmp["n_years"], 60)


class TestConverterCheck(unittest.TestCase):
    """转换器自检：ok 与逐项结果必须自洽，损失必须显式列出。"""

    def test_ok_implies_no_failed_check(self):
        chk = load(CHK)
        if chk.get("ok"):
            failed = [k for k, v in chk["checks"].items() if not v.get("passed")]
            self.assertEqual(failed, [], f"ok 为真但有失败项: {failed}")

    def test_checks_cover_core_matrices(self):
        chk = load(CHK)
        for key in ("M", "maturity", "WAA_catch", "WAA_ssb", "CAA_at_age", "CAA_total"):
            self.assertIn(key, chk["checks"], f"自检缺 {key}——少一项就少一处静默丢数据的可能")

    def test_tolerance_is_tight(self):
        chk = load(CHK)
        for key in ("M", "maturity", "WAA_catch", "WAA_ssb", "CAA_at_age"):
            self.assertLessEqual(chk["checks"][key]["tolerance"], 1e-8)

    def test_lossy_items_declared(self):
        chk = load(CHK)
        items = chk.get("lossy_items") or {}
        self.assertTrue(items, "有损项必须显式列出，不能悄悄丢")
        # 这四条是本轮实际发生的信息损失，缺一条说明映射规则被改过而没记录
        for key in ("year_2015_dropped", "discards_merged", "survey_cv_and_ess"):
            self.assertIn(key, items)

    def test_dims_match_sam_source(self):
        chk = load(CHK)
        self.assertEqual(chk["dims"]["n_years"], 52)
        self.assertEqual(chk["dims"]["n_ages"], 6)
        self.assertEqual(chk["dims"]["n_indices"], 2)
        self.assertEqual(chk["dims"]["year1"], 1963)


class TestNotesTellTheTruth(unittest.TestCase):
    """结论文档不许把失败写成成功。"""

    def test_notes_state_failure_up_front(self):
        text = NOTES.read_text(encoding="utf-8")
        self.assertIn("对比失败", text)
        self.assertIn("inconclusive_pdHess", text)

    def test_notes_include_isolation_experiments(self):
        """PLAN §5.1 要求「回答是不是转换的错」用隔离实验清单，不是表态。"""
        text = NOTES.read_text(encoding="utf-8")
        self.assertIn("隔离实验", text)
        # 至少列出三种对照设定，否则「隔离」名不副实
        self.assertGreaterEqual(text.count("FALSE"), 6,
                                "隔离实验表里应有多行 pdHess=FALSE 的记录")

    def test_notes_admit_unfinished(self):
        text = NOTES.read_text(encoding="utf-8")
        self.assertIn("未做", text)
        self.assertIn("未穷尽", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
