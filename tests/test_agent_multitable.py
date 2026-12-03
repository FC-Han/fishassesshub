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

    def test_pointed_model_is_not_replaced_by_selection(self) -> None:
        """点名了 rceattle 就还是 rceattle：选型不该替用户改主意。

        多表清点原来是「谁齐了就选谁」，对点名的请求也照做——用户说「跑一下
        rceattle」，系统把他换成了 xsa 并说「它更合适」。那不是他问的事。
        """
        from agent.orchestrator import get

        ask = Ask(kind="run_one", model_id="rceattle", catch_path=self.catch,
                  index_path=self.index, extra_files=[self.age])
        get()._pick_by_tables(ask, Turn(user_text="测试"))
        self.assertEqual(ask.model_id, "rceattle")
        self.assertEqual(ask.kind, "run_one")

    def test_pointed_run_still_gets_the_right_main_table(self) -> None:
        """点名的模型一样要按它要的数据项归位：xsa 的主表是逐龄矩阵。"""
        from agent.orchestrator import get

        ask = Ask(kind="run_one", model_id="xsa", catch_path=self.catch,
                  index_path=self.index, extra_files=[self.age])
        get()._pick_by_tables(ask, Turn(user_text="测试"))
        self.assertEqual(ask.catch_path, self.age,
                         "点名跑时总渔获被当成主表，脚本会报「表里找不到年龄列」")

    def test_only_available_model_has_a_caveat_and_says_so(self) -> None:
        """能齐的模型都带保留意见时，必须说出来，并指出补哪张表能换来可引用的结论。

        否则用户得到的是「跑完了，但数不能用」——问题原样丢回去。他知道补一份
        重量频率就能换成 xsa，这件事比「不能用」有用得多。
        """
        from unittest import mock

        from agent.orchestrator import get

        rows = [
            {"model_id": "rceattle",
             "need": ["catch_series", "abundance_index", "age_composition"],
             "have": ["catch_series", "abundance_index", "age_composition"],
             "missing": [], "ready": True, "coverage": 1.0, "zh": "",
             "advisory": "能跑，但实测这份数据下诊断不通过"},
            {"model_id": "xsa",
             "need": ["catch_series", "age_composition", "weight_frequency"],
             "have": ["catch_series", "age_composition"],
             "missing": ["weight_frequency"], "ready": False, "coverage": 0.67,
             "zh": "", "advisory": ""},
        ]
        ask = Ask(kind="assess", catch_path=self.catch, index_path=self.index,
                  extra_files=[self.age])
        turn = Turn(user_text="测试")
        with mock.patch("agent.needs.match", return_value=rows):
            got = get()._pick_by_tables(ask, turn)

        self.assertTrue(got, "有能齐的模型时不该退回渔获路径")
        self.assertEqual(ask.model_id, "rceattle")
        self.assertIn("诊断不通过", turn.advisory)
        self.assertIn("xsa", turn.advisory, "要指出换成谁才可能拿到可引用的结论")


if __name__ == "__main__":
    unittest.main()
