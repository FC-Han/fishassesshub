"""汇总 SAM 正演的区间覆盖率，并按预注册门槛给出判定。

为什么判定必须写在代码里
------------------------
`models/sam/validation/forward/PLAN.md` §7 的门槛（覆盖率 ≥ 0.90、二项检验 p ≥ 0.01、
点估计中位偏差 ≤ 0.10）是在跑之前写死的。判定逻辑同样写死在这里，而不是跑完由人
对着数字说「差不多算通过」——否则门槛等于没有。

两个必须一起报的数字
--------------------
`pdHess = FALSE` 的样本在覆盖率里**剔除**（伪逆算出的区间不是区间），同时必须在
C3 里计数。只报覆盖率不报剔除比例，等于用「删掉不合格样本」换一个好看的覆盖率。

用法:
    python scripts/summarize_sam_coverage.py models/sam/validation/evidence/forward_harness
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path

# --- 预注册门槛（PLAN.md §7），写死，不从命令行传 ---------------------------
GATE_COVERAGE = 0.90          # C1/C2 的下界
GATE_P = 0.01                 # 二项检验（H0: p = 0.9545）单侧 p 的下界
GATE_PDHESS = 0.95            # C3
GATE_ABS_MEDIAN_LOG = 0.10    # C4
NOMINAL = 0.9545              # tableit.sam 用 y ± 2 sd，正态下覆盖 0.9545


def wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - h) / d, (c + h) / d


def binom_cdf_le(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p)。"""
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def load_cases(root: Path) -> list[dict]:
    """读主文件与所有分片；同一 (Fbase, seed, rep) 只保留一份。"""
    files = sorted(root.glob("coverage*.json"))
    if not files:
        sys.exit(f"没有找到 {root}/coverage*.json")
    seen: dict[tuple, dict] = {}
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        for c in d.get("cases", []):
            if c is None:
                continue
            seen[(c["Fbase"], c["seed"])] = c
    return [seen[k] for k in sorted(seen)]


def summarize(cases: list[dict]) -> dict:
    n_total = len(cases)
    ok = [c for c in cases if "error" not in c]
    usable = [c for c in ok if c.get("pd_hess") is True and c.get("convergence") == 0]

    def cov(rows: list[dict], key: str) -> tuple[int, int, float]:
        k = sum(1 for c in rows if c.get(key) is True)
        n = len(rows)
        return k, n, (k / n if n else float("nan"))

    out = {"n_total": n_total, "n_error": n_total - len(ok),
           "n_pdhess_ok": len(usable),
           "frac_pdhess_ok": len(usable) / n_total if n_total else float("nan"),
           "by_scenario": {}, "pooled": {}}

    for sc in sorted({c["Fbase"] for c in usable}):
        rows = [c for c in usable if c["Fbase"] == sc]
        k1, n1, p1 = cov(rows, "ssb_covered")
        k2, _, p2 = cov(rows, "fbar_covered")
        out["by_scenario"][str(sc)] = {
            "n": n1, "ssb_covered": k1, "ssb_rate": p1, "ssb_wilson": wilson(k1, n1),
            "fbar_covered": k2, "fbar_rate": p2,
            "ssb_ratio_median": statistics.median([c["ssb_ratio"] for c in rows]) if rows else float("nan"),
            "fbar_ratio_median": statistics.median([c["fbar_ratio"] for c in rows]) if rows else float("nan"),
        }

    for name, key in (("ssb", "ssb_covered"), ("fbar", "fbar_covered")):
        k, n, p = cov(usable, key)
        out["pooled"][name] = {"k": k, "n": n, "rate": p, "wilson": wilson(k, n),
                               "p_value_le": binom_cdf_le(k, n, NOMINAL) if n else float("nan")}

    logs = [math.log(c["ssb_ratio"]) for c in usable if c.get("ssb_ratio")]
    out["pooled"]["ssb_median_log_ratio"] = statistics.median(logs) if logs else float("nan")
    widths = [2 * c["ssb_terminal"]["sd_log"] for c in usable if c.get("ssb_terminal")]
    out["pooled"]["ssb_median_width_log"] = statistics.median(widths) if widths else float("nan")
    return out


def verdicts(s: dict) -> list[tuple[str, str, bool]]:
    v = []
    ssb, fbar = s["pooled"]["ssb"], s["pooled"]["fbar"]
    v.append(("C1", f"终端 SSB 覆盖率 {ssb['rate']:.3f} (n={ssb['n']})，"
                    f"二项 p={ssb['p_value_le']:.4f}",
              ssb["rate"] >= GATE_COVERAGE and ssb["p_value_le"] >= GATE_P))
    v.append(("C2", f"终端 Fbar 覆盖率 {fbar['rate']:.3f} (n={fbar['n']})，"
                    f"二项 p={fbar['p_value_le']:.4f}",
              fbar["rate"] >= GATE_COVERAGE and fbar["p_value_le"] >= GATE_P))
    v.append(("C3", f"pdHess 且 conv=0 比例 {s['frac_pdhess_ok']:.3f} (剔除 {s['n_total'] - s['n_pdhess_ok']} 例)",
              s["frac_pdhess_ok"] >= GATE_PDHESS))
    med = s["pooled"]["ssb_median_log_ratio"]
    v.append(("C4", f"SSB log 比值中位数 {med:+.4f}", abs(med) <= GATE_ABS_MEDIAN_LOG))
    return v


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path)
    args = ap.parse_args()

    s = summarize(load_cases(args.root))
    print(f"样本总数 {s['n_total']}，读取失败 {s['n_error']}，"
          f"可用于覆盖率 {s['n_pdhess_ok']}\n")
    print(f"{'F 基准':>8} {'n':>4} {'SSB 覆盖':>10} {'Wilson 下界':>12} {'Fbar 覆盖':>10} "
          f"{'SSB 比中位':>11} {'Fbar 比中位':>12}")
    for sc, r in s["by_scenario"].items():
        print(f"{sc:>8} {r['n']:>4} {r['ssb_rate']:>10.3f} {r['ssb_wilson'][0]:>12.3f} "
              f"{r['fbar_rate']:>10.3f} {r['ssb_ratio_median']:>11.3f} {r['fbar_ratio_median']:>12.3f}")

    print(f"\n区间宽度（log 尺度，中位）: {s['pooled']['ssb_median_width_log']:.3f}"
          f"  -> 约 {math.exp(s['pooled']['ssb_median_width_log'] / 2):.2f} 倍区间")

    print("\n判据：")
    failed = False
    for code, msg, ok in verdicts(s):
        if not ok:
            failed = True
        print(f"  [{code}] {'PASS' if ok else 'FAIL'}  {msg}")
    print("\n结论:", "全部 gating 判据通过" if not failed else "存在 gating 判据未通过")
    return 0 if not failed else 3


if __name__ == "__main__":
    sys.exit(main())
