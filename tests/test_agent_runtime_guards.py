# -*- coding: utf-8 -*-
"""运行时守卫：诊断不过怎么办、同一份结果审几次、兜底答复说不说数。

这些不是「提示词该写得更清楚」的问题，而是**必须由代码保证**的行为：
规划器每次都会按「形态最贴」重选同一个模型，靠提示词拦不住；汇报智能体
调用失败时，兜底答复要不要给数，也不该取决于它这次有没有成功。
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent.agents.base import State
from agent.agents.runtime import (
    AgentRuntime, _headline_sentence, _recall, _resume_kind, _settle_shape,
    _with_swap_note,
)


def _ran(model: str, *, usable: bool, ok: bool = True, failed: list | None = None) -> dict:
    return {"ok": ok, "usable": usable, "model_id": model, "trace_id": f"t-{model}",
            "failed_checks": failed or [{"check": "convergence"}, {"check": "sd_finite"}]}


def _sel(model: str, alts: list[str]) -> dict:
    return {"model_id": model, "why": "", "evidence": [],
            "alternatives": [{"model_id": a, "why": ""} for a in alts],
            "candidates": [model] + alts}


class RetryGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rt = AgentRuntime()

    def test_usable_result_is_not_retried(self) -> None:
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=True))
        self.assertFalse(self.rt._maybe_retry(st))
        self.assertEqual(st.alt_tries, 0)

    def test_crashed_run_is_not_retried(self) -> None:
        """跑崩了换模型没用——那是缺参数或入口问题，不是模型选错。"""
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False, ok=False))
        self.assertFalse(self.rt._maybe_retry(st))

    def test_failed_diagnostics_switches_model_once(self) -> None:
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False))
        self.assertTrue(self.rt._maybe_retry(st))
        # 换模型时旧结论必须清空，否则下一轮参数/审核会读到上一份结果
        self.assertIsNone(st.outcome)
        self.assertIsNone(st.critique)
        self.assertEqual(st.selection["model_id"], "")
        self.assertIn("spict", st.tried_models)
        self.assertIn("spict", st.selection["_retry_from"])

    def test_retries_at_most_once(self) -> None:
        """降两次就成了「试到某个能出数为止」，那是 p-hacking。"""
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False))
        self.assertTrue(self.rt._maybe_retry(st))
        st.selection = _sel("jabba", ["cmsy"])
        st.outcome = _ran("jabba", usable=False)
        self.assertFalse(self.rt._maybe_retry(st))

    def test_no_alternative_is_reported_not_silent(self) -> None:
        st = State(user_text="x", selection=_sel("spict", []),
                   outcome=_ran("spict", usable=False))
        self.assertFalse(self.rt._maybe_retry(st))
        self.assertTrue(any(h.get("action") == "no_alternative" for h in st.history))

    def test_already_tried_alternative_is_skipped(self) -> None:
        st = State(user_text="x", selection=_sel("spict", ["jabba"]),
                   outcome=_ran("spict", usable=False), tried_models=["jabba"])
        self.assertFalse(self.rt._maybe_retry(st))


class CritiqueIdempotentTest(unittest.TestCase):
    def test_same_result_is_not_reviewed_twice(self) -> None:
        """同一份执行结果只审一次。

        实测：规划器看到 usable=False 会以为「还没审」，连派 4 次 critic，
        四次模型调用写下的结论一字不差，最后靠 loop_guard 收场。
        """
        rt = AgentRuntime()
        st = State(user_text="x", selection=_sel("spict", []),
                   outcome=_ran("spict", usable=False),
                   critique={"verdict": "not_usable"}, critiqued="t-spict")
        with mock.patch.object(rt.critic, "think") as think:
            rt._critique(st, "")
        think.assert_not_called()
        self.assertTrue(any(h.get("action") == "skip" for h in st.history))


class HeadlineSentenceTest(unittest.TestCase):
    def test_reports_value_with_interval(self) -> None:
        s = _headline_sentence({"headline": [
            {"name": "B/Bmsy", "value": 1.68643675, "lo": 1.2233, "hi": 2.09748}]})
        self.assertIn("B/Bmsy=1.69", s)
        self.assertIn("1.22–2.1", s)

    def test_empty_when_nothing_to_say(self) -> None:
        self.assertEqual(_headline_sentence({}), "")
        self.assertEqual(_headline_sentence({"headline": [{"name": "x", "value": None}]}), "")


class SwapNoteTest(unittest.TestCase):
    def test_question_is_prefixed_with_why_model_changed(self) -> None:
        st = State(user_text="x", alt_tries=1)
        st.note("选型", "retry_alternative", "", {"from": "spict", "to": ["jabba"],
                                                 "failed": ["convergence", "sd_finite"]})
        out = _with_swap_note(st, "jabba 需要 r 先验")
        self.assertTrue(out.startswith("先说一句：spict 先跑过"))
        self.assertIn("没正常收敛", out)      # 不能直接甩 convergence 给用户
        self.assertIn("已换成 jabba", out)
        self.assertTrue(out.endswith("jabba 需要 r 先验"))

    def test_no_swap_leaves_question_alone(self) -> None:
        st = State(user_text="x")
        self.assertEqual(_with_swap_note(st, "原始问题"), "原始问题")


class NormalizeCompositionTest(unittest.TestCase):
    """组成表也要过整理这一道。

    它以前被漏掉，理由写成「形态在不同模型间不同，整理错方向比不整理更糟」。
    实测不成立：rceattle 与 sporc 的 `--comp` 声明同为 `year, age, n`，preprocess
    里 role="age" 的长表解析、宽表转长表、按年龄排序也早就写好了，只有这个循环
    没遍历到它。代价不是「少整理一份表」，而是**把用户手里最关键的证据扔了**：
    同一份数据不给组成表 usable=False（why_not 第一条就是「没有提供年龄组成」），
    给一份整理好的组成表 usable=True、why_not 空。
    """

    def setUp(self) -> None:
        self.rt = AgentRuntime()
        self.tmp = Path(tempfile.mkdtemp())
        # 一份体检能过、列名也标准的渔获表：它必须被原样放行，
        # 否则测出来的「组成表被整理」可能是被别的报错连带触发的。
        clean = ["year,catch"] + [f"{y},{900 + y % 40}" for y in range(2009, 2021)]
        (self.tmp / "catch.csv").write_text("\n".join(clean) + "\n", encoding="utf-8")
        self.catch = str(self.tmp / "catch.csv")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _state(self, comp: str) -> State:
        return State(user_text="x", files={"catch": self.catch, "comp": comp})

    def test_messy_age_table_is_normalized(self) -> None:
        raw = ("# 数据来源：2023 年渔业统计年报，单位：尾\n"
               "统计年,年龄(龄),尾数\n"
               "2020,1,\"1,204\"\n2020,2,\"2,133\"\n2020,3,980\n"
               "2019,1,\"1,510\"\n2019,2,\"2,020\"\n2019,3,745\n")
        p = self.tmp / "年龄组成.csv"
        p.write_bytes(raw.encode("gbk"))
        st = self._state(str(p))
        self.rt._normalize(st)

        self.assertNotEqual(st.files["comp"], str(p))     # 换成整理产物
        out = Path(st.files["comp"])
        self.assertTrue(out.is_file())
        lines = out.read_text(encoding="utf-8-sig").strip().splitlines()
        self.assertEqual(lines[0], "year,age,count")
        self.assertEqual(len(lines) - 1, 6)
        self.assertIn("2019,3,745", lines)                # 千分位剥掉、按年份+年龄排序
        self.assertIn("2020,1,1204", lines)

    def test_standard_age_table_is_left_alone(self) -> None:
        p = self.tmp / "comp.csv"
        p.write_text("year,age,n\n2020,1,1204\n2020,2,2133\n", encoding="utf-8")
        st = self._state(str(p))
        self.rt._normalize(st)
        # 模型认 n / count 两种，已经是标准名的表不该被重写一遍
        self.assertEqual(st.files["comp"], str(p))
        self.assertEqual(st.normalized, [])

    def test_wide_age_table_is_melted(self) -> None:
        """宽表（年份为行、年龄为列）是年鉴最常见的形状，要熔成长表。

        以前这里报「需要年龄+数量两列」——用户手里那张表其实完整，只是年龄
        写在列头上。现在按列头熔开，并在 changes 里说清楚熔了几列。
        """
        p = self.tmp / "wide.csv"
        p.write_text("统计年,1龄,2龄,3龄\n2020,1204,2133,980\n2019,1510,2020,745\n",
                     encoding="gbk")
        st = self._state(str(p))
        self.rt._normalize(st)
        self.assertNotEqual(st.files["comp"], str(p))
        lines = Path(st.files["comp"]).read_text(encoding="utf-8-sig").strip().splitlines()
        self.assertEqual(lines[0], "year,age,count")
        self.assertEqual(len(lines) - 1, 6)
        self.assertIn("2019,2,2020", lines)
        self.assertIn("2020,3,980", lines)

    def test_proportional_wide_table_is_refused_with_reason(self) -> None:
        """比例表不能悄悄乘个数当计数：乘多少是业务口径，猜错整条曲线权重都错。"""
        p = self.tmp / "prop.csv"
        p.write_text("year,1,2,3\n2020,0.31,0.52,0.17\n2019,0.35,0.48,0.17\n",
                     encoding="utf-8")
        st = self._state(str(p))
        self.rt._normalize(st)
        self.assertEqual(st.files["comp"], str(p))        # 不换成空表
        failed = [n for n in st.history if n.get("action") == "normalize_failed"]
        self.assertTrue(failed, "拒绝也要留下理由")
        self.assertIn("比例", str(failed[0].get("reason")))


class SettleShapeTest(unittest.TestCase):
    """形态判定的代码纠偏：数据智能体按「更高阶的能力」把组成表判成年龄别渔获。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.catch = str(d / "catch.csv")
        Path(self.catch).write_text(
            "year,catch\n" + "\n".join(f"{y},1000" for y in range(2001, 2011)) + "\n",
            encoding="utf-8")
        self.age = str(d / "comp.csv")
        Path(self.age).write_text("year,age,count\n2009,1,110\n2009,2,95\n",
                                  encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_composition_table_is_judged_composition(self) -> None:
        """值列是 n / count 的表，数据智能体会按「更高阶能力」判成年龄别渔获。"""
        st = State(user_text="x", files={"catch": self.catch, "comp": self.age})
        shape, why = _settle_shape("catch_at_age", st)
        self.assertEqual(shape, "age_composition")
        self.assertIn("采样计数", why)

    def test_catch_at_age_with_catch_column_is_kept(self) -> None:
        """值列叫 catch 就是真的年龄别渔获（xsa 吃），纠偏不能把它改掉。"""
        p = str(Path(self.tmp.name) / "caa.csv")
        Path(p).write_text("year,age,catch\n2009,1,110\n2009,2,95\n", encoding="utf-8")
        st = State(user_text="x", files={"catch": self.catch, "comp": p})
        self.assertEqual(_settle_shape("catch_at_age", st), ("catch_at_age", ""))

    def test_other_shapes_are_untouched(self) -> None:
        st = State(user_text="x", files={"catch": self.catch, "comp": self.age})
        self.assertEqual(_settle_shape("catch_series", st), ("catch_series", ""))


class ResumeKeepsModelTest(unittest.TestCase):
    """追问轮不许换模型。

    实测症状：同一段对话跑两次，一次 sporc→补参数→sporc，另一次
    sporc→补参数→spict→换 jabba。用户刚回答的那个参数跟着被换掉的模型
    一起作废了。根因是「续跑」只认关键词（报告/为什么/结果），而用户答参数
    说的是「0.3」「用 100 厘米」「M 给 0.2」，一个词都不命中。
    """

    def _prior(self, **kw) -> State:
        base = dict(
            user_text="用这份渔获和指数评估一下",
            files={"catch": "c.csv", "index": "i.csv"},
            selection={"model_id": "sporc", "candidates": ["sporc"]},
            outcome=_ran("sporc", usable=False),
        )
        base.update(kw)
        return State(**base)

    def _rt(self) -> tuple[AgentRuntime, mock.Mock]:
        rt = AgentRuntime()
        sel = mock.Mock()
        sel.think.return_value = {"model_id": "spict", "why": "换一个",
                                  "evidence": [], "alternatives": []}
        rt.selector = sel
        return rt, sel

    def test_numeric_answer_after_result_keeps_model(self) -> None:
        """上一轮跑出了结果、同时问了参数，用户回一个数。"""
        prior = self._prior(param_plan={"ask": [{"key": "M", "why": "缺自然死亡率"}]})
        st = State(user_text="0.2", files={"catch": "c.csv", "index": "i.csv"})
        _recall(st, prior)
        self.assertTrue(st.resumed)
        self.assertEqual(st.resume_kind, "param")
        rt, sel = self._rt()
        rt._select(st, "选型")
        self.assertEqual(st.selection["model_id"], "sporc")
        sel.think.assert_not_called()

    def test_short_answer_with_unit_keeps_model(self) -> None:
        prior = self._prior(param_plan={"ask": [{"key": "linf", "why": "缺 L∞"}]})
        st = State(user_text="用 100 厘米", files={"catch": "c.csv", "index": "i.csv"})
        _recall(st, prior)
        self.assertEqual((st.resumed, st.resume_kind), (True, "param"))

    def test_prior_question_alone_is_enough_to_resume(self) -> None:
        """param_plan 没记到 ask 时，上一轮 ask 本身就是「在等人答」的信号。"""
        prior = self._prior(ask="这份数据的渔获单位是吨还是千吨？")
        st = State(user_text="吨", files={"catch": "c.csv", "index": "i.csv"})
        _recall(st, prior)
        self.assertEqual((st.resumed, st.resume_kind), (True, "param"))

    def test_result_question_still_recalls(self) -> None:
        prior = self._prior()
        st = State(user_text="为什么这个数这么低", files={"catch": "c.csv", "index": "i.csv"})
        _recall(st, prior)
        self.assertEqual((st.resumed, st.resume_kind), (True, "recall"))

    def test_explicit_switch_is_not_swallowed(self) -> None:
        """用户主动说「换个模型试试」，不能被续跑守卫吃掉。"""
        prior = self._prior(param_plan={"ask": [{"key": "M", "why": "缺 M"}]})
        st = State(user_text="换个模型试试", files={"catch": "c.csv", "index": "i.csv"})
        _recall(st, prior)
        self.assertFalse(st.resumed)
        rt, sel = self._rt()
        rt._select(st, "选型")
        self.assertEqual(st.selection["model_id"], "spict")
        sel.think.assert_called_once()

    def test_new_file_is_a_new_task(self) -> None:
        """这轮换了文件就是新任务，不沿着上一轮的模型走。"""
        prior = self._prior()
        st = State(user_text="再看看这份", files={"catch": "other.csv"})
        _recall(st, prior)
        self.assertFalse(st.resumed)

    def test_same_file_passed_again_is_still_resume(self) -> None:
        """前端每轮都带上已上传的路径，同一份文件不算新任务。"""
        prior = self._prior()
        st = State(user_text="出个报告", files={"catch": "c.csv", "index": "i.csv"})
        _recall(st, prior)
        self.assertEqual((st.resumed, st.resume_kind), (True, "recall"))


class ParamGateBeforeRunTest(unittest.TestCase):
    """送进模型之前的那道参数闸门，智能体这条路也得有。

    实测：网页上传跑 cmsy，第一次退出码 5。执行智能体重试时把
    `startbio/intbio/endbio` 显式传成 `"defaulted"`——它想表达「走脚本内置
    默认」，脚本收到的却是字面量，argparse 再拒一次，退出码还是 5。用户看到
    「连续两次跑不出来」，会去怀疑数据和模型。
    """

    def test_placeholder_never_reaches_the_model(self) -> None:
        from agent.contracts import Outcome

        rt = AgentRuntime()
        rt._critique = lambda *a, **k: None      # 不测核查，只看参数
        st = State(user_text="跑", files={"catch": "c.csv"})
        st.selection = {"model_id": "cmsy", "why": ""}
        st.params = {"resilience": "Low", "startbio": "defaulted"}
        seen: dict = {}

        def fake_run(mid, **kw):
            seen.update(kw.get("params") or {})
            return Outcome(ok=True, usable=True, model_id=mid, seconds=0)

        with mock.patch("agent.tools.run", fake_run):
            rt._execute(st, "跑一下")
        self.assertNotIn("startbio", seen, "占位词被当成值送进了模型")
        self.assertEqual(seen.get("resilience"), "Low")
        self.assertTrue(any(h.get("action") == "param_normalize" for h in st.history))


if __name__ == "__main__":
    unittest.main()
