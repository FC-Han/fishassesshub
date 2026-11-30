#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LBSPR 适配器测试。

设计原则：每条测试都必须**能失败**。尤其是校验规则——这些规则存在的理由
是 LBSPR 自己的 ``validObject`` 拦不住它们（MK=0、L95>=Linf），所以每条
都配了一个"模型层不会拦"的对照断言。

不依赖 R 的部分必须永远通过；依赖本机 R 的部分在缺失时 skip，不假装通过。

运行：python -m unittest tests.test_lbsp_adapter -v
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.lbsp_adapter import (  # noqa: E402
    CHECKS,
    LbspAdapter,
    LbspInput,
    check_bin_grid,
    check_counts_integer,
    check_maturity_ordering,
    check_mk_positive,
    check_mll_consistency,
    check_units_vs_linf,
    check_year_order,
    check_years_nonempty,
)
from core.assessment_adapter import (  # noqa: E402
    EnvironmentNotReady,
    InputValidationError,
    ModelRunError,
    RunArtifact,
)


def good_input(**overrides) -> LbspInput:
    """一份能通过全部校验的输入（结构复制官方示例，数值是简化的）。"""
    base = dict(
        linf=100.0,
        mk=1.5,
        l50=66.0,
        l95=70.0,
        years=[2010, 2011, 2012],
        bins=[5.0 * i + 2.5 for i in range(26)],
        counts=[[10.0] * 3 for _ in range(26)],
        species="test",
        l_units="mm",
        bin_width=5.0,
    )
    base.update(overrides)
    return LbspInput(**base)


def codes(issues) -> list[str]:
    return [i.rule_id for i in issues]


def blocking(issues) -> list:
    return [i for i in issues if i.severity == "block"]


class TestInputValidation(unittest.TestCase):
    def test_good_input_has_no_blocking_issue(self) -> None:
        issues = []
        for check in CHECKS:
            issues.extend(check(good_input(), {}))
        self.assertEqual(blocking(issues), [], f"合格输入不应有阻断项: {[str(i) for i in issues]}")

    def test_zero_sample_year_blocks(self) -> None:
        """R01：某年零样本。模型只会报 'missing values'，指不到原因。"""
        rows = [[10.0, 0.0, 10.0] for _ in range(26)]
        issues = check_years_nonempty(good_input(counts=rows))
        self.assertIn("R01", codes(issues))
        self.assertEqual(blocking(issues)[0].severity, "block")

    def test_mk_zero_blocks(self) -> None:
        """R02：MK=0。validObject 只查 MK<0，因此**必须由我们在外部拦**。"""
        issues = check_mk_positive(good_input(mk=0.0))
        self.assertIn("R02", codes(issues))
        self.assertTrue(blocking(issues))

    def test_mk_negative_blocks(self) -> None:
        self.assertTrue(blocking(check_mk_positive(good_input(mk=-1.0))))

    def test_l95_above_linf_blocks(self) -> None:
        """R03：L95>=Linf。实测 validObject 会放行（L95=120, Linf=100 通过）。"""
        issues = check_maturity_ordering(good_input(l95=120.0))
        self.assertIn("R03", codes(issues))
        self.assertTrue(any("L95 < Linf" in i.message for i in blocking(issues)))

    def test_l50_above_l95_blocks(self) -> None:
        self.assertTrue(blocking(check_maturity_ordering(good_input(l50=80.0))))

    def test_non_uniform_bins_block(self) -> None:
        """R04：间距不一致。BinWidth 槽位不参与 freq 路径，模型不会纠正。"""
        bins = [2.5, 7.5, 12.5, 20.0, 25.0]
        issues = check_bin_grid(good_input(bins=bins))
        self.assertIn("R04", codes(issues))
        self.assertTrue(blocking(issues))

    def test_bin_width_mismatch_is_warning_not_block(self) -> None:
        """BinWidth 与数据间距不符只是提醒：freq 路径下它确实不参与计算。"""
        issues = check_bin_grid(good_input(bin_width=10.0))
        self.assertIn("R04", codes(issues))
        self.assertEqual(blocking(issues), [])

    def test_fractional_counts_block(self) -> None:
        """R05：比例/小数值。不报错，但离散似然含义失效。"""
        rows = [[10.0] * 3 for _ in range(26)]
        rows[3][1] = 0.25
        issues = check_counts_integer(good_input(counts=rows))
        self.assertIn("R05", codes(issues))

    def test_negative_counts_block(self) -> None:
        rows = [[10.0] * 3 for _ in range(26)]
        rows[0][0] = -1.0
        self.assertTrue(blocking(check_counts_integer(good_input(counts=rows))))

    def test_partial_mll_trio_blocks(self) -> None:
        """R06：只给 MLL+fDisc 不给 sdLegal → R 端 'argument is of length zero'。"""
        issues = check_mll_consistency(good_input(mll=60.0, f_disc=0.5))
        self.assertIn("R06", codes(issues))
        self.assertTrue(blocking(issues))

    def test_complete_mll_trio_passes(self) -> None:
        issues = check_mll_consistency(good_input(mll=60.0, f_disc=0.5, sd_legal=1.0))
        self.assertEqual(issues, [])

    def test_unsorted_years_warn(self) -> None:
        """R07：年份乱序。平滑器按时间推进，会被静默按序处理。"""
        issues = check_year_order(good_input(years=[2012, 2010, 2011]))
        self.assertIn("R07", codes(issues))
        self.assertEqual(blocking(issues), [])

    def test_duplicate_years_warn(self) -> None:
        self.assertIn("R07", codes(check_year_order(good_input(years=[2010, 2010, 2012]))))

    def test_unit_scale_sanity(self) -> None:
        """L_units 只做量级提醒：它不参与换算，标错不报错也不改变结果。"""
        self.assertIn("R04", codes(check_units_vs_linf(good_input(l_units="mm", linf=12.0))))
        self.assertEqual(check_units_vs_linf(good_input()), [])

    def test_shape_mismatch_blocks(self) -> None:
        data = good_input()
        data.counts = data.counts[:-1]
        adapter = LbspAdapter(tempfile.mkdtemp())
        self.assertTrue(blocking(adapter.validate_input(data)))


class TestMaskedOptimError(unittest.TestCase):
    """E_MASKED_OPTIM：R 的真实错误被 '$ operator is invalid' 覆盖时必须还原。"""

    def test_masked_error_becomes_input_error(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        adapter = LbspAdapter(tmp, rscript="fake-Rscript")
        run_dir = tmp / "runs" / "x"
        (run_dir / "input").mkdir(parents=True)
        (run_dir / "error.txt").write_text(
            "LBSPRfit 失败: $ operator is invalid for atomic vectors", encoding="utf-8"
        )
        fake = mock.Mock(returncode=2, stdout="", stderr="")
        with mock.patch("adapters.lbsp_adapter.subprocess.run", return_value=fake):
            with self.assertRaises(InputValidationError) as ctx:
                adapter._invoke(good_input(), {}, run_dir, 10.0)
        self.assertIn("E_MASKED_OPTIM", ctx.exception.message)
        self.assertIn("M/K", ctx.exception.message)

    def test_plain_fit_error_stays_run_error(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        adapter = LbspAdapter(tmp, rscript="fake-Rscript")
        run_dir = tmp / "runs" / "y"
        (run_dir / "input").mkdir(parents=True)
        (run_dir / "error.txt").write_text("读 params.json 失败: boom", encoding="utf-8")
        fake = mock.Mock(returncode=2, stdout="", stderr="")
        with mock.patch("adapters.lbsp_adapter.subprocess.run", return_value=fake):
            with self.assertRaises(ModelRunError):
                adapter._invoke(good_input(), {}, run_dir, 10.0)


class TestResultParsing(unittest.TestCase):
    def _artifact(self, key: dict, diag: dict | None) -> RunArtifact:
        tmp = Path(tempfile.mkdtemp())
        run_dir = tmp / "runs" / "k"
        run_dir.mkdir(parents=True)
        (run_dir / "key_quantities.json").write_text(json.dumps(key, ensure_ascii=False), encoding="utf-8")
        if diag is not None:
            (run_dir / "diagnostics.json").write_text(json.dumps(diag, ensure_ascii=False), encoding="utf-8")
        return RunArtifact("t" * 12, run_dir, 0, 1.0)

    def _key(self) -> dict:
        return {
            "spr": [0.4372, 0.5405],
            "fm": [0.56, 0.37],
            "sl50": [49.1, 46.35],
            "sl95": [62.9, 59.79],
            "spr_smoothed": [0.44, 0.45],
            "fm_smoothed": [0.55, 0.54],
            "spr_mean": 0.48885,
            "years": [2014, 2015],
            "linf": 100.0,
            "mk": 1.5,
            "l50": 66.0,
            "l95": 70.0,
            "l_units": "mm",
            "bin_width_used": 5.0,
            "use_cpp": True,
            "n_years": 2,
            "n_bins": 26,
            "sample_size_total": 2868,
            "package_version": "0.1.6",
            "r_version": "R version 4.6.1",
            "convergence_note": "not provided by LBSPR",
        }

    def test_extract_results_shape(self) -> None:
        art = self._artifact(self._key(), {"usable": True, "items": {}})
        res = LbspAdapter(tempfile.mkdtemp()).extract_results(art)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["model_id"], "lbspr")
        self.assertAlmostEqual(res["quantities"]["stock_status"]["SPR_mean"]["value"], 0.48885)
        # 最新一年应取序列末位，不是首位
        self.assertAlmostEqual(res["quantities"]["stock_status"]["SPR_latest"]["value"], 0.5405)
        self.assertEqual(len(res["quantities"]["series"]["SPR"]["value"]), 2)
        self.assertTrue(res["provenance"]["use_cpp"])

    def test_convergence_is_declared_unavailable(self) -> None:
        """不得伪造收敛码：LBSPR 不提供，输出必须显式声明。"""
        art = self._artifact(self._key(), {"usable": True, "items": {}})
        res = LbspAdapter(tempfile.mkdtemp()).extract_results(art)
        self.assertFalse(res["provenance"]["convergence_available"])
        self.assertIn("not provided", res["provenance"]["convergence_note"])

    def test_reference_points_are_not_invented(self) -> None:
        """LBSPR 不估参考点。输出里不能出现 Bmsy/Fmsy 一类字段。"""
        art = self._artifact(self._key(), {"usable": True, "items": {}})
        res = LbspAdapter(tempfile.mkdtemp()).extract_results(art)
        rp = res["quantities"]["reference_points"]
        self.assertIn("note", rp)
        self.assertNotIn("Bmsy", rp)
        self.assertNotIn("Fmsy", rp)

    def test_missing_key_file_raises(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        art = RunArtifact("t" * 12, tmp, 0, 1.0)
        with self.assertRaises(ModelRunError):
            LbspAdapter(tmp).extract_results(art)

    def test_missing_diagnostics_raises(self) -> None:
        art = self._artifact(self._key(), None)
        with self.assertRaises(ModelRunError):
            LbspAdapter(tempfile.mkdtemp()).diagnose(art)

    def test_diagnose_passes_through_failed_items(self) -> None:
        diag = {
            "usable": False,
            "items": {
                "boundary": {"pass": False, "value": 1.0, "criterion": "SPR < 0.999", "reason": "pinned at 1"}
            },
            "failed_items": ["boundary"],
            "unknown_items": [],
            "spr_cv": [0.08],
            "descriptive": {"max_abs_proportion_deviation": 0.051},
            "convergence_note": "not provided",
            "note": "usable=TRUE means our checks passed",
        }
        art = self._artifact(self._key(), diag)
        out = LbspAdapter(tempfile.mkdtemp()).diagnose(art)
        self.assertFalse(out["usable"])
        self.assertEqual(out["failed"], ["boundary"])
        self.assertFalse(out["checks"]["boundary"]["pass"])
        self.assertFalse(out["convergence_available"])


class TestEnvironmentFailure(unittest.TestCase):
    def test_no_r_gives_environment_error(self) -> None:
        tmp = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"FISHASSESS_RSCRIPT": ""}, clear=False):
            adapter = LbspAdapter(tmp)
            self.assertIsNone(adapter.rscript)
            with self.assertRaises(EnvironmentNotReady) as ctx:
                adapter.run(good_input())
            self.assertEqual(ctx.exception.code, "E_ENV")

    def test_no_result_files_when_env_missing(self) -> None:
        """环境缺失时禁止留下任何结果文件——包括不该有的 COMPLETED 标记。"""
        tmp = Path(tempfile.mkdtemp())
        with mock.patch.dict(os.environ, {"FISHASSESS_RSCRIPT": ""}, clear=False):
            adapter = LbspAdapter(tmp)
            with self.assertRaises(EnvironmentNotReady):
                adapter.run(good_input())
        runs = tmp / "runs"
        produced = list(runs.rglob("*.json")) + list(runs.rglob("COMPLETED")) if runs.exists() else []
        self.assertEqual(produced, [])

    def test_explicit_bad_path_is_not_silently_replaced(self) -> None:
        adapter = LbspAdapter(tempfile.mkdtemp(), rscript="D:/no/such/Rscript.exe")
        self.assertEqual(adapter.rscript, "D:/no/such/Rscript.exe")
        with self.assertRaises(EnvironmentNotReady):
            adapter.preflight()


@unittest.skipUnless(
    Path("D:/R-4.6.1/bin/x64/Rscript.exe").exists(), "本机未安装 R，跳过需要真实环境的用例"
)
class TestREnvironmentContract(unittest.TestCase):
    def test_preflight_reports_private_lib(self) -> None:
        pre = LbspAdapter(tempfile.mkdtemp()).preflight()
        self.assertEqual(pre["package"], "LBSPR")
        self.assertTrue(pre["in_private_lib"], f"LBSPR 应解析到项目私有库: {pre['package_dir']}")
        self.assertTrue(pre["package_version"])

    def test_validate_input_passes_on_official_like_data(self) -> None:
        adapter = LbspAdapter(tempfile.mkdtemp())
        self.assertEqual(blocking(adapter.validate_input(good_input())), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
