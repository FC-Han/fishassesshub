# -*- coding: utf-8 -*-
"""傻瓜式交互的三条链路：口述参数、结果追问、脏表预处理。

这里只测「系统听懂了没有、说的理由对不对」，不测模型拟合质量。
跑模型的真跑测试在 test_e2e_model_runs.py，两套互不重复。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import detail, param_gate, preprocess, tools  # noqa: E402
from agent.contracts import Ask, Choice, Outcome, Turn  # noqa: E402
from agent.orchestrator import Intake, Orchestrator  # noqa: E402

CATCH = ROOT / "tests" / "artifacts" / "rceattle_catch_pollock.csv"


class SpokenParamsTest(unittest.TestCase):
    def test_common_verbs_are_recognized(self):
        intake = Intake()
        cases = {
            "把 M 设成 0.5": {"m": 0.5},
            "M 调到 0.25": {"m": 0.25},
            "Linf 定为 86.9": {"linf": 86.9},
            "生长系数 K 设为 0.16": {"k": 0.16},
            "t0 改成 -1": {"t0": -1.0},
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                for k, v in want.items():
                    self.assertAlmostEqual(intake._extract_params(text).get(k), v)

    def test_numbers_not_next_to_a_param_name_are_ignored(self):
        intake = Intake()
        self.assertEqual(intake._extract_params("我有 30 年的数据"), {})
        self.assertEqual(intake._extract_params("M/K=1.5"), {"mk": 1.5})
        self.assertEqual(intake._extract_params("m50 是 0.3"), {})

    def test_spoken_param_alone_is_a_task_not_unclear(self):
        # 「用 M 为 0.5」「M=0.5」和「把 M 设成 0.5」是同一句话的三种说法。
        # 以前只认「设成」，前两种落到 unclear，回一句「没太听明白」。
        for text in ("把 M 设成 0.5", "用 M 为 0.5", "M=0.5", "M 0.5"):
            with self.subTest(text=text):
                ask = Intake().interpret(text)
                self.assertEqual(ask.kind, "param_set")
                self.assertAlmostEqual(ask.params.get("m"), 0.5)

    def test_param_set_is_remembered_without_a_result(self):
        o = Orchestrator()
        t = o.handle("把 M 设成 0.5")             # 只有参数，没数据也没上一轮
        self.assertEqual(t.ask.kind, "param_set")
        self.assertIsNone(o._last_turn)           # 没跑过就不该凭空造一个结果
        self.assertAlmostEqual(o._last_params.get("m"), 0.5)
        self.assertIn("记下了", t.reply)
        self.assertNotIn("没太听明白", t.reply)
        self.assertNotIn("参数判定", t.reply)

    def test_rerun_reply_confirms_in_plain_language(self):
        """说人话：先确认「按你说的重跑了」，别摆「参数判定」审核表。"""
        from agent.orchestrator import Reporter
        out = Outcome(ok=True, usable=True, model_id="cmsypp", seconds=1.2)
        turn = Turn(user_text="用M为0.5",
                    ask=Ask(kind="assess", model_id="cmsypp", catch_path="dummy.csv"),
                    choice=Choice(model_id="cmsypp", ok=True),
                    outcome=out, spoken_params={"m": 0.5})
        reply = Reporter().compose(turn)
        self.assertIn("已经按你说的 M=0.5 重跑了", reply)
        self.assertNotIn("参数判定", reply)
        self.assertNotIn("已按你说的 m=0.5 跑", reply)

    def test_param_followup_reruns_on_last_data(self):
        o = Orchestrator()
        o.handle("看看状态", files={"catch": str(CATCH)},
                 params={"resilience": "Low", "dry_run": True})
        t = o.handle("把 M 设成 0.5", params={"dry_run": True})
        # 上一轮的文件被沿用，这一轮仍是评估而不是「没太听明白」
        self.assertIn(t.ask.kind, ("assess", "run_one"))
        self.assertIsNotNone(t.data)
        self.assertTrue(t.data.ok, t.data.blocking)


class ParamGateTest(unittest.TestCase):
    def test_rejected_param_gets_a_reason_and_way_out(self):
        ds = param_gate.judge("cmsy", {"m": 0.5}, dropped={"m": 0.5})
        self.assertEqual(len(ds), 1)
        self.assertEqual(ds[0]["status"], "rejected")
        self.assertIn("m_prior", ds[0]["why"] + ds[0]["suggestion"])
        note = param_gate.reply_lines(ds)
        self.assertIn("没用上", note)
        self.assertNotIn("参数判定", note)   # 不摆机器标签，直接说为什么

    def test_no_nonsense_self_suggestion(self):
        ds = param_gate.judge("mlz", {"m": 0.5}, dropped={"m": 0.5})
        for d in ds:
            self.assertNotIn("不收「m」，它收的是「自然死亡 M（不给就只能报 Z，报不出 F）（m）」",
                             d["why"])

    def test_bad_choice_is_removed_before_running(self):
        ex = tools.load_exec().get("cmsy") or {}
        bad = param_gate.invalid_values({"resilience": "Wrong"}, ex)
        self.assertEqual(bad, {"resilience": "Wrong"})
        self.assertEqual(param_gate.invalid_values({"resilience": "Low"}, ex), {})


class FollowUpTest(unittest.TestCase):
    def _turn(self, *, usable=True, model="spict", raw=None, critique=None) -> Turn:
        out = Outcome(ok=True, usable=usable, model_id=model, seconds=1.2,
                      headline=[{"name": "B/Bmsy", "value": 0.66}],
                      raw=raw or {})
        return Turn(user_text="为什么这个数这么低", ask=Ask(kind="assess"),
                    outcome=out, critique=critique)

    def test_why_value_classified_before_why(self):
        self.assertEqual(detail.classify("为什么 B/Bmsy 这么低"), "why_value")
        self.assertEqual(detail.classify("为什么选这个模型"), "why")
        self.assertEqual(detail.classify("这个数靠谱吗"), "limits")

    def test_why_value_refuses_to_explain_unusable_number(self):
        d = detail.answer("why_value", self._turn(usable=False))
        self.assertIn("不能引用", d["text"])

    def test_why_value_uses_result_note_when_available(self):
        raw = {"quantities": {"stock_status": {
            "B_over_Bmsy": {"value": 0.66, "interval": [0.3, 0.9]}}}}
        d = detail.answer("why_value", self._turn(raw=raw))
        self.assertIn("B/Bmsy", d["text"])
        self.assertIn("读法", d["text"])

    def test_limits_reports_critic_findings(self):
        crit = {"verdict": "usable_with_caveats", "summary": "有保留",
                "findings": [{"rule": "RS04", "severity": "warn",
                              "title": "没有区间", "detail": "点估计不能当唯一答案",
                              "action": "看完整报表"}]}
        d = detail.answer("limits", self._turn(critique=crit))
        self.assertIn("没有区间", d["text"])
        self.assertIn("点估计", d["text"])


class MessyXlsxTest(unittest.TestCase):
    def test_merged_header_cells_are_filled(self):
        """A1:C1 合并的表头在 xlsx 里只存 A1，缺列会让角色识别认不出年份。"""
        ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        sheet = (
            f'<?xml version="1.0"?><worksheet xmlns="{ns}">'
            '<sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>年份</t></is></c></row>'
            '<row r="2"><c r="A2"><v>2020</v></c><c r="B2"><v>100</v></c></row>'
            '</sheetData>'
            '<mergeCells count="1"><mergeCell ref="A1:C1"/></mergeCells>'
            '</worksheet>'
        )
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "merged.xlsx"
            with zipfile.ZipFile(p, "w") as z:
                z.writestr("xl/worksheets/sheet1.xml", sheet)
            rows = preprocess._read_xlsx(p)
        self.assertEqual(rows[0][:3], ["年份", "年份", "年份"])


if __name__ == "__main__":
    unittest.main()
