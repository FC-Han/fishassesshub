# -*- coding: utf-8 -*-
"""用户口述参数的「能不能照办」判定。

系统不替用户编参数，但用户明说了要设什么，就不能静默丢掉：
  · 这个模型认 → 收下执行，并在答复里回显，让用户知道确实按它跑了；
  · 不认但有近亲（例如 cmsy 收 m_prior 不收 m）→ 说清楚，并给出可替换的说法；
  · 值与模型声明冲突（choices / 数字类型）→ 说清楚，不硬跑一个改过味的参数。

判定只做「翻译与拒绝」，不产生任何模型数字。所有事实取自
registry/executables.yaml 的 param_ui —— 前端表单、后端白名单、这里的解释
读的是同一份声明，不会出现「表单能填、后端说不支持」。
"""

from __future__ import annotations

import re
from typing import Any

from agent import tools


def _nearby(ex: dict[str, Any], key: str) -> dict[str, Any] | None:
    """在这个模型的参数表里找一个语义相近的项，用于给出路，而不是干拒。"""
    k = str(key or "").strip().lower()
    if not k:
        return None
    # 单字母参数（M、K）用词边界找中文说明里的「M 先验」，
    # 否则 "m" 会命中 Medium 里的 m，给出完全无关的提示。
    word = re.compile(r"(?<![a-z])" + re.escape(k) + r"(?![a-z])", re.I) if len(k) <= 2 else None
    for item in tools.param_ui(ex):
        arg = tools._arg_key(item.get("arg"))
        if arg == k:
            continue          # 自己不是自己的近亲，否则会说「不收 m，收的是 m」
        zh = str(item.get("zh") or "")
        if k in arg or arg in k:
            return item
        if word and word.search(zh):
            return item
        if len(k) > 2 and k in zh.lower():
            return item
    # M 的点值和 M 的先验是两回事，但后者在 ASSESS_FLAGS 里、
    # 不写在 param_ui 里，上面的循环找不到。这是最常用的一条出路。
    if k == "m" and "m_prior" in tools.allowed_params(ex):
        return {"arg": "--m_prior", "zh": "自然死亡系数 M 的先验区间"}
    return None


def _label(item: dict[str, Any] | None, fallback: str) -> str:
    if not item:
        return fallback
    arg = tools._arg_key(item.get("arg"))
    zh = str(item.get("zh") or "").strip()
    return f"{zh}（{arg}）" if zh and arg else (zh or arg or fallback)


def judge(model_id: str | None, params: dict[str, Any] | None,
          *, dropped: dict[str, Any] | None = None,
          ex: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """返回 [{key, value, status, why, suggestion}]，顺序即展示顺序。"""
    out: list[dict[str, Any]] = []
    if not model_id:
        # 没定模型时参数被暂存，不当场判死——下一轮选型可能正好要它。
        return out
    ex = ex if ex is not None else (tools.load_exec().get(model_id) or {})
    ui = tools.param_ui(ex)

    for key, val in (dropped or {}).items():
        near = _nearby(ex, key)
        if near is not None:
            arg = tools._arg_key(near.get("arg"))
            out.append({
                "key": key, "value": val, "status": "rejected",
                "why": f"{model_id} 不收「{key}」这个参数，它收的是「{_label(near, arg)}」",
                "suggestion": f"要说「把 {arg} 设成 {val}」，我就按它跑",
            })
        else:
            out.append({
                "key": key, "value": val, "status": "rejected",
                "why": f"{model_id} 用不到「{key}」——这个模型不读这一项",
                "suggestion": "",
            })

    # 收下的参数也要核一遍声明：档位写错、数字写成文字，
    # 与其让脚本在几十秒后失败，不如当场说清楚有哪些合法值。
    for key, val in (params or {}).items():
        choices = _KNOWN_CHOICES.get(key)
        if choices and str(val) not in choices:
            out.append({
                "key": key, "value": val, "status": "rejected",
                "why": f"{key} 只能是 {' / '.join(choices)}，收到的是「{val}」",
                "suggestion": "按上面的合法值再说一次",
            })
    for item in ui:
        key = tools._arg_key(item.get("arg"))
        if key not in (params or {}):
            continue
        val = (params or {})[key]
        if val is None:
            continue
        choices = [str(c) for c in (item.get("choices") or [])]
        if choices and str(val) not in choices:
            out.append({
                "key": key, "value": val, "status": "rejected",
                "why": f"{_label(item, key)} 只能是 {' / '.join(choices)}，收到的是「{val}」",
                "suggestion": "按上面的合法值再说一次",
            })
            continue
        typ = str(item.get("type") or "").lower()
        if typ in ("float", "int", "number") and not _numeric(val):
            out.append({
                "key": key, "value": val, "status": "rejected",
                "why": f"{_label(item, key)} 要填数字，收到的是「{val}」",
                "suggestion": "",
            })
    return out


def _numeric(v: Any) -> bool:
    try:
        float(v)
        return True
    except (TypeError, ValueError):
        return False


# assess.py 的 argparse 档位，不写在任何模型的 param_ui 里。
# 不匹配时当场说清楚，比让脚本几十秒后退出码 2 强。
_KNOWN_CHOICES = {"resilience": ["High", "Medium", "Low", "Very low"]}


def invalid_values(params: dict[str, Any] | None, ex: dict[str, Any] | None) -> dict[str, Any]:
    """执行前就要剔掉的值：档位不在合法集合里、数字填成了文字。

    必须在开跑前调用。等跑完再在答复里说「这个参数我没照办」，
    用户看到的却是一份用了错值算出来的报告——那就晚了。
    """
    bad: dict[str, Any] = {}
    for item in tools.param_ui(ex or {}):
        key = tools._arg_key(item.get("arg"))
        if key not in (params or {}):
            continue
        val = params[key]
        choices = [str(c) for c in (item.get("choices") or [])]
        typ = str(item.get("type") or "").lower()
        if (choices and str(val) not in choices) or (
                typ in ("float", "int", "number") and not _numeric(val)):
            bad[key] = val
    for key, choices in _KNOWN_CHOICES.items():
        val = (params or {}).get(key)
        if val is not None and str(val) not in choices:
            bad[key] = val
    return bad


# 只用在给用户的那句话里。内部日志、卡片仍用原始 key，免得对不上台账。
_ZH = {"m": "M", "k": "K", "mk": "M/K", "linf": "Linf", "t0": "t0",
       "l50": "L50", "l95": "L95", "lm50": "Lm50", "lc": "Lc",
       "resilience": "恢复力", "agemat": "成熟年龄", "depletion": "耗竭率"}


def reply_lines(decisions: list[dict[str, Any]] | None) -> str:
    """把「没照办」的原因说成人话。采用的参数不在这里重复——
    答复开头已经有一句「已经按你说的 M=0.5 重跑了」，再摆一张
    「参数判定：已按你说的 m=0.5 跑」既啰嗦又像机器报表。
    """
    lines: list[str] = []
    for d in decisions or []:
        if d.get("status") != "rejected":
            continue
        key = str(d.get("key") or "")
        zh = _ZH.get(key, key)
        line = f"你说的 {zh}={d.get('value')} 没用上：{d.get('why')}"
        if d.get("suggestion"):
            line += f"。{d['suggestion']}"
        lines.append("  · " + line)
    if not lines:
        return ""
    return "有件事得说清楚——\n" + "\n".join(lines)
