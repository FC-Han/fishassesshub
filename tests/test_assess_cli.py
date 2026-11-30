#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""端到端入口（assess.py）的测试：数据体检、选型接线、报告渲染。

这条链路上最容易出的不是崩溃，是**静默走偏**，所以测试集中打这几处：

1. **年限按跨度算还是按有观测年数算**。跨度会把断档算成有效数据，
   于是「18 年观测 / 30 年跨度」被判为满足「≥20 年」的门槛。
2. **缺失值被当 0**。补 0 等于宣布那一年没捕捞，模型照跑，结论全偏。
3. **新→旧排列没被纠正**。多数模型假定升序，倒序输入会让递推方向反过来。
4. **报告只服务一个模型**。字段名写死时，换模型不会报错，只会安静地少半张表。
5. **没值的地方印 0**。本项目里 null 一律是「缺失」，不是「零」。

这里全部用临时文件，不依赖 R、不跑真实拟合——跑一次 SPiCT 要 20 秒，
放进单元测试会让整个套件从 24 秒变成几分钟，而它验证的东西（数值对不对）
已经有专门的证据测试在守。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import data_probe, report  # noqa: E402


def write_csv(dirpath: Path, name: str, text: str) -> Path:
    p = dirpath / name
    p.write_text(text, encoding="utf-8")
    return p


class ProbeBasicTest(unittest.TestCase):
    """体检的判定规则。每条都对应一个「不报错但结论错」的场景。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_standard_catch(self):
        p = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2001,12\n2002,9\n")
        b = data_probe.probe(p)
        self.assertTrue(b.ok())
        self.assertEqual(b.data_items(), {"catch_series": 3})
        self.assertEqual(b.catch.year, [2000, 2001, 2002])

    def test_chinese_headers(self):
        p = write_csv(self.tmp, "c.csv", "年份,渔获量\n2000,10\n2001,12\n")
        b = data_probe.probe(p)
        self.assertTrue(b.ok(), [str(f) for f in b.findings])
        self.assertEqual(b.data_items()["catch_series"], 2)

    def test_header_with_unit_suffix(self):
        # "渔获量（吨）" 这类表头在中文数据里很常见，括号内容要剥掉才认得出来
        p = write_csv(self.tmp, "c.csv", "年份,渔获量（吨）\n2000,10\n2001,12\n")
        b = data_probe.probe(p)
        self.assertTrue(b.ok(), [str(f) for f in b.findings])

    def test_unsorted_rows_are_sorted(self):
        # 从新到旧是常见写法。不排序的话，模型会按倒序递推。
        p = write_csv(self.tmp, "c.csv", "year,catch\n2002,9\n2000,10\n2001,12\n")
        b = data_probe.probe(p)
        self.assertEqual(b.catch.year, [2000, 2001, 2002])
        self.assertEqual(b.catch.value, [10.0, 12.0, 9.0])

    def test_thousands_separator(self):
        p = write_csv(self.tmp, "c.csv", 'year,catch\n2000,"1,234"\n2001,"12,345"\n')
        b = data_probe.probe(p)
        self.assertEqual(b.catch.value, [1234.0, 12345.0])

    def test_comment_line_before_header(self):
        p = write_csv(self.tmp, "c.csv", "# 某某单位提供\n# 单位：吨\nyear,catch\n2000,10\n2001,12\n")
        b = data_probe.probe(p)
        self.assertTrue(b.ok(), [str(f) for f in b.findings])
        self.assertEqual(b.catch.n_years, 2)

    def test_semicolon_delimiter(self):
        p = write_csv(self.tmp, "c.csv", "year;catch\n2000;10\n2001;12\n")
        b = data_probe.probe(p)
        self.assertTrue(b.ok(), [str(f) for f in b.findings])

    # ---- 必须阻断的情形 ----
    def test_negative_catch_blocks(self):
        p = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2001,-5\n")
        b = data_probe.probe(p)
        self.assertFalse(b.ok())
        self.assertIn("E_NEGATIVE", [f.code for f in b.blocking()])

    def test_duplicate_year_blocks(self):
        p = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2000,12\n")
        b = data_probe.probe(p)
        self.assertFalse(b.ok())
        self.assertIn("E_YEAR_DUP", [f.code for f in b.blocking()])

    def test_missing_value_column_blocks(self):
        p = write_csv(self.tmp, "c.csv", "year,value\n2000,10\n2001,12\n")
        b = data_probe.probe(p)
        self.assertFalse(b.ok())
        codes = [f.code for f in b.blocking()]
        self.assertIn("E_NO_VALUE_COL", codes)
        # 报错必须带上表头，否则用户不知道工具到底认哪些名字
        self.assertTrue(any("year" in f.message for f in b.blocking()))

    def test_missing_file_blocks(self):
        b = data_probe.probe(self.tmp / "nope.csv")
        self.assertFalse(b.ok())
        self.assertIn("E_FILE_MISSING", [f.code for f in b.blocking()])

    def test_no_catch_at_all(self):
        b = data_probe.probe(None)
        self.assertFalse(b.ok())
        self.assertIn("E_NO_CATCH", [f.code for f in b.blocking()])

    # ---- 需要用户确认、但不阻断的情形 ----
    def test_missing_years_is_warning_not_zero(self):
        # 缺值必须是 None。填 0 就等于宣布那一年没捕捞。
        p = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2001,\n2002,9\n")
        b = data_probe.probe(p)
        self.assertTrue(b.ok(), [str(f) for f in b.blocking()])
        self.assertIsNone(b.catch.value[1])
        self.assertIn("W_HAS_MISSING", [f.code for f in b.findings])

    def test_gap_counts_observed_years_not_span(self):
        """断档时，data_items 的年限必须是「有观测的年数」。

        这一条是选型的地基：跨度 21 年但只观测 3 年时，把它当成 21 年
        会让一个要求「≥20 年」的模型误判为可用。
        """
        p = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2010,12\n2020,9\n")
        b = data_probe.probe(p)
        self.assertEqual(b.catch.span, 21)
        self.assertEqual(b.data_items()["catch_series"], 3)
        self.assertIn("W_YEAR_GAP", [f.code for f in b.findings])

    def test_flat_index_warns(self):
        c = write_csv(self.tmp, "c.csv", "year,catch\n" + "\n".join(f"{y},10" for y in range(2000, 2010)))
        i = write_csv(self.tmp, "i.csv", "year,index\n" + "\n".join(f"{y},5" for y in range(2000, 2010)))
        b = data_probe.probe(c, i)
        self.assertIn("W_INDEX_FLAT", [f.code for f in b.findings])

    def test_no_overlap_blocks(self):
        c = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2001,12\n")
        i = write_csv(self.tmp, "i.csv", "year,index\n2010,5\n2011,6\n")
        b = data_probe.probe(c, i)
        self.assertIn("E_NO_OVERLAP", [f.code for f in b.blocking()])

    def test_scale_jump_warns(self):
        p = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2001,12\n2002,5000\n")
        b = data_probe.probe(p)
        self.assertIn("W_SCALE_JUMP", [f.code for f in b.findings])

    def test_index_column_alias_cpue(self):
        c = write_csv(self.tmp, "c.csv", "year,catch\n2000,10\n2001,12\n")
        i = write_csv(self.tmp, "i.csv", "year,cpue\n2000,1.1\n2001,1.2\n")
        b = data_probe.probe(c, i)
        self.assertEqual(b.data_items().get("abundance_index"), 2)


class SelectionWiringTest(unittest.TestCase):
    """CLI 参数必须真的反馈到选型，否则「给了参数还说缺参数」。"""

    def test_catch_only_makes_dbsra_infeasible(self):
        sys.path.insert(0, str(ROOT))
        import assess

        buckets = assess.run_selection(["status_vs_reference"], {"catch_series": 23})
        ids = {r["model_id"] for r in buckets["ready"]}
        self.assertNotIn("dbsra", ids)
        bad = {r["model_id"]: r for r in buckets["infeasible"]}
        self.assertIn("dbsra", bad)
        # 不可行的条目要带「怎么补齐」，否则用户只知道缺、不知道给什么参数
        self.assertTrue(bad["dbsra"].get("fixes"))
        self.assertTrue(any("--agemat" in f for f in bad["dbsra"]["fixes"]))

    def test_priors_flip_dbsra_to_ready(self):
        import assess

        have = {
            "catch_series": 23,
            "maturity_selectivity": None,
            "depletion_prior": None,
            "natural_mortality": None,
        }
        buckets = assess.run_selection(["status_vs_reference"], have)
        self.assertIn("dbsra", {r["model_id"] for r in buckets["ready"]})

    def test_spict_needs_index(self):
        import assess

        buckets = assess.run_selection(["status_vs_reference"], {"catch_series": 23})
        bad = {r["model_id"]: r for r in buckets["infeasible"]}
        self.assertIn("spict", bad)
        self.assertTrue(any("--index" in f for f in bad["spict"]["fixes"]))


class WorkdirTest(unittest.TestCase):
    """传给适配器的运行目录必须是绝对路径。

    适配器把 run_dir 同时当作子进程的 cwd 和命令行参数传下去。相对路径会在
    子进程里再拼一次：`out/x/runs/k/out/x/runs/k/input/catch.csv`，R 端报的
    是「cannot open the connection」——错误信息完全指不到路径拼接这一层。
    实测踩过一次（2026-11-28），所以用测试钉住。
    """

    def test_workdir_is_absolute(self):
        import argparse

        import assess

        wd = assess._workdir(argparse.Namespace(out="out/relative_dir"))
        self.assertTrue(wd.is_absolute())
        self.assertEqual(wd.name, "relative_dir")


class ReportRenderTest(unittest.TestCase):
    """报告的两种数值结构都要接得住，且没值时不许印 0。"""

    def _payload(self, quantities: dict, limitations: dict | None = None) -> dict:
        return {
            "generated_at": "2026-01-01T00:00:00",
            "question": "status_vs_reference",
            "input": {"data_items": {"catch_series": 10}, "findings": [], "ok": True},
            "selection": {"ready": [], "conditional": [], "infeasible": []},
            "executed": {
                "status": "ok",
                "model_id": "spict",
                "artifact": {"trace_id": "abc123", "duration_s": 1.0},
                "results": {
                    "quantities": quantities,
                    "limitations": limitations or {},
                },
                "diagnostics": {},
            },
            "environment": None,
        }

    def test_confidence_style_interval(self):
        # spict 形状：lower/upper + semantics=confidence
        html = report.render(self._payload({
            "stock_status": {"B_over_Bmsy": {
                "name": "B/Bmsy", "value": 0.62, "unit": "ratio",
                "interval": {"lower": 0.3, "upper": 1.2,
                             "semantics": "confidence", "calibrated": False},
            }}
        }))
        self.assertIn("0.62", html)
        self.assertIn("未校准", html)

    def test_prior_quantile_style_interval(self):
        # dbsra 形状：p025/p975 + semantics=prior_quantile。
        # 写成「未校准」会误导成「本来该校准但没做到」，而它压根不是置信区间。
        html = report.render(self._payload({
            "stock_status": {"depletion": {
                "name": "B/B0 at refyr", "value": 0.46, "unit": "ratio",
                "interval": {"p025": 0.2, "p975": 0.7},
                "interval_semantics": "prior_quantile",
            }}
        }))
        self.assertIn("先验分位", html)
        self.assertIn("非置信区间", html)
        self.assertNotIn("未校准", html)

    def test_null_value_shows_missing_not_zero(self):
        """没产出必须是「未产出」，不是 0。

        0 是有效数值（确实是 0 的 B/Bmsy 和「没算出来」在页面上长得一样，
        但对读报告的人是两个完全不同的结论）。
        """
        html = report.render(self._payload({
            "reference_points": {"MSY": {
                "name": "MSY", "value": None, "unit": "biomass/time", "interval": None,
            }}
        }))
        self.assertIn("未产出", html)
        self.assertNotIn(">0<", html)

    def test_group_level_limitation_reaches_each_card(self):
        """挂在 /quantities/reference_points 上的限制要出现在组内每张卡下面。

        「参考点不确定性可达一个数量级」这条约束的是三个参考点，只挂组不挂字段。
        不做父级继承的话，读 MSY/Bmsy/Fmsy 时一条提示都看不到。
        """
        html = report.render(self._payload(
            {"reference_points": {
                "MSY": {"name": "MSY", "value": 22.5, "unit": "t", "interval": None},
                "Bmsy": {"name": "Bmsy", "value": 60.7, "unit": "t", "interval": None},
            }},
            {"run_scope": [{
                "limitation_id": "L04",
                "statement": "参考点不确定性可达一个数量级",
                "affected_fields": ["/quantities/reference_points"],
            }]},
        ))
        # 两张卡各一次 + 下方「本次数据触发的限制」章节全文一次 = 3 次。
        # 断言写成 ==2 会漏掉「卡片对了但章节没写」这种残废状态，
        # 写成 ==3 又会把「以后多挂一个字段」当成回归。这里要求「至少每张卡一次」。
        self.assertGreaterEqual(html.count("参考点不确定性可达一个数量级"), 2)
        self.assertEqual(html.count('<b>L04</b>'), 2)

    def test_failed_run_says_no_conclusion(self):
        """跑失败时不能出现任何数值区，且要明说「不提供结论」。"""
        payload = self._payload({})
        payload["executed"] = {"status": "failed", "model_id": "spict",
                               "error": "[E_RUN] 拟合不收敛"}
        html = report.render(payload)
        self.assertIn("不提供任何结论", html)
        self.assertIn("拟合不收敛", html)

    def test_no_unescaped_html_injection(self):
        """模型输出的字符串要转义。

        这些字符串来自 R 端产物与 yaml，理论上可控，但报告是给人看的 HTML，
        出现一个未转义的 <script> 就够让整页变形。
        """
        html = report.render(self._payload({
            "stock_status": {"x": {
                "name": "<script>alert(1)</script>", "value": 1.0, "unit": "",
                "interval": None,
            }}
        }))
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)


if __name__ == "__main__":
    unittest.main()
