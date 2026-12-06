#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SS3 适配器的回归测试。

重点守三类东西，每一类都对应一次真实踩坑：

1. **年份平移不能误伤数值**。simple 模板的渔获序列里有一条 `1975 1 1 2000 0.01`，
   其中 2000 是渔获量不是年份。早期实现按「四位数且落在年份区间」替换，
   把它改成 2019 —— 模型照样收敛，结果只差 1.5e-4，不拿 echoinput.sso 逐行比
   根本发现不了。
2. **关掉 survey fleet 必须成对删**。只删 Q setup 不删 LnQ 参数，ADMB 会报
   "Invalid index -7"，报错完全指不到真正原因。
3. **年龄聚合规则要可核对**。分箱是模型设定的一部分，写错了不会报错。
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.ss3_adapter import SS3Input, _aggregate_age, _bin_index, _describe_bins
from models.ss3.reference.ss3_control import disable_survey_fleet, survey_fleets_in_q
from models.ss3.reference.ss3_data import DataFile
from models.ss3.reference.ss3_years import (
    YearWindow, _remap_year_fields, audit, read_window, retarget,
)

TEMPLATE = ROOT / "models" / "ss3" / "examples" / "model_files" / "simple"
BINS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 20, 25]


class YearRemapTest(unittest.TestCase):
    """守第 1 类坑：数值不能被当成年份。"""

    def test_catch_value_in_year_range_is_untouched(self):
        """`1975 1 1 2000 0.01` 里的 2000 是渔获量，动它就是错的。"""
        old, new = YearWindow(1971, 2001), YearWindow(1990, 2020)
        line = "1975 1 1 2000 0.01"
        got = _remap_year_fields(line, old, new)
        self.assertEqual(got, "1994 1 1 2000 0.01")
        # 关键断言：渔获量部分逐字不变
        self.assertTrue(got.endswith("1 1 2000 0.01"))
        self.assertNotIn("2019", got)

    def test_index_observation_value_untouched(self):
        line = "1977 7 2 339689 0.3 #_ SURVEY1"
        got = _remap_year_fields(line, YearWindow(1971, 2001), YearWindow(1990, 2020))
        self.assertTrue(got.startswith("1996 7 2 339689"))
        self.assertIn("#_ SURVEY1", got)

    def test_relative_year_not_shifted(self):
        """-999 是 styr 的别名，不是年份，不能被平移。"""
        line = "-999 1 1 0 0.01"
        self.assertEqual(_remap_year_fields(line, YearWindow(1971, 2001), YearWindow(1990, 2020)), line)

    def test_comment_spacing_preserved(self):
        """拼接时不能把注释粘在数字上（曾产出 `1990#`）。"""
        line = "1971 # first year of main recr_devs"
        got = _remap_year_fields(line, YearWindow(1971, 2001), YearWindow(1990, 2020))
        self.assertEqual(got, "1990 # first year of main recr_devs")
        self.assertIn("1990 ", got)


class YearRetargetTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_control_semantic_fields_moved(self):
        """endyr+1、styr-1 这类不在窗口内的相对年份必须按语义改。"""
        dst = self.tmp / "m"
        retarget(TEMPLATE, YearWindow(1990, 2020), dst, retime_data=False)
        ctl = (dst / "control.ss").read_text(encoding="utf-8")
        self.assertIn("1990 # first year of main recr_devs", ctl)
        self.assertIn("2020 # last year of main recr_devs", ctl)
        self.assertIn("2021 #_end_yr_for_ramp_in_MPD", ctl)
        # block 边界是 styr-1
        self.assertIn("1989 1989", ctl)

    def test_forecast_bmark_all_ten_years_moved(self):
        dst = self.tmp / "m"
        retarget(TEMPLATE, YearWindow(1990, 2020), dst, retime_data=False)
        fc = (dst / "forecast.ss").read_text(encoding="utf-8").split("\n")
        for i, ln in enumerate(fc):
            if "Bmark_years:" in ln:
                body = fc[i + 1].split("#")[0].split()
                self.assertEqual(body, ["2020", "2020", "2020", "2020", "2020", "2020",
                                        "1990", "2020", "1990", "2020"])
                break
        else:
            self.fail("没找到 Bmark_years")

    def test_bmark_years_clamp_into_shorter_window(self):
        """新窗口比模板短很多时，右端年份必须夹回窗口而不是溢出。

        模板是 1971–2001（31 年）。搬到 2007–2020（14 年）后按 start 偏移，
        2001 会被推成 2037 —— 比窗口末端晚 17 年。旧写法只在「落在旧窗口内」
        时平移、溢出值原样保留，于是 SS3 自检报「Bmark_years 含窗口外年份」。
        既有用例用 1990–2020（只短 1 年）刚好不溢出，等于没测到边界。
        """
        dst = self.tmp / "m_short"
        window = YearWindow(2007, 2020)
        retarget(TEMPLATE, window, dst, retime_data=False)
        self.assertEqual(audit(dst, window), [])
        fc = (dst / "forecast.ss").read_text(encoding="utf-8").split("\n")
        for i, ln in enumerate(fc):
            if "Bmark_years:" in ln:
                body = [int(float(t)) for t in fc[i + 1].split("#")[0].split()]
                break
        else:
            self.fail("没找到 Bmark_years")
        self.assertEqual(body, [2020, 2020, 2020, 2020, 2020, 2020,
                                2007, 2020, 2007, 2020])

    def test_bmark_years_pairs_never_inverted(self):
        """夹回窗口后每对 (beg, end) 不能倒挂。"""
        dst = self.tmp / "m_inv"
        window = YearWindow(2007, 2020)
        retarget(TEMPLATE, window, dst, retime_data=False)
        fc = (dst / "forecast.ss").read_text(encoding="utf-8").split("\n")
        for i, ln in enumerate(fc):
            if "Bmark_years:" in ln:
                body = [int(float(t)) for t in fc[i + 1].split("#")[0].split()]
                break
        for p in range(0, len(body) - 1, 2):
            self.assertLessEqual(body[p], body[p + 1], f"第 {p // 2} 对倒挂: {body}")

    def test_data_header_only_when_not_retiming(self):
        """retime_data=False 时只改 data.ss 的头两行，观测行不碰。"""
        dst = self.tmp / "m"
        retarget(TEMPLATE, YearWindow(1990, 2020), dst, retime_data=False)
        self.assertEqual(read_window(dst), YearWindow(1990, 2020))

    def test_cross_span_requires_explicit_flag(self):
        """跨度不同且要求平移数据 → 必须报错，而不是悄悄丢行。"""
        with self.assertRaises(ValueError):
            retarget(TEMPLATE, YearWindow(1990, 2035), self.tmp / "m2", retime_data=True)


class DataSectionTest(unittest.TestCase):
    def setUp(self):
        self.df = DataFile.load(TEMPLATE / "data.ss")

    def test_sections_located(self):
        self.assertIn("catch", self.df.sections)
        self.assertIn("index", self.df.sections)
        self.assertIn("age_comp", self.df.sections)
        # index 段的第一条数据行必须是观测行，而不是 fleet 定义行
        first = self.df.lines[self.df.sections["index"].first_data].split()
        self.assertGreaterEqual(len(first), 5)

    def test_set_catch_keeps_value_and_count(self):
        rows = [(y, 1, 1, 100.0, 0.01) for y in range(1971, 2002)]
        self.df.set_catch(rows)
        sec = self.df.sections["catch"]
        self.assertEqual(sec.last_data - sec.first_data + 1, 31)
        self.assertEqual(self.df.lines[sec.first_data].split(), ["1971", "1", "1", "100", "0.01"])

    def test_age_comp_rejects_wrong_vector_length(self):
        with self.assertRaises(ValueError):
            self.df.set_age_comp(1, [(1971, 75.0, [1.0, 2.0])], BINS)

    def test_age_comp_inherits_month_and_ageerr(self):
        """month/ageerr 必须从同 fleet 的现有行继承，不能硬编码。"""
        rows = [(1971, 75.0, [1.0] * (len(BINS) * 2))]
        self.df.set_age_comp(1, rows, BINS)
        line = self.df.lines[self.df.sections["age_comp"].first_data].split()
        self.assertEqual(line[1], "7")   # month，模板是 7
        self.assertEqual(line[2], "1")   # fleet
        self.assertEqual(line[5], "2")   # ageerr，模板是 2


class ControlTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.ctl = self.tmp / "control.ss"
        shutil.copy(TEMPLATE / "control.ss", self.ctl)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_disable_removes_q_and_parameter_together(self):
        """只删 Q 不删 LnQ 会让 ADMB 越界，所以必须成对。"""
        self.assertIn(3, survey_fleets_in_q(self.ctl))
        removed = disable_survey_fleet(self.ctl, 3)
        self.assertEqual(len(removed), 2, f"应删 2 行（Q setup + LnQ 参数），实际：{removed}")
        self.assertNotIn(3, survey_fleets_in_q(self.ctl))
        text = self.ctl.read_text(encoding="utf-8")
        self.assertNotIn("LnQ_base_SURVEY2", text)

    def test_disable_is_idempotent(self):
        disable_survey_fleet(self.ctl, 3)
        self.assertEqual(disable_survey_fleet(self.ctl, 3), [])

    def test_disable_unknown_fleet_returns_empty(self):
        self.assertEqual(disable_survey_fleet(self.ctl, 9), [])


class AgeAggregationTest(unittest.TestCase):
    def test_bin_index_boundaries(self):
        self.assertEqual(_bin_index(0, BINS), 0)     # 0 岁并入第一箱
        self.assertEqual(_bin_index(1, BINS), 0)
        self.assertEqual(_bin_index(15, BINS), 14)
        self.assertEqual(_bin_index(16, BINS), 15)   # 16-20 并箱
        self.assertEqual(_bin_index(20, BINS), 15)
        self.assertEqual(_bin_index(21, BINS), 16)   # 21+ 为累积箱
        self.assertEqual(_bin_index(99, BINS), 16)

    def test_describe_bins_is_readable(self):
        desc = _describe_bins(BINS)
        self.assertEqual(desc[0], "0-1")
        self.assertEqual(desc[15], "16-20")
        self.assertEqual(desc[16], ">= 21")
        self.assertEqual(len(desc), len(BINS))

    def test_aggregate_sums_within_bin(self):
        data = SS3Input(
            year=(2000,), catch=(100.0,),
            age_obs=((2000, 16, 3.0), (2000, 18, 4.0), (2000, 20, 5.0)),
        )
        rows, mapping = _aggregate_age(data, BINS, 2)
        self.assertEqual(len(rows), 1)
        y, nsamp, vec = rows[0]
        self.assertEqual(len(vec), len(BINS) * 2)
        # 三岁数都落进 16-20 那一箱，合计 12
        self.assertAlmostEqual(vec[15], 12.0)
        self.assertAlmostEqual(nsamp, 12.0)  # 没给样本量时用计数和
        self.assertEqual(mapping["expanded"][15], "16-20")

    def test_aggregate_uses_given_nsamp(self):
        data = SS3Input(
            year=(2000,), catch=(100.0,),
            age_obs=((2000, 5, 10.0),),
            age_nsamp=((2000, 250.0),),
        )
        rows, _ = _aggregate_age(data, BINS, 2)
        self.assertAlmostEqual(rows[0][1], 250.0)


class ValidationTest(unittest.TestCase):
    def setUp(self):
        from adapters.ss3_adapter import SS3Adapter
        self.tmp = Path(tempfile.mkdtemp())
        self.ad = SS3Adapter(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _base(self, **kw):
        years = tuple(range(1990, 2010))
        obs = tuple((y, 5, 10.0) for y in years)
        defaults = dict(year=years, catch=tuple(100.0 for _ in years),
                        age_obs=obs, age_nsamp=tuple((y, 100.0) for y in years))
        defaults.update(kw)
        return SS3Input(**defaults)

    def _ids(self, data):
        return [i.rule_id for i in self.ad.validate_input(data)]

    def test_valid_input_passes(self):
        self.assertEqual(self._ids(self._base()), [])

    def test_missing_age_composition_blocks(self):
        """没有年龄组成时 SS3 不该被选——这是与 spict 的分界线。"""
        ids = self._ids(self._base(age_obs=()))
        self.assertIn("R11", ids)
        issue = next(i for i in self.ad.validate_input(self._base(age_obs=())) if i.rule_id == "R11")
        self.assertEqual(issue.severity, "block")
        self.assertIn("spict", issue.message)

    def test_year_gap_blocks(self):
        years = tuple(range(1990, 1995)) + tuple(range(1997, 2010))
        ids = self._ids(self._base(year=years, catch=tuple(100.0 for _ in years),
                                   age_obs=tuple((y, 5, 10.0) for y in years)))
        self.assertIn("R04", ids)

    def test_catch_length_mismatch_blocks(self):
        ids = self._ids(self._base(catch=(100.0, 200.0)))
        self.assertIn("R01", ids)

    def test_age_out_of_range_blocks(self):
        years = tuple(range(1990, 2010))
        obs = tuple((y, 5, 10.0) for y in years) + ((1990, 45, 1.0),)
        self.assertIn("R12", self._ids(self._base(age_obs=obs)))

    def test_index_outside_catch_years_blocks(self):
        self.assertIn("R09", self._ids(self._base(index_year=(1989,), index_value=(1.0,))))

    def test_short_age_series_warns(self):
        years = tuple(range(1990, 1995))
        data = self._base(year=years, catch=tuple(100.0 for _ in years),
                          age_obs=tuple((y, 5, 10.0) for y in years))
        ids = [i for i in self.ad.validate_input(data)]
        self.assertIn("R14", [i.rule_id for i in ids])
        self.assertEqual(next(i for i in ids if i.rule_id == "R14").severity, "warn")


if __name__ == "__main__":
    unittest.main()
