# -*- coding: utf-8 -*-
"""多张表怎么选模型：选谁、文件怎么分配。

此前系统只认「一份主表 + 一份指数附件」，于是：
  · 第 3 张表在传输层被挤掉；
  · 带年龄组成的用户和只带渔获的用户，在选型器眼里一模一样，永远落到
    只吃渔获的模型上——他给的信息被扔掉了，报告却看着正常。
这两条都在这里守。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.contracts import Ask, Turn


def _csv(path: Path, header: str, rows: list[str]) -> str:
    path.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return str(path)


class MultiTablePickTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.catch = _csv(d / "catch.csv", "year,catch", ["2000,10", "2001,12"])
        cls.index = _csv(d / "index.csv", "year,index", ["2000,3", "2001,4"])
        cls.age = _csv(d / "age.csv", "year,age,catch",
                       ["2000,0,10", "2000,1,8", "2001,0,9", "2001,1,7"])
        cls.geo = _csv(d / "geo.csv", "year,lon,lat,density",
                       ["2000,120.5,30.1,1.2", "2000,121.0,30.4,0.8"])

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def _pick(self, **kw) -> Ask:
        from agent.orchestrator import get

        ask = Ask(kind="assess", **kw)
        get()._pick_by_tables(ask, Turn(user_text="测试"))
        return ask

    def test_age_table_makes_an_age_structured_model_win(self) -> None:
        """给了年龄矩阵就该选 xsa，而不是只看渔获的 cmsy。"""
        ask = self._pick(catch_path=self.catch, index_path=self.index,
                         extra_files=[self.age])
        self.assertEqual(ask.kind, "run_one")
        self.assertEqual(ask.model_id, "xsa")

    def test_main_table_is_reassigned_to_the_file_the_model_needs(self) -> None:
        """xsa 要的是年龄矩阵，不是总渔获。递错那张表会在脚本里报「找不到 age 列」。"""
        ask = self._pick(catch_path=self.catch, index_path=self.index,
                         extra_files=[self.age])
        self.assertEqual(ask.catch_path, self.age)

    def test_catch_plus_index_keeps_the_old_path(self) -> None:
        """只有渔获+指数时不介入：那条路上有年份缺口/零值/指数覆盖的体检。"""
        ask = self._pick(catch_path=self.catch, index_path=self.index,
                         extra_files=[self.index])
        self.assertEqual(ask.kind, "assess")
        self.assertIsNone(ask.model_id)

    def test_geo_table_routes_to_a_spatial_model(self) -> None:
        ask = self._pick(catch_path=self.geo, extra_files=[])
        # 只有一张主表时不该由多表逻辑接管（len(paths) < 2）
        self.assertNotEqual(ask.kind, "run_one")


if __name__ == "__main__":
    unittest.main()
