"""LBSPR 独立正演验证的判定与报告。

判据见 models/lbspr/validation/forward/PLAN.md（预注册，跑之前写定）。
本脚本只做三件事：统计、按判据判定、出报告。不做任何「调参再跑一次」。

用法：
    python scripts/validate_lbsp_forward.py \
        --cases models/lbspr/validation/forward/_gen/cases.json \
        --results models/lbspr/validation/forward/_gen/results.json \
        --out models/lbspr/validation/evidence/forward/summary.json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "models" / "lbspr" / "validation" / "forward"))

import forward_model as fm  # noqa: E402  只借用它的生命表参数与 SPR 曲线，不借它的随机数

EQ_SCENARIOS = ["B_EQ_02", "B_EQ_05", "B_EQ_10"]
EQ_SENSITIVITY = ["A_EQ_02", "A_EQ_05", "A_EQ_10"]
BIAS_TOL_REL = 0.05
COVERAGE_BAND = (0.85, 0.99)
Z95 = 1.959963984540


def spr_to_fm(target: float, epr0: float, arm: str, hi: float = 6.0) -> float:
    """把 SPR 反解成 F/M（二分）。用于把偏差翻译成「等效 F/M 差」。"""
    lo = 0.0
    if fm.spr_at_fm(hi, arm, epr0) > target:
        return float("nan")
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if fm.spr_at_fm(mid, arm, epr0) > target:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)


_EPR0_CACHE: dict[str, float] = {}


def epr0_of(arm: str) -> float:
    """未捕捞每补充量卵量，按臂缓存。"""
    if arm not in _EPR0_CACHE:
        _EPR0_CACHE[arm] = fm.epr(fm.equilibrium_numbers(0.0, arm), arm)
    return _EPR0_CACHE[arm]


def summarize(results: list[dict]) -> dict:
    by: dict[str, list[dict]] = {}
    for r in results:
        by.setdefault(r["scenario"], []).append(r)

    out = {}
    for name, rows in sorted(by.items()):
        ok = [r for r in rows if r.get("ok") and r.get("spr") is not None]
        failed = [r for r in rows if not r.get("ok")]
        truth = rows[0]["truth_spr"]
        if not ok:
            out[name] = {"n": len(rows), "n_ok": 0, "n_failed": len(failed), "truth_spr": truth}
            continue
        est = [r["spr"] for r in ok]
        med = statistics.median(est)
        mean = statistics.fmean(est)
        bias = med - truth
        rel = med / truth - 1.0 if truth else float("nan")
        rmse = math.sqrt(statistics.fmean([(x - truth) ** 2 for x in est]))
        emp_sd = statistics.stdev(est) if len(est) > 1 else float("nan")
        cov = [abs(r["spr"] - truth) <= Z95 * math.sqrt(r["var_spr"]) for r in ok
               if r.get("var_spr") and r["var_spr"] > 0]
        coverage = statistics.fmean(cov) if cov else float("nan")
        se = [math.sqrt(r["var_spr"]) for r in ok if r.get("var_spr") and r["var_spr"] > 0]
        fm_true = rows[0]["truth_fm"]
        arm = rows[0].get("arm") or ("age_normal" if name.startswith("A_") else "linf_types")
        fm_equiv = spr_to_fm(med, epr0_of(arm), arm)
        out[name] = {
            "n": len(rows),
            "n_ok": len(ok),
            "n_failed": len(failed),
            "fail_examples": [r["error"] for r in failed[:3]],
            "truth_spr": truth,
            "truth_fm": fm_true,
            "median_spr": med,
            "mean_spr": mean,
            "bias_abs": bias,
            "bias_rel": rel,
            "rmse": rmse,
            "emp_sd": emp_sd,
            "mean_reported_se": statistics.fmean(se) if se else float("nan"),
            "coverage95": coverage,
            "fm_equivalent": fm_equiv,
            "fm_lag": fm_equiv - fm_true if fm_equiv == fm_equiv else float("nan"),
        }
    return out


def evaluate(summary: dict) -> list[dict]:
    """按 PLAN.md 判据判定。gating=True 的失败阻断 L2；gating=False 的只报告。"""
    checks = []

    # G1：平衡态无偏（B 臂，主判定）
    for name in EQ_SCENARIOS:
        rel = summary.get(name, {}).get("bias_rel")
        checks.append({
            "check_id": f"G1_{name}",
            "gating": True,
            "description": f"{name} 平衡情景：SPR 估计的相对偏差 ≤ {BIAS_TOL_REL:.0%}",
            "value": rel,
            "passed": rel is not None and abs(rel) <= BIAS_TOL_REL,
        })

    # G2：区间覆盖率（B 臂）
    lo, hi = COVERAGE_BAND
    for name in EQ_SCENARIOS:
        cov = summary.get(name, {}).get("coverage95")
        checks.append({
            "check_id": f"G2_{name}",
            "gating": True,
            "description": f"{name} 平衡情景：95% 区间覆盖率落在 [{lo}, {hi}]",
            "value": cov,
            "passed": cov is not None and lo <= cov <= hi,
        })

    # G3：非平衡情景的方向性预测（B 臂，A 臂同向即为稳健性佐证）
    inc = summary.get("B_INC", {}).get("bias_abs")
    dec = summary.get("B_DEC", {}).get("bias_abs")
    checks.append({
        "check_id": "G3_INC_sign",
        "gating": True,
        "description": "INC（F 十年升 10 倍）：预注册预测 SPR 被高估，偏差应为正",
        "value": inc,
        "passed": inc is not None and inc > 0,
    })
    checks.append({
        "check_id": "G3_DEC_sign",
        "gating": True,
        "description": "DEC（F 降至原来的 1/5）：预注册预测 SPR 被低估，偏差应为负",
        "value": dec,
        "passed": dec is not None and dec < 0,
    })

    # C1：非平衡偏差量级（不 gating，但必须报告）
    for name in ("B_INC", "B_DEC"):
        s = summary.get(name, {})
        checks.append({
            "check_id": f"C1_{name}_magnitude",
            "gating": False,
            "description": f"{name} 的偏差已量化，并折算为等效 F/M 滞后",
            "value": s.get("bias_rel"),
            "passed": s.get("bias_rel") is not None,
        })

    # C2：Baranov 观测模型敏感性
    bar = summary.get("B_EQ_05_BARANOV", {})
    checks.append({
        "check_id": "C2_baranov_sensitivity",
        "gating": False,
        "description": "把观测模型换成 Baranov 渔获组成后，平衡态偏差的量级",
        "value": bar.get("bias_rel"),
        "passed": bar.get("bias_rel") is not None,
    })

    # C3：生长核错设的代价（A 臂 vs B 臂）
    a_bias = [summary.get(n, {}).get("bias_rel") for n in EQ_SENSITIVITY]
    b_bias = [summary.get(n, {}).get("bias_rel") for n in EQ_SCENARIOS]
    if all(x is not None for x in a_bias + b_bias):
        checks.append({
            "check_id": "C3_growth_kernel_misspecification",
            "gating": False,
            "description": (
                "生长核与 LBSPR 假定不一致（各龄独立正态）时的平衡态偏差，"
                "对比持续性生长类型："
                f"A 臂 {[f'{x:+.1%}' for x in a_bias]} vs B 臂 {[f'{x:+.1%}' for x in b_bias]}"
            ),
            "value": statistics.fmean(a_bias),
            "passed": True,
        })
    return checks


def fmt(v, nd=4):
    if v is None:
        return "—"
    if isinstance(v, float) and (v != v):
        return "nan"
    return f"{v:.{nd}f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", required=True)
    ap.add_argument("--results", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    res = json.loads(Path(args.results).read_text(encoding="utf-8"))["results"]

    arm_b = cases["meta"]["arms"]["linf_types"]
    summary = summarize(res)
    checks = evaluate(summary)
    gating = [c for c in checks if c["gating"]]
    gating_ok = all(c["passed"] for c in gating)

    doc = {
        "plan": "models/lbspr/validation/forward/PLAN.md",
        "model": "age-structured forward model (independent of LBSPRsim)",
        "primary_arm": arm_b,
        "generator_params": cases["meta"]["params"],
        "n_cases": len(res),
        "scenarios": summary,
        "gating_checks": gating,
        "informative_checks": [c for c in checks if not c["gating"]],
        "gating_all_passed": gating_ok,
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=True, indent=1), encoding="utf-8")

    print("情景              真值SPR  中位估计   偏差     相对偏差   RMSE   经验SD  报告SE  覆盖率  等效F/M滞后")
    for name, s in summary.items():
        if not s.get("n_ok"):
            print(f"{name:<17} 全部失败（{s.get('n_failed')} 例）")
            continue
        print(f"{name:<17} {s['truth_spr']:.4f}   {s['median_spr']:.4f}   "
              f"{s['bias_abs']:+.4f}   {s['bias_rel']:+.1%}    "
              f"{s['rmse']:.4f}  {s['emp_sd']:.4f}   {s['mean_reported_se']:.4f}  "
              f"{s['coverage95']:.3f}   {s['fm_lag']:+.3f}")
    print()
    for c in checks:
        tag = "gating" if c["gating"] else "  info"
        print(f"{'PASS' if c['passed'] else 'FAIL'}  [{tag}] {c['check_id']:<34} 值={fmt(c['value'])}")
    print()
    print(f"gating 全通过: {gating_ok}；结果写入 {out}")
    return 0 if gating_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
