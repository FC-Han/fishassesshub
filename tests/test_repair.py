#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""自动修复层的测试。

这里测的不是「能不能修好」，而是**修的边界**：
该修的修、不该修的绝不碰、修过必须留痕。

运行：python -m unittest tests.test_repair -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import repair  # noqa: E402
from agent.contracts import Outcome  # noqa: E402


def _fail(err: str) -> Outcome:
    return Outcome(ok=False, model_id="x", error=err)


class DetectTest(unittest.TestCase):
    def test_missing_package_is_repairable(self) -> None:
        for err in ("Error in library(SAMtool) : there is no package called 'SAMtool'",
                    "package or namespace load failed for ‘wham’"):
            got = repair.detect(_fail(err))
            self.assertIsNotNone(got, err)
            self.assertEqual(got["kind"], "r_pkg")

    def test_convergence_failure_is_not_repairable(self) -> None:
        """目标函数不收敛不修。重试到收敛等于把调参结果包装成拟合结果。"""
        for err in ("objective function is Inf, model did not converge",
                    "退出码 1: Error in optim(...) : non-finite finite-difference value",
                    "B/Bmsy 顶在 1e16，诊断未通过"):
            self.assertIsNone(repair.detect(_fail(err)), err)

    def test_unknown_function_is_not_mistaken_for_package(self) -> None:
        """`could not find function "fitfun"` 可能是包内函数没导出，装包没用。"""
        self.assertIsNone(repair.detect(_fail('Error: could not find function "fitfun"')))

    def test_ok_outcome_is_never_touched(self) -> None:
        out = Outcome(ok=True, model_id="x")
        self.assertIsNone(repair.detect(out))


class RunTest(unittest.TestCase):
    def test_repairs_once_then_reruns(self) -> None:
        calls = {"n": 0}

        def fake_run(model_id, **kw):
            calls["n"] += 1
            if calls["n"] == 1:
                return _fail("there is no package called 'SAMtool'")
            return Outcome(ok=True, model_id=model_id)

        with mock.patch("agent.tools.run", side_effect=fake_run), \
             mock.patch.object(repair, "install_r_package", return_value=(True, "已装")):
            out = repair.run("sam")
        self.assertTrue(out.ok)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(len(out.repairs), 1)
        self.assertTrue(out.repairs[0]["done"])

    def test_failed_install_does_not_rerun(self) -> None:
        """装不上还硬跑一遍，只会白等一次超时——那不是修复，是撞运气。"""
        calls = {"n": 0}

        def fake_run(model_id, **kw):
            calls["n"] += 1
            return _fail("there is no package called 'Nope'")

        with mock.patch("agent.tools.run", side_effect=fake_run), \
             mock.patch.object(repair, "install_r_package", return_value=(False, "CRAN 装不到")):
            out = repair.run("x")
        self.assertFalse(out.ok)
        self.assertEqual(calls["n"], 1)
        self.assertFalse(out.repairs[0]["done"])

    def test_non_repairable_error_runs_exactly_once(self) -> None:
        calls = {"n": 0}

        def fake_run(model_id, **kw):
            calls["n"] += 1
            return _fail("model did not converge")

        with mock.patch("agent.tools.run", side_effect=fake_run):
            out = repair.run("x")
        self.assertEqual(calls["n"], 1)
        self.assertEqual(out.repairs, [])

    def test_same_package_is_not_retried_forever(self) -> None:
        """同一个包修过一次还报，就该停——否则每轮都装一次、跑一次。"""
        calls = {"n": 0}

        def fake_run(model_id, **kw):
            calls["n"] += 1
            return _fail("there is no package called 'Zzz'")

        with mock.patch("agent.tools.run", side_effect=fake_run), \
             mock.patch.object(repair, "install_r_package", return_value=(True, "装了")):
            repair.run("x")
        self.assertLessEqual(calls["n"], repair.MAX_RUNS)


class ParamSpellingTest(unittest.TestCase):
    def test_spelling_variant_is_accepted(self) -> None:
        got, fixes = repair.normalize_params("lbspr", {"l_inf": 45, "k": 0.3})
        self.assertIn("linf", got)
        self.assertNotIn("l_inf", got)
        self.assertEqual(len(fixes), 1)
        self.assertEqual(fixes[0]["kind"], "param_spelling")

    def test_semantic_nearby_is_not_auto_substituted(self) -> None:
        """m 与 m_prior 语义不同：自动顶替就是替用户改口径。只能留着等他说。"""
        got, fixes = repair.normalize_params("cmsy", {"m": 0.5})
        self.assertEqual(got, {"m": 0.5})
        self.assertEqual(fixes, [])

    def test_unknown_model_changes_nothing(self) -> None:
        """没有台账就没有「这个模型认哪些参数」，不能凭猜把参数名换掉。"""
        got, fixes = repair.normalize_params("no_such_model", {"zzz_custom": 1})
        self.assertEqual(got, {"zzz_custom": 1})
        self.assertEqual(fixes, [])

    def test_global_param_spelling_still_fixed_without_ledger(self) -> None:
        """但 l_inf → linf 这类拼写变体与模型无关，是全局已知的参数名。

        2026-12-04 把 linf/k/m/l50 等加进 ASSESS_FLAGS（SS3 的生物学参数
        要走命令行透传），于是这条也跟着变：未知模型下 l_inf 仍会被正名。
        这不是语义替换——l_inf 与 linf 指的是同一个量，换个模型也一样。
        """
        got, fixes = repair.normalize_params("no_such_model", {"l_inf": 1})
        self.assertEqual(got, {"linf": 1})
        self.assertEqual([f["kind"] for f in fixes], ["param_spelling"])


class ParamPlaceholderTest(unittest.TestCase):
    """「用内置默认值」不能真的当值传下去。

    网页上传那条路实测过：cmsy 第一次退出码 5，执行智能体重试时把
    `startbio/intbio/endbio` 显式传成 `"defaulted"`——它的意思是「走脚本内置
    默认」，但脚本收到的是字面量 `defaulted`，argparse 解析失败又退出码 5，
    第二次也白跑。用户看到的是「连续两次退出码 5」，数据和方法都没问题。

    这类占位词必须拦在送进模型之前：宁可让脚本自己用默认值，也不能递一串
    它读不懂的说明文字。
    """

    def test_defaulted_placeholder_is_dropped(self) -> None:
        got, fixes = repair.normalize_params(
            "cmsy", {"resilience": "Low", "startbio": "defaulted",
                     "intbio": "defaulted", "endbio": "defaulted"})
        self.assertEqual(got, {"resilience": "Low"})
        self.assertEqual(sorted(f["to"] for f in fixes),
                         ["endbio", "intbio", "startbio"])
        self.assertTrue(all(f["kind"] == "param_placeholder" for f in fixes))

    def test_chinese_placeholder_is_dropped(self) -> None:
        got, _ = repair.normalize_params(
            "cmsy", {"startbio": "内置默认值（显式传入，结果中标记 defaulted）"})
        self.assertEqual(got, {})

    def test_real_values_are_untouched(self) -> None:
        got, fixes = repair.normalize_params(
            "cmsy", {"startbio": "0.2,0.6", "resilience": "Low", "nsims": 1000})
        self.assertEqual(got, {"startbio": "0.2,0.6", "resilience": "Low", "nsims": 1000})
        self.assertEqual(fixes, [])

    def test_enum_words_are_not_placeholders(self) -> None:
        """中文枚举（绝对/相对）是合法取值，不能被当成占位词丢掉。"""
        got, _ = repair.normalize_params("sporc", {"index_scale": "绝对"})
        self.assertEqual(got, {"index_scale": "绝对"})


if __name__ == "__main__":
    unittest.main()