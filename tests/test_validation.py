# -*- coding: utf-8 -*-
"""检验器与假设空间的判据。

为什么这些要测
--------------
这两个模块的作用是「不让一个由假设决定的数被当成估计」。它们一旦悄悄失效，
表现是报告**看起来更干净**：所有检验都「通过」、所有组合都「可用」。
这种失败不会报错，只会让人更相信一个错结论，所以边界必须钉死。

测的三类：
1. Mohn's rho 的算法（含「必须是同一年」这条，最容易写成跨年相减）。
2. 假设空间的三分法（structural 可搜、prior/data 不许搜且要报出来）。
3. 裁决（estimate / range / unusable）——尤其「没有组合通过」不能算「通过」。
"""

from __future__ import annotations

import csv
import tempfile
import unittest
from pathlib import Path

from agent import hypothesis as H
from agent import validation as V


class MohnRhoTest(unittest.TestCase):
    def test_same_year_comparison(self):
        """每档都拿**同一年的两个估计**比。若写成「截断模型的末期 vs 完整模型的
        末期」，比较的是不同年份，2020 与 2017 的差会被误读成漂移。"""
        full = [1.0, 0.8, 0.6, 0.4, 0.2]        # 1981..1985
        # 砍 1 年 → 截断到 1984，模型对 1984 的估计 0.22（完整是 0.4，+? ）
        # 砍 2 年 → 截断到 1983，估计 0.30（完整是 0.6）
        rho = V.mohn_rho(full, [(1, 0.44), (2, 0.66)])
        # 相对差：(0.44-0.4)/0.4=0.10；(0.66-0.6)/0.6=0.10 → 平均 0.10
        self.assertAlmostEqual(rho, 0.10, places=6)

    def test_skips_out_of_range_and_zero(self):
        full = [1.0, 0.5]
        self.assertIsNone(V.mohn_rho(full, [(5, 0.1)]))       # 该年不存在
        self.assertIsNone(V.mohn_rho([0.0, 0.5], [(1, 0.2)]))  # 分母为 0
        self.assertIsNone(V.mohn_rho([], [(1, 0.2)]))

    def test_levels(self):
        r = V.Retro(rho=0.10)
        self.assertEqual(r.level, "ok")
        self.assertEqual(V.Retro(rho=0.22).level, "warn")
        self.assertEqual(V.Retro(rho=-0.45).level, "bad")
        # 没跑成不是「通过」，是「检验不了」——这个区分必须保住
        self.assertEqual(V.Retro(rho=None).level, "unknown")


class TruncateTest(unittest.TestCase):
    def test_by_year_not_by_row(self):
        """按 year 列截，不按行数：组成表一年有多行，按行数截会留下「年龄组不全」
        的一年，模型不报错、只把选择性估偏。"""
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "c.csv"
            src.write_text("year,age,n\n2019,1,5\n2019,2,6\n2020,1,7\n2020,2,8\n",
                           encoding="utf-8")
            dst = V.truncate_csv(src, 2019, Path(td) / "o.csv")
            with dst.open(encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual([r["year"] for r in rows], ["2019", "2019"])

    def test_rejects_missing_year(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "c.csv"
            src.write_text("a,b\n1,2\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                V.truncate_csv(src, 2020, Path(td) / "o.csv")


class GateTest(unittest.TestCase):
    def _fake(self, **kw):
        class O:
            ok = True
            raw = {"fit": {"max_gradient": 0.001, "F_max": 0.4,
                           "index_fit": {"log_rmse": 0.16}}}
            usable = True
            error = ""

        o = O()
        for k, v in kw.items():
            setattr(o, k, v)
        return o

    def test_all_pass(self):
        gs = V.gates(self._fake(), V.Retro(rho=0.05), quantity=0.2)
        self.assertTrue(V.passed(gs))
        self.assertIn("可以引用", V.verdict(gs))

    def test_retro_bad_is_hard_fail(self):
        gs = V.gates(self._fake(), V.Retro(rho=0.5), quantity=0.2)
        self.assertFalse(V.passed(gs))
        self.assertIn("回顾性", V.verdict(gs))

    def test_retro_missing_is_not_pass(self):
        """跑不成回顾性时，那一项判 False 且 hard=False：不阻断引用，
        但也绝不能被当成「通过」。否则「没有证据」会被读成「证据支持」。"""
        gs = V.gates(self._fake(), V.Retro(rho=None, error="没有序列"), quantity=0.2)
        g = [x for x in gs if x.key == "retro"][0]
        self.assertFalse(g.ok)
        self.assertFalse(g.hard)
        self.assertTrue(V.passed(gs))
        self.assertIn("没做成", V.verdict(gs))

    def test_F_breaks_physical_bound(self):
        o = self._fake()
        o.raw["fit"]["F_max"] = 2636
        self.assertFalse(V.passed(V.gates(o, V.Retro(rho=0.05), quantity=0.2)))

    def test_not_ok_means_nothing(self):
        gs = V.gates(self._fake(ok=False))
        self.assertEqual(len(gs), 1)
        self.assertIn("没跑通", V.verdict(gs))

    def test_missing_quantity_is_hard_fail(self):
        """「跑完了、报告也生成了」不等于「有结论」。实测 sr_fun=4 那格：
        dep=None、rho=None，却被算进 n_passing —— 因为脚本构造 recFun 就报错，
        而进程正常结束。没有这一道，搜索会把「什么都没有」当成「通过」。"""
        gs = V.gates(self._fake(), V.Retro(rho=0.05), quantity=None)
        self.assertFalse(V.passed(gs))
        self.assertIn("结论量", V.verdict(gs))

    def test_self_verdict_false_blocks(self):
        """脚本自评 usable=false 且理由是**拟合失败**（进程跑完、拟合没成）
        → 这一组参数就是坏的，直接判死。"""
        o = self._fake()
        o.raw["usable"] = False
        o.raw["why_not"] = ["模型没跑完：Error : srr_est_mode = 3 ..."]
        gs = V.gates(o, V.Retro(rho=0.05), quantity=0.2)
        self.assertFalse(V.passed(gs))
        self.assertIn("拟合成立", V.verdict(gs))

    def test_self_verdict_range_is_soft(self):
        """脚本自评 false 但理由是「结论定不住」→ 不能判死。

        这一条是搜索能不能工作的分界：定不住恰恰是搜索要解决的问题，
        在这里判死的话，每个组合都会被自己那句 why_not 拦住，搜索永远
        unusable —— 而那个 unusable 是假的。"""
        o = self._fake()
        o.raw["usable"] = False
        o.raw["why_not"] = ["末期耗竭率定不住：只换初始状态假设，0.214–0.362"]
        gs = V.gates(o, V.Retro(rho=0.05), quantity=0.2)
        self.assertTrue(V.passed(gs))
        self.assertIn("没做成", V.verdict(gs))


class AxisTest(unittest.TestCase):
    def _spec(self, space, where="data_entry"):
        return {where: {"search_space": space}}

    def test_reads_both_locations(self):
        space = [{"key": "sr_fun", "kind": "structural", "values": ["0", "2"]}]
        self.assertEqual(len(H.axes_from_spec(self._spec(space))), 1)
        self.assertEqual(len(H.axes_from_spec({"search_space": space})), 1)

    def test_only_structural_is_searchable(self):
        space = [{"key": "a", "kind": "structural", "values": [1, 2]},
                 {"key": "b", "kind": "prior", "values": [0.2, 0.7]},
                 {"key": "c", "kind": "data", "values": ["absolute", "relative"]}]
        axes = H.axes_from_spec(self._spec(space))
        self.assertEqual([a.key for a in axes if a.searchable], ["a"])
        # 没搜的必须报出来，且带上理由——否则等于静默缩小了搜索范围
        skipped = H.skipped_axes(axes)
        self.assertEqual({s["key"] for s in skipped}, {"b", "c"})
        self.assertTrue(all(s["why"] for s in skipped))

    def test_base_comes_first_and_no_duplicates(self):
        """「把轴设回默认」不能变成一个独立组合：白跑一次，还会显示成
        「这一档不影响结论」，而它根本没被施加过。"""
        space = [{"key": "a", "kind": "structural", "base": 2, "values": [1, 2, 3]},
                 {"key": "b", "kind": "structural", "base": "x", "values": ["x", "y"]}]
        axes = H.axes_from_spec(self._spec(space))
        combos = H.grid(axes, {})
        self.assertEqual(combos[0], {"a": 2, "b": "x"})
        sigs = [tuple(sorted(c.items())) for c in combos]
        self.assertEqual(len(sigs), len(set(sigs)))
        self.assertNotIn(("a", 2, "b", "x"),
                         [tuple(x for kv in sorted(c.items()) for x in kv)
                          for c in combos[1:]])


class LevelTest(unittest.TestCase):
    def _trial(self, dep, rho=0.05, passes=True, rmse=0.16):
        t = H.Trial(params={}, label="x", ok=True, dep_end=dep, rho=rho,
                    index_rmse=rmse)
        t.gates = []
        t.passes  # noqa: B018 — 由属性推导，这里只保证构造合法
        return t

    def _rep(self, trials, best=None):
        r = H.Report(model_id="m", trials=trials)
        r.best = best if best is not None else (trials[0] if trials else None)
        return r

    def test_no_passing_is_unusable(self):
        """一个都没过硬检验 → 不可引用。这一步最容易写成「挑最好的那个报出去」。"""
        ts = [self._trial(0.2, passes=True)]
        ts[0].gates = [V.Gate("retro", "回顾", False, 0.6)]
        rep = self._rep(ts)
        self.assertIsNone(rep.best if False else H.Report(model_id="m", trials=ts).best)
        self.assertEqual(H.Report(model_id="m", trials=ts).level, "unusable")

    def test_wide_spread_is_range_not_estimate(self):
        a = self._trial(0.197)
        b = self._trial(0.380)
        for t in (a, b):
            t.gates = [V.Gate("retro", "回顾", True, 0.05)]
        rep = self._rep([a, b], best=a)
        self.assertEqual(rep.level, "range")
        self.assertIn("区间", rep.verdict())

    def test_range_ignores_failed_trials(self):
        """区间只用**通过硬检验**的组合。

        没通过的那些不是「另一种可能的答案」，是「这一组解不出来」（回顾性漂
        200%、F 破上界）。把它们算进区间会把真实的窄区间撑成假宽区间——
        而区间是这层唯一的产出，撑宽了同样不诚实。"""
        good = self._trial(0.20)
        good.gates = [V.Gate("retro", "回顾", True, 0.05)]
        good2 = self._trial(0.21)
        good2.gates = [V.Gate("retro", "回顾", True, 0.05)]
        bad = self._trial(0.90)
        bad.gates = [V.Gate("retro", "回顾", False, 2.07)]
        rep = self._rep([good, good2, bad], best=good)
        self.assertEqual(rep.level, "estimate")
        self.assertEqual(rep.deps, [0.20, 0.21])
        self.assertIn(0.90, rep.attempted_deps)

    def test_single_passing_says_it_cannot_compare(self):
        """只有一个组合过检验时，不能假装「结构影响很小」——那是没比较，不是没差异。"""
        one = self._trial(0.28)
        one.gates = [V.Gate("retro", "回顾", True, 0.206)]
        other = self._trial(0.35)
        other.gates = [V.Gate("retro", "回顾", False, 2.066)]
        rep = self._rep([one, other], best=one)
        self.assertIn("只有 1 个通过", rep.verdict())
        self.assertIn("说不出来", rep.verdict())

    def test_tight_spread_can_be_estimate(self):
        a = self._trial(0.20)
        b = self._trial(0.21)
        for t in (a, b):
            t.gates = [V.Gate("retro", "回顾", True, 0.05)]
        self.assertEqual(self._rep([a, b], best=a).level, "estimate")


if __name__ == "__main__":
    unittest.main()
