# -*- coding: utf-8 -*-
"""岔路口之后：用户直接报数，系统接着上一轮的模型跑。

场景很具体：上一轮说了「mlz 还差 Linf、K、t0」，用户回「Linf 86.9，K 0.16，t0 0」。
如果解析不出来，他就得补一句「跑一下 mlz」——那句话对用户没有任何信息量，
只是为了迁就解析器。

要守两条：
  1. 只在「参数名贴着数字」时取值。句子里随便一个数字不能被当成参数——
     把「我有 30 年数据」读成 Lc=30，会让结论差一截，而且看不出来。
  2. 读到了必须原样回显。参数是从口语里抽的，抽错不会报错，只会让结论偏，
     所以要让用户当场能看见「系统读成了什么」。
"""

from __future__ import annotations

import unittest

from agent import tools
from agent.contracts import Ask, Turn
from agent.orchestrator import Intake, Orchestrator


class ExtractParamsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.intake = Intake()

    def test_reads_labelled_growth_params(self) -> None:
        p = self.intake._extract_params("Linf 86.9，K 0.16，t0 0，Lc 30")
        self.assertAlmostEqual(p["linf"], 86.9)
        self.assertAlmostEqual(p["k"], 0.16)
        self.assertAlmostEqual(p["t0"], 0.0)
        self.assertAlmostEqual(p["lc"], 30.0)

    def test_t0_zero_survives(self) -> None:
        """t0=0 是合法值（vB 生长方程常这么取）。用真值判断会把它丢掉。"""
        self.assertIn("t0", self.intake._extract_params("t0=0"))

    def test_m_over_k_does_not_become_k(self) -> None:
        """「M/K 1.5」不能顺手读出 K=1.5——那是两个不同的量。"""
        p = self.intake._extract_params("M/K 1.5")
        self.assertAlmostEqual(p["mk"], 1.5)
        self.assertNotIn("k", p)

    def test_bare_numbers_are_not_params(self) -> None:
        p = self.intake._extract_params("我有 30 年的渔获数据，从 1995 到 2024")
        for k in ("linf", "k", "t0", "lc", "m"):
            self.assertNotIn(k, p, f"句子里没有参数名，却读出了 {k}")

    def test_chinese_wording(self) -> None:
        p = self.intake._extract_params("渐近体长是 86.9，生长系数 0.16，理论零龄是 0")
        self.assertAlmostEqual(p["linf"], 86.9)
        self.assertAlmostEqual(p["k"], 0.16)
        self.assertAlmostEqual(p["t0"], 0.0)

    def test_unit_from_words(self) -> None:
        self.assertEqual(self.intake._extract_params("体长单位是毫米")["unit"], "mm")
        self.assertEqual(self.intake._extract_params("单位：cm")["unit"], "cm")


class ResumeForkTest(unittest.TestCase):
    def setUp(self) -> None:
        self.o = Orchestrator()

    def _fork_turn(self) -> Turn:
        """造一个「上一轮是岔路口」的状态，不发请求、不跑模型。"""
        ask = Ask(kind="fork", catch_path="x.csv")
        prev = Turn(user_text="看看这份表")
        prev.ask = ask
        prev.fork = {"shape": {"kind": "mean_length"}, "fits": [
            {"model_id": "mlz", "runnable": True,
             "missing": [{"arg": "--linf"}, {"arg": "--k"}, {"arg": "--t0"}, {"arg": "--lc"}]},
        ]}
        self.o._last_turn = prev
        return prev

    def test_numbers_alone_continue_the_previous_model(self) -> None:
        self._fork_turn()
        turn = Turn(user_text="Linf 86.9，K 0.16，t0 0，Lc 30")
        turn.ask = Ask(kind="assess", catch_path=None, params={"linf": 86.9, "k": 0.16,
                                                               "t0": 0.0, "lc": 30.0})
        self.o._resume_fork(turn)
        self.assertEqual(turn.ask.kind, "run_one")
        self.assertEqual(turn.ask.model_id, "mlz")
        self.assertEqual(turn.ask.catch_path, "x.csv", "上一轮的数据要沿用，用户不会再贴一遍")

    def test_no_numbers_no_hijack(self) -> None:
        """岔路口之后用户聊别的，不能被硬拽回那个模型。"""
        self._fork_turn()
        turn = Turn(user_text="支持哪些模型")
        turn.ask = Ask(kind="catalog", params={})
        self.o._resume_fork(turn)
        self.assertEqual(turn.ask.kind, "catalog")
        self.assertIsNone(turn.ask.model_id)

    def test_partial_numbers_still_continue(self) -> None:
        """只补了两项也照样跑——缺什么由执行层列出来，比在这里猜准。"""
        self._fork_turn()
        turn = Turn(user_text="linf 86.9")
        turn.ask = Ask(kind="assess", params={"linf": 86.9})
        self.o._resume_fork(turn)
        self.assertEqual(turn.ask.model_id, "mlz")


class MlzRequiredTest(unittest.TestCase):
    def test_lc_is_required(self) -> None:
        """MLZ 缺 Lc 会在 JAGS 里报 `Lc length=0`——这是模型必需项，
        不是「可选的高级设置」。标成可选会让用户跑到一半才看到一句看不懂的报错。"""
        ex = tools.load_exec()["mlz"]
        args = {x.get("arg") for x in tools.required_params(ex)}
        self.assertIn("--lc", args)
        self.assertIn("--linf", args)


if __name__ == "__main__":
    unittest.main()
