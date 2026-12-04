# -*- coding: utf-8 -*-
"""真跑回归：按每类输入形态各跑一个代表模型，确认「台账说能跑」是真的。

与 test_script_data_entry.py 的区别：那里只查脚本文件在不在，这里真启动进程、
取回产出，并核对 ok / usable 两个布尔是否表达了正确的事。

慢测按约定放在独立文件里，不进默认 unittest discover 的 fast 套件：
    python -m unittest tests.test_e2e_model_runs -v     # 真跑，约 3–4 分钟
    E2E_FAST=1 python -m unittest tests.test_e2e_model_runs -v   # 只跑不启动进程的守卫
"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from agent import tools

ROOT = Path(__file__).resolve().parents[1]
A = ROOT / "tests" / "artifacts"
CATCH = str(A / "rceattle_catch_pollock.csv")
INDEX = str(A / "rceattle_index_pollock.csv")
COMP = str(A / "rceattle_comp_pollock.csv")
AGE = str(A / "catch_at_age_demo.csv")
GEO = str(A / "geo_jacopever.csv")
LBB = str(A / "lbb_official_length.csv")


def _official_lbb_csv() -> str | None:
    """从 external/LBB 官方示例切一份够密的体长表（第三方数据不入库）。

    tests/artifacts/length_demo.csv 只有 3 年 12 行，LBB 数值求解必然不收敛——
    那是测试数据太稀，不是入口坏了。真跑回归要用官方那份 7 年 256 行。
    """
    import csv

    src = ROOT / "external" / "LBB" / "Example_Dat.csv"
    if not src.exists():
        return None
    years = {"1996", "1999", "2001", "2002", "2009", "2014", "2016"}
    out = Path(A / "lbb_official_length.csv")
    with src.open(encoding="utf-8-sig") as fh, out.open("w", newline="",
                                                        encoding="utf-8") as fo:
        w = csv.writer(fo)
        w.writerow(["year", "length_mm", "count"])
        for r in csv.DictReader(fh):
            if r["Stock"] == "Ille_coi_AD" and r["Year"] in years:
                w.writerow([r["Year"], int(r["Length"]), r["CatchNo"]])
    return str(out)
FAST = os.environ.get("E2E_FAST") == "1"

# (模型, 输入形态, 参数, 期望 ok, 期望 usable)
CASES = [
    ("cmsy", "渔获 + 指数", dict(catch=CATCH, index=INDEX,
                                 params={"resilience": "Low"}), True, True),
    ("spict", "渔获 + 指数", dict(catch=CATCH, index=INDEX), True, True),
    ("xsa", "逐龄渔获 + 指数", dict(catch=COMP, index=INDEX,
                                    params={"m": 0.2}), True, True),
    ("lbb", "体长频率", dict(catch=LBB,
                             params={"unit": "mm", "linf": 23,
                                     "years": "1996,1999,2001,2002,2009,2014,2016"}),
     True, True),
    ("sdmtmb", "带经纬度逐条记录", dict(catch=GEO), True, True),
    # ok 与 usable 必须分开报。sporc 单位改对（千吨，不是 kg）后判可用；
    # rceattle 贴界已归零，只剩 zero_n_penalty 一条，仍不可引用。
    # 这里显式给阿拉斯加鳕的 L∞/K/M（本地 FishBase 两级中位数），因为不给就会
    # 落到脚本的自带默认值（60/0.25/0.2 = 模板鱼）——那套参数下它反而判可用，
    # 测出来的就不是「用户拿真鱼跑」的结果了。
    ("rceattle", "渔获 + 指数 + 年龄组成",
     dict(catch=CATCH, index=INDEX, comp=COMP,
          params={"linf": 71.12, "k": 0.14, "m": 0.25}), True, False),
    ("sporc", "渔获 + 指数 + 年龄组成",
     dict(catch=CATCH, index=INDEX, comp=COMP,
          params={"linf": 71.12, "k": 0.14, "m": 0.25}), True, True),
]


class ModelRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    @unittest.skipIf(FAST, "E2E_FAST=1：跳过真跑")
    def test_each_shape_runs_a_real_model(self) -> None:
        for mid, shape, kw, want_ok, want_usable in CASES:
            with self.subTest(model=mid, shape=shape):
                if mid == "lbb" and not _official_lbb_csv():
                    self.skipTest("缺 external/LBB/Example_Dat.csv，按 docs/setup.md 下载后再跑")
                out = tools.run(mid, outdir=self.out / mid, **kw)
                self.assertTrue(out.ok, f"{mid}（{shape}）没跑起来：{out.error}")
                self.assertEqual(out.usable, want_usable,
                                 f"{mid} 的 usable 应为 {want_usable}")
                # 脚本入口自己会分配 trace_id；adapter 类目前只在产物 provenance
                # 里留痕，Outcome.trace_id 可能是空的，不在本测试里强求。
                if mid in ("rceattle", "sporc", "lbb", "sdmtmb", "xsa"):
                    self.assertTrue(out.trace_id, f"{mid} 的脚本入口该有 trace_id")
                self.assertGreaterEqual(out.seconds, 0)
                if want_usable:
                    self.assertTrue(out.headline, f"{mid} 跑通了却没给关键量")
                    names = {str(h.get("name")) for h in out.headline}
                    self.assertTrue(names, f"{mid} 的关键量没有名字")
                else:
                    # 跑完但不能用：必须把「为什么不能引用」说清楚，
                    # 否则网页上只剩一行红色标签，用户不知道错在哪。
                    self.assertTrue(out.failed_checks or out.raw.get("why_not"),
                                    f"{mid} 标了不可用却没给原因")

    @unittest.skipIf(FAST, "E2E_FAST=1：跳过真跑")
    def test_missing_required_param_does_not_start_process(self) -> None:
        """缺 M 就该秒回「缺什么」，不能烧几秒后报脚本内部错误。"""
        o = tools.run("xsa", catch=COMP, index=INDEX, params={},
                      outdir=self.out / "xsa_missing")
        self.assertFalse(o.ok)
        self.assertFalse(o.usable)
        self.assertTrue(o.need)
        # 台账里必填项写作 --m（脚本开关形式），不是裸 m
        self.assertTrue(any(str(n["arg"]).lstrip("-") == "m" for n in o.need),
                        [n["arg"] for n in o.need])
        self.assertLess(o.seconds, 5, "缺参数不该启动进程")

    def test_length_guard_respects_mm_unit(self) -> None:
        """cm 的 Linf 与 mm 的长度表要先统一单位再比。

        官方示例 Linf=23 cm、Length 最大 235 mm 是正确组合。此前守卫直接比
        23 < 235 把它拦下，等于把对的输入判成错的。
        """
        ex = tools.load_exec()["lbb"]
        self.assertEqual(tools._length_guard(ex, LBB,
                                             {"unit": "mm", "linf": 23}), "")
        bad = tools._length_guard(ex, LBB, {"unit": "mm", "linf": 3.6})
        self.assertIn("折算为", bad)
        self.assertIn("36 mm", bad)

    def test_length_guard_still_rejects_wrong_scale(self) -> None:
        """修单位不能把真正的量级错放过：cm 表配 3.6 cm 的 Linf 仍该拦。"""
        ex = tools.load_exec()["lbb"]
        bad = tools._length_guard(ex, LBB, {"unit": "cm", "linf": 3.6})
        self.assertIn("小于数据里最大的体长", bad)


if __name__ == "__main__":
    unittest.main()
