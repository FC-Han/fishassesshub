# -*- coding: utf-8 -*-
"""端到端选型矩阵：给什么数据，就该落到哪个模型。

此前单元测试只覆盖「needs.classify / match 的单步行为」和「多表选型的一两条路径」。
用户问的是「能不能真的按数据类型选对模型」，这需要把文件从 intake 一路送到
选型结果上验证，而不是只看某一层的返回值。

本文件用 dry-run 走完整编排链路（不真跑模型，避免套件变慢），逐格断言：
  · 一张表识别成什么数据项；
  · 几张表凑起来哪些模型「齐了」；
  · 用户没点名时系统选谁、点名后是否尊重；
  · 文件有没有被分派到模型真正要的那个槽位。
真跑模型、诊断口径与前端交互另见 test_e2e_model_runs.py / test_e2e_frontend.py。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent import needs
from agent.contracts import Ask, Turn
from agent.orchestrator import Orchestrator

ROOT = Path(__file__).resolve().parents[1]
A = ROOT / "tests" / "artifacts"
CATCH = str(A / "rceattle_catch_pollock.csv")
INDEX = str(A / "rceattle_index_pollock.csv")
COMP = str(A / "rceattle_comp_pollock.csv")
AGE = str(A / "catch_at_age_demo.csv")
GEO = str(A / "geo_jacopever.csv")
LENGTH = str(A / "length_demo.csv")
PLAIN_CATCH = str(ROOT / "data" / "catch_ices.csv")


def _turn(text: str, files: dict[str, str] | None = None) -> Turn:
    """每次新建编排器：会话记忆不能从上一格用例串到下一格。"""
    return Orchestrator().handle(text, files, params={"dry_run": True},
                                 write_report=False)


class ClassifyMatrixTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _csv(self, name: str, header: str, rows: list[str]) -> str:
        p = self.d / name
        p.write_text(header + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
        return str(p)

    def test_each_shape_is_recognized(self) -> None:
        cases = [
            (self._csv("c.csv", "year,catch", ["2000,10"]), {"catch_series"}),
            (self._csv("i.csv", "year,index", ["2000,3"]), {"abundance_index"}),
            (self._csv("l.csv", "year,length_mm,count", ["2000,300,4"]),
             {"length_composition"}),
            (self._csv("m.csv", "year,mean_length", ["2000,320"]), {"mean_length"}),
            (self._csv("a.csv", "year,age,catch", ["2000,0,10"]),
             {"catch_at_age", "age_composition"}),
            (self._csv("g.csv", "year,lon,lat,density", ["2000,120,30,2"]),
             {"geo_records"}),
            (self._csv("x.csv", "foo,bar", ["1,2"]), set()),
        ]
        for path, expected in cases:
            with self.subTest(path=Path(path).name):
                self.assertEqual(set(needs.classify(path)["items"]), expected)

    def test_geo_table_does_not_pretend_to_be_a_catch_series(self) -> None:
        """带坐标的表被当渔获序列送去 cmsy，等于把「在哪」这层信息扔掉。"""
        self.assertNotIn("catch_series", needs.classify(GEO)["items"])

    def test_real_fixtures_are_recognized_as_intended(self) -> None:
        """测试用的真 fixture 不能悄悄变成 unknown——否则后面所有用例都在测空集。"""
        self.assertIn("age_composition", needs.classify(COMP)["items"])
        self.assertIn("abundance_index", needs.classify(INDEX)["items"])
        self.assertIn("catch_series", needs.classify(CATCH)["items"])
        self.assertIn("geo_records", needs.classify(GEO)["items"])
        self.assertIn("length_composition", needs.classify(LENGTH)["items"])

    def test_duplicate_table_is_not_counted_twice(self) -> None:
        sv = needs.survey([CATCH, CATCH])
        self.assertEqual(set(sv), {"catch_series"})
        self.assertEqual(len(sv["catch_series"].get("also", [])), 1)


class MatchMatrixTest(unittest.TestCase):
    def _rows(self, paths: list[str]) -> dict[str, dict]:
        return {r["model_id"]: r for r in needs.match(needs.survey(paths))}

    def test_catch_only(self) -> None:
        rows = self._rows([CATCH])
        self.assertTrue(rows["cmsy"]["ready"])
        self.assertFalse(rows["spict"]["ready"])
        self.assertEqual(rows["spict"]["missing"], ["abundance_index"])

    def test_catch_plus_index(self) -> None:
        rows = self._rows([CATCH, INDEX])
        for mid in ("spict", "aspic", "jabba"):
            with self.subTest(mid=mid):
                self.assertTrue(rows[mid]["ready"], rows[mid]["missing"])

    def test_three_tables_make_xsa_ready(self) -> None:
        rows = self._rows([CATCH, INDEX, AGE])
        self.assertTrue(rows["xsa"]["ready"], rows["xsa"]["missing"])

    def test_geo_records_only_match_spatial_models(self) -> None:
        rows = self._rows([GEO])
        self.assertTrue(rows["sdmtmb"]["ready"])
        self.assertFalse(rows["cmsy"]["ready"])

    def test_advisory_models_are_flagged_and_do_not_win_pick(self) -> None:
        """rceattle/sporc 能跑但这批数据诊断不过：标记要带出，选型要让位。

        这里必须用 `year,age,catch`（真的年龄别渔获）才轮得到 xsa 竞争：
        `year,age,n` 的 n 是采样计数，按组成用，那种情况下 rceattle 才是对的
        答案（它要 catch_series + index + age_composition）。
        """
        rows = needs.match(needs.survey([CATCH, INDEX, AGE]))
        by_id = {r["model_id"]: r for r in rows}
        for mid in ("rceattle", "sporc"):
            with self.subTest(mid=mid):
                self.assertTrue(by_id[mid]["ready"])
                self.assertTrue(by_id[mid]["advisory"], "台账的保留意见要一路带到候选行")

        # 真正的排序发生在 _pick_by_tables，而非 needs.match：
        # 同样齐三张表，先给能引用的 xsa，而不是跑得完但结论不可引用的 rceattle。
        self.assertEqual(self._pick_age(), "xsa")

    @staticmethod
    def _pick_age() -> str | None:
        return _turn("用这三张表看看资源状态",
                     {"catch": CATCH, "index": INDEX, "attach": [AGE]}).ask.model_id

    def test_native_dir_models_never_claim_csv_ready(self) -> None:
        rows = self._rows([CATCH, INDEX, AGE])
        for mid in ("asap", "sam", "gmacs", "amak", "casal"):
            with self.subTest(mid=mid):
                self.assertNotIn(mid, rows)


class EndToEndPickTest(unittest.TestCase):
    def test_catch_only_does_not_jump_to_an_age_model(self) -> None:
        t = _turn("看看状态", {"catch": PLAIN_CATCH})
        self.assertEqual(t.ask.kind, "assess")
        self.assertNotIn(t.ask.model_id, ("xsa", "rceattle", "sporc"))

    def test_three_tables_auto_pick_xsa(self) -> None:
        """给了年龄表还落到只要渔获的模型，等于把用户给的信息扔了。"""
        t = _turn("用这三张表看看资源状态",
                  {"catch": CATCH, "index": INDEX, "attach": [AGE]})
        self.assertEqual(t.ask.kind, "run_one")
        self.assertEqual(t.ask.model_id, "xsa")

    def test_pointed_model_is_not_silently_replaced(self) -> None:
        t = _turn("跑一下 rceattle",
                  {"catch": CATCH, "index": INDEX, "attach": [COMP]})
        self.assertEqual(t.ask.model_id, "rceattle")

    def test_length_table_routes_to_a_length_model(self) -> None:
        t = _turn("看看状态", {"catch": LENGTH})
        self.assertEqual(t.ask.kind, "run_one")
        self.assertIn(t.ask.model_id, ("lbb", "lbspr", "mlz", "tropfishr"))

    def test_geo_table_routes_to_a_spatial_model(self) -> None:
        t = _turn("看看状态", {"catch": GEO})
        self.assertEqual(t.ask.kind, "run_one")
        self.assertIn(t.ask.model_id, ("sdmtmb", "vast"))

    def test_comp_table_goes_to_its_own_slot(self) -> None:
        """塞进 catch_path 会让模型把组成表当渔获喂进去——列名同为 catch 时不报错，只是数全错。"""
        from agent.orchestrator import _assign_tables

        ask = Ask(kind="run_one", catch_path=CATCH, index_path=INDEX)
        _assign_tables(ask, "rceattle", needs.survey([CATCH, INDEX, COMP]))
        self.assertEqual(ask.comp_path, COMP)
        self.assertNotEqual(ask.catch_path, COMP)

    def test_unknown_table_does_not_crash(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "mystery.csv"
            p.write_text("foo,bar\n1,2\n", encoding="utf-8")
            t = _turn("看看状态", {"catch": str(p)})
            self.assertTrue(t.reply)


if __name__ == "__main__":
    unittest.main()
