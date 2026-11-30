#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""许可证台账的守卫测试。

这里测的不是「台账写了什么」，而是「校验器能不能拦住假 clear」。
一条纪律如果只写在文档里、没有任何东西验证它会失败，那它就等于不存在——
上一轮 `agent_ready` 的 if/then 写了三个月没人验过，正是这个毛病。
"""

from __future__ import annotations

import copy
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import license_audit as la  # noqa: E402


def load_ledger() -> dict:
    return yaml.safe_load(la.LEDGER.read_text(encoding="utf-8"))


def load_registry() -> dict:
    return yaml.safe_load(la.REGISTRY.read_text(encoding="utf-8"))


class LedgerGuardTest(unittest.TestCase):
    """每个用例都复制一份台账到临时目录，改一处，看 check 是否非零。"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.ledger_path = self.tmp / "licenses.yaml"
        self.registry_path = self.tmp / "models.yaml"
        shutil.copy(la.LEDGER, self.ledger_path)
        shutil.copy(la.REGISTRY, self.registry_path)
        self.ledger = load_ledger()
        self.registry = load_registry()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self) -> int:
        self.ledger_path.write_text(
            yaml.safe_dump(self.ledger, allow_unicode=True, sort_keys=False, width=100),
            encoding="utf-8",
        )
        self.registry_path.write_text(
            yaml.safe_dump(self.registry, allow_unicode=True, sort_keys=False, width=100),
            encoding="utf-8",
        )
        return la.check(self.ledger_path, self.registry_path)

    def entry(self, model_id: str) -> dict:
        return next(e for e in self.ledger["entries"] if e["model_id"] == model_id)

    def reg(self, model_id: str) -> dict:
        return next(m for m in self.registry["models"] if m["model_id"] == model_id)

    # ---------------- 反证 ----------------
    def test_pristine_ledger_passes(self) -> None:
        """原始台账必须通过。否则下面所有「被拒绝」的断言都可能是别的原因造成的。"""
        self.assertEqual(la.check(), 0, "真实台账未通过校验，后续测试的结论全部无效")

    # ---------------- 假 clear 的四种形态 ----------------
    def test_clear_without_quote_rejected(self) -> None:
        e = self.entry("amak")
        self.assertEqual(e["verdict"], "clear")
        e["code"]["evidence_quote"] = None
        self.assertEqual(self.write(), 1, "clear 却复述不出原文，必须被拒")

    def test_clear_without_locator_rejected(self) -> None:
        e = self.entry("amak")
        e["code"]["evidence_locator"] = None
        self.assertEqual(self.write(), 1, "clear 却没有可定位的证据，必须被拒")

    def test_clear_with_ambiguous_spdx_rejected(self) -> None:
        """EUPL 不标版本，义务无法列举 → 不能 clear。这是 jabba / ss3diags 停在上游的原因。"""
        e = self.entry("amak")
        e["code"]["spdx"] = "EUPL"
        self.assertEqual(self.write(), 1, "SPDX 未定版的许可证不能支撑 clear")

    def test_clear_with_redistributed_data_rejected(self) -> None:
        """库内重分发了数据还判 clear —— spict / sam 曾经就是因此停在 review_required。

        paths 特意指向一个**确实存在**的目录：否则拒绝可能来自「路径不存在」那条检查，
        测试就成了「因为别的理由通过」，查不出「重分发 vs clear 互斥」这一条是否有效。
        """
        e = self.entry("amak")
        assert (ROOT / "models" / "sam" / "validation" / "evidence").is_dir()
        e["data"]["redistributed_in_repo"] = True
        e["data"]["paths"] = ["models/sam/validation/evidence/"]
        e["data"]["basis"] = "借来的路径（目录确实存在，只违反重分发这一条）"
        self.assertEqual(self.write(), 1, "重分发数据却判 clear，必须被拒")

    # ---------------- unknown 必须能证明查过 ----------------
    def test_unknown_without_probe_log_rejected(self) -> None:
        e = self.entry("cmsy")
        self.assertEqual(e["verdict"], "unknown")
        e.pop("probe_log", None)
        self.assertEqual(self.write(), 1, "unknown 且无 probe_log，无法区分「查不到」与「没查」")

    # ---------------- 两边必须一致 ----------------
    def test_ledger_registry_mismatch_rejected(self) -> None:
        self.reg("amak")["license_status"] = "unknown"
        self.assertEqual(self.write(), 1, "台账 clear 而 registry unknown，只改一边必须被拒")

    def test_evidence_not_pointing_back_rejected(self) -> None:
        self.reg("amak")["sources"]["license_evidence"] = "看仓库 LICENSE 就行"
        self.assertEqual(self.write(), 1, "registry 的证据字段未指回台账，必须被拒")

    # ---------------- 结构完整性 ----------------
    def test_missing_entry_rejected(self) -> None:
        self.ledger["entries"] = [e for e in self.ledger["entries"] if e["model_id"] != "cmsy"]
        self.assertEqual(self.write(), 1, "registry 有模型但台账缺条目，必须被拒")

    def test_phantom_entry_rejected(self) -> None:
        ghost = copy.deepcopy(self.entry("amak"))
        ghost["model_id"] = "not_a_model"
        self.ledger["entries"].append(ghost)
        self.assertEqual(self.write(), 1, "台账有条目但 registry 无此模型，必须被拒")

    def test_nonexistent_data_path_rejected(self) -> None:
        e = self.entry("sam")
        e["data"]["paths"] = ["models/sam/reference/data/does_not_exist.dat"]
        self.assertEqual(self.write(), 1, "台账声明的数据路径不存在，说明台账与仓库脱节")


class LedgerContentTest(unittest.TestCase):
    """对真实台账的内容断言：这些是审计结论，不该被随手改掉。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ledger = load_ledger()
        cls.entries = {e["model_id"]: e for e in cls.ledger["entries"]}

    def test_covers_every_registry_model(self) -> None:
        reg = {m["model_id"] for m in load_registry()["models"]}
        self.assertEqual(set(self.entries), reg, "台账与 registry 的模型集合必须相同")

    def test_no_entry_claims_redistribution_and_clear(self) -> None:
        """判据本身：重分发与 clear 互斥。

        原来是「sam/spict 必须不是 clear」——那条在 2026-11-23 之后会永远为假，
        因为两处再分发已经消除（.dat 与 CSV 改为运行时导出）。改成守规则而不是守结论：
        任何一条自认重分发了数据的条目，都不许判 clear。
        """
        for m, e in self.entries.items():
            if e["data"]["redistributed_in_repo"]:
                self.assertNotEqual(e["verdict"], "clear", f"{m} 重分发数据却判 clear")

    def test_former_redistribution_dirs_are_gone(self) -> None:
        """两处曾入库的第三方数据必须真的不在仓库里。

        台账写 `redistributed_in_repo: false` 是一句话；这句测试才是它成立的依据。
        谁把目录加回来（或忘了 gitignore），这里立刻红。
        """
        gone = [
            ROOT / "models" / "sam" / "reference" / "data",
            ROOT / "models" / "spict" / "reference" / "official_example",
        ]
        for d in gone:
            self.assertFalse(d.exists(), f"{d} 又在仓库里了：这会重新构成再分发，台账需重新判")

    def test_runtime_export_targets_are_outside_the_repo(self) -> None:
        """导出物必须落在 runs/ 下——那是 .gitignore 覆盖的位置。

        如果哪天有人把导出目录改回 models/ 里，台账的 clear 立刻失效而没人会发现。
        """
        from core import official_inputs

        for d in (official_inputs.SPICT_DIR, official_inputs.SAM_DIR):
            self.assertEqual(d.parent.parent.name, "runs", f"{d} 不在 runs/ 下")
        gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("runs/", gitignore, "runs/ 必须被忽略，否则导出物会入库")

    def test_every_unknown_has_probe_log(self) -> None:
        for m, e in self.entries.items():
            if e["verdict"] == "unknown":
                self.assertTrue(e.get("probe_log"), f"{m} 是 unknown 但没记录试过什么")

    def test_eupl_entries_stay_review_required(self) -> None:
        """EUPL 不标版本是上游的写法问题，本库不能用「大概是 1.2」替它补全。"""
        for m, e in self.entries.items():
            if e["code"].get("spdx") == "EUPL":
                self.assertEqual(e["verdict"], "review_required", f"{m}: EUPL 未定版不得 clear")
                self.assertTrue(e["code"].get("spdx_note"), f"{m}: 必须写明「版本未指定」")

    def test_cmsy_family_is_unknown(self) -> None:
        """CMSY 系列没有 LICENSE。这条断言防的是「顺手把它改成 clear」。"""
        for m in ("cmsy", "cmsypp"):
            self.assertEqual(self.entries[m]["verdict"], "unknown", f"{m} 仓库无 LICENSE，不能标 clear")

    def test_no_model_is_agent_ready_without_clear_license(self) -> None:
        """agent_ready 的许可证前置：这是跨文件的硬约束，不能只在 schema 里写着。"""
        for m in load_registry()["models"]:
            if m.get("agent_ready"):
                self.assertEqual(
                    self.entries[m["model_id"]]["verdict"], "clear",
                    f"{m['model_id']} 标了 agent_ready 但许可证不是 clear",
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
