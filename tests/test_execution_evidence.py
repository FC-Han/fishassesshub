#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""纪律九：execution.status=tested 必须有可复核的证据。

这一组测试要防的不是「字段写错了」，而是**一种很容易成立的假象**：
``status: tested`` 写在文件里，看起来执行链已经验证过，但仓库里既没有
产物、也没有能重跑的脚本。读者无法区分它和 ``implemented``。

本项目此前真实发生过三次：
  - dbsra：41 项测试全是离线读归档 JSON，``run()`` 从未被调用过；
  - sam：确实跑过，但产物落在 .scratch，runs/ 下查不到；
  - spict：脚本只 dump 不校验，把包装层丢进 schema 会报「缺 status」，
    于是看起来像产物不合格，实际是校验对象错了。

因此这里既测「真数据通过」，也测「造假必须被抓」——后者才是检查有效的证据。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402
import yaml  # noqa: E402

import tools.check_registry as cr  # noqa: E402

MODEL_SCHEMA = json.loads((ROOT / "schemas" / "model.schema.json").read_text(encoding="utf-8"))
REGISTRY = yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))
PACKAGES = sorted(p for p in (ROOT / "models").iterdir() if (p / "model.yaml").exists())


def schema_errors(entry: dict) -> list[str]:
    return [f"{list(e.path)}: {e.message}" for e in jsonschema.Draft7Validator(MODEL_SCHEMA).iter_errors(entry)]


def real_errors() -> list[str]:
    """按真实仓库跑一遍 check_model_packages。"""
    errors: list[str] = []
    with mock.patch.object(cr, "MODELS_DIR", ROOT / "models"):
        cr.check_model_packages(errors, REGISTRY)
    return errors


class EvidenceRequiredTest(unittest.TestCase):
    """schema 层：tested 缺 evidence 必须被拒绝。"""

    def test_tested_without_evidence_rejected(self) -> None:
        entry = yaml.safe_load((ROOT / "models" / "dbsra" / "model.yaml").read_text(encoding="utf-8"))
        del entry["execution"]["evidence"]
        errors = schema_errors(entry)
        self.assertTrue(errors, "tested 缺 evidence 时必须被 schema 拒绝")
        self.assertTrue(any("evidence" in e for e in errors), errors)

    def test_implemented_needs_no_evidence(self) -> None:
        """反证：未到 tested 的条目不该被误伤。

        用 spict 而不是 dbsra：dbsra 的 agent_ready=true，纪律七已经把它的
        execution.status 锁死在 tested（这正是写这条测试时发现的——第一次
        拿 dbsra 改成 implemented，schema 报 'tested was expected'，
        说明那条纪律确实是双向生效的，不是摆设）。
        """
        entry = yaml.safe_load((ROOT / "models" / "spict" / "model.yaml").read_text(encoding="utf-8"))
        entry["execution"]["status"] = "implemented"
        del entry["execution"]["evidence"]
        self.assertEqual(schema_errors(entry), [])

    def test_evidence_requires_script_and_artifact(self) -> None:
        entry = yaml.safe_load((ROOT / "models" / "dbsra" / "model.yaml").read_text(encoding="utf-8"))
        del entry["execution"]["evidence"]["artifact"]
        self.assertTrue(schema_errors(entry), "evidence 缺 artifact 时必须被拒绝")


class CrossFileEvidenceTest(unittest.TestCase):
    """跨文件层：evidence 指向的文件必须真实存在。"""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.models_dir = Path(self.tmp) / "models"
        self.models_dir.mkdir()
        # 只复制 dbsra 一个包，减少运行时间；其余包与本次断言无关
        shutil.copytree(ROOT / "models" / "dbsra", self.models_dir / "dbsra")

    def _rewrite_model_yaml(self, mutate) -> None:
        p = self.models_dir / "dbsra" / "model.yaml"
        entry = yaml.safe_load(p.read_text(encoding="utf-8"))
        mutate(entry)
        p.write_text(yaml.dump(entry, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def _errors(self) -> list[str]:
        errors: list[str] = []
        with mock.patch.object(cr, "MODELS_DIR", self.models_dir):
            cr.check_model_packages(errors, REGISTRY)
        return errors

    def test_missing_artifact_is_caught(self) -> None:
        def mutate(entry):
            entry["execution"]["evidence"]["artifact"] = "runs/does_not_exist_results.json"

        self._rewrite_model_yaml(mutate)
        errors = self._errors()
        self.assertTrue(errors, "artifact 不存在必须报错")
        self.assertTrue(any("不存在" in e for e in errors), errors)

    def test_missing_script_is_caught(self) -> None:
        def mutate(entry):
            entry["execution"]["evidence"]["script"] = "scripts/no_such_script.py"

        self._rewrite_model_yaml(mutate)
        self.assertTrue(self._errors(), "script 不存在必须报错")

    def test_pristine_copy_passes(self) -> None:
        """反证：未改动的真实包必须零错误，否则上面的报错可能来自无关原因。"""
        self.assertEqual(self._errors(), [])


class StatusDriftTest(unittest.TestCase):
    """两份拷贝的 execution.status 必须同答。"""

    def test_drift_between_copies_is_caught(self) -> None:
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        models_dir = Path(tmp) / "models"
        models_dir.mkdir()
        shutil.copytree(ROOT / "models" / "dbsra", models_dir / "dbsra")

        # 模型包说 tested，注册表说 implemented
        registry = json.loads(json.dumps(REGISTRY))
        for m in registry["models"]:
            if m.get("model_id") == "dbsra":
                m["execution"] = {"adapter": "x", "entrypoint": "y", "status": "implemented"}

        errors: list[str] = []
        with mock.patch.object(cr, "MODELS_DIR", models_dir):
            cr.check_model_packages(errors, registry)
        self.assertTrue(any("execution.status 与注册表不一致" in e for e in errors), errors)


class RealRepositoryInvariantsTest(unittest.TestCase):
    """对真实仓库的四条不变量。这些是结论层的断言，不是形式检查。"""

    def test_no_violations(self) -> None:
        self.assertEqual(real_errors(), [])

    def test_every_agent_ready_is_tested_with_existing_evidence(self) -> None:
        """agent_ready=true ⇒ 执行链 tested 且证据文件真实存在。

        「就绪」如果建立在没跑通的适配器上，下游拿到的是一个会失败的入口。
        """
        for pkg in PACKAGES:
            entry = yaml.safe_load((pkg / "model.yaml").read_text(encoding="utf-8"))
            if not entry.get("agent_ready"):
                continue
            with self.subTest(model=entry["model_id"]):
                execu = entry.get("execution") or {}
                self.assertEqual(execu.get("status"), "tested",
                                 "agent_ready 但执行链未 tested")
                ev = execu.get("evidence") or {}
                for field_name in ("script", "artifact"):
                    rel = ev.get(field_name)
                    self.assertTrue(rel, f"缺 evidence.{field_name}")
                    self.assertTrue((ROOT / rel).exists(), f"evidence.{field_name} 不存在: {rel}")

    def test_spict_tested_but_not_agent_ready(self) -> None:
        """spict 的阻塞点必须是「验证没到 L2」，而不是执行链或许可证。

        2026-11-23 前它的阻塞点是许可证（库内重分发了两份 pol 导出的 CSV）；
        这两份 CSV 改为运行时导出后许可证已 clear，门槛随之挪到 validation_status——
        执行链（tested）与许可证（clear）都已过，只剩 L2。
        这条测试守的是「阻塞点必须指得出来且只有一处」：
        三个门槛里恰好一个没过，混淆（把 L2 的问题记成许可证的问题）会让真因查不出来。
        """
        entry = yaml.safe_load((ROOT / "models" / "spict" / "model.yaml").read_text(encoding="utf-8"))
        self.assertEqual(entry["execution"]["status"], "tested")
        self.assertEqual(entry["license_status"], "clear")
        self.assertFalse(entry["agent_ready"])
        self.assertNotEqual(entry["validation_status"], "l2_statistical_validated",
                            "L2 已过就该是 agent_ready；两边矛盾说明有一处没同步")

    def test_lbspr_reaches_ready_via_real_l2_not_exemption(self) -> None:
        """lbspr 与 dbsra 到 agent_ready 的路径必须不同。

        dbsra 靠 l2_exemption（无似然，L2 分母为零）；lbspr 靠真 L2
        （独立正演真值、覆盖率 0.93-0.975）。如果哪天 lbspr 也挂上 exemption，
        说明它的 L2 证据被撤了却没人注意——那正是门槛失效的方式。
        """
        entry = yaml.safe_load((ROOT / "models" / "lbspr" / "model.yaml").read_text(encoding="utf-8"))
        self.assertTrue(entry["agent_ready"])
        self.assertEqual(entry["validation_status"], "l2_statistical_validated")
        self.assertIsNone(entry.get("l2_exemption"))

    def test_dbsra_reaches_ready_via_exemption(self) -> None:
        entry = yaml.safe_load((ROOT / "models" / "dbsra" / "model.yaml").read_text(encoding="utf-8"))
        self.assertTrue(entry["agent_ready"])
        self.assertIsNotNone(entry.get("l2_exemption"))
        self.assertEqual(entry["validation_status"], "l1_software_repro")


if __name__ == "__main__":
    unittest.main(verbosity=2)
