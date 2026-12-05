# -*- coding: utf-8 -*-
"""多智能体运行时：知识库、数字守卫、调度边界的单元测试。

真实 LLM 的端到端测试放在 `LiveAgentTest`，默认跳过；要跑就设
`AGENT_E2E=1`（会调用 DeepSeek 并真跑一次模型，约 1-2 分钟）。
"""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.agents import kb  # noqa: E402
from agent.agents.base import State, available  # noqa: E402
from agent.agents.runtime import AgentRuntime, _numbers_not_in  # noqa: E402

CATCH = ROOT / "tests" / "artifacts" / "rceattle_catch_pollock.csv"
LIVE = os.environ.get("AGENT_E2E") == "1"


class KnowledgeBaseTest(unittest.TestCase):
    def test_catch_query_returns_catch_models_first(self):
        got = kb.search("我有逐年渔获，想做资源状态评估", shape=["catch_series"], top=8)
        ids = [c["model_id"] for c in got]
        self.assertIn("cmsy", ids)
        # 只吃年龄结构、不吃渔获的模型不该排进前几名
        self.assertNotIn("ss3", ids[:3])

    def test_cards_separate_entry_from_validation(self):
        """有入口 ≠ 统计验证到 L2。混成一个布尔值会让选型误判。"""
        c = kb.cards()["cmsypp"]
        self.assertTrue(c["runnable"])
        brief = kb.brief("cmsypp")
        self.assertIn("有入口：是", brief)
        self.assertIn("统计验证", brief)

    def test_brief_carries_blocking_rules(self):
        brief = kb.brief("spict")
        self.assertIn("阻断规则", brief)
        self.assertIn("R04", brief)       # 无指数不可识别，应改用纯渔获方法


class NumberGuardTest(unittest.TestCase):
    def test_rounded_values_pass(self):
        allowed = {"1.24990827", "0.62495413"}
        self.assertEqual(_numbers_not_in("B/Bmsy 约 1.25，B/K 约 0.62", allowed), [])

    def test_invented_number_is_flagged(self):
        self.assertEqual(_numbers_not_in("生物量大约是 48000 吨", {"1.25"}), ["48000"])

    def test_year_is_not_a_guess(self):
        self.assertEqual(_numbers_not_in("数据到 2017 年", set()), [])

    def test_whitelist_covers_outcome_headline(self):
        st = State(user_text="跑一下")
        st.outcome = {"headline": [{"name": "B/Bmsy", "value": 1.24990827}]}
        self.assertIn("1.24990827", st.numeric_whitelist())


class RuntimeBoundaryTest(unittest.TestCase):
    def test_no_credentials_is_an_explicit_failure(self):
        """没有凭据时不许假装智能，也不许静默退回流水线。"""
        from unittest.mock import patch
        with patch("agent.agents.runtime.available", return_value=False):
            st = AgentRuntime().run("看看状态")
        self.assertTrue(st.done)
        self.assertIn("凭据", st.failure)

    def test_forced_model_is_not_overwritten(self):
        """点名就是点名：规划/选型都不许把它换成别的。"""
        from unittest.mock import patch

        def fake_json(msgs, timeout=25.0, max_tokens=1800):
            system = msgs[0]["content"]
            if "规划智能体" in system:
                return {"next": "done", "reason": "只验证指定模型不被覆盖"}
            if "汇报智能体" in system:
                return {"reply": "按你指定的 cmsy 来。"}
            return {"reason": ""}

        with patch("agent.llm.json_chat", fake_json):
            st = AgentRuntime().run("跑一下 cmsy", params={"model_id": "cmsy"})
        self.assertEqual((st.selection or {}).get("model_id"), "cmsy")
        self.assertTrue((st.selection or {}).get("forced"))

    def test_main_path_is_agents_not_legacy(self):
        """入口默认必须是智能体；--rules 才是旧流水线。"""
        from agent.chat import ChatSession
        self.assertFalse(hasattr(ChatSession(), "_legacy")
                         and ChatSession()._legacy is not None)


class ReportTest(unittest.TestCase):
    """报告：模型只定口径，数字由程序填。"""

    def _state(self) -> State:
        st = State(user_text="把这次的结果整理成一份完整报告")
        st.data = {"shape": "catch_series", "quality": "ok"}
        st.selection = {"model_id": "cmsy", "why": "纯渔获首选",
                        "alternatives": [{"model_id": "dbsra",
                                          "reason": "需要额外先验"}]}
        st.param_plan = {"use": {"resilience": "Low"}, "infer": {},
                         "reject": [{"arg": "m", "value": 0.5,
                                     "why": "cmsy 不收 M 点值"}], "ask": []}
        st.outcome = {"ok": True, "usable": True, "model_id": "cmsy",
                      "seconds": 12.3, "headline": [
                          {"name": "B/Bmsy", "value": 1.24990827,
                           "lo": 0.8235, "hi": 1.5752}],
                      "raw": {}, "failed_checks": []}
        st.critique = {"verdict": "usable_with_caveats",
                       "summary": "结果在参考点附近，区间较宽。",
                       "caveats": ["区间是先验分位区间"]}
        st.answer = "跑了，结果能用但有保留。"
        st.note("执行", "run", "cmsy ok=True")
        return st

    def test_report_html_carries_facts_and_collab(self):
        import tempfile
        from agent.report_writer import _write_html
        from agent.agents.runtime import _as_turn, _plain_meta

        st = self._state()
        meta = _plain_meta(st)
        with tempfile.TemporaryDirectory() as d:
            p = _write_html(_as_turn(st), Path(d) / "r.html",
                            collab=st.history, meta=meta,
                            param_plan=st.param_plan)
            h = p.read_text(encoding="utf-8")
        self.assertIn("结论概览", h)
        self.assertIn("参数来源", h)          # 参数从哪来必须写进报告
        self.assertIn("智能体协作", h)
        self.assertIn("cmsy", h)
        # 不可用的参数要留痕，不能悄悄消失
        self.assertIn("未采用", h)

    def test_meta_drops_invented_numbers(self):
        from agent.agents.runtime import _clean_meta

        st = self._state()
        meta = {"title": "报告", "summary": "B/Bmsy 约 1.25",
                "emphasis": ["区间跨参考点", "总生物量 99999 吨"]}
        got = _clean_meta(st, meta)
        self.assertEqual(got["emphasis"], ["区间跨参考点"])

    def test_not_usable_meta_must_say_so(self):
        """口径错了比数字错更隐蔽：审核说不能用，摘要就不能写成「已完成分析」。

        措辞统一在「这些数不能用」：网页详情块、报告正文、答复正文用的是同一句。
        此前三处各写各的（「不能引用」「不可用」「不能用」），同一屏上像是三件事。
        """
        from agent.agents.runtime import _clean_meta

        st = self._state()
        st.critique = {"verdict": "not_usable", "summary": "诊断三项未过"}
        got = _clean_meta(st, {"title": "报告", "summary": "分析已完成",
                               "emphasis": []})
        self.assertTrue(any("不能用" in x for x in got["emphasis"]))

    def test_payload_exposes_report_link(self):
        from agent.chat import _payload_state

        st = self._state()
        st.report_path = str(ROOT / "agent" / "reports" / "x.html")
        st.report = {"title": "CMSY 评估报告"}
        d = _payload_state(st)
        self.assertEqual(d["report_url"], "/reports/x.html")
        self.assertEqual(d["report_title"], "CMSY 评估报告")

    def test_render_report_actually_writes_file(self):
        """真落盘这条路不能被桩掉：目录、文件名、正文都得对。"""
        from agent.agents.runtime import _render_report

        p = _render_report(self._state())
        try:
            self.assertIsNotNone(p)
            self.assertTrue(p.exists())
            self.assertEqual(p.parent.name, "reports")
            self.assertTrue(p.name.endswith("-cmsy.html"))
            h = p.read_text(encoding="utf-8")
            self.assertIn("结论概览", h)
            self.assertIn("B/Bmsy", h)
        finally:
            if p is not None and p.exists():
                p.unlink()

    def test_report_then_done_does_not_recompose(self):
        """报告里已经有答复了，规划再派汇报只会把同一件事说第二遍。"""
        import tempfile
        from unittest.mock import patch

        calls = {"plan": 0, "compose": 0}

        def fake_json(msgs, timeout=25.0, max_tokens=1800):
            system = msgs[0]["content"]
            if "规划智能体" in system:
                calls["plan"] += 1
                return ({"next": "report", "reason": "用户要报告"}
                        if calls["plan"] == 1 else {"next": "done", "reason": "已收尾"})
            if "报告智能体" in system:
                return {"title": "测试报告", "summary": "结论可用。",
                        "emphasis": [], "audience": ""}
            if "汇报智能体" in system:
                calls["compose"] += 1
                return {"reply": "结果能用，完整报表已生成。"}
            return {"reason": ""}

        with tempfile.TemporaryDirectory() as d, \
                patch("agent.llm.json_chat", fake_json), \
                patch("agent.agents.runtime._render_report",
                      lambda st, meta=None: Path(d) / "r.html"):
            st = AgentRuntime().run("把结果整理成一份完整报告")
        self.assertEqual(calls["compose"], 1)
        self.assertTrue(st.report_path)
        self.assertEqual((st.report or {}).get("title"), "测试报告")


class RecallTest(unittest.TestCase):
    """追问要接上上一轮事实，但不能把目录问题答成对上个数据集的评价。"""
    def _prior(self) -> State:
        p = State(user_text="看看状态")
        p.outcome = {"ok": True, "usable": True, "model_id": "cmsy"}
        p.selection = {"model_id": "cmsy", "why": "纯渔获"}
        p.data = {"shape": "catch_series"}
        p.critique = {"verdict": "usable"}
        p.param_plan = {"use": {"resilience": "Low"}}
        return p

    def test_followup_reuses_previous_result(self):
        from agent.agents.runtime import _recall

        st = State(user_text="为什么这个数这么低")
        _recall(st, self._prior())
        self.assertEqual((st.outcome or {}).get("model_id"), "cmsy")
        self.assertTrue(any(h["action"] == "recall" for h in st.history))

    def test_catalog_question_does_not_reuse(self):
        from agent.agents.runtime import _recall

        st = State(user_text="支持哪些模型")
        _recall(st, self._prior())
        self.assertIsNone(st.outcome)

    def test_forced_other_model_does_not_reuse(self):
        from agent.agents.runtime import _recall

        st = State(user_text="把结果出份报告")
        st.selection = {"model_id": "spict", "forced": True}
        _recall(st, self._prior())
        self.assertIsNone(st.outcome)


class TalkBackTest(unittest.TestCase):
    """追问与缺口：一句话回答、缺先验、长回答被截断，这三处都会让链路空转。"""

    def test_truncated_reply_retries_with_bigger_budget(self):
        from unittest.mock import patch

        from agent import llm

        budgets: list[int] = []

        def fake_chat(msgs, *, temperature=0.0, timeout=25.0, max_tokens=900):
            budgets.append(max_tokens)
            if max_tokens < 1800:
                return '{"model_id":"cmsy","why":"话说到一半'   # 花括号不平衡
            return '{"model_id":"cmsy","why":"完整"}'

        with patch("agent.llm.chat", fake_chat):
            got = llm.json_chat([{"role": "user", "content": "选个模型"}], max_tokens=900)
        self.assertEqual((got or {}).get("model_id"), "cmsy")
        # 先按 900 要，发现截断后按 1800 再要一次
        self.assertEqual(budgets, [900, 1800])

    def test_cmsy_missing_prior_is_reported_before_run(self):
        """param_ui 说不缺、选型器说缺——不一致时该在提问阶段拦住，而不是跑失败再换模型。"""
        from agent.agents.roles import ParamAdvisor

        st = State(user_text="看看状态")
        st.data = {"shape": ["catch_series"], "quality": "ok"}
        st.selection = {"model_id": "cmsy", "why": "纯渔获"}
        obs = ParamAdvisor().observe(st)
        self.assertTrue(any(g.get("param") == "resilience"
                            for g in obs.get("prior_gaps") or []))

    def test_short_answer_maps_to_resilience(self):
        from agent.agents.runtime import _answered_prior

        ask = "cmsy 还差一项只有你能定的先验：恢复力档位：高 / 中 / 低 / 很低"
        self.assertEqual(_answered_prior(ask, "低"), {"resilience": "Low"})
        self.assertEqual(_answered_prior(ask, "很低"), {"resilience": "Very low"})
        self.assertEqual(_answered_prior(ask, "中等"), {"resilience": "Medium"})
        # 问的不是恢复力，就不要硬套
        self.assertEqual(_answered_prior("这个模型需要体长数据", "低"), {})

    def test_param_key_with_cli_prefix_is_accepted(self):
        """模型照抄 CLI 旗标（--linf）也要认。

        只差两个连字符，参数会被整条丢掉，然后执行报「缺 4 项必填」，
        用户看到的却是「我已经说了，它说没收到」——实测在 lbspr 上撞过。
        """
        from unittest.mock import patch

        from agent.agents.runtime import AgentRuntime

        rt = AgentRuntime()
        st = State(user_text="Linf 100，M/K 1.5")
        st.selection = {"model_id": "lbspr", "why": "体长数据"}
        st.data = {"shape": "length_composition", "quality": "ok",
                   "columns": ["year", "length_mm", "count"]}
        with patch.object(rt.param_agent, "think",
                          return_value={"use": {"--linf": 100, "--mk": 1.5},
                                        "ask": [], "reason": "用户给的"}):
            rt._params(st, "")
        self.assertEqual(st.params.get("linf"), 100)
        self.assertEqual(st.params.get("mk"), 1.5)

    def test_columns_from_shape_reach_param_agent(self):
        """形态判定里的列名要进 state.data，否则参数智能体只会说「列清单为空」。"""
        from unittest.mock import patch

        from agent.agents.runtime import AgentRuntime

        rt = AgentRuntime()
        st = State(user_text="这份体长表能评估吗",
                   files={"catch": "tests/artifacts/lbb_official_length.csv"})
        with patch.object(rt.data_agent, "think",
                          return_value={"shape": "length_composition", "quality": "ok",
                                        "reason": "有 length_mm + count"}):
            rt._data(st, "")
        self.assertIn("length_mm", st.data.get("columns") or [])
        self.assertIn("count", st.data.get("columns") or [])


@unittest.skipUnless(LIVE, "设 AGENT_E2E=1 才跑真实 LLM 与模型")
class LiveAgentTest(unittest.TestCase):
    def test_full_chain_cmsy(self):
        st = AgentRuntime().run("看看这片渔业的状态",
                                files={"catch": str(CATCH)},
                                params={"resilience": "Low"})
        roles = [h["agent"] for h in st.history]
        for want in ("规划", "数据", "选型", "参数", "执行", "审核", "汇报"):
            self.assertIn(want, roles, f"缺少角色 {want}：{roles}")
        self.assertTrue(st.answer)
        self.assertNotIn("没太听明白", st.answer)
        self.assertTrue((st.outcome or {}).get("ok"))
        # 结论必须带保留：cmsy 的区间是先验分位区间，不是观测置信区间
        self.assertTrue((st.critique or {}).get("caveats")
                        or "区间" in st.answer)


if __name__ == "__main__":
    unittest.main()
