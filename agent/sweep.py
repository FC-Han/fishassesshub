# -*- coding: utf-8 -*-
"""敏感性扫描：把一个（或两个）参数扫一遍，看结论跟着怎么动。

为什么不是「自动调参」
----------------------
用户说「自动调整超参数」，听起来该是「跑到诊断通过为止」。在渔业资源评估里
这件事不能做：调 M 调到 B/Bmsy 好看，那个 M 就成了拟合出来的自由参数，而它
本来是先验。写进论文，审稿人一问「M 是怎么定的」就崩了。

所以这里做的是**正向**扫描：你给一组值，我逐个跑，把结果列出来给你看。
它回答的是「这个结论对 M 有多敏感」，不是「M 该取多少」。

三个交付
--------
1. 表：每一组参数一行，带上关键指标、是否跑通、诊断是否通过、耗时。
2. 图：横向是扫描值，纵向是指标，一个指标一条线。
3. 话：明说这是敏感度不是推荐值，并指出「结论翻转」发生在哪一段——
   那才是真正要写进报告的一句话。

边界
----
· 组数上限 MAX_RUNS：一组几十秒，十组就是十分钟。超了先问，不闷头跑。
· 某个点跑挂了不中止整轮：记下失败原因继续扫——「这个参数区间跑不出来」
  本身就是敏感性的一部分。
· 指标只取 headline 里已有的，不为凑数去算模型没产出的量。
"""

from __future__ import annotations

import csv
import re
import time
from pathlib import Path
from typing import Any

MAX_RUNS = 12
DEFAULT_STEPS = 5

# 「B/Bmsy」这类名字里带斜杠，做列名和标题都不方便，统一给个安全的短名。
_METRIC_ORDER = (
    "stock_status.B_over_Bmsy", "stock_status.F_over_Fmsy",
    "stock_status.depletion", "stock_status.B_over_B0",
    "biomass.ssb", "fishing.F",
)

_SPEC_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_\-]*)\s*=\s*(.+?)\s*$")


def parse_spec(raw: str) -> dict[str, Any]:
    """`dep=0.3:0.7` / `m=0.2,0.3,0.4` / `resilience=High,Medium,Low` → 值列表。

    冒号是「区间」，逗号是「明确列出」。区间默认 5 个点（含两端），
    写 `0.3:0.7:3` 就是 3 个点。为什么不默认多点：模型一次几十秒，
    11 个点的曲线和 5 个点在「趋势往哪走」这件事上没有区别。
    """
    m = _SPEC_RE.match(raw or "")
    if not m:
        raise ValueError(
            f"看不懂这组扫描：{raw!r}。写法是 名字=下限:上限（如 dep=0.3:0.7），"
            "或者 名字=值1,值2,值3（如 resilience=High,Medium,Low）")
    key, body = m.group(1), m.group(2).strip()

    if ":" in body:
        parts = [p.strip() for p in body.split(":")]
        if len(parts) not in (2, 3):
            raise ValueError(f"{raw!r} 的区间写法应为 下限:上限 或 下限:上限:点数")
        lo, hi = float(parts[0]), float(parts[1])
        n = int(parts[2]) if len(parts) == 3 else DEFAULT_STEPS
        if n < 2:
            raise ValueError(f"{raw!r} 的点数至少 2")
        if n > 10:
            raise ValueError(f"{raw!r} 的点数最多 10，再多就跑不完了")
        if lo >= hi:
            raise ValueError(f"{raw!r} 的下限要小于上限")
        step = (hi - lo) / (n - 1)
        vals: list[Any] = [round(lo + step * i, 6) for i in range(n)]
    else:
        vals = []
        for p in body.split(","):
            p = p.strip()
            if not p:
                continue
            try:
                vals.append(float(p))
            except ValueError:
                vals.append(p)          # 档位类（High/Medium/Low）原样留着
        if len(vals) < 2:
            raise ValueError(f"{raw!r} 至少给两个值，一个值扫不出敏感度")
    return {"key": key, "values": vals, "raw": raw}


def plan(specs: list[dict[str, Any]], *, max_runs: int = MAX_RUNS) -> list[dict[str, Any]]:
    """把若干组扫描展开成待跑的格子。两个参数是笛卡尔积，三个以上直接拒。"""
    if not specs:
        return []
    if len(specs) > 2:
        raise ValueError(
            f"一次最多扫两个参数（给了 {len(specs)} 个）。三个参数的组合数会爆炸，"
            "而且三维以上的表没人看得下去——先固定一个再扫")
    combos: list[dict[str, Any]] = [{}]
    for sp in specs:
        nxt: list[dict[str, Any]] = []
        for base in combos:
            for v in sp["values"]:
                d = dict(base)
                d[sp["key"]] = v
                nxt.append(d)
        combos = nxt
    if len(combos) > max_runs:
        raise ValueError(
            f"这组扫描要跑 {len(combos)} 次，超过上限 {max_runs}。"
            f"少给几个点（每个参数 3~4 个就够看趋势），或者用 --sweep-max 放宽")
    return combos


def _metric_map(outcome: Any) -> dict[str, float]:
    """从 headline 里取指标。取不到就返回空——不为凑数去算模型没给的量。"""
    got: dict[str, float] = {}
    for row in (getattr(outcome, "headline", None) or []):
        # 键名不统一：脚本产出写 label（lb1pr 的 lbsp_report.json），
        # 归一化之后变成 name / name_zh（cmsy 这批走 CLI 的直接是 name）。
        # 只认 label 的后果是——CLI 型模型的扫描表整列空白，一个指标都没有，
        # 图也画不出来，而每一格其实都算成功了。
        label = str(row.get("label") or row.get("name") or row.get("key")
                    or row.get("name_zh") or "")
        val = row.get("value")
        if not label or not isinstance(val, (int, float)):
            continue
        got[label] = float(val)
    return got


def _pick_metrics(rows: list[dict[str, Any]]) -> list[str]:
    """挑要画图的指标：优先常用状态量，其次按出现次数。最多 3 个。"""
    seen: dict[str, int] = {}
    for r in rows:
        for k in (r.get("metrics") or {}):
            seen[k] = seen.get(k, 0) + 1
    ordered = [k for k in _METRIC_ORDER if k in seen]
    ordered += [k for k, _ in sorted(seen.items(), key=lambda kv: -kv[1]) if k not in ordered]
    return ordered[:3]


def _short(label: str) -> str:
    return label.split(".")[-1].replace("_", " ")


def _plot(rows: list[dict[str, Any]], specs: list[dict[str, Any]],
          metrics: list[str], path: Path) -> bool:
    """画图。画不出来（没 matplotlib / 没有数值）就返回 False，不假装有图。

    x 轴有两种：数值（M 从 0.2 到 0.6）和档位（恢复力 Low/Medium/High）。
    早先只认数值，于是「恢复力 High/Low」的扫描画出一张空白图——
    数据都在，只是被 `isinstance(x, (int,float))` 全过滤掉了。
    档位图按出现顺序排位次，刻度显示原名。
    """
    if not rows or not metrics:
        return False
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return False

    xkey = specs[0]["key"]
    color_key = specs[1]["key"] if len(specs) > 1 else None

    # x 的取值：数值直接用；档位/文字按出现顺序排位次，画完再把名字贴回刻度。
    raw_x = [r.get(xkey) for r in rows]
    numeric_x = bool(raw_x) and all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                    for v in raw_x)
    order = list(dict.fromkeys(raw_x))
    pos = {v: i for i, v in enumerate(order)}

    def _x(val: Any) -> float | None:
        if numeric_x:
            return float(val) if isinstance(val, (int, float)) else None
        return float(pos.get(val)) if val in pos else None

    series: dict[Any, list[tuple[float, float]]] = {}
    for r in rows:
        x = _x(r.get(xkey))
        m = r.get("metrics") or {}
        if x is None:
            continue
        for met in metrics:
            if met not in m:
                continue
            key = (r.get(color_key), met) if color_key else met
            series.setdefault(key, []).append((x, m[met]))
    if not series:
        return False

    n = len(metrics)
    fig, axes = plt.subplots(1, n, figsize=(4.2 * n, 3.4), squeeze=False)
    for i, met in enumerate(metrics):
        ax = axes[0][i]
        for key, pts in series.items():
            if isinstance(key, tuple):
                if key[1] != met:
                    continue
                label = f"{color_key}={key[0]}"
            else:
                # 不按当前子图过滤的话，每个子图都会把三个指标全画一遍——
                # 那张图看着像「三条线三个指标」，其实每个框里都是同样三条。
                if key != met:
                    continue
                label = _short(met)
            pts = sorted(pts)
            ax.plot([p[0] for p in pts], [p[1] for p in pts], marker="o", ms=4, label=label)
        ax.set_xlabel(xkey)
        ax.set_ylabel(_short(met))
        ax.set_title(_short(met))
        ax.grid(alpha=0.25)
        if not numeric_x:
            ax.set_xticks(range(len(order)))
            ax.set_xticklabels([str(v) for v in order], fontsize=8)
        if color_key:
            ax.legend(fontsize=7, frameon=False)
    fig.suptitle("Sensitivity sweep (not a recommended value)", fontsize=9, color="#666")
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    return True


def _verdict(rows: list[dict[str, Any]], specs: list[dict[str, Any]],
             metrics: list[str]) -> str:
    """一句话说清「结论对哪个参数敏感」。这是整份扫描唯一值得写进报告的结论。"""
    if not rows or not metrics:
        return "没有可用的指标，判断不了敏感度。"
    xkey = specs[0]["key"]
    met = metrics[0]
    good = [r for r in rows if isinstance((r.get("metrics") or {}).get(met), (int, float))]
    if len(good) < 2:
        return f"只有 {len(good)} 个点跑出了 {met}，样本太少，判断不了敏感度。"
    vals = [r["metrics"][met] for r in good]
    xs = [r.get(xkey) for r in good]
    lo, hi = min(vals), max(vals)
    if lo == 0:
        return f"{met} 在 {len(good)} 个取值上从 {lo:g} 变到 {hi:g}，量级差异过大。"
    spread = (hi - lo) / abs(lo)
    msg = (f"{met} 在这组参数上从 {lo:.4g} 变到 {hi:.4g}（{xkey} {xs[vals.index(lo)]}→"
           f"{xs[vals.index(hi)]}），相对变化 {spread:.0%}。")
    # 1 是 B/Bmsy、F/Fmsy 这类「过没过线」的天然分界；跨过它就是结论翻转，
    # 比「变了多少」重要得多——报告里该写的是这句。
    if met.endswith("B_over_Bmsy") or met.endswith("F_over_Fmsy"):
        side = {(v > 1) for v in vals}
        if len(side) > 1:
            msg += f" 注意：这组取值里跨过了 1，结论会在「{met}>1」与「<1」之间翻转。"
    else:
        msg += " 参数取值区间内没有天然的分界线，所以只能说「敏感 / 不敏感」，不能说「结论翻转」。"
    return msg


def run(model_id: str, specs: list[dict[str, Any]], *, base_params: dict[str, Any] | None = None,
        catch: str | None = None, index: str | None = None, comp: str | None = None,
        data_dir: str | None = None, outdir: str | Path,
        timeout_s: float = 900.0, log: Any = None) -> dict[str, Any]:
    """逐格跑。返回 {rows, metrics, verdict, csv, png, html, spec}。

    某一格失败不中止：把失败原因记进那一行。参数区间跑不出来，本身就是结论。
    """
    from agent import repair

    combos = plan(specs)
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, Any]] = []
    started = time.monotonic()

    for i, combo in enumerate(combos, 1):
        params = dict(base_params or {})
        params.update(combo)
        res = repair.run(model_id, catch=catch, index=index, comp=comp,
                         data_dir=data_dir, params=params, outdir=out / f"{i:02d}",
                         timeout_s=timeout_s)
        row: dict[str, Any] = dict(combo)
        row.update({
            "n": i, "ok": bool(res.ok), "usable": bool(res.usable),
            "seconds": getattr(res, "seconds", 0.0),
            "metrics": _metric_map(res) if res.ok else {},
            "error": "" if res.ok else str(res.error or "")[:200],
            "failed": [str(x.get("check")) for x in (res.failed_checks or [])][:4],
        })
        rows.append(row)
        if callable(log):
            try:
                log(i, len(combos), combo, row)
            except Exception:
                pass

    metrics = _pick_metrics(rows)

    # 表：参数列在前，指标列在后，最后一列是「这一格能不能用」。
    keys = [s["key"] for s in specs]
    csv_path = out / "sweep.csv"
    with csv_path.open("w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(keys + metrics + ["usable", "seconds", "note"])
        for r in rows:
            note = r["error"] if not r["ok"] else ("诊断未通过: " + "、".join(r["failed"])
                                                   if r["failed"] else "")
            w.writerow([r.get(k) for k in keys]
                       + [r["metrics"].get(m) for m in metrics]
                       + [int(r["usable"]), r["seconds"], note])

    png = out / "sweep.png"
    has_png = _plot(rows, specs, metrics, png)
    verdict = _verdict(rows, specs, metrics)

    html = out / "sweep.html"
    html.write_text(_html(rows, specs, metrics, verdict, png if has_png else None),
                    encoding="utf-8")

    return {
        "model_id": model_id, "spec": [s["raw"] for s in specs],
        "rows": rows, "metrics": metrics, "verdict": verdict,
        "n_runs": len(rows), "n_ok": sum(1 for r in rows if r["ok"]),
        "n_usable": sum(1 for r in rows if r["usable"]),
        "csv": str(csv_path), "png": str(png) if has_png else "",
        "html": str(html), "seconds": round(time.monotonic() - started, 1),
    }


def _html(rows: list[dict[str, Any]], specs: list[dict[str, Any]], metrics: list[str],
          verdict: str, png: Path | None) -> str:
    import base64
    import html as _h

    keys = [s["key"] for s in specs]
    head = "".join(f"<th>{_h.escape(k)}</th>" for k in keys)
    head += "".join(f"<th>{_h.escape(_short(m))}</th>" for m in metrics)
    head += "<th>可用</th><th>秒</th>"
    body = []
    for r in rows:
        tds = "".join(f"<td>{_h.escape(str(r.get(k)))}</td>" for k in keys)
        for m in metrics:
            val = r["metrics"].get(m)
            tds += "<td>—</td>" if val is None else f"<td>{val:.4g}</td>"
        mark = "✓" if r["usable"] else ("!" if r["ok"] else "✗")
        tds += f"<td class='m'>{mark}</td><td>{r['seconds']:.1f}</td>"
        note = "" if r["ok"] else r["error"]
        body.append(f"<tr{' class=bad' if not r['ok'] else ''}>{tds}</tr>")
        if note:
            span = len(keys) + len(metrics) + 2
            body.append(f"<tr class=note><td colspan='{span}'>{_h.escape(note)}</td></tr>")
    img = ""
    if png and png.is_file():
        b64 = base64.b64encode(png.read_bytes()).decode()
        img = f'<img src="data:image/png;base64,{b64}" alt="sensitivity">'
    return f"""<!doctype html><html lang="zh"><meta charset="utf-8">
<title>敏感性扫描 · {_h.escape(str(specs[0]['raw']))}</title>
<style>
body{{font:14px/1.7 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif;margin:32px auto;max-width:960px;color:#1a1a1a}}
h1{{font-size:19px;margin:0 0 6px}} .sub{{color:#666;font-size:12px;margin-bottom:18px}}
.warn{{background:#fff8e6;border-left:3px solid #d9a227;padding:10px 14px;margin:16px 0;font-size:13px}}
.verdict{{background:#f4f8ff;border-left:3px solid #3b6fd4;padding:10px 14px;margin:16px 0}}
table{{border-collapse:collapse;width:100%;font-size:13px;margin-top:10px}}
th,td{{border-bottom:1px solid #e6e6e6;padding:6px 8px;text-align:right}}
th:first-child,td:first-child{{text-align:left}}
th{{background:#fafafa;font-weight:600}} .m{{text-align:center;font-weight:700}}
tr.bad td{{color:#a33}} tr.note td{{text-align:left;color:#888;font-size:12px;padding-top:0}}
img{{max-width:100%;margin:14px 0}}
</style>
<h1>敏感性扫描</h1>
<div class="sub">{_h.escape(str(specs[0]['raw']))}{'，' + _h.escape(str(specs[1]['raw'])) if len(specs) > 1 else ''}
 · {len(rows)} 组</div>
<div class="warn"><b>这是敏感度，不是推荐值。</b>扫描只回答「结论对这个参数有多敏感」，
不回答「这个参数该取多少」。选一个让诊断最好看的取值再报出去，等于用结果反选输入。</div>
<div class="verdict">{_h.escape(verdict)}</div>
{img}
<table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table>
</html>"""
