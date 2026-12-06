# -*- coding: utf-8 -*-
"""编排层的新流程：计划 → 预处理 → 追问。

这里用 dry_run 跑，不调模型：要验证的是「流程与状态」，不是模型能不能算。
真跑模型的用例在 test_agent_scan / test_assess_cli 里，那部分跑一次几十秒，
混进来会让这条测试从「随时能跑」变成「跑之前先想想」。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent.orchestrator import Orchestrator

ROOT = Path(__file__).resolve().parents[1]
ICES = str(ROOT / "data" / "catch_ices.csv")


class PlanFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.o = Orchestrator()

    def test_missing_data_is_asked_for_not_called_unfit(self) -> None:
        """「还没给数据」与「数据不合格」是两件事。

        混成一句「数据没过体检：没有渔获数据文件」，用户会去翻自己的表找问题，
        而问题只是他还没把文件发过来。
        """
        t = self.o.handle("帮我评估这份数据")
        self.assertIn("还没拿到数据", t.reply)
        self.assertNotIn("没过体检", t.reply)
        self.assertTrue(t.next_actions, "空手问评估时要给出下一步能点的动作")

    def test_catalog_turn_finishes_its_plan(self) -> None:
        t = self.o.handle("支持哪些模型")
        self.assertEqual(t.ask.kind, "catalog")
        statuses = {s["id"]: s["status"] for s in t.plan}
        self.assertEqual(statuses.get("answer"), "done")
        self.assertNotIn("pending", statuses.values())

    def test_dry_run_skips_execute_with_reason(self) -> None:
        t = self.o.handle("看看状态", files={"catch": ICES},
                          params={"resilience": "Low", "dry_run": True})
        step = next(s for s in t.plan if s["id"] == "execute")
        self.assertEqual(step["status"], "skipped")
        self.assertIn("只出计划", step["note"])
        self.assertIsNone(t.outcome)
        self.assertIn("只出计划", t.reply)

    def test_plan_never_contains_numbers(self) -> None:
        """计划只写「做什么」。一旦出现结果数字，它就会被当成结论引用。"""
        t = self.o.handle("看看状态", files={"catch": ICES},
                          params={"resilience": "Low", "dry_run": True})
        for s in t.plan:
            self.assertNotIn("B/Bmsy", s.get("note") or "")
            self.assertNotIn("=", s.get("note") or "")

    def test_followup_after_dry_run_stays_detail(self) -> None:
        self.o.handle("看看状态", files={"catch": ICES},
                      params={"resilience": "Low", "dry_run": True})
        t = self.o.handle("诊断是什么")
        self.assertEqual(t.ask.kind, "detail")
        self.assertEqual((t.detail or {}).get("topic"), "diagnostics")
        self.assertIn("没有执行模型", t.reply)

    def test_followup_before_any_run_explains_instead_of_playing_dumb(self) -> None:
        """没跑过就问「诊断」，该说「还没有跑过」，而不是「没太听明白」。"""
        t = self.o.handle("诊断是什么")
        self.assertEqual(t.ask.kind, "detail")
        self.assertIn("还没有跑过", t.reply)
        step = next(s for s in t.plan if s["id"] == "recall")
        self.assertEqual(step["status"], "skipped")

    def test_followup_does_not_inherit_files_and_rerun(self) -> None:
        self.o.handle("看看状态", files={"catch": ICES},
                      params={"resilience": "Low", "dry_run": True})
        t = self.o.handle("为什么选它")
        self.assertEqual(t.ask.kind, "detail")
        self.assertIsNone(t.outcome)


class PreprocessFlowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.o = Orchestrator()
        self.tmp = Path(tempfile.mkdtemp())

    def _messy_csv(self) -> Path:
        # 竖线分隔 + 表头前有注释 + GBK 编码：data_probe 只认 , \t ; 三种分隔符，
        # 所以这张表必须经由 preprocess 整理后才能体检。
        # 「GBK 中文表头」单独也是一个例子：体检能过，但模型只认 year/catch，
        # 照样要整理——见 test_gbk_chinese_header_is_normalized_to_standard_names。
        raw = ("# 说明\n"
               "# 单位：吨\n"
               "年份|渔获量（吨）\n"
               "2015|1234\n2014|1100\n2013|980\n2012|1020\n2011|900\n"
               "2010|870\n2009|910\n2008|880\n2007|930\n2006|860\n2005|900\n")
        p = self.tmp / "渔获 2015.csv"
        p.write_bytes(raw.encode("gbk"))
        return p

    def test_gbk_chinese_header_is_normalized_to_standard_names(self) -> None:
        """GBK + 中文列名的表要整理成 year/catch，不能直接送进模型。

        这条以前断言「体检通过就不该重写一遍」。错在把体检当成模型可用性：
        体检认「年份」「渔获量」这些中文别名，模型适配器只读 `year, catch`。
        实测 cmsy 拿到这份表直接退回——「缺年份列。现有列：统计年、渔获量、
        备注」——而体检刚说过它 ok。所以整理的判据必须是「列名已是标准名」。
        """
        raw = ("# 单位：吨\n年份,渔获量（吨）\n"
               "2015,1234\n2014,1100\n2013,980\n2012,1020\n2011,900\n"
               "2010,870\n2009,910\n2008,880\n2007,930\n2006,860\n2005,900\n")
        p = self.tmp / "gbk.csv"
        p.write_bytes(raw.encode("gbk"))
        t = self.o.handle("看看状态", files={"catch": str(p)},
                          params={"resilience": "Low", "dry_run": True})
        self.assertTrue(t.data.ok, t.data.blocking)
        self.assertIsNotNone(t.preprocess)
        self.assertTrue(t.preprocess["ok"])
        out = Path(t.preprocess["items"][0]["path"]).read_text(encoding="utf-8-sig")
        self.assertTrue(out.startswith("year,catch"), out[:40])

    def test_clean_intent_only_normalizes(self) -> None:
        t = self.o.handle("帮我整理一下这份表", files={"catch": str(self._messy_csv())})
        self.assertEqual(t.ask.kind, "clean")
        self.assertTrue(t.preprocess["ok"])
        self.assertIsNone(t.outcome)                  # 只整理，不评估
        self.assertIn("原文件", t.reply)

    def test_assess_preprocesses_before_probe(self) -> None:
        t = self.o.handle("用这份数据看看状态", files={"catch": str(self._messy_csv())},
                          params={"resilience": "Low", "dry_run": True})
        self.assertEqual(t.ask.kind, "assess")
        self.assertIsNotNone(t.preprocess)
        self.assertTrue(t.data.ok, t.data.blocking)
        step = next(s for s in t.plan if s["id"] == "preprocess")
        self.assertEqual(step["status"], "done")

    def test_clean_csv_is_not_rewritten(self) -> None:
        """已经是标准格式的文件不该被再写一份副本——多一份产物就多一次选错的机会。"""
        t = self.o.handle("看看状态", files={"catch": ICES},
                          params={"resilience": "Low", "dry_run": True})
        self.assertIsNone(t.preprocess)
        self.assertEqual([s["id"] for s in t.plan].count("preprocess"), 0)


if __name__ == "__main__":
    unittest.main()
