# -*- coding: utf-8 -*-
"""模型失败时，用户看到的那句话必须指向真正的原因。

实测踩过：LBB 因为「体长组太少」拒绝了一份数据（它自己判 Data are unsuitable），
而系统报给用户的是——

    E_RUN: lbb 以退出码 1 结束 —— Warning message: | package 'Hmisc' was built under R version 4.6.2

真实原因在更上面几行。用户拿着这句话去查 Hmisc，方向从一开始就错了。
"""

from __future__ import annotations

import unittest

from agent import tools
from agent.orchestrator import Reporter

LBB_TAIL = [
    "[LBB] 数值求解未收敛（Linf 估到 18.0 cm，贴近观测最大体长 18.0 cm）",
    "[LBB] 改用 Linf = 19.0 cm（观测最大值 ×1.05）重试",
    "LBB 运行失败： Data are unsuitable ",
    "",
    "[stderr]",
    "Warning messages:",
    "1: package 'R2jags' was built under R version 4.6.2 ",
    "Attaching package: 'Hmisc'",
    "Warning message:",
    "package 'Hmisc' was built under R version 4.6.2 ",
]


class TailHintTest(unittest.TestCase):
    def test_picks_the_error_line_not_the_warning(self) -> None:
        hint = tools._tail_hint(LBB_TAIL)
        self.assertIn("Data are unsuitable", hint)
        self.assertNotIn("Hmisc", hint, "包版本提醒被当成了失败原因")

    def test_only_warnings_falls_back_to_them(self) -> None:
        """一条像错误的都没有时，末行就是唯一信息，不能返回空。"""
        hint = tools._tail_hint(["Warning message:", "package 'x' was built under R version 4.6.2"])
        self.assertTrue(hint)

    def test_empty_tail_is_empty(self) -> None:
        self.assertEqual(tools._tail_hint([]), "")
        self.assertEqual(tools._tail_hint(["", "  "]), "")


class ErrorGlossTest(unittest.TestCase):
    def test_unsuitable_is_translated(self) -> None:
        zh = Reporter._error_gloss("E_RUN: lbb 以退出码 1 结束 —— LBB 运行失败： Data are unsuitable")
        self.assertIn("不适合", zh)
        self.assertIn("不是程序坏了", zh)

    def test_unknown_error_gets_no_gloss(self) -> None:
        """不认识就别硬解释——编一句人话比原样返回更糟。"""
        self.assertEqual(Reporter._error_gloss("E_RUN: 天知道发生了什么"), "")

    def test_missing_package(self) -> None:
        zh = Reporter._error_gloss("there is no package called 'rstan'")
        self.assertIn("环境缺", zh)


if __name__ == "__main__":
    unittest.main()
