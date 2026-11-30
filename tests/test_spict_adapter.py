#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT 适配器测试。

六类测试对应 validation.yaml 的六个 category：
  - 输入校验、环境失败、结果解析、诊断判定 —— 不依赖 R，必须永远通过；
  - R 环境契约（私有库、指定路径不回落）—— 依赖本机 R，缺失时 skip 而非假装通过；
  - 官方示例拟合、数值复现 —— 由 scripts/validate_spict.py 承担并留证，不在此重复。

运行：python -m unittest discover -s tests -v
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

from adapters.spict_adapter import SpictAdapter, SpictInput  # noqa: E402
from core import r_env  # noqa: E402
from core.assessment_adapter import (  # noqa: E402
    EnvironmentNotReady,
    InputValidationError,
    ModelRunError,
    RunArtifact,
)

ARTIFACTS = Path(__file__).resolve().parent / "artifacts"
ARTIFACTS.mkdir(parents=True, exist_ok=True)
_records: list[str] = []


def record(kind: str, line: str) -> None:
    _records.append(f"{kind}\t{line}")


def tearDownModule() -> None:
    for kind, filename in (("INPUT", "input_validation.log"), ("ENV", "error_handling.log")):
        lines = [r for r in _records if r.startswith(kind)]
        (ARTIFACTS / filename).write_text(
            f"# 由 tests/test_spict_adapter.py 生成，环境: python {sys.version.split()[0]}\n"
            + "\n".join(lines)
            + "\n",
            encoding="utf-8",
        )


def valid_input() -> SpictInput:
    years = [2000 + i for i in range(10)]
    return SpictInput(
        catch_time=[float(y) for y in years],
        catch=[1000.0 + 10 * i for i in range(10)],
        catch_flag=[0] * 10,
        index_time=[y + 0.5 for y in years],
        index=[1.0 + 0.1 * i for i in range(10)],
        index_flag=[0] * 10,
        dtc=1.0,
        dti=1.0,
    )


class TestInputValidation(unittest.TestCase):
    """R01-R05：数据不合格必须在调用模型之前拒绝。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.adapter = SpictAdapter(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _ids(self, issues) -> set[str]:
        return {i.rule_id for i in issues}

    def test_valid_input_has_no_blocking_issue(self) -> None:
        issues = self.adapter.validate_input(valid_input())
        blocking = [i for i in issues if i.severity == "block"]
        record("INPUT", f"valid_input -> issues={[str(i) for i in issues]} blocking={len(blocking)}")
        self.assertEqual(blocking, [])

    def test_r01_catch_interval_gap_detected(self) -> None:
        data = valid_input()
        data.catch_time[5] = 2005.5  # 步长 0.5，与 dtc=1 不符
        issues = self.adapter.validate_input(data)
        record("INPUT", f"r01_gap -> {[str(i) for i in issues]}")
        self.assertIn("R01", self._ids(issues))
        self.assertTrue(any(i.severity == "block" for i in issues if i.rule_id == "R01"))

    def test_r01_non_monotonic_time_detected(self) -> None:
        data = valid_input()
        data.catch_time[3] = 2001.0  # 回退
        issues = self.adapter.validate_input(data)
        record("INPUT", f"r01_non_monotonic -> {[str(i) for i in issues]}")
        self.assertIn("R01", self._ids(issues))

    def test_r02_index_outside_window_detected(self) -> None:
        data = valid_input()
        data.index_time[0] = 1998.0
        issues = self.adapter.validate_input(data)
        record("INPUT", f"r02_outside -> {[str(i) for i in issues]}")
        self.assertIn("R02", self._ids(issues))
        self.assertTrue(any(i.severity == "block" for i in issues if i.rule_id == "R02"))

    def test_r03_negative_catch_detected(self) -> None:
        data = valid_input()
        data.catch[2] = -5.0
        issues = self.adapter.validate_input(data)
        record("INPUT", f"r03_negative -> {[str(i) for i in issues]}")
        self.assertIn("R03", self._ids(issues))

    def test_r04_missing_index_detected(self) -> None:
        data = valid_input()
        data.index_time = []
        data.index = []
        issues = self.adapter.validate_input(data)
        record("INPUT", f"r04_no_index -> {[str(i) for i in issues]}")
        self.assertIn("R04", self._ids(issues))

    def test_r05_scale_proximity_is_warning_not_block(self) -> None:
        data = valid_input()
        data.index = [1000.0 + 10 * i for i in range(10)]  # 与渔获同量级
        issues = self.adapter.validate_input(data)
        r05 = [i for i in issues if i.rule_id == "R05"]
        record("INPUT", f"r05_scale -> {[str(i) for i in issues]}")
        self.assertTrue(r05)
        self.assertEqual(r05[0].severity, "warn")
        self.assertFalse(any(i.severity == "block" for i in issues))

    def test_run_refuses_bad_input_before_touching_model(self) -> None:
        data = valid_input()
        data.catch[0] = -1.0
        with self.assertRaises(InputValidationError) as ctx:
            self.adapter.run(data)
        record("INPUT", f"run_refused -> code={ctx.exception.code} issues={len(ctx.exception.detail.get('issues', []))}")
        self.assertEqual(ctx.exception.code, "E_INPUT")
        self.assertFalse(any((Path(self.tmp.name) / "runs").glob("*/key_quantities.json")))


class TestEnvironmentFailure(unittest.TestCase):
    """环境缺失必须明确失败，且不留下任何「看起来成功」的产物。"""

    def test_preflight_reports_missing_r(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("adapters.spict_adapter.shutil.which", return_value=None), mock.patch.dict(
                os.environ, {"FISHASSESS_RSCRIPT": ""}
            ):
                adapter = SpictAdapter(tmp)
                with self.assertRaises(EnvironmentNotReady) as ctx:
                    adapter.preflight()
                record(
                    "ENV",
                    f"preflight_no_r -> code={ctx.exception.code} msg={ctx.exception.message[:60]}...",
                )
                self.assertEqual(ctx.exception.code, "E_ENV")
                self.assertIn("E_ENV_NO_R", ctx.exception.message)

    def test_run_without_r_produces_no_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch("adapters.spict_adapter.shutil.which", return_value=None), mock.patch.dict(
                os.environ, {"FISHASSESS_RSCRIPT": ""}
            ):
                adapter = SpictAdapter(tmp)
                with self.assertRaises(EnvironmentNotReady):
                    adapter.run(valid_input())
                runs = Path(tmp) / "runs"
                produced = list(runs.glob("*/*.json")) + list(runs.glob("*/COMPLETED"))
                record("ENV", f"run_no_r -> 产物文件数={len(produced)}（期望 0）")
                self.assertEqual(produced, [], "环境缺失时不允许产生任何结果文件")


class TestResultParsing(unittest.TestCase):
    """结果解析：用固定 fixture 验证，不依赖 R。"""

    def _artifact(self, tmp: str, with_diag: bool = True, sd_finite: bool = False) -> RunArtifact:
        run_dir = Path(tmp) / "runs" / "fixture01"
        run_dir.mkdir(parents=True)
        (run_dir / "key_quantities.json").write_text(
            json.dumps(
                {
                    "B_Bmsy": 0.62,
                    "F_Fmsy": 1.31,
                    "MSY": 120000.0,
                    "Fmsy": 0.28,
                    "Bmsy": 410000.0,
                    "spict_version": "1.3.8",
                    "r_version": "R version 4.x",
                    "nobs_catch": 40,
                    "nobs_index": 35,
                    "warnings": [],
                }
            ),
            encoding="utf-8",
        )
        (run_dir / "params.csv").write_text("parameter,estimate\nK,500000\nr,0.4\n", encoding="utf-8")
        (run_dir / "sd.csv").write_text("par,sd\nlogK,0.12\nlogr,0.08\n", encoding="utf-8")
        if with_diag:
            # sd_finite 同时充当「其余各项是否通过」的总开关，保证 fixture 自相一致
            all_pass = sd_finite
            (run_dir / "diagnostics.json").write_text(
                json.dumps(
                    {
                        "schema_version": "2.0",
                        "checklist_source": "spict_guidelines.md :: acceptance checklist",
                        "items": {
                            "convergence": {"pass": True, "value": 0},
                            "sd_finite": {"pass": sd_finite, "value": 0 if sd_finite else 2},
                            "osa_residuals": {"pass": True, "value": 0.0617},
                            "retrospective": {"pass": all_pass, "value": -0.3653},
                            "production_curve": {"pass": True, "value": 0.3015},
                            "uncertainty": {"pass": True, "value": 1},
                            "initial_values": {"pass": True, "value": 0.0},
                        },
                        "osa_series": {
                            "catch": {"n": 22, "scale": "log", "min_p": 0.0617, "pass": True}
                        },
                        "retrospective": {
                            "available": True,
                            "n_peels": 3,
                            "mohn_rho": {"BBmsy": -0.3653, "FFmsy": 0.7366},
                            "pass": all_pass,
                        },
                        "failed_items": [] if all_pass else ["retrospective"],
                        "unknown_items": [],
                        "usable": all_pass,
                    }
                ),
                encoding="utf-8",
            )
        return RunArtifact(trace_id="fixture01", run_dir=run_dir, exit_code=0, duration_s=1.5)

    def test_extract_results_shapes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adapter = SpictAdapter(tmp)
            res = adapter.extract_results(self._artifact(tmp))

            self.assertEqual(res["status"], "ok")
            b = res["quantities"]["stock_status"]["B_over_Bmsy"]
            self.assertEqual(b["value"], 0.62)
            self.assertEqual(b["unit"], "ratio")
            self.assertIsNone(b["sd"], "未解析出 sd 时必须为 None，不能填 0")

            self.assertEqual(res["quantities"]["reference_points"]["Bmsy"]["value"], 410000.0)
            self.assertEqual(len(res["parameters"]), 2)
            self.assertEqual(res["provenance"]["spict_version"], "1.3.8")
            self.assertEqual(res["provenance"]["nobs_catch"], 40)

    def test_extract_results_missing_output_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "runs" / "empty"
            run_dir.mkdir(parents=True)
            adapter = SpictAdapter(tmp)
            art = RunArtifact(trace_id="empty", run_dir=run_dir, exit_code=0, duration_s=0.0)
            with self.assertRaises(ModelRunError) as ctx:
                adapter.extract_results(art)
            self.assertEqual(ctx.exception.code, "E_RUN")

    def test_diagnose_flags_unusable_when_sd_nonfinite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adapter = SpictAdapter(tmp)
            diag = adapter.diagnose(self._artifact(tmp))
            self.assertFalse(diag["sd_finite"])
            self.assertFalse(diag["usable"], "标准差非有限时不得判为可用")
            self.assertEqual(diag["failed_items"], ["retrospective"])
            # 残差与回顾性这次是「接了但没过」，不是「没接」——两者必须能区分
            self.assertIsNotNone(diag["osa_residuals"], "OSA 已接入，不得再返回 None")
            self.assertAlmostEqual(diag["osa_residuals"]["series"]["catch"]["min_p"], 0.0617, places=4)
            self.assertAlmostEqual(diag["retrospective"]["mohn_rho"]["FFmsy"], 0.7366, places=4)
            record("DIAG", f"v2 -> usable={diag['usable']} failed={diag['failed_items']}")

    def test_diagnose_all_pass_is_usable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adapter = SpictAdapter(tmp)
            art = self._artifact(tmp, sd_finite=True)
            diag = adapter.diagnose(art)
            self.assertTrue(diag["usable"], "七条全过时应为可用")
            self.assertEqual(diag["failed_items"], [])
            self.assertEqual(diag["unknown_items"], [])

    def test_diagnose_legacy_schema_is_never_usable(self) -> None:
        """旧版 diagnostics.json 只有两项证据，必须拒绝判定可用。"""
        with tempfile.TemporaryDirectory() as tmp:
            art = self._artifact(tmp, with_diag=False)
            (art.run_dir / "diagnostics.json").write_text(
                json.dumps({"convergence_ok": True, "sd_finite": True, "message": "ok"}),
                encoding="utf-8",
            )
            diag = SpictAdapter(tmp).diagnose(art)
            self.assertFalse(diag["usable"], "证据不全不允许判可用")
            self.assertEqual(len(diag["unknown_items"]), 5)
            record("DIAG", "legacy_v1 -> usable=False（证据不全）")


class TestIdempotency(unittest.TestCase):
    def test_key_stable_and_sensitive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            adapter = SpictAdapter(tmp)
            k1 = adapter._idempotency_key(valid_input().as_dict(), {"dtc": 1.0})
            k2 = adapter._idempotency_key(valid_input().as_dict(), {"dtc": 1.0})
            data = valid_input()
            data.catch[0] = 1001.0
            k3 = adapter._idempotency_key(data.as_dict(), {"dtc": 1.0})
            self.assertEqual(k1, k2)
            self.assertNotEqual(k1, k3)


class TestREnvironmentContract(unittest.TestCase):
    """R 环境契约：包必须来自私有库，指定路径不得被悄悄替换。

    这两条是「可审计」的前提，而不是环境配置偏好：
      - 若包能从系统库解析到，就无法断言我们审计的版本；
      - 若指定 R 不存在时回落到 PATH 里的另一个 R，版本与编译器都会漂移。
    """

    def test_explicit_missing_rscript_is_not_silently_replaced(self) -> None:
        """指定一个不存在的 Rscript，必须报该路径不可用，而不能改用别的 R。"""
        bogus = str(Path(tempfile.gettempdir()) / "no_such_dir" / "Rscript.exe")
        with tempfile.TemporaryDirectory() as tmp:
            adapter = SpictAdapter(tmp, rscript=bogus)
            self.assertEqual(adapter.rscript, bogus, "显式路径必须原样保留")
            with self.assertRaises(EnvironmentNotReady) as ctx:
                adapter.preflight()
            self.assertEqual(ctx.exception.code, "E_ENV")
            self.assertIn("E_ENV_NO_R", ctx.exception.message)
            self.assertEqual(ctx.exception.detail.get("configured_rscript"), bogus)
            record("ENV", f"explicit_missing_rscript -> 未回落到其它 R，code={ctx.exception.code}")

    def test_empty_env_var_asserts_no_r(self) -> None:
        """FISHASSESS_RSCRIPT 置空表示「本机没有 R」，用于验证失败分支。"""
        with mock.patch.dict(os.environ, {"FISHASSESS_RSCRIPT": ""}):
            self.assertIsNone(r_env.resolve_rscript())
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(EnvironmentNotReady):
                    SpictAdapter(tmp).preflight()

    def test_is_in_private_lib_boundaries(self) -> None:
        """私有库判定要能区分库根、包目录、系统库三者。"""
        lib = r_env.PRIVATE_LIB
        self.assertTrue(r_env.is_in_private_lib(lib), "库根本身应命中")
        self.assertTrue(r_env.is_in_private_lib(lib / "spict"), "包目录应命中")
        self.assertFalse(r_env.is_in_private_lib(Path("D:/R-4.6.1/library/spict")), "系统库不得命中")
        self.assertFalse(r_env.is_in_private_lib(Path("D:/R-4.6.1/library")), "系统库根不得命中")

    @unittest.skipUnless(
        r_env.resolve_rscript() and (r_env.PRIVATE_LIB / "spict").exists(),
        "本机无 R 或私有库中未安装 spict",
    )
    def test_preflight_reports_private_lib_provenance(self) -> None:
        """真实环境下 preflight 必须报告 spict 的解析路径，且落在私有库内。"""
        with tempfile.TemporaryDirectory() as tmp:
            env = SpictAdapter(tmp).preflight()
            self.assertTrue(env["private_lib_ok"])
            self.assertTrue(r_env.is_in_private_lib(env["spict_path"], env["private_lib"]))
            self.assertEqual(Path(env["r_libs_user"]), Path(env["private_lib"]))
            record("ENV", f"preflight_real -> spict={env['spict_version']} path={env['spict_path']}")


class TestIntervals(unittest.TestCase):
    """区间：名义 95% 的 delta 法区间必须照实带出，且不许伪造。

    这一组的存在理由是一个实测踩过的坑（2026-11-22）：
    `get.par` 的 CI 是概率水平而不是开关，且 exp 参数对「已在自然尺度的量」
    会二次取指数。两种错法都不报错，只会让区间与点估计错位或出现负下界。
    所以这里既验「有没有带区间」，也验「区间是否包住点估计、是否为正」。
    """

    EVIDENCE = ROOT / "models" / "spict" / "validation" / "evidence" / "key_quantities.json"

    def _artifact(self, tmp: str, ci: dict | None) -> RunArtifact:
        run_dir = Path(tmp) / "runs" / "fixture_ci"
        run_dir.mkdir(parents=True)
        payload = {
            "B_Bmsy": 0.93,
            "F_Fmsy": 1.20,
            "MSY": 22.58,
            "Fmsy": 0.3718,
            "Bmsy": 60.74,
            "spict_version": "1.3.9",
            "r_version": "R version 4.6.1",
            "nobs_catch": 23,
            "nobs_index": 23,
            "warnings": [],
        }
        if ci is not None:
            payload["ci_available"] = True
            payload["ci_level"] = 0.95
            payload["ci_method"] = "get.par(..., exp = TRUE, CI = 0.95)"
            payload["ci"] = ci
        (run_dir / "key_quantities.json").write_text(json.dumps(payload), encoding="utf-8")
        return RunArtifact(trace_id="fixture_ci", run_dir=run_dir, exit_code=0, duration_s=0.1)

    def test_interval_is_attached_and_marked_uncalibrated(self) -> None:
        ci = {
            "B_Bmsy": {"value": 0.93, "lower": 0.30, "upper": 2.94, "source": "logBlBmsy"},
            "F_Fmsy": {"value": 1.20, "lower": 0.29, "upper": 5.03, "source": "logFlFmsy"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            res = SpictAdapter(tmp).extract_results(self._artifact(tmp, ci))
            b = res["quantities"]["stock_status"]["B_over_Bmsy"]
            self.assertIsNotNone(b["interval"], "有 ci 块时必须带出区间")
            self.assertEqual(b["interval"]["lower"], 0.30)
            self.assertEqual(b["interval"]["upper"], 2.94)
            self.assertEqual(b["interval"]["level"], 0.95)
            self.assertEqual(b["interval"]["semantics"], "confidence")
            self.assertFalse(b["interval"]["calibrated"], "名义 95% 不等于实测覆盖率，必须标 False")

            # 未提供区间的参考点不许凭空补一个
            self.assertIsNone(res["quantities"]["reference_points"]["MSY"]["interval"])

    def test_absent_ci_block_yields_null_not_zero_width(self) -> None:
        """旧产物没有 ci 块：区间必须是 null，不能退化成 [value, value]。"""
        with tempfile.TemporaryDirectory() as tmp:
            res = SpictAdapter(tmp).extract_results(self._artifact(tmp, None))
            for group in res["quantities"].values():
                for q in group.values():
                    self.assertIsNone(q["interval"], f"{q['name']} 在无 ci 块时应为 null")
                    self.assertNotEqual(q["interval"], {"lower": q["value"], "upper": q["value"]})

    def test_evidence_intervals_bracket_point_estimates(self) -> None:
        """参考证据里的每个区间都必须为正且包住点估计。

        这条直接拦两种尺度错法：
          - 裸名 + exp=TRUE → 点估计被二次取指数，区间整体上移，包不住；
          - 裸名 + exp=FALSE → 对称区间出现负下界（实测 Fmsy 下界 −0.237、Bmsy −22.59）。
        """
        if not self.EVIDENCE.exists():
            self.skipTest("缺少参考证据")
        key = json.loads(self.EVIDENCE.read_text(encoding="utf-8"))
        self.assertTrue(key.get("ci_available"), "参考证据必须声明区间可用")
        self.assertEqual(key.get("ci_level"), 0.95)
        ci = key["ci"]
        self.assertTrue(ci, "ci 块不能为空")
        for name, node in ci.items():
            with self.subTest(quantity=name):
                self.assertGreater(node["lower"], 0.0, f"{name} 下界必须为正")
                self.assertLessEqual(node["lower"], node["value"], f"{name} 下界高于点估计")
                self.assertGreaterEqual(node["upper"], node["value"], f"{name} 上界低于点估计")
                self.assertEqual(node.get("source", "").startswith("log"), True,
                                 f"{name} 的区间必须取自 log 名，否则尺度会错")

    def test_interval_policy_declares_confidence_but_uncalibrated(self) -> None:
        from core.limitations import INTERVAL_POLICIES

        p = INTERVAL_POLICIES["spict"]
        self.assertEqual(p.semantics, "confidence")
        self.assertFalse(p.calibrated)


if __name__ == "__main__":
    unittest.main(verbosity=2)
