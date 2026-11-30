#!/usr/bin/env python3
"""把正演 400 例的偏差结构，与 attribution 的「中心跑偏」结论接起来。

要回答的问题只有一个：`interval_attribution` 在 nobs=15/60、q 自由下测到
「漏掉真值的方向是单向的（B/Bmsy 与 B 低估、F/Fmsy 高估），中位 z 0.11–0.52、
p90 z 1.2–4.3」——这个偏向是 SPiCT 的**固有性质**，还是**短序列 + 尺度不可识别**
的产物？

判据（跑前写死，不按结果改）：
  - 60 年、q 钉真值时，若 B/Bmsy 与 F/Fmsy 的漏掉方向中任一侧占比 >= 0.75，
    判 `directional`：偏向是固有的，与序列长度无关。
  - 若两侧都出现且任一侧占比 <= 0.60，判 `dispersion`：缺口来自离散度而非偏向，
    即短序列的结论不能外推到长序列。
  - 样本内漏掉的例数 < 5 时不下方向结论（判 `insufficient`），避免拿 2/2 当证据。

z 的定义与 scripts/analyze_spict_attribution.py 第 215–221 行完全一致：
reach = 点估计到**较近一侧**边界的距离，z = |est − truth| / reach，z > 1 即漏掉。
两侧伸距不对称（log 参数在自然尺度上左右不等长），不能用 (hi − lo)/2。

用法：
  python scripts/analyze_forward_bias.py runs/spict_forward [--out JSON]
"""
from __future__ import annotations

import argparse
import csv
import json
import statistics
import sys
from pathlib import Path

# 每个情景的「正当 sdf 设定」：真值 sdf = 0 时钉 1e-6，F 剧变时必须放开。
# 这不是挑好看的设定，是 PLAN §9.7.1 第 2 条：钉住等于禁止 F 移动。
ARM = {
    "FLAT": "fixed",
    "F_HI": "fixed",
    "RAMP": "fixed_sdffree",
    "PULSE": "fixed_sdffree",
}

# 方向判定的门槛，写死在这里
DIRECTIONAL_SHARE = 0.75
DISPERSION_SHARE = 0.60
MIN_MISSES = 5

# attribution 在 nobs=60 下测到的方向，用于对照（README 第 19–20 行）
ATTRIBUTION_DIRECTION = {"B_over_Bmsy": "under", "F_over_Fmsy": "over"}


def num(x, default=float("nan")):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def quantile(xs: list[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] * (1 - (pos - lo)) + s[hi] * (pos - lo)


def load(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        return list(csv.DictReader(f))


def one_param(rows: list[dict], est_k: str, lo_k: str, hi_k: str, truth_k: str) -> dict:
    """单个参数的偏差结构。pdHess=FALSE 的行区间为 NA，直接剔除并记数。"""
    est, z, miss_under, miss_over = [], [], 0, 0
    n_valid = n_miss = 0
    for r in rows:
        e, lo, hi, t = (num(r[est_k]), num(r[lo_k]), num(r[hi_k]), num(r[truth_k]))
        if not all(x == x for x in (e, lo, hi, t)):
            continue
        dl, du = e - lo, hi - e
        if not (dl > 0 and du > 0):
            continue
        n_valid += 1
        est.append(e / t - 1)
        reach = dl if e > t else du
        z.append(abs(e - t) / reach if reach > 0 else float("inf"))
        if lo < t < hi:
            continue
        n_miss += 1
        # 真值在上界之上 = 模型低估；在下界之下 = 高估
        if t >= hi:
            miss_under += 1
        elif t <= lo:
            miss_over += 1

    covered = n_valid - n_miss
    out = {
        "n_valid": n_valid,
        "n_missing": len(rows) - n_valid,
        "n_miss": n_miss,
        "coverage": covered / n_valid if n_valid else float("nan"),
        "median_rel_bias": statistics.median(est) if est else float("nan"),
        "z_p50": quantile(z, 0.50),
        "z_p90": quantile(z, 0.90),
        "miss_under": miss_under,
        "miss_over": miss_over,
    }
    if n_miss < MIN_MISSES:
        out["direction"] = "insufficient"
        out["direction_note"] = f"漏掉 {n_miss} 例 < {MIN_MISSES}，不下方向结论"
    else:
        share_under = miss_under / n_miss
        if max(share_under, 1 - share_under) >= DIRECTIONAL_SHARE:
            out["direction"] = "under" if share_under >= 0.5 else "over"
            out["direction_note"] = (
                f"单向：低估 {miss_under} / 高估 {miss_over}（{max(share_under, 1-share_under):.0%} 偏一侧）")
        elif min(share_under, 1 - share_under) >= (1 - DISPERSION_SHARE):
            out["direction"] = "dispersion"
            out["direction_note"] = (
                f"两侧都有：低估 {miss_under} / 高估 {miss_over}，缺口来自离散度")
        else:
            out["direction"] = "mixed"
            out["direction_note"] = (
                f"混合：低估 {miss_under} / 高估 {miss_over}，未达单向阈值 {DIRECTIONAL_SHARE:.0%}")
    return out


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", type=Path, help="runs/spict_forward 之类的根目录")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    doc = {
        "gate": {
            "directional_share": DIRECTIONAL_SHARE,
            "dispersion_share": DISPERSION_SHARE,
            "min_misses": MIN_MISSES,
        },
        "reference": {
            "source": "models/spict/validation/evidence/attribution/README.md",
            "setting": "nobs=15/60, q free, sim.spict",
            "observed": ATTRIBUTION_DIRECTION,
            "z_p50": [0.11, 0.52],
            "z_p90": [1.2, 4.3],
        },
        "scenarios": {},
    }

    print(f"{'情景':<7}{'参数':<12}{'n':>4}{'覆盖':>7}{'中位偏差':>10}"
          f"{'z_p50':>7}{'z_p90':>7}{'低估':>5}{'高估':>5}  方向")
    for sc, arm in ARM.items():
        p = args.root / sc / f"coverage_{arm}.csv"
        if not p.exists():
            print(f"{sc:<7}缺失（{p.name}）")
            continue
        rows = load(p)
        res = {"arm": arm, "source": p.name}
        for key, cols in (
            ("B_over_Bmsy", ("B_est", "B_lo", "B_hi", "B_true")),
            ("F_over_Fmsy", ("F_est", "F_lo", "F_hi", "F_true")),
        ):
            s = one_param(rows, *cols)
            ref = ATTRIBUTION_DIRECTION[key]
            s["attribution_direction"] = ref
            s["same_as_attribution"] = (
                None if s["direction"] in ("insufficient", "dispersion", "mixed")
                else s["direction"] == ref)
            res[key] = s
            print(f"{sc:<7}{key:<12}{s['n_valid']:>4}{s['coverage']:>7.3f}"
                  f"{s['median_rel_bias']:>+10.3f}{s['z_p50']:>7.2f}{s['z_p90']:>7.2f}"
                  f"{s['miss_under']:>5}{s['miss_over']:>5}  {s['direction']}"
                  f"（{s['direction_note']}）")
        doc["scenarios"][sc] = res

    # 总体判定：只看模型类内情景（真值 F 平滑），RAMP/PULSE 的 F 剧变本身在模型类外
    in_class = ["FLAT", "F_HI"]
    dirs = []
    for sc in in_class:
        for key in ("B_over_Bmsy", "F_over_Fmsy"):
            d = doc["scenarios"].get(sc, {}).get(key, {}).get("direction")
            if d:
                dirs.append(f"{sc}/{key}={d}")
    n_directional = sum(1 for x in dirs if x.endswith("=under") or x.endswith("=over"))
    doc["in_class_directions"] = dirs
    doc["verdict"] = (
        "directional" if n_directional >= 3 else "not_directional" if not n_directional else "partial")
    doc["verdict_note"] = {
        "directional": "长序列 + q 已知时仍单向偏 → 偏向是固有性质，与序列长度无关",
        "not_directional": "长序列 + q 已知时不再单向 → 缺口来自短序列下的离散度，不能外推到长序列",
        "partial": "部分参数单向、部分不是 → 只能按参数分别陈述，不能说「SPiCT 一律低估」",
    }[doc["verdict"]]

    print()
    print("模型类内情景（FLAT + F_HI）的方向：" + "，".join(dirs))
    print("判定：" + doc["verdict"] + " —— " + doc["verdict_note"])
    print("对照：attribution 在 nobs=15/60 下是 B/Bmsy 低估、F/Fmsy 高估（单向）")

    if args.out:
        args.out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"写出: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
