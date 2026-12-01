#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""JABBA 确定性证据的契约测试（不依赖 R/JAGS）。

守的是「结论必须由数值推出」：
  - bitwise_identical 必须等价于两个 max|diff| 都为 0；
  - key_all_identical 必须等价于六个量逐个 identical；
  - 运行参数（种子、链长）必须写进证据，否则「可复现」无从复核。
"""

from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVID = ROOT / "models" / "jabba" / "validation" / "evidence" / "jabba_determinism.json"


@unittest.skipUnless(EVID.exists(), "JABBA 确定性证据尚未生成")
class TestJabbaDeterminism(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads(EVID.read_text(encoding="utf-8"))

    def test_bitwise_flag_is_derived_from_diffs(self) -> None:
        derived = (
            self.doc["dims_match"]
            and self.doc["max_abs_diff_pars"] == 0
            and self.doc["max_abs_diff_refpts"] == 0
        )
        self.assertEqual(self.doc["bitwise_identical"], derived)

    def test_key_flag_is_derived_from_each_quantity(self) -> None:
        q = self.doc["key_quantities"]
        self.assertEqual(set(q), {"K", "r", "q", "MSY", "Bmsy", "Fmsy"})
        self.assertEqual(self.doc["key_all_identical"],
                         all(v["identical"] for v in q.values()))

    def test_seeds_and_chain_are_recorded(self) -> None:
        self.assertEqual(self.doc["seed_r"], self.doc["seed_jags"])
        self.assertGreater(self.doc["mcmc"]["ni"], 0)
        self.assertIn("pars_dim", self.doc)
        self.assertEqual(self.doc["pars_dim"], [7, 5])


if __name__ == "__main__":
    unittest.main()
