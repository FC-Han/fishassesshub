# -*- coding: utf-8 -*-
"""按「每个模型要哪些表」清点的测试。

守的是两条底线：
  1. 一张表只登记它**实际能充当**的数据项，不为了凑「齐了」重复计数；
  2. 「表齐了」只在有用户入口时才算——没入口的模型说齐了，等于承诺跑不到的事。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent import needs, tools


def _csv(path: Path, header: str, rows: list[str]) -> str:
    path.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return str(path)


class NeedsClassifyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_catch_table_is_only_catch_series(self) -> None:
        p = _csv(self.d / "catch.csv", "year,catch", ["2000,10", "2001,12"])
        c = needs.classify(p)
        self.assertEqual(c["items"], ["catch_series"])

    def test_age_table_serves_two_uses(self) -> None:
        """同一份数据既是「渔获年龄矩阵」也是「年龄组成」——两种用途，不是模糊。"""
        p = _csv(self.d / "age.csv", "year,age,catch", ["2000,0,10", "2000,1,8"])
        c = needs.classify(p)
        self.assertIn("catch_at_age", c["items"])
        self.assertIn("age_composition", c["items"])

    def test_geo_table_is_not_plain_catch(self) -> None:
        """带坐标的表不能同时算渔获序列：送给只吃总量列的模型会丢掉「在哪」。"""
        p = _csv(self.d / "geo.csv", "year,lon,lat,density",
                 ["2000,120.5,30.1,1.2", "2000,121.0,30.4,0.8"])
        c = needs.classify(p)
        self.assertEqual(c["items"], ["geo_records"])
        self.assertNotIn("catch_series", c["items"])

    def test_unknown_table_claims_nothing(self) -> None:
        p = _csv(self.d / "weird.csv", "foo,bar", ["1,2"])
        self.assertEqual(needs.classify(p)["items"], [])


class NeedsMatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        self.catch = _csv(self.d / "catch.csv", "year,catch", ["2000,10", "2001,12"])
        self.index = _csv(self.d / "index.csv", "year,index", ["2000,3", "2001,4"])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_catch_only_marks_index_models_not_ready(self) -> None:
        sv = needs.survey([self.catch])
        rows = {r["model_id"]: r for r in needs.match(sv)}
        self.assertTrue(rows["cmsy"]["ready"])
        self.assertFalse(rows["spict"]["ready"])
        self.assertEqual(rows["spict"]["missing"], ["abundance_index"])

    def test_catch_plus_index_makes_two_item_models_ready(self) -> None:
        sv = needs.survey([self.catch, self.index])
        rows = {r["model_id"]: r for r in needs.match(sv)}
        self.assertTrue(rows["spict"]["ready"])
        self.assertTrue(rows["aspic"]["ready"])

    def test_native_input_models_are_not_counted(self) -> None:
        """asap 的入口要自己的 .dat，拿几张 CSV 判它「齐了」会在跑到一半时失败。"""
        sv = needs.survey([self.catch, self.index])
        ids = {r["model_id"] for r in needs.match(sv)}
        self.assertNotIn("asap", ids)
        self.assertNotIn("sam", ids)

    def test_models_without_entry_never_claim_ready(self) -> None:
        sv = needs.survey([self.catch])
        for r in needs.match(sv):
            ex = tools.load_exec().get(r["model_id"]) or {}
            if r["ready"]:
                self.assertTrue(tools.has_user_entry(ex),
                                f"{r['model_id']} 没有用户入口却被判成表齐了")

    def test_summary_mentions_what_is_missing(self) -> None:
        sv = needs.survey([self.catch])
        text = needs.coverage_zh(needs.match(sv))
        self.assertIn("缺", text)
        self.assertNotIn("geo_records", text, "数据项 id 不该原样露给用户")


if __name__ == "__main__":
    unittest.main()
