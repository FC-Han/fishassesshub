#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""敏感性扫描的测试。

重点是三个「不许」：
  · 不许把扫描当成推荐值（表里必须有这句警告）；
  · 不许无限展开（组数上限先拦，不是闷头跑两小时）；
  · 不许因为一格失败就丢掉整轮（跑不出来本身是结论）。

运行：python -m unittest tests.test_sweep -v
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import sweep  # noqa: E402
from agent.contracts import Outcome  # noqa: E402


class ParseSpecTest(unittest.TestCase):
    def test_range_defaults_to_five_points(self) -> None:
        got = sweep.parse_spec("dep=0.3:0.7")
        self.assertEqual(len(got["values"]), 5)
        self.assertAlmostEqual(got["values"][0], 0.3)
        self.assertAlmostEqual(got["values"][-1], 0.7)

    def test_explicit_point_count(self) -> None:
        self.assertEqual(sweep.parse_spec("m=0.2:0.6:3")["values"], [0.2, 0.4, 0.6])

    def test_choices_are_kept_as_text(self) -> None:
        got = sweep.parse_spec("resilience=High,Medium,Low")
        self.assertEqual(got["values"], ["High", "Medium", "Low"])

    def test_bad_specs_are_rejected_with_a_usable_hint(self) -> None:
        for raw in ("bad", "m=0.5", "m=0.6:0.2", "m=0.2:0.6:1", "m=0.2:0.6:99"):
            with self.assertRaises(ValueError, msg=raw) as ctx:
                sweep.parse_spec(raw)
            self.assertTrue(str(ctx.exception), raw)


class PlanTest(unittest.TestCase):
    def test_two_params_expand_to_cartesian(self) -> None:
        combos = sweep.plan([sweep.parse_spec("dep=0.3:0.7:3"),
                             sweep.parse_spec("m=0.2:0.6:2")])
        self.assertEqual(len(combos), 6)
        self.assertEqual(combos[0], {"dep": 0.3, "m": 0.2})

    def test_over_cap_is_refused_not_truncated(self) -> None:
        """静默截断等于「你以为跑了 36 组，其实跑了 12 组」。必须报错。"""
        with self.assertRaises(ValueError) as ctx:
            sweep.plan([sweep.parse_spec("a=1:2:6"), sweep.parse_spec("b=1:2:6")])
        self.assertIn("36", str(ctx.exception))

    def test_three_params_refused(self) -> None:
        with self.assertRaises(ValueError):
            sweep.plan([sweep.parse_spec("a=1:2:2"), sweep.parse_spec("b=1:2:2"),
                        sweep.parse_spec("c=1:2:2")])


class VerdictTest(unittest.TestCase):
    def _rows(self, vals: list[float]) -> list[dict]:
        return [{"m": 0.2 + 0.1 * i,
                 "metrics": {"stock_status.B_over_Bmsy": v}} for i, v in enumerate(vals)]

    def test_crossing_one_is_called_out(self) -> None:
        """跨过 1 就是结论翻转。这比「变了 10%」重要得多，必须单独说。"""
        txt = sweep._verdict(self._rows([1.4, 1.2, 0.9]), [{"key": "m"}],
                             ["stock_status.B_over_Bmsy"])
        self.assertIn("翻转", txt)

    def test_same_side_only_reports_change(self) -> None:
        txt = sweep._verdict(self._rows([1.4, 1.2, 1.1]), [{"key": "m"}],
                             ["stock_status.B_over_Bmsy"])
        self.assertNotIn("翻转", txt)
        self.assertIn("相对变化", txt)

    def test_single_point_says_it_cannot_judge(self) -> None:
        txt = sweep._verdict(self._rows([1.4]), [{"key": "m"}], ["stock_status.B_over_Bmsy"])
        self.assertIn("判断不了", txt)


class RunTest(unittest.TestCase):
    def _fake(self, model_id, **kw):
        m = float(kw["params"].get("m") or 0)
        out = Outcome(ok=True, usable=True, model_id=model_id, seconds=1.0)
        out.headline = [{"label": "stock_status.B_over_Bmsy", "value": 1.0 + m}]
        return out

    def test_produces_table_figure_and_a_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td, \
             mock.patch("agent.repair.run", side_effect=self._fake):
            res = sweep.run("cmsy", [sweep.parse_spec("m=0.2:0.4:2")],
                            catch="x.csv", outdir=td)
            self.assertEqual(res["n_runs"], 2)
            self.assertTrue(Path(res["csv"]).is_file())
            self.assertTrue(Path(res["html"]).is_file())
            page = Path(res["html"]).read_text(encoding="utf-8")
            self.assertIn("敏感度", page)
            self.assertIn("不是推荐值", page)

    def test_a_failed_cell_does_not_abort_the_sweep(self) -> None:
        calls = {"n": 0}

        def flaky(model_id, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return Outcome(ok=False, model_id=model_id, error="did not converge")
            return self._fake(model_id, **kw)

        with tempfile.TemporaryDirectory() as td, \
             mock.patch("agent.repair.run", side_effect=flaky):
            res = sweep.run("cmsy", [sweep.parse_spec("m=0.2:0.4:2")],
                            catch="x.csv", outdir=td)
        self.assertEqual(res["n_runs"], 2)
        self.assertEqual(res["n_ok"], 1)
        self.assertIn("converge", res["rows"][0]["error"])

    def test_failed_cells_are_never_counted_as_usable(self) -> None:
        with tempfile.TemporaryDirectory() as td, \
             mock.patch("agent.repair.run",
                        return_value=Outcome(ok=False, model_id="x", error="boom")):
            res = sweep.run("x", [sweep.parse_spec("m=0.2:0.4:2")], catch="x.csv", outdir=td)
        self.assertEqual(res["n_usable"], 0)


class MetricMapTest(unittest.TestCase):
    """指标提取要认三种键名。

    踩过：只认 label，于是走 CLI 的那批模型（归一化后键叫 name）扫描表整列
    空白——五格全跑成功了，表里一个数都没有，图也画不出来。
    """

    def _out(self, *rows):
        o = Outcome(ok=True, model_id="x")
        o.headline = list(rows)
        return o

    def test_label_key(self) -> None:
        got = sweep._metric_map(self._out({"label": "SPR", "value": 0.9}))
        self.assertEqual(got, {"SPR": 0.9})

    def test_name_key_is_read_too(self) -> None:
        got = sweep._metric_map(self._out(
            {"name": "stock_status.B_over_Bmsy", "value": 1.25},
            {"name": "stock_status.depletion", "value": 0.625}))
        self.assertEqual(got["stock_status.B_over_Bmsy"], 1.25)
        self.assertEqual(len(got), 2)

    def test_non_numeric_is_skipped(self) -> None:
        got = sweep._metric_map(self._out({"name": "note", "value": "n/a"},
                                          {"name": "ok", "value": 2}))
        self.assertEqual(got, {"ok": 2.0})


if __name__ == "__main__":
    unittest.main()
