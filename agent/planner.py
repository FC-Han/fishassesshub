# -*- coding: utf-8 -*-
"""规划：动手之前先把「打算怎么做」摆出来，做完再把每步的真实结果填回去。

为什么要有这一层，而不是直接跑：
  1. 用户问「为什么这么久/为什么没跑」时，得有一份能对上的清单，而不是
     「反正它自己会处理」。
  2. 计划是**确定性**的：这一步该不该存在只取决于意图与数据状态，不取决于
     模型今天心情如何。所以同一句话得到的计划一定一样，可以用单测钉住。
  3. 计划里**不许出现任何数字结论**。它只能写「要做什么」，不能写「结果是
     B/Bmsy=0.8」——那个数必须等执行完从 Outcome 里取。

状态只有四种，语义互斥：
  pending  还没走到（中途失败时留下来的就是它，等于「没轮到」）
  done     做了，且拿到了预期产物
  skipped  主动不做，note 里必须写为什么
  failed   做了但失败，note 里带原始错误
"""

from __future__ import annotations

from typing import Any

PENDING, DONE, SKIPPED, FAILED = "pending", "done", "skipped", "failed"

STATUS_ZH = {PENDING: "待执行", DONE: "已完成", SKIPPED: "已跳过", FAILED: "失败"}


def build(ask: Any, *, scan: bool = False, preprocess: bool = False,
          dry_run: bool = False) -> list[dict[str, Any]]:
    """按意图铺一份计划。

    参数只用「这一步存不存在」的判定结果，不看数据内容——看内容会让计划
    随数据抖动，用户第二次跑同一句话会看到不一样的步骤，反而不可信。
    """
    kind = getattr(ask, "kind", "unclear")
    plan: list[dict[str, Any]] = []

    def add(sid: str, title: str, agent: str, why: str) -> None:
        plan.append({"id": sid, "title": title, "agent": agent,
                     "why": why, "status": PENDING, "note": ""})

    add("understand", "理解你的意图", "接待",
        "把这句话拆成可执行参数：做什么、用哪份数据、回答哪个问题")

    # 形态路由改写了「这份数据该给谁」时，它本身就是计划里的一步——用户看到
    # 「判成体长频率表，因为 year+length+count」，才明白后面为什么没走渔获体检。
    # 只在真的改写了路线的形态上记这一步：渔获序列走的是主路径，多一行反而噪声。
    sh = getattr(ask, "shape", None) or {}
    if sh and sh.get("kind") not in ("catch_series", "unknown"):
        add("detect", "认数据形态", "形态路由",
            f"判成「{sh.get('label_zh') or sh.get('kind')}」——{sh.get('evidence') or ''}")

    if kind == "fork":
        add("ask", "摆出岔路口：谁能吃、差什么参数", "解释",
            "缺的是模型的输入而不是数据质量，这个决定不能替用户做")
        return plan

    if kind == "detail":
        add("recall", "找回上一轮的结果", "回忆",
            "细节追问必须基于某个具体运行；没有就跑一次评估")
        add("answer", "按运行记录回答", "解释",
            "从当轮的步骤、诊断、产物里取答案，不重新编数")
        return plan

    if kind == "clean":
        add("preprocess", "整理成标准表", "数据预处理",
            "编码/表头/千分位/倒序/Excel 这些格式问题在这里解决，原文件不动")
        add("answer", "列出改了哪些地方", "解释",
            "每处改动都要能对上原件，改不动就直说改不动")
        return plan

    if kind in ("catalog", "explain", "unclear"):
        add("answer", "查台账后回答", "解释",
            "能力范围与模型说明都来自 registry，不靠模型记忆")
        return plan

    if scan:
        add("scout", "侦察目录里的数据", "数据侦察",
            "按表头判断哪张是渔获、哪张是指数，只读不改")
    if preprocess:
        add("preprocess", "整理成标准表", "数据预处理",
            "编码/表头/千分位/倒序这些格式问题在这里解决，原文件不动")
    add("inspect", "体检数据", "数据管家",
        "算清年限、缺年、量纲，缺什么就列什么，不补值")

    if kind == "assess":
        add("choose", "挑模型并说明理由", "选型",
            "按数据档位与所问问题筛，排除谁要写原因")
    else:
        add("choose", "确认要跑的模型", "选型",
            "用户点名的模型要先确认它能吃这份数据")

    if dry_run:
        add("execute", "执行模型", "执行",
            "你选了「只出计划」，所以这一步不跑；去掉勾选就会真跑")
    else:
        add("execute", "执行模型", "执行",
            "调模型、收产物；失败原样返回，不换模型糊一个数")
    add("critique", "核查结论能不能引用", "纠错",
        "按确定性规则查数据与结果的自洽性；只标问题、不改数字")
    add("report", "出报表与结论", "汇报",
        "数值连同限制一起写进报告，并留一份可回查的追溯")
    return plan


def mark(plan: list[dict[str, Any]], sid: str, status: str, note: str = "") -> None:
    """改某一步的状态。找不到这一步时**不新增**——计划里凭空多一步，
    等于事后编了一段没发生过的流程。"""
    for s in plan or []:
        if s.get("id") == sid:
            s["status"] = status
            if note:
                s["note"] = note
            return


def finish(plan: list[dict[str, Any]], reason: str = "") -> list[dict[str, Any]]:
    """收尾：没走到的步骤统一标成 skipped，并写明为什么没轮到。"""
    for s in plan or []:
        if s.get("status") == PENDING:
            s["status"] = SKIPPED
            s["note"] = s.get("note") or reason or "前面的步骤没有继续往下走"
    return plan


def summary(plan: list[dict[str, Any]]) -> str:
    """一句话概括，给终端和网页的标题用。"""
    if not plan:
        return "没有计划"
    counts = {k: 0 for k in (DONE, SKIPPED, FAILED, PENDING)}
    for s in plan:
        counts[s.get("status", PENDING)] = counts.get(s.get("status", PENDING), 0) + 1
    parts = [f"{len(plan)} 步"]
    for k, zh in ((DONE, "完成"), (SKIPPED, "跳过"), (FAILED, "失败"), (PENDING, "待执行")):
        if counts.get(k):
            parts.append(f"{zh} {counts[k]}")
    return "，".join(parts)


def to_text(plan: list[dict[str, Any]]) -> str:
    """终端里的紧凑版。命令行没有卡片，只能靠这个看计划。"""
    icons = {DONE: "✓", SKIPPED: "–", FAILED: "✗", PENDING: "·"}
    lines = []
    for s in plan or []:
        line = f"  {icons.get(s.get('status'), '·')} {s.get('title')}（{s.get('agent')}）"
        if s.get("note"):
            line += f" —— {s['note']}"
        lines.append(line)
    return "\n".join(lines)
