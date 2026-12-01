#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ASAP 回溯脚本的契约测试。

守三件事：
  1. dat 的年份解析只认标题后的第一个整数（ASAP 的注释行很多，容易读串）。
  2. SSB 表与 F 表都以 "year" 开头，解析时不能张冠李戴——
     这是实际踩过的坑：F 解析器先命中了生物量表头，把 TotJan1B 当成 F。
  3. 证据文件里的 rho 必须能由逐层 rel 复算出来，acceptance 必须由数值推出，
     不允许「数值不过线、status 却写 pass」。
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "models" / "asap" / "reference"))

import asap_retrospective as retro  # noqa: E402

EVID = ROOT / "models" / "asap" / "validation" / "evidence" / "asap_retrospective.json"


def make_rep(path: Path, ssb: list[tuple[int, float]], f: list[tuple[int, float]]) -> None:
    lines = ["ASAP report (fixture)", "", "Biomass Time Series",
             "Year, TotJan1B, SSB, ExploitableB"]
    lines += [f"{y}  {v * 1.9:.4f}  {v:.4f}  {v * 1.2:.4f}" for y, v in ssb]
    lines += ["", "Average F for ages 7 to 10", "year    unweighted   Nweighted    Bweighted"]
    lines += [f"{y}  {v:.6f}  {v:.6f}  {v:.6f}" for y, v in f]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestDatYears(unittest.TestCase):
    def test_reads_first_year_and_count(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.dat"
            p.write_text(
                "# ASAP VERSION 3.0\n# title\n# Number of Years\n20\n"
                "# First Year\n1986\n# Number of Ages\n10\n",
                encoding="utf-8",
            )
            self.assertEqual(retro.dat_years(p), (1986, 20))

    def test_missing_block_is_loud(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.dat"
            p.write_text("# Number of Years\n20\n", encoding="utf-8")
            with self.assertRaises(SystemExit):
                retro.dat_years(p)


class TestTableDisambiguation(unittest.TestCase):
    def test_f_table_does_not_steal_biomass_header(self) -> None:
        """两张表都以 year 开头；F 必须靠 unweighted 区分出来。"""
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asap3_000.rep"
            make_rep(p, [(2004, 1500.0), (2005, 1786.37)],
                     [(2004, 0.10), (2005, 0.0684)])
            ssb, f = retro.parse_rep(p)
            self.assertAlmostEqual(ssb[2005], 1786.37, places=4)
            self.assertAlmostEqual(f[2005], 0.0684, places=6)
            # 如果 F 解析器错拿了生物量表，这里会是 2071.7（ExploitableB）或 3394（TotJan1B）
            self.assertNotAlmostEqual(f[2005], 2071.7, places=3)

    def test_missing_table_returns_empty(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "x.rep"
            p.write_text("nothing here\n", encoding="utf-8")
            self.assertEqual(retro.parse_rep(p), ({}, {}))


@unittest.skipUnless(EVID.exists(), "ASAP 回溯证据尚未生成")
class TestRetroEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.doc = json.loads(EVID.read_text(encoding="utf-8"))

    def test_rho_recomputes_from_peel_rows(self) -> None:
        rows = self.doc["peels"]
        self.assertGreaterEqual(len(rows), 2)
        rho = sum(r["ssb_rel"] for r in rows) / len(rows)
        self.assertAlmostEqual(rho, self.doc["mohn_rho"]["ssb"], places=6)
        f_rows = [r for r in rows if "f_rel" in r]
        if f_rows:
            rho_f = sum(r["f_rel"] for r in f_rows) / len(f_rows)
            self.assertAlmostEqual(rho_f, self.doc["mohn_rho"]["f"], places=6)

    def test_acceptance_is_derived_not_typed(self) -> None:
        gate = self.doc["acceptance"]["threshold_abs"]
        rho = self.doc["mohn_rho"]
        self.assertEqual(self.doc["acceptance"]["ssb"],
                         "pass" if abs(rho["ssb"]) < gate else "fail")
        self.assertEqual(self.doc["acceptance"]["f"],
                         "pass" if abs(rho["f"]) < gate else "fail")

    def test_peels_are_consecutive_and_terminal(self) -> None:
        rows = self.doc["peels"]
        last = self.doc["last_year_in_model"]
        self.assertEqual([r["last_year"] for r in rows],
                         [last - r["peel"] for r in rows])
        self.assertEqual(self.doc["peels_completed"], len(rows))


if __name__ == "__main__":
    unittest.main()
