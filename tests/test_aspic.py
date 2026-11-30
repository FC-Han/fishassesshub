#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ASPIC 适配器的回归测试。

守五类东西，每一类都对应一次真实踩坑：

1. **CC 与 CE 的语义不能混**。CE 第二列是努力率、CC 第二列是相对丰度。
   把 CPUE 填进 CE，模型照样收敛，但 K 会偏大 67 倍（实测）。
   适配器只生成 CC——这条用「生成的输入里不含 CE」来守。
2. **B1K 必须物理落在第 10 行，且估计时要有 min/max + penalty 三段**。
   少任何一段都报 FATAL line 10，而报错信息不区分「行错了」还是「字段错了」。
3. **at_bound 的容差必须是相对到界的距离**。q 的区间跨 7 个数量级，
   按「占区间宽度的比例」判会把 8.8e-7（下界 1e-9）误判成贴界——实测误报过一次。
4. **年份必须连续**。缺口会被 ASPIC 当成「那年渔获为 0」，看起来像休渔。
5. **输出契约**：FIT 模式不产区间，产物里出现「置信/覆盖率」就该被拦下。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.aspic_adapter import (  # noqa: E402
    ASPIC_VERSION_LINE,
    AspicAdapter,
    AspicInput,
    IndexSeries,
    _parse_fit_text,
    _parse_goodness,
)

EXE = Path(r"D:\ASPIC7 Suite\aspic7.exe")


def _years(n: int = 15, start: int = 2000) -> list[int]:
    return list(range(start, start + n))


def _minimal(**overrides) -> AspicInput:
    years = _years(15)
    base = dict(
        years=years,
        catch=[1.0e4 * (1 + 0.03 * i) for i in range(15)],
        indices=[IndexSeries("survey", [1.0 - 0.02 * i for i in range(15)])],
    )
    base.update(overrides)
    return AspicInput(**base)


class ValidationRules(unittest.TestCase):
    def setUp(self) -> None:
        self.ad = AspicAdapter(tempfile.mkdtemp())

    def rules(self, data: AspicInput) -> list[str]:
        return [i.rule_id for i in self.ad.validate_input(data) if i.severity == "block"]

    def test_minimal_passes(self):
        self.assertEqual(self.rules(_minimal()), [])

    def test_length_mismatch_blocked(self):
        self.assertIn("A01", self.rules(_minimal(catch=[1.0] * 14)))

    def test_index_length_mismatch_blocked(self):
        bad = _minimal(indices=[IndexSeries("s", [1.0] * 10)])
        self.assertIn("A01", self.rules(bad))

    def test_year_gap_blocked(self):
        years = _years(15)
        years[7] = years[7] + 1          # 2007 -> 2008，与下一个 2008 重复，缺口在 2007
        years = sorted(set(years))
        self.assertIn("A02", self.rules(_minimal(years=years, catch=[1.0] * len(years),
                                                indices=[IndexSeries("s", [1.0] * len(years))])))

    def test_negative_catch_blocked(self):
        self.assertIn("A03", self.rules(_minimal(catch=[-1.0] + [1.0] * 14)))

    def test_no_index_blocked(self):
        self.assertIn("A04", self.rules(_minimal(indices=[])))

    def test_index_with_too_few_points_blocked(self):
        vals = [-1.0] * 15
        vals[0] = vals[1] = 1.0
        self.assertIn("A04", self.rules(_minimal(indices=[IndexSeries("s", vals)])))

    def test_mse_rejected(self):
        # MSE/MAP 要求数据行第 4 列是 CV，适配器不生成
        self.assertIn("A05", self.rules(_minimal(objective="MAP")))

    def test_genfit_rejected(self):
        self.assertIn("A06", self.rules(_minimal(model_shape="GENFIT")))

    def test_fox_allowed(self):
        self.assertEqual(self.rules(_minimal(model_shape="FOX")), [])


class InputFileLayout(unittest.TestCase):
    """输入文件的物理布局：ASPIC 靠行号与字段个数定位，写错不报「字段错」。"""

    def setUp(self) -> None:
        self.ad = AspicAdapter(tempfile.mkdtemp())
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / "m.a7inp"

    def build(self, data: AspicInput) -> list[str]:
        self.ad._build_input(data, self.path, (1e2, 1e7))
        return self.path.read_text(encoding="ascii").splitlines()

    def test_first_line_is_version_tag(self):
        self.assertEqual(self.build(_minimal())[0], ASPIC_VERSION_LINE)

    def test_b1k_is_line_10(self):
        lines = self.build(_minimal())
        self.assertTrue(lines[9].startswith("B1K"), f"第 10 行应是 B1K，实际：{lines[9]!r}")

    def test_b1k_estimate_carries_bounds_and_penalty(self):
        lines = self.build(_minimal())
        parts = lines[9].split()
        # B1K guess 1 lo hi penalty 0.0 —— 缺 penalty 段会 FATAL line 10
        self.assertEqual(parts[0], "B1K")
        self.assertEqual(parts[2], "1")
        self.assertIn("penalty", parts)

    def test_b1k_fixed_has_no_extra_fields(self):
        lines = self.build(_minimal(estimate_b1k=False))
        self.assertEqual(len(lines[9].split()), 3, f"固定 B1/K 时只应有 3 个字段：{lines[9]!r}")

    def test_maxf_line_has_three_values(self):
        # 手册说 N steps 只在广义模型需要，但实测 FOX 少给第三个值直接 FATAL
        lines = self.build(_minimal(model_shape="FOX"))
        self.assertEqual(len(lines[7].split()), 3, f"第 8 行应有三值：{lines[7]!r}")

    def test_series_type_is_cc_not_ce(self):
        self.build(_minimal())
        text = self.path.read_text(encoding="ascii")
        self.assertIn("\nCC\n", text)
        self.assertNotIn("\nCE\n", text)

    def test_only_first_series_carries_yield(self):
        data = _minimal(indices=[
            IndexSeries("a", [1.0] * 15),
            IndexSeries("b", [2.0] * 15),
        ])
        lines = self.build(data)
        i = lines.index('"b"')
        # b 序列第一年那行：year abundance 0
        row = lines[i + 2].split()
        self.assertEqual(float(row[2]), 0.0)

    def test_missing_index_marked_as_minus_one(self):
        vals = [1.0] * 15
        vals[3] = -1.0                    # 调用方显式声明缺失时的写法
        lines = self.build(_minimal(indices=[IndexSeries("s", vals)]))
        i = lines.index('"s"')
        self.assertEqual(float(lines[i + 2 + 3].split()[1]), -1.0)


class FitParsing(unittest.TestCase):
    """解析 .fit 的脆点：标签固定但列宽浮动。"""

    SAMPLE = """\
PROGRAM STATUS INFORMATION (NON-BOOTSTRAPPED ANALYSIS)                                                   error code  0

MODEL PARAMETER ESTIMATES (NON-BOOTSTRAPPED)
Parameter                                            Estimate   User guess   2nd guess    Min bound   Max bound  Estim?

B1/K      Starting relative biomass (in 2000)       9.292E-01    9.000E-01   9.075E-01    5.000E-02   1.000E+00      1
MSY       Maximum sustainable yield                 9.946E+04    1.010E+05   8.581E+04    1.010E+02   1.010E+08      1
Fmsy      Fishing rate at MSY                       2.072E-01    2.000E-01   2.518E-01    1.000E-03   1.500E+00      1
phi       Shape of production curve (Bmsy/K)           0.5000       0.5000       -----        -----       -----      0
q(1)      survey                                    8.756E-07    1.000E-06   1.115E-06    1.000E-09   1.000E-02      1

MANAGEMENT and DERIVED PARAMETER ESTIMATES
MSY       Maximum sustainable yield                 9.946E+04                            ----
Bmsy      Stock biomass giving MSY                  4.973E+05                             K/2
K         Carrying capacity                         9.946E+05                          2*Bmsy

B./Bmsy   Ratio: B(2021)/Bmsy                       6.862E-01                            ----
F./Fmsy   Ratio: F(2020)/Fmsy                       9.606E-01                            ----

ESTIMATED POPULATION TRAJECTORY (NON-BOOTSTRAPPED)

           Estimated   Estimated    Estimated     Observed        Model    Estimated     Ratio of     Ratio of
      Year     total    starting      average        total        total      surplus       F mort      biomass
Obs  or ID    F mort     biomass      biomass        yield        yield   production      to Fmsy      to Bmsy

  1   2000     0.020   9.842E+05    9.801E+05    2.000E+04    2.000E+04    1.234E+04    1.069E-01    1.942E+00
  2   2001     0.030   9.766E+05    9.695E+05    2.940E+04    2.940E+04    1.610E+04    1.589E-01    1.927E+00
"""

    def test_params_parsed(self):
        p = _parse_fit_text(self.SAMPLE)
        self.assertAlmostEqual(p["params"]["B1_over_K"], 0.9292, places=4)
        self.assertAlmostEqual(p["management"]["Bmsy"], 4.973e5, places=0)
        self.assertAlmostEqual(p["management"]["K"], 9.946e5, places=0)

    def test_ratio_lines_parsed(self):
        p = _parse_fit_text(self.SAMPLE)
        self.assertAlmostEqual(p["management"]["B_over_Bmsy"], 0.6862, places=4)
        self.assertAlmostEqual(p["management"]["F_over_Fmsy"], 0.9606, places=4)

    def test_q_entries_parsed(self):
        p = _parse_fit_text(self.SAMPLE)
        self.assertEqual(len(p["q_values"]), 1)
        self.assertEqual(p["q_values"][0]["series"], 1)
        self.assertAlmostEqual(p["q_values"][0]["estimate"], 8.756e-7, places=12)

    def test_trajectory_parsed(self):
        p = _parse_fit_text(self.SAMPLE)
        self.assertEqual(len(p["trajectory"]), 2)
        self.assertEqual(p["trajectory"][0]["year"], 2000)
        self.assertAlmostEqual(p["trajectory"][0]["B_over_Bmsy"], 1.942, places=3)

    def test_error_code_parsed(self):
        p = _parse_fit_text(self.SAMPLE.replace("error code  0", "error code  51"))
        self.assertEqual(p["error_code"], 51)

    def test_missing_value_is_none_not_zero(self):
        # 0 是有意义的数值（B/Bmsy=0 表示崩溃），不能拿来冒充「没解析到」
        text = "\n".join(l for l in self.SAMPLE.splitlines() if not l.startswith("K "))
        p = _parse_fit_text(text)
        self.assertIsNone(p["management"]["K"])


class BoundDetection(unittest.TestCase):
    """容差必须按「相对到界的距离」，不能按「占区间宽度的比例」。"""

    def test_q_not_flagged_when_far_from_bounds_in_relative_terms(self):
        text = "q(1)      survey      8.756E-07    1.000E-06   1.115E-06    1.000E-09   1.000E-02      1"
        self.assertEqual(AspicAdapter._at_bound(text), [])

    def test_b1k_flagged_when_equal_to_upper(self):
        text = "B1/K      Starting relative biomass (in 2000)   9.990E-01    9.000E-01   9.075E-01    5.000E-02   9.990E-01      1"
        self.assertEqual(AspicAdapter._at_bound(text), ["B1/K"])

    def test_msy_flagged_at_upper(self):
        text = "MSY       Maximum sustainable yield   1.000E+07    6.000E+04   8.581E+04    1.000E+02   1.000E+07      1"
        self.assertEqual(AspicAdapter._at_bound(text), ["MSY"])

    def test_fixed_parameter_ignored(self):
        # Estim? = 0 的行不参与判界：它是用户给的常数，不是估计结果
        text = "phi       Shape of production curve (Bmsy/K)   0.5000   0.5000   -----   -----   -----      0"
        self.assertEqual(AspicAdapter._at_bound(text), [])


class OutputContract(unittest.TestCase):
    def test_interval_policy_is_none(self):
        from core.limitations import INTERVAL_POLICIES

        policy = INTERVAL_POLICIES["aspic"]
        self.assertEqual(policy.semantics, "none")
        self.assertIn("置信区间", policy.forbidden)

    def test_limitations_declared(self):
        from core.limitations import LimitationLedger

        ledger = LimitationLedger.load("aspic")
        ids = [l.limitation_id for l in ledger.limitations]
        self.assertEqual(sorted(ids), ["L01", "L02", "L03", "L04", "L05", "L06"])


@unittest.skipUnless(EXE.exists(), "本机未安装 ASPIC（D:/ASPIC7 Suite/aspic7.exe）")
class EndToEnd(unittest.TestCase):
    """真跑一次：0.2 秒，能验的就验。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp())
        cls.ad = AspicAdapter(cls.tmp, exe=EXE)
        years = list(range(2000, 2021))
        b, rows = 1.0e6, []
        for i, y in enumerate(years):
            f = 0.05 + 0.015 * i if i < 11 else 0.20 - 0.004 * (i - 11)
            c = f * b
            rows.append((y, c, 1.0e-6 * b))
            b = b + 0.4 * b * (1 - b / 1.0e6) - c
        cls.data = AspicInput(
            years=years,
            catch=[c for _, c, _ in rows],
            indices=[IndexSeries("survey", [v for _, _, v in rows])],
        )
        cls.artifact = cls.ad.run(cls.data, timeout_s=120, max_attempts=1, reuse=False)
        cls.res = cls.ad.extract_results(cls.artifact)
        cls.diag = cls.ad.diagnose(cls.artifact)

    def test_preflight_reports_version(self):
        env = self.ad.preflight()
        self.assertEqual(env["aspic_version"], "7.05")

    def test_run_completes(self):
        self.assertTrue((self.artifact.run_dir / "COMPLETED").exists())

    def test_stock_status_present(self):
        b = self.res["quantities"]["stock_status"]["B_over_Bmsy"]
        self.assertIsNotNone(b)
        self.assertGreater(b["value"], 0.0)

    def test_depletion_is_null(self):
        # ASPIC 的 B1/K 是初年值，不是当前耗竭率，不能拿来充 depletion
        self.assertIsNone(self.res["quantities"]["stock_status"]["depletion"])

    def test_all_intervals_are_null(self):
        for group in self.res["quantities"].values():
            for node in group.values():
                if isinstance(node, dict):
                    self.assertIsNone(node.get("interval"), f"{node.get('name')} 不应有区间")

    def test_limitations_attached(self):
        lim = self.res["limitations"]
        self.assertTrue(lim["run_scope"] or lim["model_scope"])

    def test_trajectory_has_one_row_per_year(self):
        self.assertEqual(len(self.res["series"]), len(self.data.years))

    def test_diagnostics_have_items(self):
        self.assertIn("items", self.diag)
        self.assertGreaterEqual(len(self.diag["items"]), 5)

    def test_reuse_is_idempotent(self):
        again = self.ad.run(self.data, timeout_s=120, max_attempts=1, reuse=True)
        self.assertTrue(again.reused)
        self.assertEqual(again.trace_id, self.artifact.trace_id)


if __name__ == "__main__":
    unittest.main()
