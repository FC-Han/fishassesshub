# -*- coding: utf-8 -*-
"""智能体基类与共享状态。

架构立场（与旧流水线相反）：
  · 谁做下一步，由规划智能体判断，不由 if/else 顺序写死；
  · 每个角色自己调模型做决策，工具只提供事实与执行；
  · 模型不许产数字——所有数字必须来自工具返回值，汇报前还要过白名单。

没有 LLM 凭据时，这里不会静默退回流水线：`available()` 会是 False，
运行时直接告诉用户「智能体需要模型凭据」，而不是假装还在智能。

Agent 的每次决策都写进 `State.history`，前端据此展示「谁在做什么、为什么」。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from agent import llm

NO_NUMBER_RULE = (
    "铁律：你不得编造、估算或复述任何未经工具返回的数值（资源量、B/Bmsy、"
    "F/Fmsy、MSY、参数值、年份统计、百分比）。需要数字时，只能引用上下文里"
    "工具给出的值；没有就明说「还没有算」。你可以做判断、排序、解释与追问，"
    "但不能自己产生数。"
)


def available() -> bool:
    return llm.available()


@dataclass
class State:
    """一条任务的黑板。所有智能体读写同一份，规划智能体据此决定下一步。"""

    user_text: str
    files: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    question: str = "status_vs_reference"
    # 上一轮问用户的问题原文。用户回「100」「毫米」这类短答时，参数智能体
    # 光看一句话看不出在答什么，得把问题一起给它，否则它只会再问一遍。
    answer_to: str = ""
    # 这一轮是在「补上一轮的信息」而不是开新任务。续跑要沿用上一轮的模型，
    # 否则用户刚答完的问题会和答案一起被换掉——实测两次同一段对话，一次
    # sporc→补参数→sporc，另一次 sporc→补参数→spict→jabba。
    # 用独立字段而不是往 data 字典里塞私有键：data 会被数据智能体整段替换。
    resumed: bool = False
    resume_kind: str = ""  # "param" 答参数 / "recall" 问上一轮结果

    # 数据智能体的产出
    data: dict[str, Any] | None = None
    # 自动整理过哪些表：[{source, role, path, changes, ...}]。改过就要说，
    # 这是唯一能让用户复核「系统到底动了什么」的地方。
    normalized: list[dict[str, Any]] = field(default_factory=list)
    # 选型智能体的产出
    selection: dict[str, Any] | None = None
    # 参数智能体的产出
    param_plan: dict[str, Any] | None = None
    # 执行智能体的产出（tools.Outcome 的字典形式）
    outcome: dict[str, Any] | None = None
    # 审核智能体的产出
    critique: dict[str, Any] | None = None
    # 报告智能体的产出：报告定位、摘要、要在开头强调的事项
    report: dict[str, Any] | None = None
    # 已生成的 HTML 报表路径。空表示这一轮还没落盘。
    report_path: str = ""

    # 智能体协作记录：[{agent, action, reason, facts}]
    history: list[dict[str, Any]] = field(default_factory=list)
    # 已经审过的执行结果标识（trace_id）。同一份结果不重复审：规划器看到
    # outcome.usable=False 会以为「还没审」，实测连派 4 次 critic 直到
    # 触发 loop_guard——四次模型调用换来的结论和第一次一模一样。
    critiqued: str = ""
    # 换模型重试的账：试过哪几个、试了几次。上限写死在代码里，不给模型决定。
    tried_models: list[str] = field(default_factory=list)
    alt_tries: int = 0
    # 规划智能体当前认定的待办与风险
    todo: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)

    # 给用户的答复与是否收尾
    answer: str = ""
    ask: str = ""
    done: bool = False
    # 失败原因（智能体不可用、循环超限等），原样告诉用户，不包装
    failure: str = ""
    # 前几轮的结果摘要，供规划与审核参考
    memory: list[dict[str, Any]] = field(default_factory=list)
    # 知识库概览（模型数、按数据形态分组、已验证名单）。能力咨询类问题
    # 必须基于它回答，不能凭模型记忆现编一份清单。
    catalog: dict[str, Any] = field(default_factory=dict)

    def note(self, agent: str, action: str, reason: str = "",
             facts: Any = None) -> None:
        self.history.append({"agent": agent, "action": action,
                             "reason": str(reason or "")[:400],
                             "facts": facts, "at": round(time.time(), 3)})

    def numeric_whitelist(self) -> set[str]:
        """这一轮工具产出过的所有数字的字符串形式。汇报时用来核对。"""
        out: set[str] = set()

        def walk(v: Any) -> None:
            if isinstance(v, bool) or v is None:
                return
            if isinstance(v, (int, float)):
                out.add(str(v))
                out.add(f"{v:.4g}")
                out.add(f"{v:.3g}")
                out.add(f"{v:.2f}")
            elif isinstance(v, str):
                import re
                out.update(re.findall(r"-?\d+(?:\.\d+)?", v))
            elif isinstance(v, dict):
                for x in v.values():
                    walk(x)
            elif isinstance(v, (list, tuple)):
                for x in v:
                    walk(x)

        walk(self.catalog or {})
        walk(self.data or {})
        walk(self.outcome or {})
        walk(self.critique or {})
        return out


class Agent:
    """所有角色的共同底座：一次结构化思考 + 可复核的决策记录。"""

    name = "agent"
    role = ""
    system = ""
    # 每次思考允许的模型往返次数；失败就用一次更低的温度再试
    retries = 1
    # 角色输出的是结构化判断，不是寒暄。900 token 对选型这类要逐条写依据的角色
    # 明显不够，短了就会被截断成半个 JSON；默认给足，个别角色可再调。
    max_tokens = 1800

    def __init__(self, *, temperature: float = 0.0, timeout: float = 45.0) -> None:
        self.temperature = temperature
        self.timeout = timeout

    # ------------------------------------------------------------------ #
    def system_prompt(self) -> str:
        return f"{self.system}\n\n{NO_NUMBER_RULE}"

    def prompt(self, state: State, instruction: str = "") -> str:
        """子类覆盖：把当前事实与任务压成一段话。默认给一个通用摘要。"""
        return json.dumps({
            "用户": state.user_text,
            "数据": state.data,
            "候选": (state.selection or {}).get("candidates"),
            "执行": state.outcome,
            "指令": instruction,
        }, ensure_ascii=False)[:8000]

    def schema_hint(self) -> str:
        """期望的 JSON 结构。子类用 `schema` 字符串覆盖。"""
        return getattr(self, "schema", "") or '{"reason":"你的判断依据","done":true}'

    def fallback(self, state: State, instruction: str = "") -> dict[str, Any]:
        """模型不可用或返回不合法时的**显式失败**，不假装完成。"""
        return {"_error": f"{self.name} 没有得到可用的模型响应"}

    # ------------------------------------------------------------------ #
    def think(self, state: State, instruction: str = "") -> dict[str, Any]:
        if not available():
            return {"_error": "未配置模型凭据，智能体无法决策"}
        msgs = [
            {"role": "system", "content": self.system_prompt()},
            {"role": "user", "content":
                f"{self.prompt(state, instruction)}\n\n"
                f"只输出一个 JSON 对象，结构：{self.schema_hint()}"},
        ]
        last: dict[str, Any] | None = None
        for i in range(self.retries + 1):
            got = llm.json_chat(msgs, timeout=self.timeout, max_tokens=self.max_tokens)
            if isinstance(got, dict) and not got.get("_error"):
                last = got
                break
            # 第二次把温度略升，避免同样的确定性坏输出
            if i == 0:
                msgs[0]["content"] = self.system_prompt() + "\n上一次输出不是合法 JSON，请只输出 JSON。"
        if last is None:
            return self.fallback(state, instruction)
        last.setdefault("reason", "")
        return last

    @staticmethod
    def facts_only(obj: Any, limit: int = 6000) -> str:
        """给 prompt 的事实块：去掉内部字段，避免把整份 trace 塞进上下文。"""
        return json.dumps(obj, ensure_ascii=False, default=str)[:limit]
