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
from datetime import datetime
from pathlib import Path
from typing import Any

from agent.contracts import Turn
from agent.tools import ITEM_ZH, humanize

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
        if a >= 1e6 or a < 1e-3:
            return f"{v:.4g}"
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

    kind = "软件复现" if o.result_kind == "software_repro" else "资源评估"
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
            f"<li><b>{esc(f.get('check'))}</b>：{esc(f.get('criterion') or '')}"
            + (f"　实测 {esc(json.dumps(f.get('value'), ensure_ascii=False))}"
               if f.get("value") is not None else "")
            + "</li>"
            for f in o.failed_checks
        ) or "<li>（未给出具体项）</li>"
        note = ('<div class="notice warn" style="border-color:#b42318;background:#fdf3f2">'
                '<b>诊断未通过，本页不展示关键量</b>'
                f'这个模型确实跑完了，但下面这些检查没过，点估计不可引用：<ul>{fail}</ul>'
                '未通过诊断仍被展示的数，最容易被当成结论抄走——所以这里一律不摆。</div>')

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


def write_html(turn: Turn, path: str | Path | None = None) -> Path:
    now = datetime.now()
    if path is None:
        outdir = ROOT / "agent" / "reports"
        outdir.mkdir(parents=True, exist_ok=True)
        path = outdir / f"{now.strftime('%Y%m%d-%H%M%S')}.html"
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>模型评估对话记录 · {esc(now.strftime('%Y-%m-%d %H:%M'))}</title>
<style>{CSS}</style></head>
<body><div class="wrap">
<header>
  <h1>模型评估对话记录</h1>
  <div class="sub">{esc(now.strftime('%Y-%m-%d %H:%M:%S'))}　·　FishAssessHub</div>
</header>

<div class="card"><h2>你问的</h2>
  <div class="answer">{esc(turn.user_text)}</div>
</div>

<div class="card"><h2>答复</h2>
  <div class="answer">{esc(turn.reply)}</div>
</div>

{_data_card(turn)}
{_choice_card(turn)}
{_result_card(turn)}
{_trace_card(turn)}

<footer>
  本页所有数字取自模型输出或工具检查结果，未经润色。判断结论是否可用，请连同
  「数据体检」与「选型依据」一起看——结论成立的前提是数据成立。<br>
  生成于 {esc(now.isoformat(timespec='seconds'))}
</footer>
</div></body></html>"""

    path.write_text(doc, encoding="utf-8")
    return path
