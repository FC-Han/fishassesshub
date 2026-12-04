# -*- coding: utf-8 -*-
"""「这个模型现在能不能跑」这条链上的四处约束。

背景：把 25 个能吃用户数据的模型挨个真跑时，卡住的多数不是模型，而是
「话没说清」——用户照着提示做，结果撞上另一个错。所以这里测的是四件真事：

  1. 缺数据文件时要说「还要交一份 X」，不能只说「补个参数就能跑」
     （cmsy 缺 20 年渔获时，早先只提示 --resilience）；
  2. 缺参数时给的旗标必须是**这个入口真的收的**
     （lbspr 收 --linf/--mk/--l50/--l95，不收 --m-prior）；
  3. 没跑起来的 Outcome 不能自称 usable
     （否则界面渲染成「诊断通过 · 0s」，和失败原因打架）；
  4. 年龄组成表的尾数列叫 n / count / 尾数 都得认
     （本库自己的样例就叫 n，早先只认 count）。

运行：python -m unittest tests.test_model_access -v
"""

from __future__ import annotations

import csv
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import assess  # noqa: E402
from agent.contracts import Outcome  # noqa: E402
from core.csv_api import read_age_csv  # noqa: E402


class TestFixHints(unittest.TestCase):
    """「跑不了」要分清是缺数据还是缺参数，且补法对得上这个入口。"""

    def _fixes(self, model_id: str, have: dict) -> str:
        buckets = assess.run_selection(["status_vs_reference"], have)
        hit = next((r for r in buckets["infeasible"] if r["model_id"] == model_id), None)
        self.assertIsNotNone(hit, f"{model_id} 应落在不可行桶里，实际分档变了")
        return "；".join(hit.get("fixes") or [])

    def test_missing_catch_reads_as_hand_in_data(self):
        """只有体长表时点名 cmsy：它缺的是渔获，得说「还要交」，不能只说补参数。"""
        txt = self._fixes("cmsy", {"length_composition": None})
        self.assertIn("渔获序列", txt)
        self.assertIn("还要交", txt)

    def test_length_model_gets_its_own_flags(self):
        """lbspr 缺 Linf 等四项：给的是它真正的旗标，不是 CLI 那套 --m-prior。"""
        txt = self._fixes("lbspr", {"length_composition": None})
        for flag in ("--linf", "--mk", "--l50", "--l95"):
            self.assertIn(flag, txt, f"lbspr 的补法里应有 {flag}：{txt}")
        self.assertNotIn("--m-prior", txt, "lbspr 不收 --m-prior，给这个旗标等于制造新错误")
        self.assertNotIn("无法运行", txt, "体长数据配体长模型，缺的是参数，不是「本入口无法运行」")

    def test_adapter_model_uses_cli_flags(self):
        """cmsy 没有独立入口脚本，参数走 assess.py 的命令行，补法应给 --resilience。"""
        txt = self._fixes("cmsy", {"catch_series": 39})
        self.assertIn("--resilience", txt)
        self.assertIn("恢复力", txt)

    def test_index_gap_offers_index(self):
        """aspic 只有渔获：缺指数，补法是 --index。"""
        txt = self._fixes("aspic", {"catch_series": 39})
        self.assertIn("--index", txt)


class TestOutcomeHonesty(unittest.TestCase):
    """没跑起来就没有「结果能不能用」。"""

    def test_failed_outcome_is_never_usable(self):
        o = Outcome(ok=False, model_id="cmsy", error="不在候选里")
        self.assertFalse(o.usable, "ok=False 却 usable=True 会在界面上渲染成「诊断通过」")

    def test_successful_outcome_keeps_default(self):
        self.assertTrue(Outcome(ok=True).usable)


class TestAgeCsvColumns(unittest.TestCase):
    """年龄组成表的尾数列有多种写法，不能只认 count。"""

    def _write(self, header: list[str], rows: list[list]) -> str:
        f = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                        encoding="utf-8", newline="")
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
        f.close()
        return f.name

    def test_accepts_short_n_column(self):
        p = self._write(["year", "age", "n"], [[1990, 1, 10], [1990, 2, 20]])
        obs, _ = read_age_csv(p)
        self.assertEqual(obs, ((1990, 1, 10.0), (1990, 2, 20.0)))
        Path(p).unlink()

    def test_accepts_count_and_chinese(self):
        for col in ("count", "尾数"):
            p = self._write(["year", "age", col], [[2000, 3, 7]])
            obs, _ = read_age_csv(p)
            self.assertEqual(obs, ((2000, 3, 7.0),), f"列名 {col} 应被识别")
            Path(p).unlink()

    def test_missing_both_reports_what_is_accepted(self):
        p = self._write(["year", "age", "weight"], [[2000, 3, 7]])
        with self.assertRaises(ValueError) as ctx:
            read_age_csv(p)
        Path(p).unlink()
        msg = str(ctx.exception)
        self.assertIn("count", msg, "报错要说清尾数列可以写成什么")
        self.assertIn("weight", msg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
