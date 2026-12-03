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

        def fake_json(msgs, timeout=25.0):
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
