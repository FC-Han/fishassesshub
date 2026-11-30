#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把一次评估的结果渲染成单文件 HTML。

为什么不用模板引擎：报告要能直接发给人看、双击打开、离线可读。
引入 Jinja2 只为了拼五个表格不划算，而且模板语法出错时的报错比
f-string 更难定位。这里全用 f-string + 一次性转义。

设计上只有一条硬规矩：**数字旁边必须有它的限制**。
任何从 `results` 里取出来的数值，渲染时都要经过 `_q()`，
它会把这个字段上挂着的 limitation 一起印出来。没有限制的数值不印。
"""

from __future__ import annotations

import html
import json
from datetime import datetime
from typing import Any

# --------------------------------------------------------------------------- #
# 措辞
# --------------------------------------------------------------------------- #
MODEL_LABEL = {
    "spict": "SPiCT（剩余产量模型，状态空间）",
    "dbsra": "DB-SRA（数据贫乏，耗竭率先验）",
    "lbspr": "LB-SPR（体长数据，相对捕捞死亡）",
    "sam": "SAM（年龄结构综合评估）",
    "wham": "WHAM（年龄结构综合评估）",
    "cmsypp": "CMSY++（数据贫乏，恢复力先验）",
}

STATUS_LABEL = {
    "ok": "已完成",
    "skipped": "未执行",
    "failed": "执行失败",
}

# 注册表里的验证等级是机器可读的，直接印给用户等于让他去查文档。
# 这两级的区别很关键：L1 只说明「软件能复现上游产物」，L2 才是
# 「在模拟-重估里通过统计检验」。混着看会把 L1 当成「准」。
VALIDATION_LABEL = {
    "l1_software_repro": "L1 软件复现",
    "l2_statistical_validated": "L2 统计验证",
    "not_tested": "未实测",
    "failed": "未通过",
}

LEVEL_STYLE = {
    "block": ("阻断", "#b42318", "#fef3f2"),
    "warn": ("需注意", "#b54708", "#fffaeb"),
    "info": ("参考", "#175cd3", "#eff8ff"),
}


def esc(v: Any) -> str:
    return html.escape(str(v), quote=True)


def fmt_num(v: Any, digits: int = 3) -> str:
    """数值格式化。None 一律显示为「无」，绝不显示为 0。"""
    if v is None:
        return "无"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, int):
        return f"{v:,}"
    if isinstance(v, float):
        if v != v:  # NaN
            return "无"
        if abs(v) >= 1e5 or (v != 0 and abs(v) < 1e-3):
            return f"{v:.{digits}e}"
        return f"{v:,.{digits}f}".rstrip("0").rstrip(".")
    return esc(v)


# --------------------------------------------------------------------------- #
# 限制索引：把 limitations 块压成 {json_pointer: [statement, ...]}
# --------------------------------------------------------------------------- #
def limitation_index(results: dict[str, Any]) -> dict[str, list[tuple[str, str]]]:
    """把 limitations 压成 {json_pointer: [(编号, 全文), ...]}。

    编号必须带出来：卡片上只放摘要，正文在下方限制章节，靠编号对得上。
    只放全文的后果是同一个字段挂三条限制时卡片被撑成一屏——人会直接跳过不看。
    """
    idx: dict[str, list[tuple[str, str]]] = {}
    lim = results.get("limitations") or {}
    for scope in ("run_scope", "model_scope"):
        for item in lim.get(scope) or []:
            lid = str(item.get("limitation_id") or "")
            stmt = item.get("statement") or ""
            for ptr in item.get("affected_fields") or []:
                idx.setdefault(ptr, []).append((lid, stmt))
    return idx


def _q(results: dict[str, Any], pointer: str, label: str, lim_idx: dict[str, list[tuple[str, str]]]) -> str:
    """渲染一个带限制的数值单元格。

    两个模型族返回的结构不一样，这里必须都接得住：
      · spict 走 stock_status.B_over_Bmsy + interval{lower,upper}，语义 confidence
      · dbsra 走 stock_status.depletion + interval{p025,p975}，语义 prior_quantile
    只认一套的后果是「报告里少了半张表」——而且不会报错，只是安静地少几个数。
    """
    node: Any = results
    for part in pointer.strip("/").split("/"):
        if not isinstance(node, dict) or part not in node:
            return ""
        node = node[part]
    if not isinstance(node, dict):
        return ""
    return quantity_card(node, pointer, label or node.get("name") or "", lim_idx)


def quantity_card(node: dict[str, Any], pointer: str, label: str,
                  lim_idx: dict[str, list[tuple[str, str]]]) -> str:
    value = node.get("value")
    unit = node.get("unit") or ""
    interval = node.get("interval") or {}

    shown = fmt_num(value)
    if shown == "无":
        return (
            f'<div class="q"><div class="q-k">{esc(label)}</div>'
            f'<div class="q-v muted">未产出</div></div>'
        )

    ci = ""
    if isinstance(interval, dict):
        # 两种区间形状：confidence 用 lower/upper，prior_quantile 用 p025/p975
        lo = interval.get("lower", interval.get("p025"))
        hi = interval.get("upper", interval.get("p975"))
        if lo is not None and hi is not None:
            sem = node.get("interval_semantics") or interval.get("semantics")
            tag = {"confidence": "名义区间", "prior_quantile": "先验分位",
                   "none": "无区间"}.get(sem, sem or "")
            # 先验分位数不是区间，覆盖率对它没有定义；写成「未校准」会误导成
            # 「本来该校准但没做到」，而它压根不是那个东西。
            suffix = ""
            if sem == "confidence":
                suffix = " · 未校准" if interval.get("calibrated") is False else ""
            elif sem == "prior_quantile":
                suffix = " · 非置信区间"
            ci = f'<div class="q-ci">{esc(tag)} {fmt_num(lo)} – {fmt_num(hi)}{esc(suffix)}</div>'

    # 卡片上只放编号 + 前 62 字摘要，全文在下方「本次数据触发的限制」章节。
    # 全放上去的后果是同一字段挂三条限制时卡片被撑成一屏，人会直接跳过——
    # 「写了但没人看」和「没写」在结果上是同一件事。
    #
    # 组级指针要继承：L04 挂在 /quantities/reference_points 上，约束的是整个
    # 参考点集合。只按字段精确匹配的话，MSY/Bmsy/Fmsy 三张卡下面一条限制都没有，
    # 而「参考点不确定性可达一个数量级」正是读这三个数时最该看到的话。
    notes = list(lim_idx.get(pointer) or [])
    parent = pointer.rsplit("/", 1)[0]
    if parent and parent != pointer:
        for item in lim_idx.get(parent) or []:
            if item not in notes:
                notes.append(item)
    note_html = "".join(
        f'<div class="q-note"><b>{esc(lid)}</b> {esc(stmt[:62])}{"…" if len(stmt) > 62 else ""}</div>'
        for lid, stmt in notes[:2]
    )
    return (
        f'<div class="q"><div class="q-k">{esc(label)}</div>'
        f'<div class="q-v">{shown}<span class="q-u">{esc(unit)}</span></div>'
        f"{ci}{note_html}</div>"
    )


GROUP_LABEL = {
    "stock_status": "资源状态",
    "reference_points": "参考点",
    "management": "管理量",
    "trend": "趋势",
}


def collect_cards(results: dict[str, Any], lim_idx: dict[str, list[tuple[str, str]]]) -> str:
    """按产物里真实存在的字段渲染，不按预设清单。

    预设清单的问题：模型换了，清单不会跟着变，于是少渲染的字段没有任何提示。
    这里遍历 quantities 的每个分组，凡是带 value 的节点都出一张卡。
    """
    groups: list[str] = []
    quantities = results.get("quantities") or {}
    # 分组顺序固定，避免 dict 顺序随实现漂移
    order = [k for k in GROUP_LABEL if k in quantities]
    order += [k for k in quantities if k not in GROUP_LABEL]
    for gkey in order:
        body = quantities.get(gkey)
        if not isinstance(body, dict):
            continue
        cards = []
        for ckey, node in body.items():
            if isinstance(node, dict) and "value" in node:
                cards.append(quantity_card(node, f"/quantities/{gkey}/{ckey}",
                                           node.get("name") or ckey, lim_idx))
        if cards:
            groups.append(
                f'<div class="qgroup"><div class="qg-t">{esc(GROUP_LABEL.get(gkey, gkey))}</div>'
                f'<div class="qc">{"".join(cards)}</div></div>'
            )
    return "".join(groups) or '<p class="muted small">该模型未产出可直接引用的数值。</p>'


# --------------------------------------------------------------------------- #
# 各区块
# --------------------------------------------------------------------------- #
def _section_input(bundle: dict[str, Any]) -> str:
    items = bundle.get("data_items") or {}
    rows = []
    for key, label in (("catch_series", "渔获时间序列"), ("abundance_index", "丰度指数")):
        if key in items:
            rows.append(
                f'<tr><td>{esc(label)}</td><td class="num">{items[key]}</td>'
                f'<td class="ok">已识别</td></tr>'
            )
    if not rows:
        rows.append('<tr><td colspan="3" class="muted">未识别到可用数据项</td></tr>')

    findings = bundle.get("findings") or []
    blocks = [f for f in findings if f.get("level") == "block"]
    warns = [f for f in findings if f.get("level") == "warn"]
    infos = [f for f in findings if f.get("level") == "info"]

    def finding_list(items_: list[dict], empty: str) -> str:
        if not items_:
            return f'<p class="muted small">{esc(empty)}</p>'
        lis = []
        for f in items_:
            tag, color, bg = LEVEL_STYLE.get(f.get("level"), ("参考", "#475467", "#f9fafb"))
            where = f'<span class="where">{esc(f["where"])}</span>' if f.get("where") else ""
            lis.append(
                f'<li><span class="tag" style="color:{color};background:{bg}">{esc(tag)}</span>'
                f'<code>{esc(f.get("code"))}</code> {esc(f.get("message"))}{where}</li>'
            )
        return "<ul class='findings'>" + "".join(lis) + "</ul>"

    return f"""
<section class="card">
  <h2><span class="idx">01</span>数据体检</h2>
  <p class="lead">只从内容判定，不看文件名。年限按「真正有观测的年数」计，不按跨度计。</p>
  <table class="tbl">
    <thead><tr><th>识别到的数据项</th><th class="num">有观测年数</th><th>状态</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
  <h3>阻断问题 · {len(blocks)}</h3>
  {finding_list(blocks, "无。数据结构可用。")}
  <h3>需要你确认的问题 · {len(warns)}</h3>
  {finding_list(warns, "无。")}
  {f'<h3>参考信息 · {len(infos)}</h3>' + finding_list(infos, "") if infos else ''}
</section>"""


def _section_selection(sel: dict[str, Any]) -> str:
    ready = sel.get("ready") or []
    cond = sel.get("conditional") or []
    bad = sel.get("infeasible") or []

    def table(items: list[dict], empty: str) -> str:
        if not items:
            return f'<p class="muted small">{esc(empty)}</p>'
        rows = []
        for r in items[:8]:
            reasons = "；".join(r.get("reasons") or []) or "数据与问题条件均满足"
            val = r.get("validation") or ""
            rows.append(
                f'<tr><td><code>{esc(r["model_id"])}</code></td>'
                f'<td class="small">{esc(MODEL_LABEL.get(r["model_id"], ""))}</td>'
                f'<td class="small muted">{esc(VALIDATION_LABEL.get(val, val or "—"))}</td>'
                f'<td class="small">{esc(reasons)}</td></tr>'
            )
        return (
            '<table class="tbl"><thead><tr><th>模型</th><th>方法</th>'
            '<th>验证等级</th><th>理由</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>'
        )

    # 不可行的一批动辄三四十条，做成表格会把三列文字挤成一条缝；
    # 这里只保留「模型 + 一句话原因」，一行一条，扫得动。
    bad_list = ""
    if bad:
        lis = ""
        # 折叠后不再截断：已经默认收起，不占首屏，就没有理由留住信息。
        # 只列 8 条 + 「另有 34 个见 json」，等于把查证工作推回给用户。
        for r in bad:
            reason = "；".join(r.get("reasons") or []) or "—"
            fixes = r.get("fixes") or []
            # 只报「缺什么」而不说「怎么补」，用户拿到的是一张错误清单而不是下一步。
            fix_html = (
                f'<em class="fix">→ {esc("；".join(fixes))}</em>' if fixes else ""
            )
            lis += (
                f'<li><code>{esc(r["model_id"])}</code>'
                f'<span>{esc(reason)}{fix_html}</span></li>'
            )
        # 默认折叠。42 条排开占掉整页三分之一，把「结果」挤到两屏之外——
        # 人翻两屏找不到结论就会关掉。「查得到」和「第一眼看到」要分开处理：
        # 这条清单是查证用的，不是结论。
        bad_list = (
            f'<details class="fold"><summary>{len(bad)} 个模型不可行，展开看原因与补齐方式</summary>'
            f'<ul class="badlist">{lis}</ul></details>'
        )
    else:
        bad_list = '<p class="muted small">无</p>'

    return f"""
<section class="card">
  <h2><span class="idx">02</span>模型选型</h2>
  <p class="lead">三档结论，不用总分。每条排除都给具体原因——总分一出现，「数据条件」就会悄悄变成「推荐结论」。</p>
  <h3>可以回答 · {len(ready)}</h3>
  {table(ready, "没有模型能同时满足你的数据和问题")}
  <h3>有条件回答 · {len(cond)}</h3>
  {table(cond, "无")}
  <h3 class="dim-h">不可行 · {len(bad)}</h3>
  {bad_list}
</section>"""


def render_diagnostics(diag: dict[str, Any]) -> str:
    """诊断表格。两个模型族的键名不同，都要接住：
      · spict  checks.{name}.passed
      · dbsra  items.{name}.pass + usable/accept_rate/failed_items
    键名对不上时静默跳过，结果是「诊断表空了但没人知道为什么」——
    所以这里对两种都显式处理，且认不出来时明确说认不出来。
    """
    items = diag.get("checks") or diag.get("items") or {}
    rows = []
    if isinstance(items, dict):
        for key, val in items.items():
            if not isinstance(val, dict):
                continue
            passed = val.get("passed", val.get("pass"))
            mark = "通过" if passed is True else ("不通过" if passed is False else "未判定")
            cls = "ok" if passed is True else ("bad" if passed is False else "muted")
            detail = val.get("detail")
            if detail is None:
                detail = val.get("value")
            if isinstance(detail, dict):
                detail = "；".join(f"{k}={fmt_num(v)}" for k, v in detail.items())
            elif isinstance(detail, (int, float)):
                detail = fmt_num(detail)
            crit = val.get("criterion")
            detail_txt = str(detail or "—")
            if crit:
                detail_txt += f"　（判据：{crit}）"
            rows.append(
                f'<tr><td><code>{esc(key)}</code></td><td class="{cls}">{esc(mark)}</td>'
                f'<td class="small">{esc(detail_txt)}</td></tr>'
            )
    table = (
        f'<table class="tbl"><thead><tr><th>诊断项</th><th>判定</th><th>细节</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        if rows else '<p class="muted small">该模型未产出可解析的诊断项。</p>'
    )

    head_bits = []
    if diag.get("usable") is not None:
        ok = diag["usable"] is True
        head_bits.append(
            f'<span class="kv">可用性 <b class="{"ok" if ok else "bad"}">'
            f'{"可用" if ok else "不可用"}</b></span>'
        )
    if diag.get("accept_rate") is not None:
        head_bits.append(f'<span class="kv">接受率 <b>{fmt_num(diag["accept_rate"])}</b></span>')
    failed = diag.get("failed_items") or []
    if failed:
        head_bits.append(
            f'<span class="kv">未通过 <b class="bad">{esc("、".join(map(str, failed)))}</b></span>'
        )
    if diag.get("elapsed_s") is not None:
        head_bits.append(f'<span class="kv">耗时 <b>{fmt_num(diag["elapsed_s"])}s</b></span>')

    head = f'<div class="kvbar">{"".join(head_bits)}</div>' if head_bits else ""
    note = diag.get("note") or ""
    note_html = f'<p class="small muted" style="margin:10px 0 0">{esc(note)}</p>' if note else ""
    return head + table + note_html


def _section_result(exec_block: dict[str, Any]) -> str:
    status = exec_block.get("status")
    model = exec_block.get("model_id") or "—"
    if status != "ok":
        reason = exec_block.get("reason") or exec_block.get("error") or "未执行"
        return f"""
<section class="card">
  <h2><span class="idx">04</span>评估结果</h2>
  <div class="notice warn">
    <strong>{esc(STATUS_LABEL.get(status, status))}</strong>
    <p>{esc(reason)}</p>
  </div>
  <p class="lead">没有产出数值，因此这里不提供任何结论。这是刻意的：跑不通就是跑不通，填一个看起来合理的数字比空着危险得多。</p>
</section>"""

    results = exec_block.get("results") or {}
    diag = exec_block.get("diagnostics") or {}
    lim_idx = limitation_index(results)
    cards_html = collect_cards(results, lim_idx)

    diag_html = render_diagnostics(diag)

    verdict = diag.get("verdict") or diag.get("status") or ""
    verdict_html = (
        f'<div class="notice {"warn" if verdict and verdict != "ok" else "info"}">'
        f'<strong>诊断结论</strong><p>{esc(diag.get("verdict_text") or verdict or "见下表")}</p></div>'
        if verdict else ""
    )

    # 限制清单
    lims = results.get("limitations") or {}
    run_scope = lims.get("run_scope") or []
    model_scope = lims.get("model_scope") or []
    interval = lims.get("interval_semantics") or {}

    def lim_list(items: list[dict]) -> str:
        if not items:
            return '<p class="muted small">无</p>'
        out = []
        for it in items:
            fields = "、".join(it.get("affected_fields") or []) or "（模型整体）"
            out.append(
                f'<li><strong>{esc(it.get("limitation_id"))}</strong> {esc(it.get("statement"))}'
                f'<div class="small muted">影响字段：{esc(fields)}</div></li>'
            )
        return "<ul class='lims'>" + "".join(out) + "</ul>"

    interval_html = ""
    if interval:
        interval_html = f"""
    <div class="notice info">
      <strong>区间语义</strong>
      <p>{esc(interval.get("label") or interval.get("semantics"))}</p>
      {"<p class='small'>禁止表述：" + esc("、".join(lims.get("must_not_say") or [])) + "</p>" if lims.get("must_not_say") else ""}
    </div>"""

    prov = results.get("provenance") or {}
    return f"""
<section class="card">
  <h2><span class="idx">04</span>评估结果</h2>
  <p class="lead">模型：<strong>{esc(MODEL_LABEL.get(model, model))}</strong>
     · 追踪号 <code>{esc(prov.get("trace_id") or "—")}</code>
     · 适配器 {esc(prov.get("adapter_version") or "—")}</p>
  <div class="qwrap">{cards_html}</div>
  {interval_html}
  {verdict_html}
  <h3>诊断</h3>
  {diag_html}
  <h3>本次数据触发的限制 · {len(run_scope)}</h3>
  {lim_list(run_scope)}
  <h3>模型固有边界 · {len(model_scope)}</h3>
  {lim_list(model_scope)}
</section>"""


def _section_provenance(exec_block: dict[str, Any], env: dict[str, Any] | None) -> str:
    artifact = exec_block.get("artifact") or {}
    rows = []
    if artifact:
        for k, v in artifact.items():
            rows.append(f'<tr><td><code>{esc(k)}</code></td><td class="small">{esc(v)}</td></tr>')
    if env:
        for k in ("rscript", "r_version", "spict_version", "private_lib"):
            if env.get(k):
                rows.append(f'<tr><td><code>{esc(k)}</code></td><td class="small">{esc(env[k])}</td></tr>')
    if not rows:
        return ""
    return f"""
<section class="card dim">
  <h2><span class="idx">06</span>可追溯信息</h2>
  <p class="lead">同一份输入 + 同一版本会落到同一个运行目录，可复用。删掉目录即可强制重算。</p>
  <table class="tbl compact"><tbody>{''.join(rows)}</tbody></table>
</section>"""


# --------------------------------------------------------------------------- #
# 主渲染
# --------------------------------------------------------------------------- #
CSS = """
:root{
  --bg:#f7f6f3; --card:#fffefb; --ink:#1a1a18; --ink2:#54534d; --ink3:#8a887f;
  --line:#e4e2db; --accent:#1f4b3f; --accent2:#2f6b57;
  --ok:#1f6b45; --bad:#b42318; --warn:#b54708;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:15px/1.65 -apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased}
code{font-family:"SF Mono",Consolas,"Courier New",monospace;font-size:.88em;
  background:#f0eee8;padding:.1em .38em;border-radius:3px;color:#3a3a34}
.wrap{max-width:960px;margin:0 auto;padding:44px 24px 72px}
header.top{margin-bottom:34px;padding-bottom:22px;border-bottom:2px solid var(--ink)}
header.top h1{margin:0 0 8px;font-size:27px;letter-spacing:-.4px;font-weight:650}
header.top .meta{color:var(--ink3);font-size:13px;display:flex;gap:16px;flex-wrap:wrap}
.card{background:var(--card);border:1px solid var(--line);border-radius:9px;
  padding:26px 28px;margin-bottom:20px;box-shadow:0 1px 2px rgba(20,20,18,.04)}
.card.dim{background:transparent;box-shadow:none}
h2{font-size:17px;margin:0 0 6px;display:flex;align-items:baseline;gap:11px;font-weight:640}
h2 .idx{font-size:11px;font-weight:700;letter-spacing:.8px;color:#fff;background:var(--accent);
  padding:3px 7px;border-radius:4px;font-family:monospace}
h3{font-size:13px;text-transform:uppercase;letter-spacing:.6px;color:var(--ink3);
  margin:24px 0 9px;font-weight:600}
.lead{color:var(--ink2);font-size:13.5px;margin:0 0 16px;max-width:74ch}
.small{font-size:12.5px}
.muted{color:var(--ink3)}
.tbl{width:100%;border-collapse:collapse;font-size:13.5px;margin:6px 0}
.tbl th{text-align:left;font-weight:600;font-size:11.5px;text-transform:uppercase;
  letter-spacing:.5px;color:var(--ink3);padding:7px 10px;border-bottom:1px solid var(--line)}
.tbl td{padding:8px 10px;border-bottom:1px solid #f0eee8;vertical-align:top}
.tbl tr:last-child td{border-bottom:none}
.tbl tr.grp td{background:#f4f2ec;font-size:11.5px;font-weight:700;letter-spacing:.5px;
  text-transform:uppercase;color:var(--ink2);padding:6px 10px}
.tbl.compact td{padding:5px 10px}
.num{text-align:right;font-variant-numeric:tabular-nums;font-family:monospace}
.ok{color:var(--ok);font-weight:600}
.bad{color:var(--bad);font-weight:600}
.qc{display:grid;grid-template-columns:repeat(auto-fit,minmax(158px,1fr));gap:12px;margin:10px 0 4px}
.qgroup{margin:14px 0}
.qg-t{font-size:11px;font-weight:700;letter-spacing:.7px;color:var(--accent);margin-bottom:2px}
.kvbar{display:flex;gap:18px;flex-wrap:wrap;font-size:12.5px;color:var(--ink2);
  padding:9px 13px;background:#faf9f5;border-radius:5px;margin:12px 0}
.kv b{font-variant-numeric:tabular-nums}
.q{background:#faf9f5;border:1px solid var(--line);border-left:3px solid var(--accent2);
  border-radius:6px;padding:13px 15px}
.q-k{font-size:11.5px;text-transform:uppercase;letter-spacing:.5px;color:var(--ink3);
  margin-bottom:5px;font-weight:600}
.q-v{font-size:23px;font-weight:650;font-variant-numeric:tabular-nums;letter-spacing:-.5px}
.q-u{font-size:12px;color:var(--ink3);margin-left:5px;font-weight:400;letter-spacing:0}
.q-ci{font-size:11.5px;color:var(--ink2);margin-top:4px;font-variant-numeric:tabular-nums}
.q-note{font-size:11px;color:var(--warn);margin-top:6px;line-height:1.45;
  padding-top:6px;border-top:1px dotted var(--line)}
.notice{border-radius:6px;padding:13px 16px;margin:14px 0;font-size:13.5px}
.notice strong{display:block;margin-bottom:3px;font-size:12px;text-transform:uppercase;letter-spacing:.5px}
.notice p{margin:0}
.notice.info{background:#eff6f3;border-left:3px solid var(--accent2)}
.notice.warn{background:#fdf6ec;border-left:3px solid var(--warn)}
.findings{list-style:none;padding:0;margin:0 0 6px}
.findings li{padding:7px 0 7px 0;border-bottom:1px solid #f4f2ec;font-size:13.5px;line-height:1.6}
.findings li:last-child{border-bottom:none}
.tag{font-size:10.5px;font-weight:700;padding:2px 6px;border-radius:3px;
  margin-right:8px;letter-spacing:.3px;vertical-align:1px}
.where{color:var(--ink3);font-size:11.5px;margin-left:8px}
.lims{list-style:none;padding:0;margin:0}
.lims li{padding:9px 0;border-bottom:1px solid #f4f2ec;font-size:13.5px;line-height:1.6}
.lims li:last-child{border-bottom:none}
.badlist{list-style:none;padding:0;margin:0}
.badlist li{display:flex;gap:12px;padding:5px 0;border-bottom:1px solid #f7f5f0;
  font-size:12.5px;line-height:1.55;align-items:baseline}
.badlist li:last-child{border-bottom:none}
.badlist li code{flex:0 0 118px;background:none;padding:0;font-weight:600;color:var(--ink2)}
.badlist li span{color:var(--ink3);flex:1}
.badlist li .fix{display:block;margin-top:2px;font-style:normal;color:var(--accent2);
  font-size:11.5px;font-weight:600}
.fold{margin:6px 0}
.fold summary{cursor:pointer;font-size:12.5px;color:var(--ink2);font-weight:600;
  padding:8px 12px;background:transparent;border-radius:5px;list-style:none;
  border:1px dashed var(--line);user-select:none;display:inline-block}
.fold summary::-webkit-details-marker{display:none}
.fold summary::before{content:"▸ ";color:var(--ink3);font-weight:400}
.fold[open] summary::before{content:"▾ "}
.fold summary:hover{border-color:var(--ink3);color:var(--ink)}
.fold[open] summary{margin-bottom:9px}
.fold .badlist{padding:0 12px}
.dim-h{color:#a9a79e}

/* 「为什么是它」与「这些数怎么读」 */
.whygrid{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin:8px 0 4px}
.whybox{background:#faf9f5;border:1px solid var(--line);border-radius:7px;padding:13px 15px}
.whybox h4{margin:0 0 8px;font-size:11px;letter-spacing:.6px;text-transform:uppercase;
  color:var(--ink3);font-weight:700}
.chk,.outs,.must,.reads{list-style:none;padding:0;margin:0}
.chk li{display:flex;justify-content:space-between;gap:10px;padding:4px 0;
  font-size:13px;border-bottom:1px solid #f2f0ea}
.chk li:last-child{border-bottom:none}
.chk li b{font-weight:500;color:var(--ink)}
.chk li span{color:var(--ink3);font-size:11.5px;white-space:nowrap}
.chk li b::before{content:"✓ ";color:var(--ok);font-weight:700}
.outs li{padding:3px 0;font-size:12.5px;color:var(--ink2);line-height:1.5}
.must li{padding:7px 0;font-size:13px;color:var(--ink2);line-height:1.6;
  border-bottom:1px solid #f4f2ec}
.must li:last-child{border-bottom:none}
.must li::before{content:"! ";color:var(--warn);font-weight:700}
.reads li{display:flex;gap:11px;padding:9px 0;border-bottom:1px solid #f4f2ec;
  font-size:13.5px;line-height:1.65;align-items:baseline}
.reads li:last-child{border-bottom:none}
.reads li b{flex:0 0 40px;font-size:10.5px;font-weight:700;letter-spacing:.4px;
  padding:2px 0;text-align:center;border-radius:3px;background:#f0eee8;color:var(--ink2)}
.reads li span{flex:1;color:var(--ink2)}
.reads li.r-judge b{background:#eef1f8;color:#2f4b8f}
.reads li.r-judge span{color:var(--ink)}
.reads li.r-combo b{background:#eef4ee;color:var(--ok)}
.reads li.r-derive b{background:#f3eefb;color:#6b4b9a}
.reads li.r-derive span{color:var(--ink2)}
.reads li.r-warn b{background:#fdf1e7;color:var(--warn)}
.reads li.r-concl b{background:#fbeae7;color:var(--bad)}
.reads li.r-concl span{font-weight:500;color:var(--ink)}

footer{color:var(--ink3);font-size:12px;text-align:center;margin-top:40px;line-height:1.9}
@media(max-width:640px){.wrap{padding:26px 14px 48px}.card{padding:20px 17px}
  .qc{grid-template-columns:1fr 1fr}.whygrid{grid-template-columns:1fr}}
"""


def _section_why(note: dict[str, Any]) -> str:
    """「为什么是这个模型」。

    这一节存在的理由：选型表只说了「谁可行」，没说「为什么在可行的那几个里挑它」。
    用户拿着报告去跟人解释时，最常被问的就是这一句。三个角必须都有：
    数据怎么对上、会得到什么、同档的别人为什么不行。
    """
    if not note.get("model_id"):
        return ""

    mid = note["model_id"]
    matched = note.get("matched") or []
    unused = note.get("unused") or []
    rivals = note.get("rivals") or []
    outs = note.get("will_output") or []
    must = note.get("must_read") or []
    stats = note.get("tier_stats") or {}

    chk = "".join(
        f'<li><b>{esc(m["item"])}</b><span>{esc(m["source"])}</span></li>' for m in matched
    ) or '<li class="muted">—</li>'

    out_html = "".join(f'<li>{esc(o)}</li>' for o in outs) or '<li class="muted">—</li>'

    prior_warn = ""
    if note.get("prior_driven"):
        prior_warn = (
            f'<div class="notice warn"><strong>这是先验驱动的结论</strong>'
            f'<p>{note.get("n_essential")} 项必需输入里有 {note.get("n_param")} 项靠命令行先验补足，'
            f'不是观测数据。结论随先验变——同一份渔获换一组先验，结果可以差几倍。</p></div>'
        )

    rival_rows = ""
    for r in rivals:
        cls = "ok" if r["verdict"] == "可跑但未选" else "bad"
        rival_rows += (
            f'<tr><td><code>{esc(r["model_id"])}</code></td>'
            f'<td class="small {cls}">{esc(r["verdict"])}</td>'
            f'<td class="small">{esc(r["reason"])}</td></tr>'
        )
    rival_tbl = (
        f'<table class="tbl compact"><thead><tr><th>同档模型</th><th>状态</th><th>为什么不是它</th></tr></thead>'
        f'<tbody>{rival_rows}</tbody></table>'
        if rival_rows else '<p class="muted small">本档位没有其它可执行模型。</p>'
    )

    stat_txt = ""
    if stats:
        parts = []
        for key, lbl in (("env_blocked", "被环境挡住"), ("blocked", "装好但结不出"),
                         ("native_build", "需本地编译未排"),
                         ("not_scheduled", "未排期"), ("param_module", "是参数模块"),
                         ("not_fit_model", "非拟合模型")):
            if stats.get(key):
                parts.append(f"{lbl} {stats[key]}")
        if parts:
            stat_txt = (f'<p class="muted small">同一数据档位里，还有 {esc("、".join(parts))} '
                        f'的模型未进入候选——不是它们不胜任，是当前跑不了。</p>')

    must_html = "".join(
        f'<li>{esc(m)}</li>' for m in must
    ) or '<li class="muted">档案未记录特别提示。</li>'

    unused_html = ""
    if unused:
        unused_html = (
            f'<div class="notice warn"><strong>你给了它用不上的数据</strong>'
            f'<p>{esc("、".join(unused))} 这个模型不吃。用不满就意味着这部分信息没有进入结论。</p></div>'
        )

    return f"""
<section class="card">
  <h2><span class="idx">03</span>为什么是 {esc(mid)}</h2>
  <p class="lead">数据档位 T{note.get("tier")}（{esc(note.get("tier_label") or "")}）。
  选择依据是「数据刚好够、且用到了你给的信息」，不是「综合评分最高」。</p>
  <div class="whygrid">
    <div class="whybox">
      <h4>它的必需输入，你这里的情况</h4>
      <ul class="chk">{chk}</ul>
    </div>
    <div class="whybox">
      <h4>跑完会给出</h4>
      <ul class="outs">{out_html}</ul>
    </div>
  </div>
  {prior_warn}{unused_html}
  <h3>同档位的其它模型</h3>
  {rival_tbl}
  {stat_txt}
  <h3>引用结论前必须知道</h3>
  <ul class="must">{must_html}</ul>
</section>"""


def _section_reading(notes: list[dict[str, str]]) -> str:
    """「这些数怎么读」——把数字翻译成判断，同时标出判断的可靠度。"""
    if not notes:
        return ""
    kind_cls = {"读法": "r-read", "判据": "r-judge", "组合": "r-combo",
                "推导": "r-derive", "警示": "r-warn", "结论": "r-concl", "提示": "r-read"}
    items = "".join(
        f'<li class="{kind_cls.get(n["kind"], "r-read")}">'
        f'<b>{esc(n["kind"])}</b><span>{esc(n["text"])}</span></li>'
        for n in notes
    )
    return f"""
<section class="card">
  <h2><span class="idx">05</span>这些数怎么读</h2>
  <p class="lead">同一个比值在不同模型里含义不同——B/B0 的分母是「未捕捞生物量」，
  B/Bmsy 的分母是「MSY 对应生物量」。两者不能直接比大小。</p>
  <ul class="reads">{items}</ul>
</section>"""


def render(payload: dict[str, Any]) -> str:
    bundle = payload.get("input") or {}
    selection = payload.get("selection") or {}
    exec_block = payload.get("executed") or {}
    env = payload.get("environment")
    explained = payload.get("explained") or {}
    generated = payload.get("generated_at") or datetime.now().isoformat(timespec="seconds")

    # 结论条：有结果才说结论，没结果就说没结果
    if exec_block.get("status") == "ok":
        model = MODEL_LABEL.get(exec_block.get("model_id"), exec_block.get("model_id"))
        verdict = exec_block.get("diagnostics", {}).get("verdict")
        head = (
            f'<div class="notice info"><strong>本次结论</strong>'
            f"<p>已用 {esc(model)} 完成评估。数值与它的限制在同一张卡片里，"
            f"请连同限制一起引用。{"诊断未全部通过，结论需降级使用。" if verdict and verdict != "ok" else ""}</p></div>"
        )
    else:
        head = ""

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>渔业资源评估报告</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <h1>渔业资源评估报告</h1>
    <div class="meta">
      <span>生成于 {esc(generated)}</span>
      <span>·</span>
      <span>{esc(payload.get("question_label") or "资源状态相对参考点")}</span>
    </div>
  </header>
  {head}
  {_section_input(bundle)}
  {_section_selection(selection)}
  {_section_why(explained.get("selection") or {})}
  {_section_result(exec_block)}
  {_section_reading(explained.get("result") or [])}
  {_section_provenance(exec_block, env)}
  <footer>
    本报告由 FishAssessHub 生成。所有数值附带来源与限制；<br>
    没有产出的项一律显示「无」，不以 0 或估计值代替。
  </footer>
</div>
</body>
</html>"""


def render_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)
