# -*- coding: utf-8 -*-
"""SS3 生物学参数替换的测试。

这一层最容易犯的错不是「改错数」，是**改错行**：control.ss 有 300 多行，
参数行靠行尾注释认名。认错一行的后果不是报错，是「模型收敛、结论荒谬」——
所以每个用例都同时验「改对了这一行」和「没动别的行」。
"""

from __future__ import annotations

import math
import shutil
import tempfile
import unittest
from pathlib import Path

from models.ss3.reference import ss3_biology as bio

TEMPLATE = (Path(__file__).resolve().parents[1]
            / "models" / "ss3" / "examples" / "model_files" / "simple" / "control.ss")


class GrowthTest(unittest.TestCase):
    def test_l1_is_settlement_length_not_zero(self):
        """L1 是「补充后进入模型那一刻」的体长，不是 L(0)=0.5 cm。

        实跑踩过：按 VB 的 L(0) 填 0.5 cm，SS3 warning 报
        「parm min for Lmin: 0 should not be less than population min length bin 10」，
        生长曲线整段失真。模板鱼自己就是 21.66/73 = 0.30 的比例。
        """
        l1, l2 = bio.growth_lengths(linf=71.0, k=0.14, t0=0.0, amin=0, amax=25)
        self.assertAlmostEqual(l1, 21.3, places=1)
        self.assertGreater(l1, 10)          # 模板最小长度箱是 10 cm

    def test_l2_below_linf(self):
        # Amax 岁到不了渐近值，L2 必须小于 L∞，否则隐含 L∞ 会比用户给的还大。
        l1, l2 = bio.growth_lengths(linf=71.0, k=0.14, t0=0.0, amin=0, amax=25)
        self.assertLess(l2, 71.0)
        self.assertGreater(l2, l1)

    def test_faster_growth_gets_closer_to_linf(self):
        _, slow = bio.growth_lengths(linf=71.0, k=0.08, t0=0.0, amin=0, amax=25)
        _, fast = bio.growth_lengths(linf=71.0, k=0.30, t0=0.0, amin=0, amax=25)
        self.assertGreater(fast, slow)


class R0Test(unittest.TestCase):
    def test_per_recruit_biomass_falls_with_mortality(self):
        hi_m = bio.per_recruit_biomass(71, 0.14, 0.0, 0.40, 0.005, 3.0)
        lo_m = bio.per_recruit_biomass(71, 0.14, 0.0, 0.20, 0.005, 3.0)
        self.assertGreater(lo_m, hi_m)

    def test_r0_matches_catch_magnitude(self):
        """R0 是初值，量级必须与渔获相称。

        模板给 R0≈6700 对上 120 万吨/年渔获，SS3 自己在 warning 里写
        ssb(end)/ssb(start)=7e-8 —— 一年就把种群打没了。
        """
        r0, b0 = bio.calibrate_r0(1.2e6, 0.25, 0.005, 3.0, 71.0, 0.14, -0.05)
        self.assertAlmostEqual(b0, 4 * 1.2e6 / 0.25, delta=1)
        # B0/年渔获 应在个位数到十几之间（4/M = 16）
        self.assertTrue(3 < b0 / 1.2e6 < 40)
        self.assertGreater(math.log(r0), 15)      # 模板是 8.8

    def test_no_weights_gives_nan_not_a_guess(self):
        # 没有体重参数就折不出个体数，给 nan 让上层如实报「标不了」，不硬猜。
        r0, _ = bio.calibrate_r0(1e6, 0.2, None, None, 71.0, 0.14, 0.0)
        self.assertNotEqual(r0, r0)


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctl = Path(self.tmp.name) / "control.ss"
        shutil.copy(TEMPLATE, self.ctl)
        self.before = self.ctl.read_text(encoding="utf-8").splitlines()

    def _row(self, name: str) -> str:
        return next(ln for ln in self.ctl.read_text(encoding="utf-8").splitlines()
                    if ln.rstrip().endswith("# " + name)
                    or ln.rstrip().endswith("#" + name)
                    or ln.rstrip().endswith(" " + name))

    def test_writes_values_and_keeps_phase(self):
        r = bio.apply(self.ctl, {"linf": 71.0, "k": 0.14, "m": 0.25, "l50": 35.0,
                                 "lw_a": 0.005, "lw_b": 3.0})
        self.assertTrue(r["biology"])
        m_row = self._row("NatM_uniform_Fem_GP_1")
        toks = m_row.split("#")[0].split()
        self.assertAlmostEqual(float(toks[2]), 0.25, places=4)   # INIT
        self.assertEqual(float(toks[6]), -3.0)                   # PHASE 没动
        # M=0.25 超出模板的 [0.05, 0.15]，边界必须跟着放开，否则 SS3 会把它夹回去
        self.assertLessEqual(float(toks[0]), 0.25)
        self.assertGreaterEqual(float(toks[1]), 0.25)

    def test_mat50_updated(self):
        bio.apply(self.ctl, {"l50": 35.0})
        toks = self._row("Mat50%_Fem_GP_1").split("#")[0].split()
        self.assertAlmostEqual(float(toks[2]), 35.0, places=2)

    def test_only_biology_lines_change(self):
        """改完只应动那几行生物学参数，其余 300 多行逐字不变。

        这条是防「正则匹配太宽，把选择性/先验/时变设定一起改了」——
        那类改动不会报错，只会让模型设定悄悄变成另一个模型。
        """
        bio.apply(self.ctl, {"linf": 71.0, "k": 0.14, "m": 0.25, "l50": 35.0,
                             "lw_a": 0.005, "lw_b": 3.0}, mean_catch=1.2e6)
        after = self.ctl.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(after), len(self.before))
        changed = [i for i, (a, b) in enumerate(zip(self.before, after)) if a != b]
        names = []
        for i in changed:
            tail = after[i].rsplit("#", 1)[-1].strip()
            names.append(tail)
        allowed = {
            "NatM_uniform_Fem_GP_1", "NatM_uniform_Mal_GP_1",
            "L_at_Amin_Fem_GP_1", "L_at_Amin_Mal_GP_1",
            "L_at_Amax_Fem_GP_1", "L_at_Amax_Mal_GP_1",
            "VonBert_K_Fem_GP_1", "VonBert_K_Mal_GP_1",
            "Wtlen_1_Fem_GP_1", "Wtlen_1_Mal_GP_1",
            "Wtlen_2_Fem_GP_1", "Wtlen_2_Mal_GP_1",
            "Mat50%_Fem_GP_1", "SR_LN(R0)",
        }
        self.assertTrue(set(names) <= allowed, f"改到了不该改的行：{set(names) - allowed}")

    def test_empty_biology_changes_nothing(self):
        before = self.ctl.read_text(encoding="utf-8")
        r = bio.apply(self.ctl, {})
        self.assertEqual(r["biology"], [])
        self.assertEqual(self.ctl.read_text(encoding="utf-8"), before)

    def test_no_k_no_length_write(self):
        # 只给 K 不给 L∞：生长曲线定不下来，就不该只改一半（会得到一条
        # L1 还是模板、K 已经是用户的鱼，那条鱼不存在）。
        r = bio.apply(self.ctl, {"k": 0.2})
        keys = {c["key"] for c in r["biology"]}
        self.assertNotIn("l1", keys)
        self.assertNotIn("l2", keys)
        self.assertIn("k", keys)


if __name__ == "__main__":
    unittest.main()
