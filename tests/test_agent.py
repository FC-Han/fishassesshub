# -*- coding: utf-8 -*-
"""多智能体层的测试。

测什么、不测什么：
  这里只测**判断**，不测**跑模型**。跑模型要几十秒到几分钟，放进单元测试
  会让整套变慢十倍，而且测的东西（模型能不能收敛）不是这一层负责的。
  跑模型的验证在 tools/check_schedulable.py，它是单独的一次性核查。

  重点守三类不变式：
    1. 能力口径一致——「目录说有 N 个能吃 CSV」必须等于「真能调起的集合」；
    2. 不该给数的时候不给——诊断不过、只跑示例、数据不合格，都不能摆关键量；
    3. 口语能被正确理解——尤其「恢复力」不能被当成「恢复趋势」。
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import tools  # noqa: E402
from agent import chat  # noqa: E402
from agent.contracts import Choice, DataReport, Outcome, Turn  # noqa: E402
from agent.orchestrator import Intake, Reporter, Selector, get as get_orchestrator  # noqa: E402
from agent.report_writer import write_html  # noqa: E402

EXAMPLES = ROOT / "web" / "examples"


class TestIntake(unittest.TestCase):
    def setUp(self) -> None:
        self.intake = Intake()

    def test_catalog_keywords(self):
        for text in ("支持哪些模型", "有哪些模型", "能做些什么"):
            self.assertEqual(self.intake.interpret(text).kind, "catalog", text)

    def test_assess_with_file(self):
        ask = self.intake.interpret("看看这个", {"catch": "c.csv"})
        self.assertEqual(ask.kind, "assess")
        self.assertEqual(ask.catch_path, "c.csv")

    def test_assess_without_file_is_flagged(self):
        ask = self.intake.interpret("帮我评估一下")
        self.assertEqual(ask.kind, "assess")
        self.assertIsNone(ask.catch_path)
        self.assertTrue(ask.missing, "没给数据时必须把缺失项说出来")

    def test_model_name_detected(self):
        self.assertEqual(self.intake.interpret("vast 是干什么的").model_id, "vast")
        self.assertEqual(self.intake.interpret("spict 怎么用").model_id, "spict")

    def test_resilience_not_confused_with_trend(self):
        """「恢复力低」里的「恢复」曾被趋势正则吃掉，导致问句被改成 trend。"""
        ask = self.intake.interpret("这种鱼长得慢，恢复力低", {"catch": "c.csv"})
        self.assertEqual(ask.question, "status_vs_reference")
        self.assertEqual(ask.params.get("resilience"), "Low")

    def test_resilience_levels(self):
        cases = {"这鱼长得快": "High", "恢复力中等": "Medium", "长得慢": "Low", "几十年才成熟": "Very low"}
        for text, expect in cases.items():
            got = self.intake.interpret(text, {"catch": "c.csv"}).params.get("resilience")
            self.assertEqual(got, expect, text)

    def test_agemat_extracted(self):
        ask = self.intake.interpret("成熟年龄 4 岁", {"catch": "c.csv"})
        self.assertEqual(ask.params.get("agemat"), 4)

    def test_no_param_invented(self):
        """没提到就先验，必须一个都不填——默认值会一路传进结论。"""
        ask = self.intake.interpret("看看资源状态", {"catch": "c.csv"})
        self.assertEqual(ask.params, {})


class TestCapabilityConsistency(unittest.TestCase):
    def test_csv_capable_subset_of_schedulable(self):
        """能吃 CSV 的必须在可调度集合里，否则「目录说有」与「实际能跑」会打架。"""
        rows = {r["model_id"]: r for r in tools.catalog()}
        for mid in tools.csv_capable():
            self.assertIn(mid, rows, mid)
            self.assertTrue(rows[mid]["runs"], f"{mid} 标成能吃 CSV 却没跑通")
            self.assertTrue(rows[mid]["schedulable"], f"{mid} 标成能吃 CSV 却调度不了")

    def test_no_overlap_between_data_groups(self):
        a, b = tools.csv_capable(), tools.other_data_capable()
        self.assertFalse(a & b, f"两个口径重叠: {a & b}")

    def test_repro_only_models_do_not_claim_user_data(self):
        for r in tools.catalog():
            if r["repro_only"]:
                self.assertFalse(r["data_input"], f"{r['model_id']} 只跑示例却声明了数据入口")

    def test_toolbox_is_reachable_not_vanished(self):
        """工具箱里的东西必须仍可寻址。

        这一条是被一次真实困惑逼出来的：把 mizer 按 role=framework 移出模型清单后，
        前端下拉里就没有它了，用户看到的是「昨天还在、今天跑不了」。
        分档是为了不说大话，不是为了让人找不到。
        """
        rows = tools.catalog()
        tool_ids = {r["model_id"] for r in rows if not r["conclusion"]}
        self.assertTrue(tool_ids, "工具箱不该是空的")
        box = {t["model_id"]: t for t in tools.toolbox_rows(rows)}
        self.assertEqual(set(box), tool_ids)
        for mid, t in box.items():
            self.assertTrue(t["why"], f"{mid} 没写「它是干什么的」")
        self.assertIn("mizer", box, "mizer 必须能在工具箱里找到")
        self.assertTrue(box["mizer"]["can_run"], "mizer 跑得通，就不该显示成不可用")

    def test_toolbox_not_in_model_rows(self):
        """工具箱不能混进模型清单：混进去「32 个模型」又会被读成「32 个都能吃数据」。"""
        payload = chat._models_payload()
        ids = {r["model_id"] for r in payload["rows"]}
        self.assertNotIn("mizer", ids)
        self.assertIn("mizer", {t["model_id"] for t in payload["toolbox_rows"]})


class TestSelection(unittest.TestCase):
    def test_catch_only_offers_fillable_prior(self):
        """只有渔获时，cmsy 缺的只是一个恢复力档——必须报成「可补」而不是「做不了」。"""
        c = tools.select({"catch_series": 30})
        self.assertFalse(c.ok)
        ids = [f["model_id"] for f in c.fillable]
        self.assertIn("cmsy", ids, f"可补候选里应有 cmsy，实际 {ids}")

    def test_fillable_sorted_by_least_input(self):
        """需要输入少的排前面：问三个数比问一个数更容易让人放弃。"""
        c = tools.select({"catch_series": 30})
        if len(c.fillable) > 1:
            n0, n1 = len(c.fillable[0]["needs"]), len(c.fillable[1]["needs"])
            self.assertLessEqual(n0, n1)

    def test_missing_index_is_not_fillable(self):
        """缺十年指数补不了——那不是「一句话」的事，不能混进 fillable。"""
        c = tools.select({"catch_series": 30})
        for f in c.fillable:
            for n in f["needs"]:
                self.assertIn(n["item"], tools.FILLABLE, f"{n['item']} 不该被判成可补")

    def test_model_that_only_runs_examples_is_refused(self):
        sel = Selector()
        data = DataReport(ok=True, items={"catch_series": 30}, summary="渔获 30 年")
        from agent.contracts import Ask
        c = sel.choose(data, Ask(kind="assess", question="status_vs_reference", model_id="vast"))
        self.assertFalse(c.ok)
        self.assertIn("自带示例", c.why)


class TestOutcomeSemantics(unittest.TestCase):
    def test_ok_and_usable_are_independent(self):
        """跑通但诊断不过 —— 这两个布尔值必须能分开表达。"""
        o = Outcome(ok=True, usable=False, model_id="aspic", failed_checks=[
            {"check": "converged", "criterion": "error code = 0", "value": 31}])
        self.assertTrue(o.ok)
        self.assertFalse(o.usable)

    def test_reporter_hides_numbers_when_diagnostics_fail(self):
        turn = Turn(user_text="看看状态")
        turn.ask = Intake().interpret("看看状态", {"catch": "c.csv"})
        turn.choice = Choice(ok=True, model_id="aspic")
        turn.outcome = Outcome(ok=True, usable=False, model_id="aspic", seconds=1.6,
                               headline=[{"label": "B_over_Bmsy", "value": 1.999}],
                               failed_checks=[{"check": "converged", "value": 31}])
        reply = Reporter().compose(turn)
        self.assertIn("不能用", reply)
        self.assertNotIn("1.999", reply, "诊断不过时不能把点估计摆出来")

    def test_reporter_shows_numbers_when_usable(self):
        turn = Turn(user_text="看看状态")
        turn.ask = Intake().interpret("看看状态", {"catch": "c.csv"})
        turn.choice = Choice(ok=True, model_id="cmsy")
        turn.outcome = Outcome(ok=True, usable=True, model_id="cmsy", seconds=15.8,
                               headline=[{"label": "B_over_Bmsy", "name": "B/Bmsy", "value": 0.7944}])
        reply = Reporter().compose(turn)
        self.assertIn("0.7944", reply)


class TestScriptAdapterRefusesUserData(unittest.TestCase):
    def test_repro_only_rejects_catch(self):
        from adapters.script_adapter import ScriptAdapter
        from core.assessment_adapter import InputValidationError

        a = ScriptAdapter(ROOT / "out" / "agent_test", "vast")
        issues = a.validate_input({"catch": "x.csv"})
        self.assertTrue(issues)
        self.assertEqual(issues[0].severity, "block")
        with self.assertRaises(InputValidationError):
            a.run({"catch": "x.csv"}, {}, timeout_s=1)


class TestReport(unittest.TestCase):
    def test_html_written_and_warns(self):
        turn = Turn(user_text="测一下")
        turn.ask = Intake().interpret("测一下", {"catch": "c.csv"})
        turn.choice = Choice(ok=True, model_id="aspic")
        turn.outcome = Outcome(ok=True, usable=False, model_id="aspic", seconds=2.0,
                               failed_checks=[{"check": "converged", "criterion": "code=0", "value": 31}],
                               headline=[{"label": "x", "value": 123}])
        turn.reply = Reporter().compose(turn)
        p = write_html(turn, ROOT / "out" / "agent_test" / "t.html")
        html = p.read_text(encoding="utf-8")
        self.assertIn("诊断未通过", html)
        self.assertNotIn(">123<", html, "诊断不过时页面不能出现那个数")

    def test_orchestrator_catalog_path(self):
        turn = get_orchestrator().handle("支持哪些模型", write_report=False)
        self.assertEqual(turn.ask.kind, "catalog")
        # 口径：台账总数 ≠ 模型数。框架/MSE/数据源不产出资源结论，已从模型清单
        # 移出；把它们算进「N 个模型」会让人读成「N 个都能吃我的数据」。
        self.assertIn("个是模型", turn.reply)
        self.assertIn("现在能吃你的数据", turn.reply)
        self.assertIn("不属于「跑你的数据」的工具", turn.reply)
        # 「还没接你的数据」这一档 2026-12-02 清空了（rceattle / sporc 都接上了）。
        # 断言不能写死某句文案，否则每接一个模型就要改一次测试——改成守真正的事实：
        # 模型清单里不再有「接不上用户数据」的条目。将来若再出现，这条会先红。
        missing = [r["model_id"] for r in tools.catalog()
                   if r["conclusion"] and not r["takes_user_data"]]
        self.assertEqual(missing, [], f"这些模型又没接上用户数据：{missing}")


@unittest.skipUnless((EXAMPLES / "ices_anglerfish_catch.csv").exists(), "缺示例数据")
class TestWithRealData(unittest.TestCase):
    def test_probe_real_csv(self):
        d = tools.probe(str(EXAMPLES / "ices_anglerfish_catch.csv"))
        self.assertTrue(d.ok)
        self.assertIn("catch_series", d.items)
        self.assertGreaterEqual(d.items["catch_series"], 20)

    def test_probe_rejects_missing_file(self):
        d = tools.probe(str(EXAMPLES / "不存在.csv"))
        self.assertFalse(d.ok)
        self.assertTrue(d.blocking)


if __name__ == "__main__":
    unittest.main()
