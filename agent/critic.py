# -*- coding: utf-8 -*-
"""纠错角色（Critic）：在结论交到用户手上之前，先挑自己的毛病。

## 为什么要有这个角色

前面五个角色都在「把事情做成」，没有一个负责「判断做成的这件事站不站得住」。
实测踩过的坑都属于这一类：

  · aspic 在示例数据上四项诊断全不过，流程仍报「成功」并列出 B/Bmsy=1.999；
  · 渔获与指数年份只重叠 3 年，选型器照样挑了 spict，跑出来一条平滑曲线；
  · 只跑示例的模型，报告里写着「你的资源处于…」——那是包内数据的话。

这些错都不是 bug：每一步都按契约正确执行了，错在**没人抬头看一眼**。
所以这里加一个只读角色，它不改数据、不重跑模型、不生成任何新数字。

## 三条纪律

1. **确定性规则，不用大模型**。理由与项目其他部分一致：大模型擅长把话说圆，
   不擅长保证「这条判据一定被执行」。纠错最怕的就是时灵时不灵。
2. **每条结论必须带证据**。`evidence` 里写清楚这条判断读的是哪个字段、什么值。
   没有证据的判断和一个坏消息没有区别——用户没法复核，只能信或不信。
3. **不改结论，只标问题**。判为 `not_usable` 时不删掉数字，而是把数字和
   「为什么不能用」摆在一起。删掉反而让人以为跑失败了，实际是跑成了但不能用。

## 严重度

  block  这条结论不能引用（数字照原样展示，但必须带这句）
  warn   能引用，但必须同时读限制
  info   值得知道，不影响结论
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Finding:
    """一条问题。`action` 写给用户看，不是写给程序看。"""

    rule: str
    severity: str          # block | warn | info
    title: str
    detail: str
    action: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule, "severity": self.severity, "title": self.title,
            "detail": self.detail, "action": self.action, "evidence": self.evidence,
        }


_SEV_ORDER = {"block": 0, "warn": 1, "info": 2}


def _toolbox_ids() -> set[str]:
    """台账里那些「能跑、但不产资源结论」的 id。

    读台账而不是在 critic 里硬编码名单：隐藏与档位必须来自同一处，
    否则下次移出/放回模型清单时，这里的措辞会开始说谎。
    """
    try:
        from agent import tools
        return {r["model_id"] for r in tools.catalog() if not r["conclusion"]}
    except Exception:      # 台账读不到不该让核查整体失败
        return set()


def _num(head: list[dict[str, Any]], *names: str) -> dict[str, Any] | None:
    """在 headline 里按名字找一条量。名字做小写包含匹配，容忍 B/Bmsy 与 b_bmsy。"""
    for h in head or []:
        nm = str(h.get("name") or h.get("label") or "").lower().replace(" ", "")
        for want in names:
            if want.lower() in nm:
                return h
    return None


def _val(h: dict[str, Any] | None) -> float | None:
    if not h:
        return None
    v = h.get("value")
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _ci(h: dict[str, Any] | None) -> tuple[float, float] | None:
    if not h:
        return None
    lo, hi = h.get("lo"), h.get("hi")
    if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
        return float(lo), float(hi)
    return None


# --------------------------------------------------------------------------- #
# 输入侧
# --------------------------------------------------------------------------- #
def _shape_findings(turn: Any) -> list[Finding]:
    """形态路由这一层的毛病：判弱了、单位没写、模型不是用户点的。

    这些必须在 `data is None` 时也查——非渔获形态本来就不走渔获体检，
    `check_input` 会提前返回，于是整类运行一条核查都没有。
    而「形态认错」恰恰是这类运行最可能出的错：它不报错，只给一份错口径的报告。
    """
    out: list[Finding] = []
    ask = getattr(turn, "ask", None)
    sh = getattr(ask, "shape", None) or {}
    kind = str(sh.get("kind") or "")
    if not kind or kind in ("catch_series", "unknown"):
        return out
    label = sh.get("label_zh") or kind
    conf = float(sh.get("confidence") or 0.0)

    # IN06 证据弱的形态判定：认错了不会报错，只会用错口径
    if conf and conf < 0.7:
        out.append(Finding(
            rule="IN06", severity="warn",
            title=f"「{label}」这个判定证据不强（置信度 {conf:.2f}）",
            detail=(f"判定依据：{sh.get('evidence') or '列名'}。"
                    "形态认错的后果不是报错，是模型按另一个口径读你的数据——"
                    "跑得通、有数，但那不是你要问的东西。"),
            action="核对表头：年份 / 体长或渔获 / 计数三列是不是各就各位；不对就先把表改对。",
            evidence={"shape": kind, "confidence": conf,
                      "evidence": sh.get("evidence"), "columns": sh.get("columns")},
        ))

    # IN07 体长单位没写明：cm 与 mm 差 10 倍，Linf 会跟着差 10 倍
    u = sh.get("unit")
    if isinstance(u, dict) and not u.get("value"):
        out.append(Finding(
            rule="IN07", severity="warn",
            title="表头没写体长单位，模型按自己的默认单位读",
            detail=("列名里没有 cm / mm，系统没有替你选一个——"
                    "它用的是模型自身的默认单位。如果数据实际是另一种，"
                    "Linf、L50 这类长度量会整体差 10 倍，而报告上看不出来。"),
            action="在参数区把「体长单位」填上，或把列名改成 length_cm / length_mm 再跑一次。",
            evidence={"columns": sh.get("columns")},
        ))

    # IN08 模型不是用户点的：自动路由必须留痕，否则用户以为系统懂他
    if any(s.get("act") == "route" for s in (getattr(turn, "steps", None) or [])):
        model = getattr(getattr(turn, "outcome", None), "model_id", "") or ""
        out.append(Finding(
            rule="IN08", severity="info",
            title=f"这一轮的模型不是你点的，是按数据形态选的：{model or '—'}",
            detail=(f"数据被判成「{label}」，{model} 是同形态里唯一不用补参数就能跑的入口。"
                    "选它说明「能跑」，不说明「它回答的正是你想问的问题」。"),
            action="如果你要的是别的角度（比如捕捞压力、诊断而不是状态量），换一个同形态入口。",
            evidence={"shape": kind, "model_id": model},
        ))
    return out


def check_input(turn: Any) -> list[Finding]:
    """跑之前能看出来的问题。数据还没跑，所以这里只判「够不够、对不对得上」。"""
    out: list[Finding] = _shape_findings(turn)
    data = getattr(turn, "data", None)
    if data is None:
        return out

    years = list(getattr(data, "catch_years", None) or [])
    span = int(getattr(data, "catch_span", 0) or 0)

    # IN01 跨度：多余产量的模型要 10 年以上才能把 r 与 K 分开
    if 0 < span < 10:
        out.append(Finding(
            rule="IN01", severity="warn",
            title="渔获序列太短，结论会很不稳",
            detail=(f"可用渔获只有 {span} 年（{min(years)}–{max(years)}，共 {len(years)} 条）。"
                    "剩余产量类模型要靠多年的高低起伏才能把 r 和 K 分开；"
                    "序列越短，两者的相关性越高，区间会宽到没有信息量。"),
            action="能补更早的渔获就补；补不了就把结论当方向性参考，不要用它的绝对值做配额。",
            evidence={"catch_span": span, "n_years": len(years), "years": years[:5] + years[-3:]},
        ))

    # IN02 断档：中间缺年会被模型当成「跨年一步」，把时间轴压扁
    if len(years) >= 3:
        full = set(range(min(years), max(years) + 1))
        gaps = sorted(full - set(years))
        if gaps:
            out.append(Finding(
                rule="IN02", severity="warn",
                title=f"渔获序列中间缺 {len(gaps)} 年",
                detail=("缺年份：" + "、".join(str(g) for g in gaps[:8])
                        + ("……" if len(gaps) > 8 else "")
                        + "。多数模型按「行」而不是按「年」递推，缺年会被当成连续两年，"
                          "把生物量的恢复速度算快。"),
                action="补齐这些年份；如果那年确实没有渔业，填 0 也要说明「是零捕捞还是没统计」。",
                evidence={"gaps": gaps[:20], "n_gaps": len(gaps)},
            ))

    # IN03 数据陈旧：结论说的是「末年」，末年离现在太远就不能拿来说当下
    if years:
        try:
            import datetime as _dt
            age = _dt.date.today().year - max(years)
        except Exception:
            age = 0
        if age >= 5:
            out.append(Finding(
                rule="IN03", severity="warn",
                title=f"数据到 {max(years)} 年为止，距今 {age} 年",
                detail=(f"模型给的是 {max(years)} 年的状态。这 {age} 年里捕捞、政策、环境都可能变过，"
                        "直接当成「现在」会误导。"),
                action="要么补最近年份的数据，要么在结论里写清「这是 X 年的状态」。",
                evidence={"last_year": max(years), "years_behind": age},
            ))

    # IN04 指数与渔获对不上：指数若指向别的资源，锚定就是错的
    idx_years = list(getattr(data, "index_years", None) or [])
    if idx_years and years:
        overlap = len(set(years) & set(idx_years))
        if overlap < 5:
            out.append(Finding(
                rule="IN04", severity="warn",
                title="丰度指数与渔获的年份几乎不重叠",
                detail=(f"渔获 {min(years)}–{max(years)}、指数 {min(idx_years)}–{max(idx_years)}，"
                        f"只有 {overlap} 年同时有。剩余产量模型要用指数把渔获序列锚到生物量水平，"
                        "重叠太少等于没有锚点。"),
                action="确认两份数据是不是同一条渔业；不是的话，只用渔获跑 cmsy 这类不需要指数的模型。",
                evidence={"overlap_years": overlap,
                          "catch_range": [min(years), max(years)],
                          "index_range": [min(idx_years), max(idx_years)]},
            ))

    # IN05 预处理改过数据：改了什么必须跟着结论走
    pre = getattr(turn, "preprocess", None) or {}
    items = pre.get("items") or []
    changed = [i for i in items if i.get("changes")]
    if changed:
        total = sum(len(i.get("changes") or []) for i in changed)
        out.append(Finding(
            rule="IN05", severity="info",
            title=f"输入被整理过：{len(changed)} 份文件、{total} 处改动",
            detail="；".join(
                f"{i.get('source', '?').split('/')[-1]}：{'、'.join((i.get('changes') or [])[:3])}"
                for i in changed[:3]),
            action="结论基于整理后的数据。原文件没动，整理后的副本在本次运行目录里。",
            evidence={"files": [i.get("source") for i in changed]},
        ))
    return out


# --------------------------------------------------------------------------- #
# 结果侧
# --------------------------------------------------------------------------- #
def check_result(turn: Any) -> list[Finding]:
    out: list[Finding] = []
    o = getattr(turn, "outcome", None)
    if o is None:
        return out

    # RS01 没跑起来
    if not o.ok:
        out.append(Finding(
            rule="RS01", severity="block",
            title=f"{o.model_id or '模型'} 没有跑起来",
            detail=(o.error or "执行未产出结果")[:500],
            action="按错误信息处理。这类失败没有结果可解读，不要拿上一次的数顶替。",
            evidence={"model_id": o.model_id, "error": (o.error or "")[:300]},
        ))
        return out

    head = list(o.headline or [])

    # RS02 跑通了但诊断不过：数在那儿，但不能引用
    if not o.usable:
        failed = [c for c in (o.failed_checks or []) if not c.get("passed", True)]
        out.append(Finding(
            rule="RS02", severity="block",
            title="诊断未通过，关键量不能引用",
            detail=("模型产出了数字，但诊断项没过："
                    + "；".join(str(c.get("check") or c.get("name") or c)[:80] for c in failed[:4])
                    + ("……" if len(failed) > 4 else "")
                    if failed else "模型的诊断判定为不合格。"),
            action="先修数据或换模型，不要把这里的数字写进报告结论。",
            evidence={"failed_checks": failed[:6], "n_failed": len(failed)},
        ))

    # RS03 只跑示例：这份报告讲的是包内数据，不是用户的资源
    if str(getattr(o, "result_kind", "") or "") == "software_repro":
        # 工具箱里的东西（mizer / flr / MSE 框架）本来就只会跑示例，
        # 用「这是软件复现」去说它，读起来像「它坏了」；它们是自检，
        # 不是「本该评估你的资源却没评估」。两种说法都要挡住引用，
        # 但要让用户知道该期待什么。
        is_tool = (o.model_id or "") in _toolbox_ids()
        out.append(Finding(
            rule="RS03", severity="block",
            title=("这是工具箱里的一次自检，不是对你数据的评估" if is_tool
                   else "这是软件复现结果，不是对你数据的评估"),
            detail=(f"{o.model_id} 属于工具箱：它能跑，但产物永远不是「你这份资源」的结论。"
                    "这一轮的数是包内示例数据上的自洽性检验（能解出稳态、投影守恒），"
                    "用来说明链路通，不能回答资源状况。"
                    if is_tool else
                    "本轮跑的是模型包内自带的示例数据，用来证明「本库能跑通这个模型」。"
                    "里面的每一个数都属于那份示例数据。"),
            action=("要「对你数据」的结论，请选一个能吃数据形态的模型；"
                    "要看它怎么跑，这一轮的数可以当链路证据。"
                    if is_tool else "要评估自己的资源，请提供该模型要求的输入数据。"),
            evidence={"result_kind": "software_repro", "model_id": o.model_id,
                      "in_toolbox": is_tool},
        ))

    # RS07 跑得异常久：不一定是错，但值得记一笔
    sec = float(getattr(o, "seconds", 0) or 0)
    if sec >= 600:
        out.append(Finding(
            rule="RS07", severity="info",
            title=f"本次运行耗时 {sec / 60:.1f} 分钟",
            detail="模型本身迭代多，或数据规模大。这个时间会随迭代次数线性增长。",
            action="要快速看方向可以先只出计划；正式结果建议留足时间一次跑完。",
            evidence={"seconds": sec},
        ))

    # 诊断没过就到此为止：后面三条（RS04 没区间、RS05 区间跨数量级、
    # RS06 状态与压力不自洽）全都在评价「这些数可信到什么程度」，而这些数
    # 在对话、网页卡片、存档报表三处都已经收起来了——对用户看不见的数字
    # 谈区间宽窄，他只会回头找一个并不存在的「关键量」。实测截图里，
    # 三条这样的警告把真正的失败原因挤到了屏幕外。
    if not o.usable:
        return out

    # RS04 只有点估计、没有区间
    key = [h for h in head if isinstance(h.get("value"), (int, float)) and not isinstance(h.get("value"), bool)]
    if key and not any(_ci(h) for h in key):
        out.append(Finding(
            rule="RS04", severity="warn",
            title="关键量只有点估计，没有不确定区间",
            detail=(f"{len(key)} 个关键量全部没有给出区间。渔业评估的点估计几乎从不是"
                    "「答案」，它是一族可能值里的一个；没有区间时，两个相差 20% 的估计"
                    "看起来会像是真的不同。"),
            action="看模型原始产物里的区间（多数模型会算）；报告里引用时说明「无区间」。",
            evidence={"n_metrics": len(key), "metrics": [h.get("name") or h.get("label") for h in key][:6]},
        ))

    # RS05 区间宽到一个数量级：这种「结果」不能当结论
    for h in key:
        ci = _ci(h)
        v = _val(h)
        if not ci or not v:
            continue
        lo, hi = ci
        if lo > 0 and hi / lo >= 10:
            out.append(Finding(
                rule="RS05", severity="warn",
                title=f"{(h.get('name_zh') or h.get('name') or '关键量')} 的区间跨了一个数量级以上",
                detail=(f"点估计 {v:.4g}，区间 {lo:.4g}–{hi:.4g}（比值 {hi / lo:.1f}×）。"
                        "宽度到这个程度，说明数据对它的约束很弱，"
                        "拿它做「高于/低于某个参考点」的判断基本等于抛硬币。"),
                action="补数据（更长序列 / 更好的指数）比换模型有用；只引用方向，不要引用程度。",
                evidence={"metric": h.get("name"), "value": v, "lo": lo, "hi": hi},
            ))
            break

    # RS06 状态与压力同侧矛盾：B/Bmsy>1 说明没过度捕捞，F/Fmsy>1 说明正在过度捕捞
    b = _val(_num(head, "b/bmsy", "b_bmsy", "bbmsy"))
    f = _val(_num(head, "f/fmsy", "f_fmsy", "ffmsy"))
    if b is not None and f is not None:
        if b > 1.1 and f > 1.1:
            out.append(Finding(
                rule="RS06", severity="warn",
                title="生物量与捕捞压力同时偏高，二者不自洽",
                detail=(f"B/Bmsy={b:.2f}（>1，生物量尚可）但 F/Fmsy={f:.2f}（>1，正在过度捕捞）。"
                        "短期可以是真的（刚加大捕捞、生物量还没掉下来），"
                        "但多数情况下它意味着先验或指数把两者之一拉偏了。"),
                action="看模型的时间序列：如果 F 是最近才升上去的，这条可以接受；否则先查指数与 r 先验。",
                evidence={"B_over_Bmsy": b, "F_over_Fmsy": f},
            ))
        elif b < 0.9 and f < 0.9:
            out.append(Finding(
                rule="RS06", severity="warn",
                title="生物量偏低但捕捞压力也偏低，二者不自洽",
                detail=(f"B/Bmsy={b:.2f}（<1）而 F/Fmsy={f:.2f}（<1）。"
                        "若长期低捕捞却低生物量，通常是环境或补充量出了问题，"
                        "而非捕捞——这一点会改变管理建议的方向。"),
                action="别急着减产；先看补充量与环境序列，必要时换一个能含环境因子的模型。",
                evidence={"B_over_Bmsy": b, "F_over_Fmsy": f},
            ))
    return out


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #
def critique(turn: Any, *, prev: Any = None) -> dict[str, Any]:
    """对本轮做一次完整核查。`prev` 是上一轮，用来查跨模型矛盾。"""
    findings = check_input(turn) + check_result(turn)

    # RS08 与上一轮的结论方向相反：这本身就是重要信息，不能两边都当结论
    cur = getattr(turn, "outcome", None)
    pv = getattr(prev, "outcome", None) if prev is not None else None
    if (cur is not None and pv is not None and cur.ok and pv.ok
            and cur.model_id != pv.model_id
            # 两轮都得是「可引用」的结果才能比方向：拿一个已经标明不许引用的
            # 数去和上一轮比，等于把它偷偷当成结论用了。
            and cur.usable and pv.usable):
        b1 = _val(_num(list(pv.headline or []), "b/bmsy", "b_bmsy", "bbmsy"))
        b2 = _val(_num(list(cur.headline or []), "b/bmsy", "b_bmsy", "bbmsy"))
        if b1 is not None and b2 is not None and (b1 - 1) * (b2 - 1) < 0:
            findings.append(Finding(
                rule="RS08", severity="warn",
                title=f"与上一轮（{pv.model_id}）的结论方向相反",
                detail=(f"{pv.model_id} 给出 B/Bmsy={b1:.2f}，{cur.model_id} 给出 {b2:.2f}，"
                        "一个说在参考点之上、一个说之下。不同模型假设不同，"
                        "出现分歧本身是信息，但如果两个都当结论用就会自相矛盾。"),
                action="把两个模型的假设差异说清楚（是否需要指数、r 先验从哪来），再决定信哪个；两个都引也行，但要写明分歧。",
                evidence={"prev_model": pv.model_id, "prev_B_over_Bmsy": b1,
                          "cur_model": cur.model_id, "cur_B_over_Bmsy": b2},
            ))

    findings.sort(key=lambda x: _SEV_ORDER.get(x.severity, 3))
    counts = {"block": 0, "warn": 0, "info": 0}
    for f in findings:
        counts[f.severity] = counts.get(f.severity, 0) + 1

    # 没有执行模型就没有「结论」可核。这时不能说「核查未发现问题」——
    # 那等于给一个空结论盖章。输入侧的问题照常列出来。
    if cur is None and getattr(turn, "outcome", None) is None:
        return {
            "verdict": "not_run",
            "counts": counts,
            "findings": [f.to_dict() for f in findings],
            "summary": ("这一轮没有执行模型，没有结论需要核查。"
                        + (f"另有 {len(findings)} 条输入侧提醒。" if findings else "")),
        }

    if counts["block"]:
        verdict = "not_usable"
        summary = f"核查发现 {counts['block']} 个阻断问题，这一轮的数不能当作资源状态引用。"
    elif counts["warn"]:
        verdict = "usable_with_caveats"
        summary = f"结论可用，但有 {counts['warn']} 处必须一起读的限制。"
    else:
        verdict = "usable"
        summary = "核查未发现问题。"

    return {
        "verdict": verdict,
        "counts": counts,
        "findings": [f.to_dict() for f in findings],
        "summary": summary,
    }
