#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""model.schema.json 的纪律守卫必须有测试。

起因：`agent_ready` 的 if/then 从 2026-11-18 就写在 schema 里，但**从来没有任何测试验证过它真的
会拦人**，而且它当时漏了最关键的一条——适配器有没有跑通。项目里反复出现的那句话在这里同样成立：
检查项存在 ≠ 检查有效。一个从未触发过的 if/then，和一句注释没有区别。

这组测试做的事很简单：拿真实的 model.yaml 改一个字段，看 schema 是否拒绝。
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402
import yaml  # noqa: E402

MODEL_SCHEMA = json.loads((ROOT / "schemas" / "model.schema.json").read_text(encoding="utf-8"))
MODEL_IDS = ("spict", "lbspr", "sam", "dbsra")


def load(model_id: str) -> dict:
    return yaml.safe_load((ROOT / "models" / model_id / "model.yaml").read_text(encoding="utf-8"))


def errors(doc: dict) -> list[str]:
    return [f"{list(e.path)}: {e.message}" for e in jsonschema.Draft7Validator(MODEL_SCHEMA).iter_errors(doc)]


def ready_doc() -> dict:
    """造一份「三个状态全达标」的 model.yaml，用来单独检验第四条（执行链）。"""
    doc = copy.deepcopy(load("lbspr"))
    doc["agent_ready"] = True
    doc["license_status"] = "clear"
    doc["sources"]["license_evidence"] = "https://example.invalid/LICENSE"
    doc["execution_status"] = "runs_example"
    doc["validation_status"] = "l2_statistical_validated"
    doc["execution"] = {
        "adapter": "adapters/lbsp_adapter.py",
        "entrypoint": "LbspAdapter.run",
        "status": "tested",
        # 纪律九：tested 必须带 evidence。schema 只查字段在场，
        # 文件是否存在由 tools/check_registry.py 查（见 tests/test_execution_evidence.py）。
        "evidence": {"script": "scripts/run_lbsp_official.py", "artifact": "runs/lbsp_official_results.json"},
    }
    return doc


class TestModelSchemaGate(unittest.TestCase):
    def test_current_model_yamls_are_valid(self) -> None:
        for model_id in MODEL_IDS:
            self.assertEqual(errors(load(model_id)), [], f"models/{model_id}/model.yaml 不合 schema")

    def test_agent_ready_requires_clear_license(self) -> None:
        doc = ready_doc()
        doc["license_status"] = "unknown"
        doc["sources"]["license_evidence"] = None
        errs = errors(doc)
        self.assertTrue(errs, "许可证未清就置 agent_ready=true 必须被拒")
        self.assertTrue(any("license_status" in e for e in errs), f"报错理由不对: {errs}")

    def test_agent_ready_requires_l2(self) -> None:
        doc = ready_doc()
        doc["validation_status"] = "l1_software_repro"
        self.assertTrue(errors(doc), "只做到 L1 就置 agent_ready=true 必须被拒")

    # ---------------- l2_exemption：L2 在方法上不可达时的唯一合法出口 ----------------
    def test_l1_with_documented_exemption_passes(self) -> None:
        """反证：有理由、有依据的豁免必须放行，否则 DB-SRA 这类无似然模型永远进不了 agent_ready。

        这不是降低标准：它要求一条 gating 检查把「区间语义」变成机检项，
        由 tools/check_registry.py 跨文件核对（schema 看不见 validation.yaml）。
        """
        doc = ready_doc()
        doc["validation_status"] = "l1_software_repro"
        doc["l2_exemption"] = {
            "reason": "该模型没有似然，区间是先验分位数，覆盖率这个量不存在，L2 的分母为零。",
            "evidence": "models/dbsra/validation.yaml#interval_semantics_declared",
        }
        self.assertEqual(errors(doc), [], "有理由有依据的豁免不该被拒")

    def test_exemption_reason_too_short_rejected(self) -> None:
        """「效果不好」不是豁免理由。少于 30 字说明它没写清「为什么这个量不存在」。"""
        doc = ready_doc()
        doc["validation_status"] = "l1_software_repro"
        doc["l2_exemption"] = {"reason": "做不到", "evidence": "models/dbsra/validation.yaml#x"}
        self.assertTrue(errors(doc), "豁免理由过短必须被拒")

    def test_exemption_without_evidence_rejected(self) -> None:
        doc = ready_doc()
        doc["validation_status"] = "l1_software_repro"
        doc["l2_exemption"] = {"reason": "该模型没有似然，区间是先验分位数，覆盖率这个量不存在。"}
        self.assertTrue(errors(doc), "豁免必须指向一条具体的 gating 检查，否则只是口头声明")

    def test_exemption_contradicts_l2_claim(self) -> None:
        """既说「L2 不适用」又说「L2 已验证」是自相矛盾，两份记录必须二选一。"""
        doc = ready_doc()
        doc["l2_exemption"] = {
            "reason": "该模型没有似然，区间是先验分位数，覆盖率这个量不存在，L2 的分母为零。",
            "evidence": "models/dbsra/validation.yaml#interval_semantics_declared",
        }
        self.assertTrue(errors(doc), "同时声明 L2 通过和 L2 不适用必须被拒")

    def test_real_dbsra_passes_with_exemption(self) -> None:
        """真实文件层面的反证：dbsra 是唯一使用这条出口的模型，它必须通过。"""
        self.assertEqual(errors(load("dbsra")), [], "dbsra 的 agent_ready + l2_exemption 组合不合规")
        self.assertIsNone(load("spict").get("l2_exemption"), "spict 不该用豁免——它有似然，L2 可达")

    def test_agent_ready_requires_tested_execution_chain(self) -> None:
        """纪律七：适配器写完（implemented）不等于跑通（tested）。"""
        doc = ready_doc()
        doc["execution"]["status"] = "implemented"
        self.assertTrue(errors(doc), "execution.status=implemented 时不许置 agent_ready=true")

    def test_agent_ready_without_execution_block_is_rejected(self) -> None:
        doc = ready_doc()
        doc["execution"] = None
        self.assertTrue(errors(doc), "没有 execution 块的模型谈不上 agent_ready")

    def test_fully_qualified_doc_passes(self) -> None:
        """反证：三个状态 + 执行链全达标时必须通过，否则这条纪律等于「永远为 false」。"""
        self.assertEqual(errors(ready_doc()), [])

    def test_unknown_limitation_id_pattern_rejected(self) -> None:
        doc = copy.deepcopy(load("spict"))
        doc["known_limitations"][0]["limitation_id"] = "X1"
        self.assertTrue(errors(doc), "limitation_id 必须匹配 L##，否则限制台账按 id 索引会失效")

    def test_limitation_statement_too_short_rejected(self) -> None:
        doc = copy.deepcopy(load("lbspr"))
        doc["known_limitations"][0]["statement"] = "太短"
        self.assertTrue(errors(doc), "限制陈述少于 20 字说明它没写清楚")


# 真闸门（tools/check_registry.make_validator）是 Draft2020-12 + FormatChecker。
# 上面那组测试用的 Draft7Validator 不带格式校验，所以 format: uri-reference
# 那几条规则在它眼里等于不存在——必须用同一个校验器，否则测的是另一套规则。
GATE = jsonschema.Draft202012Validator(MODEL_SCHEMA, format_checker=jsonschema.FormatChecker())


def gate_errors(doc: dict) -> list[str]:
    return [f"{list(e.path)}: {e.message}" for e in GATE.iter_errors(doc)]


class TestDocsProvenance(unittest.TestCase):
    """sources.docs 只放定位，不放状态。

    起因：四条台账违规卡了很久，根子是把两种东西塞进了同一个字段——
    cmsy/cmsypp 的用户手册是**随包分发的 PDF**（不是网址），vast/ss3sim 的
    网址后面跟着**「（未通读）」三个字**。前者被 format: uri 判成「不是 URI」，
    后者更糟：它看起来像 URI、其实是「网址 + 一句人话」，机器读不懂，
    人扫一眼却会当成「文档已核」。
    """

    def test_repo_relative_docs_pass(self) -> None:
        """随包 PDF 用相对路径，这是常态，不该逼着人编一个 file: 前缀。"""
        doc = load("cmsypp")
        self.assertEqual(gate_errors(doc), [])
        self.assertFalse(doc["sources"]["docs"].startswith("http"), doc["sources"]["docs"])

    def test_bundled_pdf_pointed_at_must_exist(self) -> None:
        """相对路径必须真的落到文件上，否则「有文档」只是一句话。

        cmsypp 原先指 external/cmsyPlusPlus/ ——那目录被 .gitignore 排除，
        换台机器路径就断，而台账照样绿灯。这里钉住的是**仓库内那份已跟踪副本**。
        """
        docs = load("cmsypp")["sources"]["docs"]
        self.assertTrue((ROOT / docs).exists(), f"台账里的手册不在仓库里: {docs}")
        self.assertFalse(docs.startswith("external/"), "不许再指 .gitignore 里的目录")

    def test_status_annotation_inside_docs_rejected(self) -> None:
        """把「未通读」写回 docs 字符串必须被拒——它该在 docs_read 里。"""
        doc = copy.deepcopy(load("ss3sim"))
        doc["sources"]["docs"] = "https://ss3sim.github.io/ss3sim/（未通读）"
        errs = gate_errors(doc)
        self.assertTrue(errs, "网址后面跟中文标注不可能被当成 URI，必须报错")
        self.assertIn("uri", " ".join(errs).lower(), f"报错没说清是格式问题: {errs}")

    def test_format_checker_actually_has_uri(self) -> None:
        """`FormatChecker` 必须真的带 uri 检查，否则上面那条测试在测空气。

        2026-12-08 实测：jsonschema 4.26.0 把 uri 校验交给 rfc3987 或
        rfc3986-validator，两个都没装时它**不报错，只是少一个 checker**。
        后果是 `format: uri` 退回成纯注解——`tools/check_registry.py` 的链接
        纪律与上面那条用例会一起失效，而报错看起来只是「断言没通过」。

        这条守的不是某条规则，是「校验器在场」这件事本身。
        """
        checkers = jsonschema.FormatChecker().checkers
        for name in ("uri", "uri-reference"):
            self.assertIn(
                name, checkers,
                f"FormatChecker 缺 {name}：装 requirements.txt 里的 rfc3986-validator，"
                "否则 format 校验静默失效",
            )

    def test_docs_read_must_be_boolean(self) -> None:
        doc = copy.deepcopy(load("vast"))
        doc["sources"]["docs_read"] = "no"
        self.assertTrue(gate_errors(doc), "docs_read 写成字符串时必须被拒")

    def test_unread_declared_without_entry_rejected(self) -> None:
        """没有入口却说「没读过」是空话，二者必须成对出现。"""
        doc = copy.deepcopy(load("vast"))
        doc["sources"]["docs"] = None
        self.assertTrue(gate_errors(doc), "docs=null 时不许留 docs_read")

    def test_real_ledger_declares_read_status_explicitly(self) -> None:
        """反证：真实台账里没读过的两份必须写明，且网址本身是干净的。"""
        for mid in ("vast", "ss3sim"):
            src = load(mid)["sources"]
            self.assertIs(src.get("docs_read"), False, f"{mid} 未通读却没标 docs_read=false")
            self.assertNotIn("（", src["docs"], f"{mid} 的 docs 里还混着说明文字")
        self.assertNotIn("docs_read", load("spict")["sources"], "读过的不要写 docs_read，省略即已读")


if __name__ == "__main__":
    unittest.main(verbosity=2)
