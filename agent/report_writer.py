# -*- coding: utf-8 -*-
"""把一轮对话写成一份可存档的 HTML。

为什么不复用 core/report.py：
  那个渲染器吃的是 assess.py 的 payload（input/selection/executed/explained），
  面向「做了评估」这一种情形。这里还要处理「只跑软件复现」「数据不合格就停」
  「只在问能力范围」——硬塞进旧模板会出现「结论」区块空着但样式还写着评估。

  两份报表并存不是重复，是两种用途：core/report.py 是单次评估的正式交付，
  这里是对话过程中的一份记录（含为什么这么答、哪一步停下的）。

一条纪律贯穿全文：**页面上不会出现任何 report 里没有的数字**。
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.contracts import Turn
from agent.tools import ITEM_ZH, humanize, load_exec

ROOT = Path(__file__).resolve().parents[1]

CSS = """
:root{
  --bg:#f7f8fa; --card:#fff; --ink:#1a1d21; --muted:#6b7280; --line:#e5e7eb;
  --accent:#1f6feb; --ok:#0f7b3f; --warn:#9a6700; --bad:#b42318; --code:#f3f4f6;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.7 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:940px;margin:0 auto;padding:32px 20px 64px}
header{margin-bottom:24px}
h1{font-size:22px;margin:0 0 6px;letter-spacing:-.2px}
.sub{color:var(--muted);font-size:13px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
  padding:18px 20px;margin:14px 0}
.card h2{font-size:14px;margin:0 0 12px;letter-spacing:.04em;text-transform:uppercase;
  color:var(--muted);font-weight:600}
dl{margin:0;display:grid;grid-template-columns:130px 1fr;gap:6px 14px}
dt{color:var(--muted);font-size:13px}
dd{margin:0}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line)}
th{color:var(--muted);font-weight:500;font-size:12px;text-transform:uppercase;letter-spacing:.04em}
td.num{font-variant-numeric:tabular-nums;font-weight:600}
.tag{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;
  border:1px solid var(--line);color:var(--muted)}
.tag.ok{color:var(--ok);border-color:#bfe3cd;background:#f2fbf5}
.tag.warn{color:var(--warn);border-color:#f0dca8;background:#fdf8ea}
.tag.bad{color:var(--bad);border-color:#f5c2bd;background:#fdf3f2}
.notice{border-left:3px solid var(--accent);background:#f2f6fd;padding:10px 14px;
  border-radius:0 8px 8px 0;font-size:14px;margin:12px 0}
.notice.warn{border-color:#d4a72c;background:#fdf8ea}
.notice b{display:block;margin-bottom:4px}
ul{margin:6px 0;padding-left:20px}
li{margin:3px 0}
pre{background:var(--code);padding:12px;border-radius:8px;overflow:auto;font-size:12px;
  line-height:1.5;max-height:360px}
details summary{cursor:pointer;color:var(--accent);font-size:13px;margin:8px 0}
.answer{white-space:pre-wrap;font-size:15px;line-height:1.75}
footer{color:var(--muted);font-size:12px;margin-top:32px;border-top:1px solid var(--line);
  padding-top:14px}

/* ---- 顶部概览：先把「能不能用、最关键的那个数是多少」摆在第一屏 ---- */
.hero{background:linear-gradient(135deg,#f2f6fd 0%,#f7f8fa 60%);border:1px solid var(--line);
  border-radius:14px;padding:20px 22px;margin:10px 0 18px}
.hero h2{margin:0 0 10px}
.verdict{display:inline-flex;align-items:center;gap:6px;font-size:13px;font-weight:600;
  padding:3px 11px;border-radius:999px;border:1px solid var(--line);background:#fff}
.verdict.ok{color:var(--ok);border-color:#bfe3cd;background:#f2fbf5}
.verdict.warn{color:var(--warn);border-color:#f0dca8;background:#fdf8ea}
.verdict.bad{color:var(--bad);border-color:#f5c2bd;background:#fdf3f2}
.verdict.muted{color:var(--muted)}
.big{display:grid;grid-template-columns:repeat(auto-fit,minmax(148px,1fr));gap:10px;margin:14px 0 6px}
.metric{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.metric .v{font-size:25px;font-weight:700;letter-spacing:-.6px;font-variant-numeric:tabular-nums;
  line-height:1.2}
.metric .l{font-size:12px;color:var(--muted);margin-top:3px}
.metric .ci{font-size:11px;color:var(--muted);margin-top:2px;font-variant-numeric:tabular-nums}
.lede{font-size:14px;color:#374151;margin:10px 0 0}

/* ---- 计划：一条竖直的时间线，状态用颜色区分 ---- */
.plan{list-style:none;padding:0;margin:0}
.plan li{display:grid;grid-template-columns:22px 1fr;gap:10px;padding:7px 0;
  border-bottom:1px dashed var(--line)}
.plan li:last-child{border-bottom:0}
.plan .dot{width:8px;height:8px;border-radius:50%;margin-top:8px;background:var(--line)}
.plan .done .dot{background:var(--ok)}
.plan .skipped .dot{background:#c7cbd1}
.plan .failed .dot{background:var(--bad)}
.plan .t{font-size:14px}
.plan .n{font-size:12px;color:var(--muted);margin-top:1px}
.plan .who{font-size:11px;color:var(--muted)}

/* ---- 自查发现：按严重度着色，证据折叠 ---- */
.finding{border-left:3px solid var(--accent);background:#f7f9fd;padding:10px 14px;
  border-radius:0 8px 8px 0;margin:9px 0;font-size:14px}
.finding.block{border-color:var(--bad);background:#fdf3f2}
.finding.warn{border-color:#d4a72c;background:#fdf8ea}
.finding.info{border-color:var(--accent);background:#f7f9fd}
.finding .fh{font-weight:600;margin-bottom:3px}
.finding .sev{font-size:11px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;
  margin-right:6px;opacity:.85}
.finding p{margin:4px 0;color:#374151}
.finding .act{color:var(--ink);font-size:13px}
.finding .act b{color:var(--muted);font-weight:600;margin-right:4px}
.finding details{margin-top:4px}
.finding pre{max-height:180px}

/* ---- 参数、量的表格 ---- */
.kv{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:6px 20px;
  font-size:14px}
.kv div{display:flex;justify-content:space-between;gap:10px;border-bottom:1px dotted var(--line);
  padding:4px 0}
.kv span{color:var(--muted)}
.kv b{font-variant-numeric:tabular-nums}
.ci{color:var(--muted);font-size:12px;font-variant-numeric:tabular-nums}
.chip{display:inline-block;padding:1px 8px;border-radius:6px;background:var(--code);
  font-size:12px;margin:2px 4px 2px 0;font-family:ui-monospace,Consolas,monospace}
@media (max-width:640px){
  .wrap{padding:20px 14px 48px}
  dl{grid-template-columns:1fr}
  .big{grid-template-columns:repeat(2,1fr)}
}
"""


def esc(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def fmt(v: Any) -> str:
    """按量级给有效数字。

    为什么不用统一小数位：渔获量的 4 位小数（7,915.4087）是假精度——数据本身的
    精度远达不到；而 B/Bmsy 这类比值又必须保留 3-4 位才有区分度。统一格式会把
    一边显得很准、一边丢掉信息。
    """
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float)):
        if v == 0:
            return "0"
        a = abs(v)
        if a >= 1e6:
            # 1.325e+06 这种科学计数法在中文报告里没法读，也没法和「MSY」对上。
            # 百万级的量本来就只能看数量级，用千分位整数就够了。
            return f"{v:,.0f}"
        if a < 1e-3:
            return f"{v:.3g}"
        if a >= 1e3:
            return f"{v:,.0f}"
        if a >= 100:
            return f"{v:,.1f}"
        if a >= 10:
            return f"{v:,.2f}".rstrip("0").rstrip(".")
        return f"{v:,.4f}".rstrip("0").rstrip(".")
    return str(v)


# 英文标签里反复出现、且中国人读起来别扭的片段。只做「看得懂」所需的替换，
# 不重写模型给的字段名——字段名要对得上原始报告，才能被复核。
_LABEL_FIX = [
    (" at last year", "（末年）"),
    (" at first year", "（首年）"),
    ("terminal", "末年"),
    ("ratio", ""),
]


def zh_label(s: Any) -> str:
    out = str(s or "")
    for a, b in _LABEL_FIX:
        out = out.replace(a, b)
    return out.strip()


def _unit(u: Any) -> str:
    """单位也要说人话。`ratio` 摆在一列数字后面，读者只能猜它是「比值」还是「比率」。"""
    s = str(u or "")
    table = {
        "ratio": "无量纲比值", "t": "吨", "1/time": "每年",
        "catch unit": "渔获单位", "catch unit/time": "渔获单位/年",
        "biomass": "生物量", "biomass/time": "生物量/年",
        "index": "指数值", "year": "年",
    }
    return table.get(s, s)


def _tidy(text: str) -> str:
    """把正文里的长小数收到 4 位。

    模型复述关键量时会把 1.24990827 原样抄进来，正文里看着像有八位精度，
    而卡片上写的是 1.2499——同一页两个数不一样，读者会以为哪边错了。
    这里只改显示精度，不改指哪一位：模型本来也不该给数据撑不起的位数。
    """
    def one(m: re.Match) -> str:
        try:
            v = float(m.group(0))
        except ValueError:
            return m.group(0)
        s = f"{v:.4f}".rstrip("0").rstrip(".")
        return s if s not in ("", "-") else m.group(0)

    return re.sub(r"-?\d+\.\d{5,}", one, text or "")


def _headline_table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return '<p class="sub">模型没有返回可展示的量。</p>'
    body = []
    for r in rows:
        name = zh_label(r.get("name") or r.get("label"))
        val = fmt(r.get("value"))
        ci = ""
        if r.get("lo") is not None and r.get("hi") is not None:
            ci = f"{fmt(r['lo'])} – {fmt(r['hi'])}"
        body.append(
            f"<tr><td>{esc(name)}</td><td class='num'>{esc(val)}</td>"
            f"<td class='sub'>{esc(ci)}</td><td class='sub'>{esc(_unit(r.get('unit')))}</td></tr>"
        )
    return ("<table><thead><tr><th>量</th><th>值</th><th>区间</th><th>单位</th></tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>")


def _data_card(turn: Turn) -> str:
    d = turn.data
    if d is None:
        return ""
    if not d.summary and not d.blocking:
        return ""
    tag = '<span class="tag ok">通过</span>' if d.ok else '<span class="tag bad">未通过</span>'
    rows = [f"<dt>检查结果</dt><dd>{tag}　{esc(d.summary)}</dd>"]
    if d.items:
        rows.append("<dt>识别到的数据项</dt><dd>"
                    + esc("、".join(f"{ITEM_ZH.get(k, k)}({v}年)" for k, v in d.items.items()))
                    + "</dd>")
    if d.blocking:
        rows.append("<dt>阻断项</dt><dd>" + "<br>".join(esc(x) for x in d.blocking[:6]) + "</dd>")
    if d.warnings:
        rows.append("<dt>需注意</dt><dd>" + "<br>".join(esc(x) for x in d.warnings[:5]) + "</dd>")
    return f'<div class="card"><h2>数据体检</h2><dl>{"".join(rows)}</dl></div>'


def _choice_card(turn: Turn) -> str:
    c = turn.choice
    if c is None:
        return ""
    if not c.ok:
        return (f'<div class="card"><h2>选型</h2><div class="notice warn">'
                f'<b>没有可执行的模型</b>{esc(c.why)}</div></div>')
    rows = [f"<dt>选中</dt><dd><b>{esc(c.model_id)}</b>　{esc(c.name or '')}</dd>",
            f"<dt>为什么</dt><dd>{esc(c.why)}</dd>"]
    if c.rejected:
        items = "".join(f"<li><b>{esc(r['model_id'])}</b>：{esc(humanize(r['reason'])[:140])}</li>"
                        for r in c.rejected[:6])
        rows.append(f"<dt>被排除</dt><dd><ul>{items}</ul></dd>")
    return f'<div class="card"><h2>选型依据</h2><dl>{"".join(rows)}</dl></div>'


def _result_card(turn: Turn) -> str:
    o = turn.outcome
    if o is None:
        return ""
    if not o.ok:
        return (f'<div class="card"><h2>执行</h2><div class="notice warn">'
                f'<b>{esc(o.model_id)} 未产出结果</b>{esc(o.error)}</div></div>')

    # 标签必须与「这份产物到底回答了什么」一致。rpath 这类质量平衡模型
    # 给的是整个生态系统的流量与平衡残差，它没有 B/Bmsy，也没有时间维度；
    # 把它标成「资源评估」会让人以为里面的总生物量是某种单种群的资源量。
    kind_map = {
        "software_repro": "软件复现",
        "ecosystem_model": "生态系统平衡",
        "index_model": "指数标准化",
        "data_query": "参数查询",
    }
    kind = kind_map.get(o.result_kind, "资源评估")
    tag_cls = "warn" if o.result_kind == "software_repro" else "ok"
    note = ""
    if o.result_kind == "software_repro":
        note = ('<div class="notice warn"><b>这不是对你数据的评估</b>'
                '这些量来自模型包内自带的示例数据集，只能说明本库跑得通这个模型，'
                '不能说明任何真实资源的状态。</div>')
    elif not o.usable:
        # 诊断不合格时整块换成警告，不摆表。摆出来就会被截图引用。
        tag_cls = "bad"
        fail = "".join(
            f"<li><b>{esc(f.get('check'))}</b>"
            # 只有存在判据时才加「：」。脚本自评送来的是一整句中文、没有
            # criterion，无条件拼会在句末留一个空冒号，恰好在最要紧那句话里。
            + (f"：{esc(f.get('criterion'))}" if f.get("criterion") else "")
            + (f"　实测 {esc(json.dumps(f.get('value'), ensure_ascii=False))}"
               if f.get("value") is not None else "")
            + "</li>"
            for f in o.failed_checks
        ) or "<li>（未给出具体项）</li>"
        # 台账里的保留意见：它不是这次跑出来的新情况，而是这个入口在实测里
        # 一贯如此。写进报表，读报告的人才知道「换个日期再跑一次」没有用。
        adv = turn.advisory or str(
            (((load_exec().get(o.model_id) or {}).get("data_entry") or {}).get("advisory")) or ""
        ).strip()
        adv_html = f'<br><br><b>台账里的保留意见</b>：{esc(adv)}' if adv else ""
        note = ('<div class="notice warn" style="border-color:#b42318;background:#fdf3f2">'
                '<b>诊断未通过，本页不展示关键量</b>'
                f'这个模型确实跑完了，但下面这些检查没过，点估计不可引用：<ul>{fail}</ul>'
                '未通过诊断仍被展示的数，最容易被当成结论抄走——所以这里一律不摆。'
                f'{adv_html}</div>')

    raw = ""
    if o.raw:
        raw = ("<details><summary>模型原始报告（未加工）</summary><pre>"
               + esc(json.dumps(o.raw, ensure_ascii=False, indent=2)[:12000])
               + "</pre></details>")

    return (f'<div class="card"><h2>结果 · {esc(o.model_id)} · '
            f'<span class="tag {tag_cls}">{kind}</span> · {o.seconds:.1f}s</h2>'
            f'{note}{"" if not o.usable else _headline_table(o.headline)}{raw}</div>')


def _trace_card(turn: Turn) -> str:
    steps = "".join(
        f"<li><b>{esc(s['role'])}</b> · {esc(s['act'])}"
        + (f"<br><span class='sub'>{esc(json.dumps(s['detail'], ensure_ascii=False)[:300])}</span>"
           if s.get("detail") is not None else "")
        + "</li>"
        for s in turn.steps
    )
    extra = ""
    if turn.outcome and turn.outcome.trace_id:
        extra = f"<dt>trace_id</dt><dd>{esc(turn.outcome.trace_id)}</dd>"
    return (f'<div class="card"><h2>这一步怎么来的</h2><ul>{steps}</ul>'
            f'<dl>{extra}</dl></div>')


_PLAN_ZH = {"pending": "未开始", "done": "完成", "skipped": "跳过", "failed": "失败"}
_SEV_ZH = {"block": "不能引用", "warn": "需注意", "info": "提示"}
_VERDICT = {
    "usable": ("结论可用", "ok"),
    "usable_with_caveats": ("可用，但有保留", "warn"),
    "not_usable": ("结论不可引用", "bad"),
    "not_run": ("这一轮没有执行模型", "muted"),
}


def _hero_card(turn: Turn) -> str:
    """第一屏：能不能用、最关键的那几个数、一句话结论。

    为什么单独做一块：原来报表第一屏是「你问的」。用户翻到报表是为了看结果，
    不是为了复习自己问过什么。判定与关键量必须先在眼前。
    """
    crit = turn.critique or {}
    v = str(crit.get("verdict") or "")
    if not v:
        return ""
    label, cls = _VERDICT.get(v, ("", "muted"))

    cells: list[str] = []
    o = turn.outcome
    # 只有「跑通且判定可用」才把数字顶到第一屏。不可引用时把数摆在最显眼处，
    # 等于用排版替它背书——这比不显示更危险。
    if o is not None and o.ok and o.usable:
        for h in (o.headline or [])[:4]:
            val = h.get("value")
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                continue
            name = zh_label(h.get("name_zh") or h.get("name") or h.get("label"))
            unit = _unit(h.get("unit"))
            # 单位放标签里，别贴着数字：「1.2499 无量纲比值」会被挤成两行，
            # 数字反而看不清。无量纲的干脆不写——比值本来就没有单位。
            if unit and unit != "无量纲比值":
                name = f"{name}（{unit}）"
            ci = ""
            if h.get("lo") is not None and h.get("hi") is not None:
                ci = f'<div class="ci">{fmt(h["lo"])} – {fmt(h["hi"])}</div>'
            cells.append(
                f'<div class="metric"><div class="v">{fmt(val)}</div>'
                f'<div class="l">{esc(name)}</div>{ci}</div>')

    big = f'<div class="big">{"".join(cells)}</div>' if cells else ""
    lede = esc(crit.get("summary") or "")
    if o is not None and o.ok:
        lede = (f'用 {esc(o.model_id)} 在 {o.seconds:.1f} 秒内跑完；'
                + (f'{len(o.headline)} 个关键量。' if o.headline else '但没有可引用的关键量。')
                + (f'　{lede}' if lede else ''))

    return (f'<div class="hero"><h2>结论概览</h2>'
            f'<span class="verdict {cls}">{esc(label)}</span>'
            f'{big}<p class="lede">{lede}</p></div>')


def _plan_card(turn: Turn) -> str:
    if not turn.plan:
        return ""
    rows = []
    for st in turn.plan:
        status = str(st.get("status") or "pending")
        note = st.get("note") or ""
        rows.append(
            f'<li class="{esc(status)}"><span class="dot"></span><div>'
            f'<div class="t">{esc(st.get("title"))}'
            f' <span class="who">· {esc(st.get("agent"))}</span></div>'
            f'<div class="n">{esc(_PLAN_ZH.get(status, status))}'
            f'{"：" + esc(note) if note else ""}</div></div></li>')
    done = sum(1 for x in turn.plan if x.get("status") == "done")
    return (f'<div class="card"><h2>执行计划 · {done}/{len(turn.plan)} 完成</h2>'
            f'<ul class="plan">{"".join(rows)}</ul></div>')


def _preprocess_card(turn: Turn) -> str:
    pre = turn.preprocess or {}
    items = pre.get("items") or []
    if not items:
        return ""
    blocks = []
    for it in items:
        if not it.get("ok"):
            blocks.append(
                f'<div class="finding block"><div class="fh">'
                f'{esc((it.get("source") or "").split("/")[-1])} 没能整理</div>'
                f'<p>{esc("；".join(it.get("blocking") or ["原因未知"]))}</p></div>')
            continue
        changes = it.get("changes") or []
        chips = "".join(f'<span class="chip">{esc(c)}</span>' for c in changes[:10])
        blocks.append(
            f'<div class="finding info"><div class="fh">'
            f'{esc((it.get("source") or "").split("/")[-1])} → '
            f'{esc((it.get("path") or "").split("/")[-1])}</div>'
            f'<p>{it.get("n_rows")} 行，{len(changes)} 处调整</p>{chips}</div>')
    return (f'<div class="card"><h2>数据整理</h2>{"".join(blocks)}'
            f'<p class="ci">原文件一个字节都没动；上面是本次用的副本。</p></div>')


def _critique_card(turn: Turn) -> str:
    crit = turn.critique or {}
    fs = crit.get("findings") or []
    if not fs:
        return ""
    blocks = []
    for f in fs:
        sev = str(f.get("severity") or "info")
        ev = f.get("evidence") or {}
        ev_html = (f'<details><summary>这条判断读的是哪些字段</summary>'
                   f'<pre>{esc(json.dumps(ev, ensure_ascii=False, indent=2))}</pre></details>'
                   if ev else "")
        act = (f'<p class="act"><b>怎么办</b>{esc(f.get("action"))}</p>'
               if f.get("action") else "")
        blocks.append(
            f'<div class="finding {esc(sev)}"><div class="fh">'
            f'<span class="sev">{esc(_SEV_ZH.get(sev, sev))}</span>{esc(f.get("title"))}</div>'
            f'<p>{esc(f.get("detail"))}</p>{act}{ev_html}</div>')
    return (f'<div class="card"><h2>自查 · {esc(crit.get("summary"))}</h2>'
            f'{"".join(blocks)}</div>')


def _param_card(plan: dict[str, Any] | None) -> str:
    """参数从哪来的。这一块缺了，读者没法判断「这个数是不是被某个手填值决定的」。"""
    plan = plan or {}
    use = plan.get("use") or {}
    infer = plan.get("infer") or {}
    rej = plan.get("reject") or []
    ask = plan.get("ask") or []
    if not (use or infer or rej or ask):
        return ""
    rows: list[str] = []
    if use:
        rows.append("<dt>用户给定</dt><dd>"
                    + "、".join(f"<b>{esc(k)}</b>={esc(fmt(v))}" for k, v in use.items())
                    + "</dd>")
    if isinstance(infer, dict) and infer:
        items = []
        for k, v in infer.items():
            why = ""
            if isinstance(v, dict):
                why = str(v.get("why") or v.get("source") or "")
                v = v.get("value")
            items.append(f"<b>{esc(k)}</b>={esc(fmt(v))}"
                         + (f"（{esc(why)}）" if why else ""))
        rows.append("<dt>从数据推断</dt><dd>" + "、".join(items) + "</dd>")
    if rej:
        items = "".join(
            f"<li><b>{esc(str(r.get('arg') or '').lstrip('-'))}</b>="
            f"{esc(fmt(r.get('value')))} 未采用：{esc(r.get('why'))}"
            + (f"　建议 {esc(r.get('suggestion'))}" if r.get("suggestion") else "")
            + "</li>" for r in rej[:6])
        rows.append(f"<dt>未采用的输入</dt><dd><ul>{items}</ul></dd>")
    if ask:
        items = "".join(f"<li>{esc(a.get('zh') or a.get('arg'))}"
                        + (f"：{esc(a.get('why'))}" if a.get("why") else "") + "</li>"
                        for a in ask[:6])
        rows.append(f"<dt>仍缺</dt><dd><ul>{items}</ul></dd>")
    return f'<div class="card"><h2>参数来源</h2><dl>{"".join(rows)}</dl></div>'


def _collab_card(history: list[dict[str, Any]] | None) -> str:
    """谁做了什么、为什么。这是多智能体模式与固定流程最直观的区别。"""
    hs = history or []
    if not hs:
        return ""
    rows = "".join(
        f'<li class="done"><span class="dot"></span><div>'
        f'<div class="t">{esc(h.get("agent"))} <span class="who">· {esc(h.get("action"))}</span></div>'
        + (f'<div class="n">{esc(str(h.get("reason") or "")[:220])}</div>'
           if h.get("reason") else "")
        + "</div></li>"
        for h in hs
    )
    who = len({str(h.get("agent")) for h in hs})
    return (f'<div class="card"><h2>智能体协作 · {who} 个角色 · {len(hs)} 步</h2>'
            f'<ul class="plan">{rows}</ul>'
            f'<p class="ci">每一步都由对应角色自己判断，规划智能体决定下一步是谁；'
            f'不是固定顺序。</p></div>')


def _write_html(turn: Turn, path: str | Path | None = None, *,
                collab: list[dict[str, Any]] | None = None,
                meta: dict[str, Any] | None = None,
                param_plan: dict[str, Any] | None = None) -> Path:
    now = datetime.now()
    if path is None:
        outdir = ROOT / "agent" / "reports"
        outdir.mkdir(parents=True, exist_ok=True)
        path = outdir / f"{now.strftime('%Y%m%d-%H%M%S')}.html"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    meta = meta or {}
    title = str(meta.get("title") or "模型评估对话记录").strip()
    summary = str(meta.get("summary") or "").strip()
    em = [str(x) for x in (meta.get("emphasis") or []) if str(x).strip()][:6]
    summary_html = ""
    if summary or em:
        lis = "".join(f"<li>{esc(_tidy(x))}</li>" for x in em)
        summary_html = (
            '<div class="card"><h2>摘要</h2>'
            + (f'<div class="answer">{esc(_tidy(summary))}</div>' if summary else "")
            + (f'<div class="notice warn" style="margin-top:12px"><b>请先看这几条</b>'
               f'<ul>{lis}</ul></div>' if lis else "")
            + "</div>")

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)} · {esc(now.strftime('%Y-%m-%d %H:%M'))}</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<header>
  <h1>{esc(title)}</h1>
  <div class="sub">{esc(now.strftime('%Y-%m-%d %H:%M:%S'))}　·　FishAssessHub
    {('　·　' + esc(meta.get("audience"))) if meta.get("audience") else ''}</div>
</header>

{_hero_card(turn)}
{summary_html}

<div class="card"><h2>你问的</h2>
  <div class="answer">{esc(turn.user_text)}</div>
</div>

<div class="card"><h2>答复</h2>
  <div class="answer">{esc(_tidy(turn.reply))}</div>
</div>

{_data_card(turn)}
{_plan_card(turn)}
{_preprocess_card(turn)}
{_choice_card(turn)}
{_param_card(param_plan)}
{_result_card(turn)}
{_critique_card(turn)}
{_collab_card(collab)}
{_trace_card(turn)}

<footer>
  本页所有数字取自模型输出或工具检查结果，未经润色。判断结论是否可用，请连同
  「数据体检」与「选型依据」一起看——结论成立的前提是数据成立。<br>
  生成于 {esc(now.isoformat(timespec='seconds'))}
</footer>
</div></body></html>"""

    path.write_text(doc, encoding="utf-8")
    return path


def write_html(turn: Turn, path: str | Path | None = None) -> Path:
    return _write_html(turn, path)
