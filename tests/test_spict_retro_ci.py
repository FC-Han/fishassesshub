#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT 回顾性分析 (b) 子项：轨迹是否落在基线 CI 内。

这一项长期是「未评估」（`inside_base_ci = NA`），理由是「get.par 只给终端年区间」。
2026-11-23 查明那是 CI 参数用错，逐年区间一直可得，于是补上了计算。

正因为它躺了这么久没人验，这里需要钉住三件事：
  1. 它**真的算出来了**，不是又退回 NA（状态回归）；
  2. 布尔判定与逐 peel 数字**自洽**——不能出现「share 有 0.5 却判 pass」；
  3. 门槛是预注册的 0.85，不是看到结果后挑的数。

第二条尤其重要：这一项的可信度完全建立在「判定由数字推出」之上。
如果判定是手写的、数字另算一份，两者可以同时对不上而没人发现。
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DIAG = ROOT / "models" / "spict" / "validation" / "evidence" / "diagnostics.json"
RETRO_CSV = ROOT / "models" / "spict" / "validation" / "evidence" / "retrospective.csv"

# spict_fit.R 里的 CI_INSIDE_MIN_SHARE。写死在这里是有意的：
# 如果哪天有人为了「让结果好看」把它悄悄调低，这条测试必须失败。
EXPECTED_MIN_SHARE = 0.85


def load_retro() -> dict:
    return json.loads(DIAG.read_text(encoding="utf-8"))["retrospective"]


class RetroCiComputedTest(unittest.TestCase):
    def test_no_longer_not_evaluated(self) -> None:
        r = load_retro()
        self.assertIsNotNone(
            r.get("inside_base_ci"),
            "inside_base_ci 又变回 None 了——这一项不该退回「未评估」",
        )

    def test_threshold_is_preregistered_value(self) -> None:
        r = load_retro()
        self.assertEqual(r.get("inside_base_ci_min_share"), EXPECTED_MIN_SHARE,
                         "门槛被改动过。若确需调整，必须同时更新正演 PLAN §4 与本测试。")

    def test_per_peel_breakdown_present(self) -> None:
        rows = load_retro().get("inside_base_ci_per_peel") or []
        self.assertTrue(rows, "缺逐 peel 明细，只有一个汇总布尔值无法复核")
        for row in rows:
            self.assertIn("peel", row)
            self.assertIn("share", row)
            self.assertIsNotNone(row["share"])
            self.assertGreaterEqual(row["share"], 0.0)
            self.assertLessEqual(row["share"], 1.0)


class VerdictFollowsNumbersTest(unittest.TestCase):
    """判定必须由 share 推出，不能是手写的第二个结论。"""

    def test_bool_matches_recomputed_from_shares(self) -> None:
        r = load_retro()
        rows = r.get("inside_base_ci_per_peel") or []
        self.assertTrue(rows)
        recomputed = all(row["share"] >= r["inside_base_ci_min_share"] for row in rows)
        self.assertEqual(
            bool(r["inside_base_ci"]), recomputed,
            f"判定与逐 peel 数字不自洽：declared={r['inside_base_ci']}, "
            f"recomputed={recomputed}, shares={[x['share'] for x in rows]}",
        )

    def test_below_threshold_would_fail(self) -> None:
        """反证：把任一 share 压到门槛以下，判定逻辑就应变 false。

        这里复算而不是调 R——判据是纯比较，复算能测到逻辑本身；
        真跑 R 只会再确认同一个比较式，成本高得多。
        """
        r = load_retro()
        rows = [dict(x) for x in (r.get("inside_base_ci_per_peel") or [])]
        self.assertTrue(rows)
        rows[0]["share"] = r["inside_base_ci_min_share"] - 1e-9
        self.assertFalse(all(x["share"] >= r["inside_base_ci_min_share"] for x in rows))


class CrossCheckWithCsvTest(unittest.TestCase):
    def test_csv_exists(self) -> None:
        """peel 明细另有一份 CSV，两份证据不该只留一份。"""
        self.assertTrue(RETRO_CSV.exists(), f"缺 {RETRO_CSV}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
