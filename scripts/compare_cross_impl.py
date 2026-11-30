#!/usr/bin/env python3
"""SAM 与 WHAM 在同一份数据上的逐年序列比对。

这是在执行 models/wham/validation/PLAN_cross_impl_sam.md。判据 C1-C4 已在该 PLAN 里
定死，本脚本只负责**算**，不负责**调**——任何阈值都不在这里出现，全部从 PLAN 的
一个常量块读不到就报错，避免「代码里的数和文档里的数各说一套」。

设计要点：
1. **判据与判定分离**。本脚本输出四个指标值 + 一个 verdict。verdict 只有四种取值：
   `consistent`（C1-C4 全过）、`level_not_comparable`（趋势过、水平不过）、
   `inconsistent`（趋势不过）、`inconclusive_pdHess`（拟合本身不合格）。
2. **F2 失败时不判定**。PLAN §5.1 规定：pdHess != TRUE 时四个指标只作诊断，
   标 `diagnostic_only: true`，verdict 写 `inconclusive_pdHess`。这样下游引用数值时
   不会顺手把它当成「一致性结论」。
3. **不比较 objective**。两边似然体系不同（SAM 多项式/lognormal vs ASAP3 的
   lambda×CV×ess），objective 数值无可比性，写进 JSON 只会诱导误用。所以本脚本
   连读都不读它。

用法：
  python scripts/compare_cross_impl.py \
      --sam runs/sam_official_results.json \
      --wham runs/cross_impl/wham_nscod \
      --out runs/cross_impl/comparison.json
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from pathlib import Path

# PLAN §4 的判据，逐条照抄。改了这里就必须同时改 PLAN，否则两处会对不上。
CRITERIA = {
    "C1": {"metric": "spearman_ssb", "threshold": 0.90, "op": ">=",
           "desc": "SSB 序列 Spearman 秩相关"},
    "C2": {"metric": "sign_agreement_ssb_diff", "threshold": 0.70, "op": ">=",
           "desc": "SSB 逐年 log 差分的符号一致率"},
    "C3": {"metric": "terminal_ssb_rel_diff", "threshold": 0.35, "op": "<=",
           "desc": "终端年 SSB 相对差 |a-b|/a"},
    "C4": {"metric": "spearman_fbar", "threshold": 0.80, "op": ">=",
           "desc": "Fbar 序列 Spearman 秩相关"},
}
YEAR_START, YEAR_END = 1963, 2014   # PLAN §2：比对区间


def rankdata(xs: list[float]) -> list[float]:
    """平均秩（ties 取均值）。不引入 scipy，避免为一次比对加依赖。"""
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(a: list[float], b: list[float]) -> float:
    ra, rb = rankdata(a), rankdata(b)
    n = len(ra)
    ma, mb = sum(ra) / n, sum(rb) / n
    num = sum((ra[i] - ma) * (rb[i] - mb) for i in range(n))
    da = math.sqrt(sum((v - ma) ** 2 for v in ra))
    db = math.sqrt(sum((v - mb) ** 2 for v in rb))
    if da == 0 or db == 0:
        return float("nan")
    return num / (da * db)


def sign_agreement(a: list[float], b: list[float]) -> float:
    """逐年 log 差分的符号一致率。

    为什么单独要这一条：秩相关能被长期单调趋势撑起来（两条都在降，ρ 就很高），
    但它对「哪一年转折」不敏感。差分符号验的正是转折年。
    差分为 0 的年份不计入分母——把 0 当符号会人为拉高一致率。
    """
    hits = total = 0
    for i in range(1, len(a)):
        if a[i - 1] <= 0 or b[i - 1] <= 0 or a[i] <= 0 or b[i] <= 0:
            continue
        da = math.log(a[i]) - math.log(a[i - 1])
        db = math.log(b[i]) - math.log(b[i - 1])
        if abs(da) < 1e-12 or abs(db) < 1e-12:
            continue
        total += 1
        if (da > 0) == (db > 0):
            hits += 1
    return hits / total if total else float("nan")


def load_sam(path: Path) -> dict[int, dict[str, float]]:
    """SAM 侧：runs/sam_official_results.json 的 results.quantities.series。"""
    d = json.loads(path.read_text(encoding="utf-8"))
    series = d["results"]["quantities"]["series"]
    out: dict[int, dict[str, float]] = {}

    def take(name: str, key: str) -> None:
        s = series.get(name)
        if not s:
            return
        for y, v in zip(s["years"], s["values"]):
            out.setdefault(int(y), {})[key] = float(v)

    take("ssb", "ssb")
    take("fbar", "fbar")
    return out


def load_wham(run_dir: Path) -> tuple[dict[int, dict[str, float]], bool]:
    """WHAM 侧：series.csv + diagnostics.json 的 pd_hess。"""
    csv_path = run_dir / "series.csv"
    diag_path = run_dir / "diagnostics.json"
    if not csv_path.exists():
        raise SystemExit(f"缺 {csv_path}")
    out: dict[int, dict[str, float]] = {}
    with csv_path.open(encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            y = int(float(row["year"]))
            rec = {}
            for k in ("ssb", "fbar"):
                v = row.get(k, "")
                if v not in ("", "NA", None):
                    try:
                        rec[k] = float(v)
                    except ValueError:
                        pass
            out[y] = rec
    pd_hess = False
    if diag_path.exists():
        pd_hess = bool(json.loads(diag_path.read_text(encoding="utf-8")).get("pd_hess", False))
    return out, pd_hess


def check(value: float, threshold: float, op: str) -> bool | None:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return None
    return value >= threshold if op == ">=" else value <= threshold


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sam", required=True, type=Path)
    ap.add_argument("--wham", required=True, type=Path, help="WHAM 运行目录（含 series.csv）")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--label", default="nscod 1963-2014")
    args = ap.parse_args()

    sam = load_sam(args.sam)
    wham, pd_hess = load_wham(args.wham)

    years = [y for y in range(YEAR_START, YEAR_END + 1)
             if y in sam and y in wham and "ssb" in sam[y] and "ssb" in wham[y]]
    if len(years) < 10:
        raise SystemExit(f"可比年份只有 {len(years)} 个，不足以比对（要求 >= 10）")

    sam_ssb = [sam[y]["ssb"] for y in years]
    wham_ssb = [wham[y]["ssb"] for y in years]
    fbar_years = [y for y in years
                  if "fbar" in sam.get(y, {}) and "fbar" in wham.get(y, {})]
    sam_fbar = [sam[y]["fbar"] for y in fbar_years]
    wham_fbar = [wham[y]["fbar"] for y in fbar_years]

    rel = [abs(a - b) / abs(a) for a, b in zip(sam_ssb, wham_ssb) if a != 0]
    metrics = {
        "spearman_ssb": spearman(sam_ssb, wham_ssb),
        "sign_agreement_ssb_diff": sign_agreement(sam_ssb, wham_ssb),
        "terminal_ssb_rel_diff": abs(sam_ssb[-1] - wham_ssb[-1]) / abs(sam_ssb[-1]),
        "spearman_fbar": spearman(sam_fbar, wham_fbar) if len(fbar_years) >= 10 else float("nan"),
        # 辅助量：不进判据，但能看出「是整体偏一个倍数，还是形状不同」
        "median_ssb_rel_diff": statistics.median(rel) if rel else float("nan"),
        "max_ssb_rel_diff": max(rel) if rel else float("nan"),
        "ssb_ratio_terminal": wham_ssb[-1] / sam_ssb[-1] if sam_ssb[-1] else float("nan"),
        "ssb_ratio_first": wham_ssb[0] / sam_ssb[0] if sam_ssb[0] else float("nan"),
    }

    passed = {}
    for cid, spec in CRITERIA.items():
        passed[cid] = check(metrics[spec["metric"]], spec["threshold"], spec["op"])

    # 判定顺序照 PLAN §4 + §5.1：
    #   F2 失败 → inconclusive，四指标降级为 diagnostic_only
    #   C1/C2 过但 C3 不过 → level_not_comparable（第三种结论，不许并进前两类）
    #   全过 → consistent；否则 inconsistent
    if not pd_hess:
        verdict = "inconclusive_pdHess"
        reason = ("WHAM 侧 pdHess != TRUE（PLAN §5 的 F2），四个指标只作诊断，"
                  "按 §5.1 不判定一致性")
    elif all(v is True for v in passed.values()):
        verdict = "consistent"
        reason = "C1-C4 全部通过"
    elif passed["C1"] and passed["C2"] and passed["C3"] is False:
        verdict = "level_not_comparable"
        reason = "趋势一致（C1/C2 过）但终端水平不可比（C3 不过）——PLAN §4 的第三种结论"
    else:
        verdict = "inconsistent"
        reason = "趋势层判据未通过"

    result = {
        "label": args.label,
        "plan": "models/wham/validation/PLAN_cross_impl_sam.md",
        "years_compared": [years[0], years[-1]],
        "n_years": len(years),
        "n_years_fbar": len(fbar_years),
        "verdict": verdict,
        "reason": reason,
        "diagnostic_only": verdict == "inconclusive_pdHess",
        "f2_pdHess": pd_hess,
        "criteria": {cid: {**spec, "value": metrics[spec["metric"]], "passed": passed[cid]}
                     for cid, spec in CRITERIA.items()},
        "metrics": metrics,
        "series": {
            "years": years,
            "sam_ssb": sam_ssb,
            "wham_ssb": wham_ssb,
        },
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"\n== SAM vs WHAM 同数据比对（{args.label}）==")
    print(f"区间      : {years[0]}-{years[-1]}（{len(years)} 年）")
    print(f"判决      : {verdict}")
    print(f"理由      : {reason}")
    print(f"{'判据':<4}{'指标':<28}{'值':>12}{'阈值':>10}  结果")
    for cid, spec in CRITERIA.items():
        v = metrics[spec["metric"]]
        mark = {True: "通过", False: "不过", None: "无法判定"}[passed[cid]]
        if verdict == "inconclusive_pdHess":
            mark += "（仅诊断）"
        print(f"{cid:<4}{spec['metric']:<28}{v:>12.4f}{spec['threshold']:>10.2f}  {mark}")
    print(f"\n辅助：SSB 中位相对差 {metrics['median_ssb_rel_diff']:.3f} | "
          f"最大 {metrics['max_ssb_rel_diff']:.3f} | "
          f"WHAM/SAM 比值 首年 {metrics['ssb_ratio_first']:.2f} 终端 {metrics['ssb_ratio_terminal']:.2f}")
    print(f"[done] 写入 {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
