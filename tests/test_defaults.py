# -*- coding: utf-8 -*-
"""参数推断层（agent/defaults.py）的回归测试。

这一层最怕两件事，测试就围绕它们写：
  1. **推不出来却硬给一个数**。那等于替用户假设了一个种群，而报告上看不出来。
  2. **推得出来却不说**。推断值悄悄进了模型，用户以为报告里是他自己的参数。

所以每条断言分两面：值对不对、有没有把「这是推的」讲清楚。
"""

from __future__ import annotations

import pathlib
import tempfile
import unittest

from agent import defaults, tools

ART = pathlib.Path(__file__).parent / "artifacts"
LEN_MM = ART / "length_demo.csv"                    # year,length_mm,count
CAA = ART / "catch_at_age_demo.csv"                 # year,age,catch
MEANLEN = ART / "mlz_mean_length_demo.csv"          # year,mean_length,sample_size


def _ex(mid: str) -> dict:
    return tools.load_exec().get(mid) or {}


class CollectTest(unittest.TestCase):
    def test_reads_length_and_age(self) -> None:
        st = defaults.collect([str(LEN_MM)])
        self.assertIsNotNone(st.lmax)
        self.assertGreater(st.n_len, 0)

        st2 = defaults.collect([str(CAA)])
        self.assertEqual(st2.tmax, 7.0)      # 样例最后一年的最大年龄

    def test_missing_file_is_not_fatal(self) -> None:
        """推断是锦上添花，读不动就当没有——不能因为它把一次能跑的执行弄挂。"""
        st = defaults.collect(["/no/such/file.csv", None, ""])
        self.assertIsNone(st.lmax)
        self.assertIsNone(st.tmax)

    def test_unit_from_column_name(self) -> None:
        st = defaults.collect([str(LEN_MM)])
        self.assertIsNotNone(st.unit_hint)
        self.assertEqual(st.unit_hint[0], "mm")
        self.assertEqual(st.unit_hint[2], "high")


class FillTest(unittest.TestCase):
    def test_lbspr_gets_all_four_from_length_table(self) -> None:
        f = defaults.fill("lbspr", _ex("lbspr"), {}, [str(LEN_MM)])
        keys = {g.key for g in f.guessed}
        self.assertEqual(f.unfilled, [])
        self.assertTrue({"linf", "mk", "l50", "l95"} <= keys)
        got = {g.key: g.value for g in f.guessed}
        # Linf 应略大于数据里的最大体长（P99=360），而不是小一大截
        self.assertGreater(got["linf"], 360)
        self.assertLess(got["linf"], 420)
        # L50 必须小于 Linf，否则成熟体长晚于渐近体长，物理上讲不通
        self.assertLess(got["l50"], got["linf"])

    def test_unit_is_filled_even_though_it_is_not_required(self) -> None:
        """unit 有默认值（cm），但默认值是错的——它必须跟着推。"""
        self.assertNotIn("--unit", [x["arg"] for x in tools.missing_params(_ex("lbspr"), {})])
        f = defaults.fill("lbspr", _ex("lbspr"), {}, [str(LEN_MM)])
        self.assertEqual(f.params.get("unit"), "mm")

    def test_user_value_is_never_overwritten(self) -> None:
        f = defaults.fill("lbspr", _ex("lbspr"),
                          {"linf": 45, "mk": 1.8, "l50": 20, "l95": 24, "unit": "cm"},
                          [str(LEN_MM)])
        self.assertEqual(f.guessed, [])
        self.assertEqual(f.params["linf"], 45)
        self.assertEqual(f.params["unit"], "cm")

    def test_xsa_m_from_max_age(self) -> None:
        f = defaults.fill("xsa", _ex("xsa"), {}, [str(CAA)])
        got = {g.key: g.value for g in f.guessed}
        self.assertIn("m", got)
        # tmax=7：两条公式落在 0.6~0.9 之间，几何均值应在这个区间内部
        self.assertGreater(got["m"], 0.5)
        self.assertLess(got["m"], 1.0)
        m = next(g for g in f.guessed if g.key == "m")
        self.assertLessEqual(m.low, m.value)
        self.assertGreaterEqual(m.high, m.value)

    def test_mlz_refuses_to_invent_growth_params(self) -> None:
        """只有年均体长、没有体长频率也没有年龄表：Linf/K/t0 一个都推不出来。

        这里**不能**拿「常见值」顶上。K=1.2、t0=-0.1 这类数字看着无害，
        但它把「我不知道」变成了「我知道」，而报告上看不出区别。
        """
        f = defaults.fill("mlz", _ex("mlz"), {}, [str(MEANLEN)])
        self.assertEqual(f.guessed, [])
        self.assertTrue({"--linf", "--k", "--t0"} <= {u["arg"] for u in f.unfilled})
        self.assertTrue(any("推" in n or "没有" in n for n in f.notes))

    def test_cmsy_resilience_defaults_to_medium(self) -> None:
        """cmsy 走 CLI，没声明必填，但没 r 先验会被插件入口拒掉。"""
        f = defaults.fill("cmsy", _ex("cmsy"), {},
                          [str(ART / "rceattle_catch_pollock.csv")])
        self.assertEqual(f.params.get("resilience"), "Medium")
        g = next(g for g in f.guessed if g.key == "resilience")
        # 这不是从数据看出来的，把握必须标低，且要提醒做敏感性
        self.assertEqual(g.confidence, "low")
        self.assertIn("敏感性", g.matters)

    def test_species_is_never_guessed(self) -> None:
        f = defaults.fill("fishbase_fishlife", _ex("fishbase_fishlife"), {}, [str(CAA)])
        self.assertNotIn("species", f.params)
        self.assertTrue(any("species" in str(u) for u in f.unfilled))


class ReplyTest(unittest.TestCase):
    def test_reply_states_basis_and_offers_override(self) -> None:
        f = defaults.fill("lbspr", _ex("lbspr"), {}, [str(LEN_MM)])
        text = defaults.reply_lines(f)
        self.assertIn("推断值", text)
        self.assertIn("依据", text)
        self.assertIn("出处", text)
        # 必须给出改法，否则用户只能重开一轮
        self.assertIn("设成", text)
        # 低把握的项要建议扫一遍
        self.assertIn("--sweep", text)

    def test_empty_fill_says_nothing(self) -> None:
        self.assertEqual(defaults.reply_lines(defaults.Fill()), "")
