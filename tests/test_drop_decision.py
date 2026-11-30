#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""「已决定不跑」这个状态的测试。

为什么要专门有一个 dropped 状态，而不是继续留着 not_tested：

  not_tested 说的是「还没轮到」，dropped 说的是「算过账，不做了」。两者在
  执行动作上都是「没跑」，但对下一步的含义完全相反——前者是一个待办，
  后者是一条结论。台账里混着写，下次翻起来就要把每一条的来龙去脉重新推一遍，
  而推的人不一定是当初做判断的人。

所以 dropped 必须带 drop_reason（理由 + 重启条件），且必须双向绑死：
有 dropped 没理由 = 判了死刑不留判决书；有理由没 dropped = 判决书挂在
一个还写着「待办」的案卷上。这两种错都得拦。

运行：python -m unittest tests.test_drop_decision -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tools.check_registry as cr  # noqa: E402

PROFILE_DIR = ROOT / "library" / "selection" / "profiles"


def load_registry() -> dict:
    return yaml.safe_load(cr.REGISTRY.read_text(encoding="utf-8"))


def dropped_ids(doc: dict) -> list[str]:
    return [m["model_id"] for m in doc["models"] if m.get("execution_status") == "dropped"]


def profile_model_ids() -> set[str]:
    ids: set[str] = set()
    for path in sorted(PROFILE_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for prof in data.get("profiles") or []:
            ids.add(prof["model_id"])
    return ids


class TestDropDecision(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.registry_path = Path(self.tmp.name) / "models.yaml"
        self.registry_path.write_text(cr.REGISTRY.read_text(encoding="utf-8"),
                                      encoding="utf-8", newline="\n")
        self._patch = mock.patch.object(cr, "REGISTRY", self.registry_path)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self.tmp.cleanup()

    def rewrite(self, mutate) -> None:
        doc = load_registry()
        mutate(doc)
        self.registry_path.write_text(
            yaml.safe_dump(doc, allow_unicode=True, sort_keys=False),
            encoding="utf-8", newline="\n",
        )

    def run_check(self) -> list[str]:
        errors: list[str] = []
        cr.check_registry(errors)
        return errors

    # ---- 真实台账 ---------------------------------------------------------

    def test_real_registry_passes(self) -> None:
        self.assertEqual(self.run_check(), [], f"真实台账应有 0 条违规: {self.run_check()}")

    def test_dropped_entries_all_carry_reason(self) -> None:
        """每一条 dropped 都必须有完整的三段式理由。"""
        doc = load_registry()
        ids = dropped_ids(doc)
        self.assertTrue(ids, "至少应有一条 dropped，否则这组测试在测空气")
        for m in doc["models"]:
            if m.get("execution_status") != "dropped":
                continue
            reason = m.get("drop_reason")
            self.assertIsInstance(reason, dict, f"{m['model_id']} 缺 drop_reason")
            for key in ("decided_on", "reason", "revisit_if"):
                self.assertTrue(str(reason.get(key) or "").strip(),
                                f"{m['model_id']}.drop_reason.{key} 为空")

    def test_undecided_buckets_are_empty(self) -> None:
        """not_tested 应清零：留下它就意味着台面上还有没人认领的待办。"""
        doc = load_registry()
        left = [m["model_id"] for m in doc["models"] if m.get("execution_status") == "not_tested"]
        self.assertEqual(left, [], f"仍有未表态的条目: {left}")

    def test_dropped_models_keep_selection_profiles(self) -> None:
        """放弃的是「本库跑不了」，不是「这个方法不好」。

        选型档案仍然保留——否则选型层会凭空少掉几个本可以推荐的方案，
        这个损失比省下的执行成本大得多。
        """
        doc = load_registry()
        missing = sorted(set(dropped_ids(doc)) - profile_model_ids())
        self.assertEqual(missing, [], f"这些 dropped 模型没有选型档案: {missing}")

    def test_dropped_models_are_not_agent_ready(self) -> None:
        """跑不通的东西不许进自动流程。"""
        doc = load_registry()
        bad = [m["model_id"] for m in doc["models"]
               if m.get("execution_status") == "dropped" and m.get("agent_ready")]
        self.assertEqual(bad, [], f"dropped 却标了 agent_ready: {bad}")

    # ---- 造假必须被抓 -----------------------------------------------------

    def test_dropped_without_reason_is_caught(self) -> None:
        doc = load_registry()
        target = dropped_ids(doc)[0]

        def mutate(d):
            for m in d["models"]:
                if m["model_id"] == target:
                    m["drop_reason"] = None

        self.rewrite(mutate)
        errors = self.run_check()
        self.assertTrue(
            any(target in e and "缺 drop_reason" in e for e in errors),
            f"判了死刑却没留判决书，应被拦下: {errors}",
        )

    def test_reason_without_dropped_is_caught(self) -> None:
        """理由挂在别的状态上，等于判决书放错了案卷。"""
        doc = load_registry()
        target = dropped_ids(doc)[0]

        def mutate(d):
            for m in d["models"]:
                if m["model_id"] == target:
                    m["execution_status"] = "runs_example"

        self.rewrite(mutate)
        errors = self.run_check()
        self.assertTrue(
            any(target in e and "填了 drop_reason" in e for e in errors),
            f"有理由却不是 dropped，应被拦下: {errors}",
        )

    def test_short_reason_is_rejected_by_schema(self) -> None:
        """「暂不处理」这类理由不算理由，schema 用长度兜住。"""
        doc = load_registry()
        target = dropped_ids(doc)[0]

        def mutate(d):
            for m in d["models"]:
                if m["model_id"] == target:
                    m["drop_reason"]["reason"] = "暂不处理"

        self.rewrite(mutate)
        errors = self.run_check()
        self.assertTrue(
            any(target in e and "reason" in e for e in errors),
            f"空话理由应被 schema 拦下: {errors}",
        )


if __name__ == "__main__":
    unittest.main()
