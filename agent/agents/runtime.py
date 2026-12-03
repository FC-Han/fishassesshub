# -*- coding: utf-8 -*-
"""智能体运行时：规划智能体决定下一步，其余角色各自做决策。

这里刻意不写「体检 → 选型 → 参数 → 执行 → 汇报」的顺序。运行时只做四件事：
  1. 维护共享状态；
  2. 问规划智能体「下一步是谁」；
  3. 调那个角色，把结果写回状态；
  4. 防止死循环、核对数字来源，最后交给汇报。

所以同一套运行时既能处理「跑一下这份数据」，也能处理「为什么这个数低」——
后者会直接被规划智能体派给审核角色，不会又跑一遍模型。
"""

from __future__ import annotations

import dataclasses
import re
from typing import Any

from agent import critic as critic_mod
from agent import tools
from agent.agents import kb
from agent.agents.base import State, available
from agent.agents.roles import (Critic, DataAnalyst, Executor, ParamAdvisor,
                                Planner, Reporter, Selector)
from agent.contracts import Ask, Choice, Outcome, Turn

MAX_STEPS = 12
# 同一个角色最多被规划智能体调用几次。超过就说明它在原地打转，
# 宁可收尾并说明，也不要让用户等一个无限循环。
MAX_PER_ROLE = 3


class AgentRuntime:
    """一条任务的多智能体协作。"""

    def __init__(self, *, timeout: float = 45.0) -> None:
        self.planner = Planner(timeout=timeout)
        self.data_agent = DataAnalyst(timeout=timeout)
        self.selector = Selector(timeout=timeout)
        self.param_agent = ParamAdvisor(timeout=timeout)
        self.executor = Executor(timeout=timeout)
        self.critic = Critic(timeout=timeout)
        self.reporter = Reporter(timeout=timeout)
        self.timeout = timeout
        self._last: State | None = None

    # ------------------------------------------------------------------ #
    def run(self, text: str, *, files: dict[str, str] | None = None,
            params: dict[str, Any] | None = None,
            memory: list[dict[str, Any]] | None = None) -> State:
        p = dict(params or {})
        forced = str(p.pop("model_id", "") or p.pop("model", "") or "").strip()
        # 网页的「数据目录」放在 params 里传进来，但它是文件入口而不是模型参数。
        # 不挪出去，它会被当成 CLI 参数透传，脚本直接退出码 2。
        p.pop("dry_run", None)
        ddir = str(p.pop("data_dir", "") or "").strip()
        f = {k: v for k, v in (files or {}).items() if v}
        if ddir:
            f["dir"] = ddir
        st = State(user_text=text, files=f,
                   params=p, memory=memory or [], catalog=kb.digest())
        if forced:
            # 用户在前端点名了模型：这是他的决定，不再让选型智能体覆盖。
            # 旧实现踩过这个坑——用户选了 cmsy，自动选型却换成了别的。
            st.selection = {"model_id": forced, "why": "用户指定了这个模型",
                            "evidence": [], "alternatives": [],
                            "candidates": [forced], "forced": True}
        self._last = st

        if not available():
            st.failure = ("智能体需要模型凭据才能决策。请配置 DEEPSEEK_API_KEY，"
                          "或在 config/llm.json 里写 api_key；没配之前不会假装在智能。")
            st.done = True
            return st

        counts: dict[str, int] = {}
        for _ in range(MAX_STEPS):
            plan = self.planner.think(st, "决定下一步")
            nxt = str(plan.get("next") or "").strip()
            why = str(plan.get("reason") or "")
            st.note("规划", "plan", why, {"next": nxt, "thought": plan.get("thought")})

            if nxt in ("done", "ask_user", "reporter"):
                # 只有明确要「问你」时才收在提问上。规划智能体返回 done 时
                # 就算顺手填了 ask 字段，也必须先让汇报智能体把结论说完——
                # 否则用户拿到一句追问，却看不到已经跑出来的结果。
                if nxt == "ask_user":
                    st.ask = str(plan.get("ask") or "").strip()
                    st.done = True
                    st.note("规划", "ask_user", st.ask)
                    break
                self._report(st, plan.get("instruction") or "")
                break

            counts[nxt] = counts.get(nxt, 0) + 1
            if counts[nxt] > MAX_PER_ROLE:
                st.note("规划", "loop_guard", f"{nxt} 已调用 {counts[nxt]} 次，强制收尾")
                self._report(st, "说明为什么停下来")
                break

            instr = str(plan.get("instruction") or "")
            if nxt == "data":
                self._data(st, instr)
            elif nxt == "selector":
                self._select(st, instr)
            elif nxt == "param":
                self._params(st, instr)
            elif nxt == "executor":
                self._execute(st, instr)
            elif nxt == "critic":
                self._critique(st, instr)
            else:
                st.note("规划", "unknown_next", f"无法识别的角色：{nxt}")
                self._report(st, "说明这一步没做成")
                break

            if st.done:
                break

        if not st.done:
            st.failure = "这一轮没有在限定步数内收尾（规划智能体一直在换步骤）。"
            st.done = True
            if not st.answer:
                self._report(st, "如实说明没有收尾")
        return st

    # ------------------------------------------------------------------ #
    def _data(self, st: State, instr: str) -> None:
        obs = self.data_agent.observe(st)
        st.data = dict(obs)
        dec = self.data_agent.think(st, instr)
        if dec.get("_error"):
            st.note("数据", "error", dec["_error"])
            st.risks.append("数据智能体没有给出判断")
            return
        shape = str(dec.get("shape") or "unknown")
        quality = str(dec.get("quality") or "unknown")
        probe = st.data.get("probe") or {}
        # 体检没有阻断项时，质量就是 ok。数据智能体容易因为「单位没确认」
        # 「没做预处理」把 quality 判成 fixable，规划智能体看到 fixable 就又派
        # 一次 data——实测会连续三轮打转。体检通过就等于可用于选型；
        # 单位是否敏感交给参数智能体按模型判断。
        if probe.get("ok") and not probe.get("blocking"):
            quality = "ok"
        st.data.update({
            "shape": shape,
            "quality": quality,
            "preprocess": dec.get("preprocess") or [],
            "reason": str(dec.get("reason") or ""),
            "_done": True,
        })
        st.note("数据", "judge", st.data["reason"],
                {"shape": shape, "quality": st.data["quality"]})
        # 只有「认不出形态」或「数据根本不能用」才值得打断用户。
        # 形态已经明确还追问单位/物种，会把本可以继续的流程卡在这里——
        # 单位是否敏感由参数智能体按所选模型判断，不归数据智能体。
        if dec.get("ask") and (shape == "unknown" or st.data["quality"] == "blocked"):
            st.ask = str(dec["ask"])
            st.done = True
        elif dec.get("ask"):
            st.risks.append("数据智能体有疑问但不影响继续：" + str(dec["ask"])[:120])
        if shape == "unknown":
            st.risks.append("数据形态没能认出来")

    def _select(self, st: State, instr: str) -> None:
        if (st.selection or {}).get("forced"):
            st.note("选型", "skip", "用户点名了模型，不覆盖他的选择")
            return
        dec = self.selector.think(st, instr)
        if dec.get("_error"):
            st.note("选型", "error", dec["_error"])
            st.risks.append("选型智能体没有给出判断")
            return
        cands = set((st.data or {}).get("_candidates") or [])
        mid = str(dec.get("model_id") or "").strip()
        if mid and cands and mid not in cands:
            # 模型只能在检索到的候选里选。它自己发明一个没被检索到的 id，
            # 等于把知识库绕过去了——这里直接拒掉，并记录下来。
            st.note("选型", "reject_out_of_candidates", f"{mid} 不在候选 {sorted(cands)}")
            st.risks.append(f"选型给出了候选外的模型 {mid}，已拒绝")
            mid = ""
        st.selection = {
            "model_id": mid,
            "why": str(dec.get("why") or ""),
            "evidence": [str(x) for x in (dec.get("evidence") or [])][:6],
            "alternatives": dec.get("alternatives") or [],
            "missing": dec.get("missing") or [],
            "candidates": sorted(cands),
        }
        st.note("选型", "choose", st.selection["why"],
                {"model": mid, "evidence": st.selection["evidence"]})
        if not mid:
            st.ask = str(dec.get("ask") or "这份数据没有匹配到能给出可信结论的模型，"
                                       "你能补充采样方式或想回答的问题吗？")
            st.done = True

    def _params(self, st: State, instr: str) -> None:
        obs = self.param_agent.observe(st)
        st.param_plan = {"_observed": obs}
        dec = self.param_agent.think(st, instr)
        if dec.get("_error"):
            st.note("参数", "error", dec["_error"])
            st.risks.append("参数智能体没有给出判断")
            return
        use = dec.get("use") if isinstance(dec.get("use"), dict) else {}
        # 只接受模型声明过的参数名；其余留在 reject/ask 里说明。
        allowed = set(obs.get("allowed") or [])
        kept = {k: v for k, v in use.items() if k in allowed}
        dropped = {k: v for k, v in use.items() if k not in allowed}
        st.params.update(kept)
        st.param_plan.update({
            "use": kept,
            "infer": dec.get("infer") or {},
            "ask": dec.get("ask") or [],
            "reject": (dec.get("reject") or []) +
                      [{"arg": k, "value": v, "why": "模型不接受这个参数名",
                        "suggestion": ""} for k, v in dropped.items()],
            "reason": str(dec.get("reason") or ""),
        })
        st.note("参数", "decide", st.param_plan["reason"],
                {"use": kept, "ask": st.param_plan["ask"],
                 "exec_ready": obs.get("exec_ready")})
        asks = st.param_plan["ask"]
        # 工具说「不缺参数」时，模型不能凭想象再要一份先验。实测踩过：
        # cmsy 的 param_ui 是空的、missing 也是空的，参数智能体却坚持要
        # startbio 区间，把一条本可以跑通的链路卡在提问上。
        if asks and (obs.get("missing") or not obs.get("exec_ready", True)):
            first = asks[0]
            st.ask = (f"{first.get('why') or '差一项输入'}。"
                      f"你可以这样给：{first.get('how') or first.get('zh') or ''}")
            st.done = True
        elif asks:
            st.risks.append("参数智能体建议补充，但工具判断参数已齐，继续执行："
                            + "；".join(str(a.get("zh") or a.get("arg")) for a in asks[:3]))

    def _execute(self, st: State, instr: str) -> None:
        mid = (st.selection or {}).get("model_id") or ""
        if not mid:
            st.risks.append("没有选中模型，无法执行")
            return
        files = st.files
        catch = files.get("catch") or files.get("csv")
        index = files.get("index")
        attach = [v for k, v in files.items() if k == "attach" or k.startswith("attach")]
        comp = attach[0] if attach else files.get("comp")
        try:
            out = tools.run(mid, catch=catch, index=index, comp=comp,
                            data_dir=files.get("dir"),
                            params=dict(st.params), timeout_s=900.0)
        except Exception as exc:          # 工具本身炸了，也要留下原文
            out = Outcome(ok=False, usable=False, model_id=mid,
                          error=f"执行工具异常：{exc}")
        st.outcome = _outcome_dict(out)
        st.note("执行", "run", f"{mid} ok={out.ok} usable={out.usable}",
                {"error": str(out.error or "")[:300], "seconds": out.seconds})

        if out.ok:
            # 跑通之后先做确定性核查，再让执行智能体判断要不要重试。
            self._critique(st, "对刚跑完的结果做确定性核查")
            return

        dec = self.executor.think(st, instr)
        nxt = str(dec.get("next") or "stop")
        st.note("执行", "decide", str(dec.get("why") or ""), {"next": nxt})
        if nxt == "retry":
            fix = dec.get("fix") if isinstance(dec.get("fix"), dict) else {}
            st.params.update(fix)
            st.risks.append(f"按执行智能体的判断重试，改动：{fix}")
        elif nxt == "switch" and dec.get("new_model"):
            old = mid
            st.selection = {**(st.selection or {}),
                            "model_id": str(dec["new_model"]),
                            "why": f"原模型 {old} 执行失败，执行智能体改选它：" + str(dec.get("why") or "")}
            st.risks.append(f"从 {old} 换到 {dec['new_model']}")
        elif nxt == "ask":
            st.ask = str(dec.get("ask") or "执行失败了，需要你补一条信息。")
            st.done = True
        elif nxt == "stop":
            st.risks.append("执行失败且无法自动恢复")

    def _critique(self, st: State, instr: str) -> None:
        crit = _deterministic_critique(st)
        st.critique = crit
        dec = self.critic.think(st, instr)
        if dec.get("_error"):
            st.note("审核", "error", dec["_error"])
            st.risks.append("审核智能体没有给出判断，只保留确定性核查")
            return
        st.critique.update({
            "agent_usable": dec.get("usable"),
            "agent_verdict": str(dec.get("verdict") or ""),
            "agent_why": str(dec.get("why") or ""),
            "caveats": [str(x) for x in (dec.get("caveats") or [])][:5],
            "answer": str(dec.get("answer") or ""),
        })
        st.note("审核", "verdict", st.critique["agent_why"],
                {"verdict": st.critique["agent_verdict"]})

    def _report(self, st: State, instr: str) -> None:
        st.note("汇报", "compose", instr or "把这一轮讲清楚")
        dec = self.reporter.think(st, instr)
        if dec.get("_error"):
            st.answer = _safe_reply(st)
            st.note("汇报", "fallback", dec["_error"])
            st.done = True
            return
        text = str(dec.get("reply") or "").strip()
        bad = _numbers_not_in(text, st.numeric_whitelist())
        if bad:
            # 汇报里出现了工具没产出的数字：让它带着违规清单重写一次。
            st.note("汇报", "number_guard", f"发现无来源数字：{bad[:6]}")
            again = self.reporter.think(
                st, f"以下数字在工具输出里找不到来源，必须删掉或改写成定性描述：{bad}。"
                    "其余内容保持。")
            text2 = str((again or {}).get("reply") or "").strip()
            if text2 and not _numbers_not_in(text2, st.numeric_whitelist()):
                text = text2
            else:
                text = _safe_reply(st)
        st.answer = text or _safe_reply(st)
        st.done = True


# --------------------------------------------------------------------------- #
def _outcome_dict(out: Outcome) -> dict[str, Any]:
    d = dataclasses.asdict(out)
    # raw 可能很大且含模型元信息；给智能体只留关键量，避免它把元信息当结论。
    raw = d.get("raw")
    if isinstance(raw, dict):
        d["raw"] = {k: raw.get(k) for k in ("quantities", "diagnostics", "self_verdict")
                    if k in raw}
    return d


def _deterministic_critique(st: State) -> dict[str, Any]:
    """复用既有核查规则，保证「跑通≠可用」不依赖模型心情。"""
    mid = (st.selection or {}).get("model_id") or ""
    out = st.outcome or {}
    try:
        outcome = Outcome(
            ok=bool(out.get("ok")), usable=bool(out.get("usable")),
            model_id=out.get("model_id") or mid, seconds=float(out.get("seconds") or 0),
            headline=out.get("headline") or [], diagnostics=out.get("diagnostics") or {},
            failed_checks=out.get("failed_checks") or [], error=str(out.get("error") or ""),
            need=out.get("need") or [], raw=out.get("raw") or {},
        )
        ask = Ask(kind="assess", model_id=mid,
                  catch_path=st.files.get("catch") or st.files.get("csv"),
                  index_path=st.files.get("index"))
        turn = Turn(user_text=st.user_text, ask=ask, outcome=outcome,
                    data=_data_report(st), choice=Choice(model_id=mid, ok=True))
        return critic_mod.critique(turn) or {}
    except Exception as exc:
        return {"verdict": "unknown", "summary": f"确定性核查未能完成：{exc}",
                "findings": []}


def _data_report(st: State):
    files = st.files
    try:
        return tools.probe(files.get("catch") or files.get("csv"), files.get("index"))
    except Exception:
        return None


def _numbers_not_in(text: str, allowed: set[str]) -> list[str]:
    """找出汇报里没有工具来源的数字。

    允许的东西：整数年份、模型名里的数字（如 ss3）、单位换算词。
    宁可误报让它重写，也不要让一个编出来的数过关。
    """
    bad: list[str] = []
    vals: list[float] = []
    for s in allowed:
        try:
            vals.append(float(s))
        except ValueError:
            pass
    for tok in re.findall(r"-?\d+(?:\.\d+)?", text or ""):
        if tok in allowed:
            continue
        try:
            v = float(tok)
        except ValueError:
            continue
        if 1900 <= v <= 2100:       # 年份不是估计值
            continue
        # 汇报把 1.24990827 写成 1.25 或 1.2499 不是编造。按相对误差放行，
        # 否则每一条正常摘要都会被判成「无来源数字」，逼它退化成没有数的空话。
        if any(abs(v - a) <= max(1e-9, abs(a) * 1e-2) for a in vals):
            continue
        bad.append(tok)
    return bad


def _safe_reply(st: State) -> str:
    """汇报智能体不可用时的保守答复：只陈述状态，不复述任何数字。"""
    mid = (st.selection or {}).get("model_id") or "—"
    out = st.outcome or {}
    crit = st.critique or {}
    if st.ask:
        return st.ask
    if not out:
        return f"这一轮还没跑到执行：选中的是 {mid}。"
    if not out.get("ok"):
        return f"{mid} 没有跑起来：{str(out.get('error') or '未知原因')[:160]}"
    if not out.get("usable"):
        return (f"{mid} 跑完了，但诊断没通过，这些数不能引用。"
                f"{crit.get('summary') or ''}")
    return (f"{mid} 跑完了，诊断通过。具体数值见报表；"
            f"{crit.get('summary') or ''}")


def run(text: str, *, files: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        memory: list[dict[str, Any]] | None = None) -> State:
    return AgentRuntime().run(text, files=files, params=params, memory=memory)
