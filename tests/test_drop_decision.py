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
ARCHIVE = ROOT / "registry" / "archive" / "dropped.yaml"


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

    def test_archive_entries_all_carry_reason(self) -> None:
        """移出活跃台账的那些条目，理由必须完整。

        2026-12-01 起活跃池是 32 条全 runs_example，dropped 在注册表里已经清零；
        原来盯着 registry 的这条断言就成了「测空气」（列表为空，循环一次不跑，
        永远绿）。所以它改成盯归档文件——真正的判决书现在在那里。
        """
        self.assertTrue(ARCHIVE.exists(), "归档文件不见了：已放弃模型的理由无处可查")
        doc = yaml.safe_load(ARCHIVE.read_text(encoding="utf-8"))
        entries = doc.get("dropped") or []
        self.assertTrue(entries, "归档里一条都没有，这组测试在测空气")
        self.assertEqual(doc.get("count"), len(entries), "count 与实际条目数不符")
        for m in entries:
            for key in ("decided_on", "reason", "revisit_if"):
                val = str(m.get(key) or "").strip()
                self.assertTrue(val, f"{m.get('model_id')}.{key} 为空")
            self.assertGreaterEqual(len(m["reason"]), 10,
                                    f"{m['model_id']} 的理由太短，等于没写")

    def test_archived_models_are_not_in_registry(self) -> None:
        """同一件事不许记两处：归档了却还留在注册表，等于又变回「能查却跑不了」。"""
        archived = {m["model_id"] for m in
                    (yaml.safe_load(ARCHIVE.read_text(encoding="utf-8")).get("dropped") or [])}
        active = {m["model_id"] for m in load_registry()["models"]}
        self.assertEqual(sorted(archived & active), [],
                         f"这些条目同时存在于归档与注册表: {sorted(archived & active)}")

    def test_undecided_buckets_are_empty(self) -> None:
        """not_tested 应清零：留下它就意味着台面上还有没人认领的待办。"""
        doc = load_registry()
        left = [m["model_id"] for m in doc["models"] if m.get("execution_status") == "not_tested"]
        self.assertEqual(left, [], f"仍有未表态的条目: {left}")

    def test_every_active_model_has_selection_profile(self) -> None:
        """活跃池里每个模型都要能在选型层被推荐。

        放弃模型时「保留选型档案」曾经是硬要求（方法好、只是本库跑不了）；
        现在这些条目整块移出，档案也一起走了。所以这条改成守另一头：
        注册表里还在的，选型档案不能缺——否则选型器会凭空少一个可推荐方案。
        """
        missing = sorted({m["model_id"] for m in load_registry()["models"]} - profile_model_ids())
        self.assertEqual(missing, [], f"这些模型没有选型档案: {missing}")

    def test_active_models_are_all_runnable(self) -> None:
        """活跃台账里不允许再出现「跑不了」的条目。

        这是 2026-12-01 那次清理要固定住的结论：能跑的留、跑不了的归档，
        中间态（not_tested / blocked / dropped）不进活跃池。
        """
        doc = load_registry()
        bad = [m["model_id"] for m in doc["models"] if m.get("execution_status") != "runs_example"]
        self.assertEqual(bad, [], f"活跃台账里有跑不了的条目: {bad}")

    # ---- 造假必须被抓 -----------------------------------------------------

    def inject_dropped(self, doc: dict) -> str:
        """在临时台账里造一条 dropped，用来验校验器会拦。

        为什么要造而不是去找：真实台账已经清零，靠「等一个天然反例」
        的测试会在反例消失后静默变成空跑。造出来的反例永远在。
        """
        target = doc["models"][0]["model_id"]
        for m in doc["models"]:
            if m["model_id"] == target:
                m["execution_status"] = "dropped"
                m["agent_ready"] = False
                m["drop_reason"] = {
                    "decided_on": "2026-12-01",
                    "reason": "合成反例：这条记录只用于验证校验器会拦。",
                    "revisit_if": "永不需要；它不是真实条目。",
                }
        return target

    def test_dropped_without_reason_is_caught(self) -> None:
        holder = {}

        def mutate(d):
            holder["target"] = self.inject_dropped(d)
            for m in d["models"]:
                if m["model_id"] == holder["target"]:
                    m["drop_reason"] = None

        self.rewrite(mutate)
        target = holder["target"]
        errors = self.run_check()
        self.assertTrue(
            any(target in e and "缺 drop_reason" in e for e in errors),
            f"判了死刑却没留判决书，应被拦下: {errors}",
        )

    def test_reason_without_dropped_is_caught(self) -> None:
        """理由挂在别的状态上，等于判决书放错了案卷。"""
        holder = {}

        def mutate(d):
            holder["target"] = self.inject_dropped(d)
            for m in d["models"]:
                if m["model_id"] == holder["target"]:
                    m["execution_status"] = "runs_example"

        self.rewrite(mutate)
        target = holder["target"]
        errors = self.run_check()
        self.assertTrue(
            any(target in e and "填了 drop_reason" in e for e in errors),
            f"有理由却不是 dropped，应被拦下: {errors}",
        )

    def test_short_reason_is_rejected_by_schema(self) -> None:
        """「暂不处理」这类理由不算理由，schema 用长度兜住。"""
        holder = {}

        def mutate(d):
            holder["target"] = self.inject_dropped(d)
            for m in d["models"]:
                if m["model_id"] == holder["target"]:
                    m["drop_reason"]["reason"] = "暂不处理"

        self.rewrite(mutate)
        target = holder["target"]
        errors = self.run_check()
        self.assertTrue(
            any(target in e and "reason" in e for e in errors),
            f"空话理由应被 schema 拦下: {errors}",
        )


if __name__ == "__main__":
    unittest.main()
