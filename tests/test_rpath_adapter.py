#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Rpath 适配器的回归测试。

守四类东西，每一类都对应一次真实踩坑或一条容易被误会成「通过」的路径：

1. **diet 合不为 1 必须拒绝**。不归一化是刻意的：除以总和之后，「谁吃谁」的比例
   与用户交上来的那张表就不再一致，而产物里不会有任何痕迹。
2. **没有碎屑组必须拒绝**。Rpath 内部 ``detfate`` 取 ``model[, 11:(10+ndead)]``，
   ndead=0 时是空矩阵，``rowSums`` 得 numeric(0)，碎屑链静默消失而不是报错。
3. **输出契约**：rpath 不产出任何区间，产物里出现「置信/覆盖率/显著」就该被拦下。
4. **不能把 Ecopath 当评估模型用**：``quantities.stock_status`` 三项必须是 null，
   而不是省略字段——省略会让下游「找不到就用默认」。
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.rpath_adapter import RpathAdapter, RpathGroup, RpathInput, load_input  # noqa: E402
from core.limitations import OutputContractError  # noqa: E402

SPEC = ROOT / "models" / "rpath" / "reference" / "synth_spec.json"
EXPECTED = ROOT / "models" / "rpath" / "reference" / "synth_expected_ee.json"


def _minimal(**overrides) -> RpathInput:
    """一个能通过校验的最小模型：2 个活体组 + 1 碎屑 + 1 渔具。"""
    groups = [
        RpathGroup("Predator", 0, biomass=1.0, pb=0.5, qb=2.0),
        RpathGroup("Prey", 0, biomass=5.0, pb=1.0, qb=4.0),
        RpathGroup("Detritus", 2, biomass=10.0),
    ]
    data = RpathInput(
        groups=groups,
        diet={"Predator": {"Prey": 1.0}, "Prey": {"Detritus": 1.0}},
        fleets=["Fishery"],
        landings={"Fishery": {"Predator": 0.1}},
        ecosystem="test",
    )
    for k, v in overrides.items():
        setattr(data, k, v)
    return data


class ValidateInputTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.adapter = RpathAdapter(self.tmp)

    def _codes(self, data: RpathInput) -> list[str]:
        return [i.rule_id for i in self.adapter.validate_input(data) if i.severity == "block"]

    def test_minimal_model_passes(self):
        self.assertEqual(self._codes(_minimal()), [])

    def test_diet_sum_off_by_tolerance_is_blocked(self):
        # 0.9999 与 1 相差 1e-4，超过 1e-6 容差 → 必须拒绝，不能悄悄归一化
        data = _minimal(diet={"Predator": {"Prey": 0.9999}, "Prey": {"Detritus": 1.0}})
        self.assertIn("R09", self._codes(data))

    def test_diet_sum_within_tolerance_passes(self):
        data = _minimal(diet={"Predator": {"Prey": 1.0 + 1e-9}, "Prey": {"Detritus": 1.0}})
        self.assertEqual(self._codes(data), [])

    def test_missing_detritus_is_blocked(self):
        groups = [
            RpathGroup("Predator", 0, biomass=1.0, pb=0.5, qb=2.0),
            RpathGroup("Prey", 0, biomass=5.0, pb=1.0, qb=4.0),
        ]
        data = _minimal(groups=groups, diet={"Predator": {"Prey": 1.0}})
        self.assertIn("R05", self._codes(data))

    def test_missing_b_and_ee_is_blocked(self):
        groups = [
            RpathGroup("Predator", 0, biomass=None, pb=0.5, qb=2.0, ee=None),
            RpathGroup("Detritus", 2, biomass=10.0),
        ]
        data = _minimal(groups=groups, diet={"Predator": {"Detritus": 1.0}}, landings={})
        self.assertIn("R12", self._codes(data))

    def test_undeclared_prey_is_blocked(self):
        data = _minimal(diet={"Predator": {"Ghost": 1.0}, "Prey": {"Detritus": 1.0}})
        self.assertIn("R08", self._codes(data))

    def test_undeclared_fleet_is_blocked(self):
        data = _minimal(landings={"Ghost fleet": {"Predator": 0.1}})
        self.assertIn("R10", self._codes(data))

    def test_negative_landings_is_blocked(self):
        data = _minimal(landings={"Fishery": {"Predator": -0.1}})
        self.assertIn("R11b", self._codes(data))

    def test_duplicate_group_name_is_blocked(self):
        groups = [
            RpathGroup("A", 0, biomass=1.0, pb=0.5, qb=2.0),
            RpathGroup("A", 0, biomass=1.0, pb=0.5, qb=2.0),
            RpathGroup("Detritus", 2, biomass=10.0),
        ]
        data = _minimal(groups=groups, diet={"A": {"Detritus": 1.0}}, landings={})
        self.assertIn("R01", self._codes(data))

    def test_wrong_input_type_is_blocked(self):
        self.assertEqual(self._codes("not a model"), ["R00"])  # type: ignore[arg-type]


@unittest.skipUnless(SPEC.exists(), "合成模型规格不存在")
class EndToEndTest(unittest.TestCase):
    """真跑一次 Rpath：同时验证 EE 回收与输出契约。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp())
        cls.adapter = RpathAdapter(cls.tmp)
        try:
            cls.adapter.preflight()
        except Exception as exc:  # noqa: BLE001 - 环境缺失时跳过而不是假装通过
            raise unittest.SkipTest(f"Rpath 环境不可用: {exc}") from exc
        cls.data = load_input(SPEC)
        cls.artifact = cls.adapter.run(cls.data, timeout_s=180)
        cls.result = cls.adapter.extract_results(cls.artifact)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, True)

    def test_ee_roundtrip(self):
        """求解器从渔获反解出的 EE 必须与构造时的期望值一致。"""
        expected = json.loads(EXPECTED.read_text(encoding="utf-8"))
        solved = {g["group"]: g["ecotrophic_efficiency"] for g in self.result["quantities"]["groups"]}
        for name, want in expected.items():
            self.assertAlmostEqual(solved[name], want, delta=1e-10, msg=f"{name} 的 EE 未能回收")

    def test_mass_balance_residual_is_tiny(self):
        self.assertTrue(self.result["quantities"]["ecosystem"]["balanced"])
        self.assertLess(self.result["quantities"]["ecosystem"]["max_abs_residual"], 1e-8)

    def test_stock_status_fields_are_null_not_absent(self):
        """Ecopath 没有 B/Bmsy；字段必须在且为 null，不能省掉。"""
        status = self.result["quantities"]["stock_status"]
        self.assertEqual(set(status), {"B_over_Bmsy", "F_over_Fmsy", "depletion"})
        self.assertTrue(all(v is None for v in status.values()))

    def test_interval_policy_is_none(self):
        policy = self.result["limitations"]["interval_semantics"]
        self.assertEqual(policy["semantics"], "none")
        self.assertFalse(policy["calibrated"])

    def test_limitations_attached_and_scoped(self):
        lim = self.result["limitations"]
        ids = {x["limitation_id"] for x in lim["run_scope"]} | {
            x["limitation_id"] for x in lim["model_scope"]
        }
        self.assertTrue({"L01", "L02", "L06"} <= ids)
        # L06（与 EwE 一致性只在官方示例上验过）是模型断言，不该混进 run_scope
        self.assertIn("L06", {x["limitation_id"] for x in lim["model_scope"]})

    def test_contract_blocks_confidence_wording(self):
        """产物里写「95% 置信区间」必须被输出契约拦下。"""
        bad = json.loads(json.dumps(self.result))
        bad.pop("limitations")
        bad["quantities"]["note"] = "EE 的 95% 置信区间为 0.4-0.6"
        with self.assertRaises(OutputContractError):
            self.adapter._ledger.attach(bad)  # noqa: SLF001 - 测试内部契约

    def test_run_is_reusable(self):
        again = self.adapter.run(self.data, timeout_s=180)
        self.assertTrue(again.reused)


if __name__ == "__main__":
    unittest.main()
