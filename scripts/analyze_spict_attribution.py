"""SPiCT 覆盖率归因分析：把「覆盖率不足」拆成偏差份额与宽度份额。

对应 models/spict/validation/attribution/PLAN.md 的判据 C3。

为什么需要这个脚本
----------------
`validation.yaml#simulation_interval_calibration` 只报了「覆盖率 0.78-0.92」，
没回答为什么。上一轮试过用 `实证相对标准差 / 报告 cv` 的比值来区分「估计有偏」
与「方差被低估」，但在重尾下这个比值不稳（logFmsy 达 11.6，被个别 replicate 主导），
不足以支撑结论。所以改用两个不依赖二阶矩的诊断量：

  1. 宽度倍数 k*：把每个区间按 k 倍加宽，`cov(k) = mean(|est-truth| <= k*半宽)`，
     k* = 使 cov(k) 达到名义 0.95 的最小 k。k*≈1 说明宽度没问题，k* 大说明偏窄。
  2. oracle 归中覆盖率：宽度不变，只把绝对偏差减去样本中位偏差后再判覆盖。
     它回答「若估计无偏，这个宽度够不够」。

两者都是**描述性诊断**，按 PLAN 的约定不参与成熟度评级，也不合并成单一百分比。

输入是 attribution_driver.R 的 attribution_raw.csv（含 ll/est/ul/truth 逐行值）。
之所以不直接用 validate_spict_simulation.py 的旧明细：那份只有相对误差 err，没有
逐条真值；而 logBl / logBlBmsy / logFlFmsy 的真值**随每个 replicate 而变**
（生成的真实状态轨迹带过程误差），无法用全局常数把相对误差还原成绝对偏差。

用法：
    python scripts/analyze_spict_attribution.py
    python scripts/analyze_spict_attribution.py --raw <path> --out <dir>
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW = ROOT / "models/spict/validation/evidence/attribution/attribution_raw.csv"
DEFAULT_OUT = ROOT / "models/spict/validation/evidence/attribution"
BASELINE_RAW = ROOT / "models/spict/validation/evidence/simulation/validation_raw.csv"
NOMINAL = 0.95
PARAMS = ["logFmsy", "logBmsy", "MSY", "logBl", "logBlBmsy",
          "logFlFmsy", "logsdb", "logsdi"]


# ---------------------------------------------------------------- 基础统计
def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (float("nan"), float("nan"))
    p = k / n
    d = 1 + z * z / n
    ctr = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0.0, ctr - half), min(1.0, ctr + half))


def median(xs: list[float]) -> float:
    return statistics.median(xs) if xs else float("nan")


def robust_sd(xs: list[float]) -> float:
    """1.4826*MAD。用 MAD 不用 sd：上一轮实测 sd 在重尾下由个别 replicate 主导。"""
    if len(xs) < 2:
        return float("nan")
    m = statistics.median(xs)
    return 1.4826 * statistics.median([abs(x - m) for x in xs])


def quantile(xs: list[float], q: float) -> float:
    if not xs:
        return float("nan")
    s = sorted(xs)
    if len(s) == 1:
        return s[0]
    pos = q * (len(s) - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return s[lo] * (1 - frac) + s[hi] * frac


def coverage_scaled(rows: list[dict], k: float, shift: float = 0.0) -> float:
    """把区间按 k 倍、围绕点估计加宽后，真值落入的比例。

    这里必须用**不对称**的两侧伸距，不能用 (ul-ll)/2：
    log 参数在自然尺度上的区间是 exp(ll_log)、exp(ul_log)，相对 exp(est) 左右不等长。
    用对称半宽会算出一个「宽度足够、实际却漏掉真值」的假象——本脚本第一版就因此
    在 logFlFmsy 上给出 k*=1.00（覆盖率其实只有 0.857）。

    方向容易写反，这里写清楚：把区间按 k 倍围绕点估计加宽后是
      [est − k·dl, est + k·du]，再判 truth 是否落在其中。
    不要写成「d = est − truth 与伸距比大小」：D 臂里出现过 ll=5e-96、ul=8e+126 的
    病态拟合，est−truth 与 est−ll 在双精度下完全相等，严格不等号会把它误判成漏掉
    （自检抓到的唯一一处不一致就是它）。在原始尺度上算边界没有这个抵消问题。
    shift 用于 oracle 归中：把点估计平移 −shift 后再判。
    自检：k=1、shift=0 时结果必须与 extract.simstats 的 ci 完全一致（见 main）。
    """
    n = hit = 0
    for r in rows:
        dl = r["est"] - r["ll"]          # 点估计到下界的距离
        du = r["ul"] - r["est"]          # 点估计到上界的距离
        if not (dl > 0 and du > 0):
            continue
        est = r["est"] - shift
        lo = est - k * dl
        hi = est + k * du
        n += 1
        if lo < r["truth"] < hi:
            hit += 1
    return hit / n if n else float("nan")


def k_star(rows: list[dict], target: float = NOMINAL,
           kmax: float = 10.0, step: float = 0.01) -> float | None:
    """使覆盖率首次达到 target 的最小宽度倍数。达不到返回 None（重尾，别硬凑）。"""
    k = 1.0
    while k <= kmax + 1e-9:
        if coverage_scaled(rows, k) >= target - 1e-12:
            return round(k, 4)
        k += step
    return None


def binom_two_sided(b: int, c: int) -> float:
    """McNemar 精确检验：两个不一致格 b/c 在 H0 下服从 p=0.5 的二项分布。"""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2 * tail)


# ---------------------------------------------------------------- 读入
def load_rows(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        out = []
        for r in csv.DictReader(fh):
            if r["ok"] not in ("TRUE", "True", "1"):
                continue
            try:
                out.append({
                    "arm": r["arm"],
                    "rep": int(r["rep_id"]),
                    "nobs": int(r["nobs"]),
                    "param": r["param"],
                    "ci": float(r["ci"]),
                    "ciw": float(r["ciw"]),
                    "err": float(r["err"]),
                    "ll": float(r["ll"]),
                    "est": float(r["est"]),
                    "ul": float(r["ul"]),
                    "truth": float(r["truth"]),
                    "conv": r.get("conv", ""),
                })
            except (TypeError, ValueError):
                continue
    return out


def check_arm_a_equals_baseline(rows: list[dict], baseline: Path) -> dict:
    """A 臂必须复现基线明细，否则本分析用的不是同一份计算。"""
    if not baseline.exists():
        return {"status": "skipped", "reason": f"缺 {baseline.name}"}
    base = {}
    with baseline.open(encoding="utf-8", newline="") as fh:
        for r in csv.DictReader(fh):
            if r["ok"] not in ("TRUE", "True", "1"):
                continue
            try:
                base[(int(r["nobs"]), int(r["rep_id"]), r["param"])] = (
                    float(r["ci"]), float(r["ciw"]), float(r["err"]))
            except (TypeError, ValueError):
                continue
    n_cmp = n_diff = 0
    for r in rows:
        if r["arm"] != "A":
            continue
        key = (r["nobs"], r["rep"], r["param"])
        if key not in base:
            continue
        n_cmp += 1
        c0, w0, e0 = base[key]
        if (abs(r["ci"] - c0) > 0 or abs(r["ciw"] - w0) > 1e-12
                or abs(r["err"] - e0) > 1e-12):
            n_diff += 1
    return {"status": "ok" if n_diff == 0 else "mismatch",
            "rows_compared": n_cmp, "rows_differing": n_diff}


# ---------------------------------------------------------------- 分解
def decompose(rows: list[dict], arm: str, nobs: int) -> dict:
    sel = [r for r in rows if r["arm"] == arm and r["nobs"] == nobs]
    out = {}
    for pn in PARAMS:
        all_rows = [r for r in sel if r["param"] == pn]
        d = [r for r in all_rows if all(math.isfinite(r[k]) for k in
                                        ("ci", "ciw", "ll", "ul", "est", "truth"))]
        # 点估计落在自己区间外的行无法按「围绕点估计加宽」定义，剔除并记账。
        # 实测基线 1414 行里这类行为 0，但记账是为了下次能看见它而不是少算。
        d = [r for r in d if r["ul"] > r["ll"] and r["ll"] < r["est"] < r["ul"]]
        if not d:
            out[pn] = {"n": 0, "n_rows_total": len(all_rows)}
            continue
        n = len(d)
        k_hit = sum(1 for r in d if r["ci"] > 0)
        lo, hi = wilson(k_hit, n)
        cov = k_hit / n

        dev = [r["est"] - r["truth"] for r in d]
        rel = [(r["est"] - r["truth"]) / r["truth"] for r in d]
        width = [r["ul"] - r["ll"] for r in d]
        # z_i = 偏差相对「较近一侧伸距」的倍数；>1 即漏掉真值
        z = []
        for r in d:
            dl = r["est"] - r["ll"]
            du = r["ul"] - r["est"]
            reach = dl if r["est"] > r["truth"] else du
            z.append(abs(r["est"] - r["truth"]) / reach if reach > 0 else float("inf"))

        m_dev = median(dev)
        recentred = coverage_scaled(d, 1.0, shift=m_dev)

        out[pn] = {
            "n": n,
            "n_rows_total": len(all_rows),
            "n_excluded_nonfinite": len(all_rows) - len(
                [r for r in all_rows if all(math.isfinite(r[k]) for k in
                                            ("ci", "ciw", "ll", "ul", "est", "truth"))]),
            "coverage": cov,
            "coverage_wilson95": [lo, hi],
            "consistent_with_nominal": bool(lo <= NOMINAL <= hi),
            "median_rel_bias": median(rel),
            "median_ci_width": median(width),
            "ciw_quantiles": {"p10": quantile(width, 0.10),
                              "p50": quantile(width, 0.50),
                              "p90": quantile(width, 0.90)},
            "z_quantiles": {"p50": quantile(z, 0.50),
                            "p75": quantile(z, 0.75),
                            "p90": quantile(z, 0.90),
                            "p95": quantile(z, 0.95)},
            "model_implied_sd": median(width) / (2 * 1.96),
            "empirical_robust_sd": robust_sd(dev),
            "sd_ratio_empirical_over_implied": (
                robust_sd(dev) / (median(width) / (2 * 1.96))
                if median(width) else float("nan")),
            "oracle_recentred_coverage": recentred,
            # 漏的方向是「真值跑到区间外面」，不是点估计跑出去。
            # 命名按真值相对区间的方位，不按偏差正负：低估时真值跑到上界之外，
            # 高估时跑到下界之外，中间没有反号的机会。
            "truth_above_ul": sum(1 for r in d if r["truth"] > r["ul"]),
            "truth_below_ll": sum(1 for r in d if r["truth"] < r["ll"]),
            "coverage_by_width_multiplier": {
                str(k): coverage_scaled(d, k) for k in (1.0, 1.25, 1.5, 2.0, 3.0)
            },
            "k_star_for_nominal": k_star(d),
            "gap_total": NOMINAL - cov,
            "gap_bias_component": recentred - cov,
            "gap_width_component": NOMINAL - recentred,
        }
    return out


def paired_compare(rows: list[dict], nobs: int, a: str, b: str) -> dict:
    """同一 seed → 同一份模拟数据，逐 replicate 配对比较覆盖率。"""
    idx = {(r["arm"], r["rep"], r["param"]): r["ci"]
           for r in rows if r["nobs"] == nobs and r["arm"] in (a, b)}
    out = {}
    for pn in PARAMS:
        reps = sorted({r["rep"] for r in rows
                       if r["nobs"] == nobs and r["arm"] == a and r["param"] == pn})
        a_only = b_only = both = neither = 0
        for rep in reps:
            ca = idx.get((a, rep, pn))
            cb = idx.get((b, rep, pn))
            if ca is None or cb is None or not (math.isfinite(ca) and math.isfinite(cb)):
                continue
            if ca > 0 and cb <= 0:
                a_only += 1
            elif cb > 0 and ca <= 0:
                b_only += 1
            elif ca > 0:
                both += 1
            else:
                neither += 1
        n = a_only + b_only + both + neither
        out[pn] = {
            "n_pairs": n,
            f"{a}_only": a_only,
            f"{b}_only": b_only,
            "delta_coverage": (b_only - a_only) / n if n else float("nan"),
            "mcnemar_exact_p": binom_two_sided(a_only, b_only),
        }
    return out


# ---------------------------------------------------------------- 输出
def fmt(x: float, nd: int = 3) -> str:
    return "NA" if x is None or (isinstance(x, float) and not math.isfinite(x)) else f"{x:.{nd}f}"


def render_markdown(doc: dict) -> str:
    chk = doc.get("arm_a_equals_published_baseline") or {}
    lines = [
        "# SPiCT 覆盖率分解（自动生成，勿手改）",
        "",
        f"生成于 {doc['generated_at']}｜spict {doc['spict_version']}｜"
        f"seed={doc['seed']}｜每格 {doc['nsim_per_level']} 次",
        "",
        f"自检：A 臂与已发表基线明细 {chk.get('status')}"
        f"（{chk.get('rows_compared', 0)} 行，差异 {chk.get('rows_differing', 0)} 行）；"
        f"k=1 覆盖率与逐条 ci 不一致的参数 {(doc.get('k1_equals_coverage_selfcheck') or {}).get('mismatched_params', '?')} 个。",
        "",
        "判据见 `models/spict/validation/attribution/PLAN.md`。名义水平 0.95。",
        "",
        "`k*` = 让覆盖率回到 0.95 所需的最小宽度倍数（1.00 表示宽度本来就对）；",
        "`归中` = 宽度不变、只把偏差按样本中位偏差平移后的覆盖率（oracle 诊断量）。",
        "",
    ]
    for nobs in doc["nobs_levels"]:
        lines.append(f"## nobs = {nobs}")
        lines.append("")
        for arm in doc["arms"]:
            sec = doc["decomposition"].get(arm, {}).get(str(nobs), {})
            if not sec:
                continue
            lines.append(f"### 臂 {arm}")
            lines.append("")
            lines.append("| 参数 | n | 覆盖率 | Wilson 95% | 相容 0.95 | 中位相对偏差 "
                         "| 真值>上界/<下界 | z p90 | k* | 归中覆盖率 | 覆盖率 @k=1/1.5/2 |")
            lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
            for pn in PARAMS:
                p = sec.get(pn) or {}
                if not p.get("n"):
                    lines.append(f"| {pn} | 0 | — | — | — | — | — | — | — | — | — |")
                    continue
                w = p["coverage_wilson95"]
                mult = p["coverage_by_width_multiplier"]
                ks = p["k_star_for_nominal"]
                ks_txt = ">10" if ks is None else f"{ks:.2f}"
                lines.append(
                    f"| {pn} | {p['n']} | {fmt(p['coverage'])} | "
                    f"[{fmt(w[0])}, {fmt(w[1])}] | "
                    f"{'是' if p['consistent_with_nominal'] else '否'} | "
                    f"{p['median_rel_bias']:+.3f} | "
                    f"{p['truth_above_ul']}/{p['truth_below_ll']} | "
                    f"{fmt(p['z_quantiles']['p90'], 2)} | {ks_txt} | "
                    f"{fmt(p['oracle_recentred_coverage'])} | "
                    f"{fmt(mult['1.0'])}/{fmt(mult['1.5'])}/{fmt(mult['2.0'])} |")
            lines.append("")
        # 配对比较：同一 seed 下逐条配对，McNemar 精确检验
        paired = doc.get("paired_vs_A") or {}
        if paired:
            lines.append(f"### 配对比较 vs 臂 A（nobs = {nobs}）")
            lines.append("")
            lines.append("`Δ` = 该臂覆盖率 − A 臂覆盖率；`不一致对` = A 覆盖而它不覆盖 / 它覆盖而 A 不覆盖。")
            lines.append("")
            arms_b = [a for a in doc["arms"] if a != "A"]
            lines.append("| 参数 | " + " | ".join(f"{a} Δ / 不一致对 / p" for a in arms_b) + " |")
            lines.append("|---" * (len(arms_b) + 1) + "|")
            for pn in PARAMS:
                cells = []
                for a in arms_b:
                    v = (paired.get(a) or {}).get(str(nobs), {}).get(pn)
                    if not v or not v.get("n_pairs"):
                        cells.append("—")
                        continue
                    cells.append(
                        f"{v['delta_coverage']:+.3f} / "
                        f"{v['A_only']}:{v[a + '_only']} / p={v['mcnemar_exact_p']:.3f}")
                lines.append(f"| {pn} | " + " | ".join(cells) + " |")
            lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="SPiCT 覆盖率归因分析")
    ap.add_argument("--raw", default=str(DEFAULT_RAW))
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--baseline", default=str(BASELINE_RAW))
    args = ap.parse_args()

    raw_path = Path(args.raw)
    if not raw_path.exists():
        print(f"找不到 {raw_path}。先跑 attribution_driver.R。", file=sys.stderr)
        return 2
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    rows = load_rows(raw_path)
    if not rows:
        print("明细为空或全部 ok=FALSE，无法分析。", file=sys.stderr)
        return 1

    meta_path = raw_path.parent / "attribution.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    arms = meta.get("arms") or sorted({r["arm"] for r in rows})
    nobs_levels = meta.get("nobs_levels") or sorted({r["nobs"] for r in rows})
    # R 侧 write_json(auto_unbox=TRUE) 会把单元素数组写成标量，这里统一成列表
    if not isinstance(arms, list):
        arms = [arms]
    if not isinstance(nobs_levels, list):
        nobs_levels = [nobs_levels]

    doc = {
        "schema_version": "1.0",
        "generated_at": meta.get("generated_at", ""),
        "model_id": "spict",
        "benchmark": "simulated_truth_attribution",
        "plan": "models/spict/validation/attribution/PLAN.md",
        "spict_version": meta.get("spict_version", ""),
        "r_version": meta.get("r_version", ""),
        "seed": meta.get("seed"),
        "nsim_per_level": meta.get("nsim_per_level"),
        "nobs_levels": nobs_levels,
        "arms": arms,
        "arm_definitions": meta.get("arm_definitions", {}),
        "nominal_level": NOMINAL,
        "arm_a_equals_published_baseline": check_arm_a_equals_baseline(rows, Path(args.baseline)),
        "decomposition": {},
        "paired_vs_A": {},
    }

    for arm in arms:
        doc["decomposition"][arm] = {
            str(nb): decompose(rows, arm, nb) for nb in nobs_levels
        }
    for arm in arms:
        if arm == "A":
            continue
        doc["paired_vs_A"][arm] = {
            str(nb): paired_compare(rows, nb, "A", arm) for nb in nobs_levels
        }

    # 自检：按伸距重算的 k=1 覆盖率必须与官方 ci 完全一致（否则两个判据不是同一件事）。
    # 必须放在写文件之前——报告开头要打印这条结果，写成之后就算不出来了。
    bad = 0
    for arm in arms:
        for nobs in nobs_levels:
            for pn, p in doc["decomposition"][arm][str(nobs)].items():
                if not p.get("n"):
                    continue
                if abs(p["coverage_by_width_multiplier"]["1.0"] - p["coverage"]) > 1e-12:
                    bad += 1
    doc["k1_equals_coverage_selfcheck"] = {"mismatched_params": bad}

    (out_dir / "decomposition.json").write_text(
        json.dumps(doc, ensure_ascii=True, indent=2), encoding="utf-8")
    (out_dir / "decomposition.md").write_text(render_markdown(doc), encoding="utf-8")

    chk = doc["arm_a_equals_published_baseline"]
    print(f"A 臂 vs 已发表基线明细：{chk.get('status')}"
          f"（比较 {chk.get('rows_compared', 0)} 行，差异 {chk.get('rows_differing', 0)} 行）")
    for nobs in nobs_levels:
        print(f"\n===== nobs = {nobs} =====")
        for arm in arms:
            sec = doc["decomposition"][arm][str(nobs)]
            covs = [sec[p]["coverage"] for p in PARAMS if sec.get(p, {}).get("n")]
            ok = sum(1 for p in PARAMS
                     if sec.get(p, {}).get("consistent_with_nominal"))
            ks = [sec[p]["k_star_for_nominal"] for p in PARAMS
                  if sec.get(p, {}).get("k_star_for_nominal")]
            print(f"  {arm}: 覆盖率 {min(covs):.3f}-{max(covs):.3f}，"
                  f"相容 0.95 的参数 {ok}/8，k* 中位 {median(ks):.2f}"
                  if covs else f"  {arm}: 无数据")
        print(f"  {'param':<12}{'A':>7}{'B':>7}{'C':>7}{'D':>7}"
              f"{'k*(A)':>7}{'归中(A)':>9}{'z90(A)':>8}{'上界/下界':>10}")
        for pn in PARAMS:
            vals = []
            for arm in ("A", "B", "C", "D"):
                p = doc["decomposition"].get(arm, {}).get(str(nobs), {}).get(pn, {})
                vals.append(fmt(p["coverage"]) if p.get("n") else "NA")
            pa = doc["decomposition"]["A"][str(nobs)].get(pn, {})
            ks = pa.get("k_star_for_nominal")
            zs = (pa.get("z_quantiles") or {}).get("p90", float("nan"))
            miss = f"{pa.get('truth_above_ul', 0)}/{pa.get('truth_below_ll', 0)}"
            print(f"  {pn:<12}{vals[0]:>7}{vals[1]:>7}{vals[2]:>7}{vals[3]:>7}"
                  f"{('—' if ks is None else f'{ks:.2f}'):>7}"
                  f"{fmt(pa.get('oracle_recentred_coverage', float('nan'))):>9}"
                  f"{fmt(zs, 2):>8}{miss:>10}")

    print(f"\n产物：\n  {out_dir / 'decomposition.json'}\n  {out_dir / 'decomposition.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
