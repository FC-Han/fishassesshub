# -*- coding: utf-8 -*-
"""FishBase 兜底层的测试。

这一层最容易出的两类错，各有一条用例守着：
  ① 把 FishBase 的值当「真值」直接填进模型，不标来源、不换单位；
  ② 反过来，表里明明推得出来却让 FishBase 抢了先——用户自己的鱼比 FishBase 近。
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent import defaults, lifehistory


def _payload(**pg) -> dict:
    """造一份最小 fishbase_report.json。字段形状抄的真产物（out/fishbase_probe）。"""
    row = {"Species": "Gadus morhua", "Loo": 148, "K": 0.12, "tmax": None,
           "to": None, "M": None, "Lm": None}
    row.update(pg)
    return {
        "generated_at": "2026-11-30T09:52:00+0800",
        "rfishbase_version": "5.0.3",
        "backend": "duckdb（rfishbase 5.x）",
        "results": {
            "Gadus morhua": {
                "query": "Gadus morhua",
                "validated": "Gadus morhua",
                "species": {"Species": "Gadus morhua", "Length": 200},
                "length_weight": {"top3": [{"a": 0.00743, "b": 3.06, "Type": "TL"}]},
                "popgrowth": [row],
            }
        },
    }


class ParseTest(unittest.TestCase):
    def test_reads_primary_fields(self):
        lk = lifehistory.parse("Gadus morhua", _payload())
        self.assertIsNotNone(lk)
        self.assertEqual(lk.linf_cm, 148)
        self.assertEqual(lk.k, 0.12)
        self.assertEqual(lk.lmax_cm, 200)
        self.assertEqual(lk.lw_a, 0.00743)
        self.assertEqual(lk.lw_b, 3.06)
        self.assertIn("5.0.3", lk.source)
        self.assertIn("2026-11-30", lk.source)

    def test_m_from_tmax_when_fishbase_gives_none(self):
        # FishBase 的 M 大面积缺失，这是常态而不是异常。有 tmax 就用 Hoenig。
        lk = lifehistory.parse("Gadus morhua", _payload(tmax=20))
        # Hoenig 1983 是 ln M = 1.46 − 1.01·ln tmax，自然对数。
        # 这里原先写成 10 ** (1.46 − 1.01·log10 tmax)，把 ln 的截距配 log10 用，
        # 20 岁推出 M=1.40（比真实值大 7 倍），测试还照着错式子断言，所以一直没抓到。
        self.assertAlmostEqual(lk.m, round(__import__("math").exp(1.46 - 1.01 * __import__("math").log(20)), 3), places=3)
        self.assertAlmostEqual(lk.m, 0.209, places=3)
        self.assertIn("Hoenig", lk.m_basis)

    def test_m_from_k_when_no_tmax(self):
        lk = lifehistory.parse("Gadus morhua", _payload())
        self.assertAlmostEqual(lk.m, 0.18, places=3)
        self.assertIn("M/K", lk.m_basis)

    def test_fishbase_m_wins_over_derived(self):
        lk = lifehistory.parse("Gadus morhua", _payload(M=0.21, tmax=25))
        self.assertEqual(lk.m, 0.21)
        self.assertIn("原始值", lk.m_basis)

    def test_empty_payload_is_none_not_zero(self):
        # 「查到了但没有值」必须是 None，不能变成一堆 0——0 会被模型当合法参数。
        bad = {"results": {"Gadus morhua": {"species": {"Length": None},
                                            "popgrowth": [{"Loo": None, "K": None}],
                                            "length_weight": {"top3": [{}]}}}}
        self.assertIsNone(lifehistory.parse("Gadus morhua", bad))

    def test_first_popgrowth_with_loo_is_used(self):
        p = _payload()
        p["results"]["Gadus morhua"]["popgrowth"].insert(0, {"Loo": None, "K": None})
        lk = lifehistory.parse("Gadus morhua", p)
        self.assertEqual(lk.linf_cm, 148)

    def test_unknown_species_falls_back_to_first_block(self):
        p = _payload()
        lk = lifehistory.parse("Gadus  morhua", p)   # 多一个空格，精确命中失败
        self.assertIsNotNone(lk)
        self.assertEqual(lk.linf_cm, 148)


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_roundtrip(self):
        with mock.patch.object(lifehistory, "CACHE_DIR", self.dir):
            p = lifehistory.store("Testus fictus", _payload())
            self.assertTrue(p.is_file())
            lk = lifehistory.get("Testus fictus", allow_network=False)
            self.assertEqual(lk.linf_cm, 148)

    def test_no_cache_and_offline_returns_none(self):
        # 离线 + 没缓存 = None。绝不能在这里编一个「常见值」出来。
        with mock.patch.object(lifehistory, "CACHE_DIR", self.dir):
            self.assertIsNone(lifehistory.get("Testus fictus", allow_network=False))

    def test_broken_cache_is_ignored(self):
        with mock.patch.object(lifehistory, "CACHE_DIR", self.dir):
            lifehistory.cache_path("Testus fictus").write_text("{坏掉的 json", encoding="utf-8")
            self.assertIsNone(lifehistory.get("Testus fictus", allow_network=False))


class FillTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._patches = [
            mock.patch.object(lifehistory, "CACHE_DIR", Path(self.tmp.name)),
            mock.patch.object(lifehistory, "CACHE_DIR", Path(self.tmp.name)),
        ]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        lifehistory.store("Testus fictus", _payload())
        from agent import tools
        self.sporc = tools.load_exec()["sporc"]

    def test_silent_defaults_are_filled_from_species(self):
        # SPoRC 的 Linf/K/M 有静默默认值（60/0.25/0.2），不填也会跑。
        # 给了物种名就该用 FishBase 的，而不是让默认值静默生效。
        f = defaults.fill("sporc", self.sporc, {}, [], species="Testus fictus")
        self.assertEqual(f.params.get("linf"), 148)
        self.assertEqual(f.params.get("k"), 0.12)
        self.assertTrue(all("FishBase" in g.source for g in f.guessed))

    def test_no_species_keeps_old_behaviour(self):
        f = defaults.fill("sporc", self.sporc, {}, [])
        self.assertEqual(f.params, {})
        self.assertEqual(f.guessed, [])

    def test_user_value_never_overwritten(self):
        f = defaults.fill("sporc", self.sporc, {"linf": 60}, [], species="Testus fictus")
        self.assertEqual(f.params["linf"], 60)

    def test_table_wins_over_fishbase_for_linf(self):
        # 表里有体长列 → 用表的 Lmax 推（Froese 式1），FishBase 不该抢。
        st = defaults.Stats(lmax=60.0, n_len=200)
        with mock.patch.object(defaults, "collect", return_value=st):
            f = defaults.fill("sporc", self.sporc, {}, [], species="Testus fictus")
        g = [x for x in f.guessed if x.key == "linf"][0]
        self.assertNotIn("FishBase", g.source)
        self.assertAlmostEqual(g.value, round(10 ** (0.044 + 0.9841 * 1.77815), 2), places=2)

    def test_mm_table_gets_cm_value_scaled(self):
        # FishBase 是 cm，表是 mm。不换算就是「Linf 148 mm」——模型不报错，数是假的。
        g = defaults._fishbase("linf", {"unit": "mm"},
                               lifehistory.parse("Gadus morhua", _payload()))
        self.assertEqual(g.value, 1480.0)

    def test_cm_table_keeps_cm(self):
        g = defaults._fishbase("linf", {"unit": "cm"},
                               lifehistory.parse("Gadus morhua", _payload()))
        self.assertEqual(g.value, 148.0)


class LocalTableTest(unittest.TestCase):
    """本地表后端（data/fishbase/）。这些用例对着仓库里真实的表跑。

    为什么允许测试依赖真实数据：这张表就是产品的一部分，随仓库分发。
    用假表测「两级中位数」只能测到代码形状，测不到「阿拉斯加鳕不会被
    单一文献拖到 66 cm」这种真正会出事的场景。
    """

    def test_lookup_from_table(self):
        lk = lifehistory.get("Gadus chalcogrammus", allow_network=False)
        self.assertIsNotNone(lk)
        self.assertEqual(lk.via, "table")
        self.assertEqual(lk.validated, "Gadus chalcogrammus")
        self.assertGreater(lk.n_records, 10)
        self.assertTrue(50 < lk.linf_cm < 120)
        self.assertIn("本地表", lk.source)

    def test_common_name_resolves(self):
        lk = lifehistory.get("Alaska pollock", allow_network=False)
        self.assertIsNotNone(lk)
        self.assertEqual(lk.validated, "Gadus chalcogrammus")

    def test_unknown_returns_none(self):
        # 不存在的物种必须是 None。拿同属其他种顶上，等于评估了另一个物种。
        self.assertIsNone(lifehistory.get("Gadus nonexistus", allow_network=False))
        self.assertIsNone(lifehistory.get("不存在的鱼", allow_network=False))

    def test_two_level_median_not_dragged_by_one_reference(self):
        # 阿拉斯加鳕 28 条记录里 14 条来自同一篇（阿留申群岛的小型种群）。
        # 单级中位数会掉到 66 cm，低于该物种最大记录体长 91 cm。
        # 按文献先各出一条再取中位，应明显高于 66，且与 FishBase 主推值同量级。
        lk = lifehistory.get("Gadus chalcogrammus", allow_network=False)
        self.assertGreater(lk.linf_cm, 68)
        self.assertLess(lk.linf_cm, 90)
        self.assertGreaterEqual(lk.extra.get("n_refs") or 0, 3)

    def test_range_is_across_references(self):
        lk = lifehistory.get("Gadus chalcogrammus", allow_network=False)
        lo, hi = lk.linf_range
        self.assertLess(lo, lk.linf_cm)
        self.assertGreater(hi, lk.linf_cm)

    def test_prior_note_says_not_measured(self):
        # 报告里最怕把先验写成实测。这句话必须说清「不是本数据源的实测」。
        note = lifehistory.get("Gadus morhua", allow_network=False).prior_note
        self.assertIn("先验", note)
        self.assertIn("不是本数据源的实测", note)

    def test_no_float32_noise(self):
        # maturity 表的长度是 float32 存的，63.79500007629395 这种尾巴不能进报告。
        lk = lifehistory.get("Gadus morhua", allow_network=False)
        self.assertEqual(lk.lm_cm, round(lk.lm_cm, 2))


if __name__ == "__main__":
    unittest.main()
