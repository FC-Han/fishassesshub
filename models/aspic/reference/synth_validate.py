"""ASPIC 的 L1 验证：正演 → 反演 → 比对。

判据在跑之前就写死（见 CRITERIA），不是跑完再挑好看的数字。
六个实验：

E1 确定性回收    —— 无噪声 Schaefer 数据，看 MSY / Bmsy / B/Bmsy 能否回收
E2 观测噪声      —— 20 组 CV=10% 的指数噪声，看中位偏差与收敛率
E3 形状错配      —— LOGISTIC 生成、FOX 拟合，看形状选择是不是结论的杠杆
E4 B1/K 敏感性   —— B1/K 固定值从 0.3 扫到 0.99
E5 序列长度      —— 21 年截到 12 年 / 8 年
E6 重复性        —— 同一输入两次运行，提取字段必须逐位一致

E2 与 E1 共用同一个正演器，正演器的种子写死，保证可复现。
"""

from __future__ import annotations

import json
import math
import random
import uuid
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from adapters.aspic_adapter import AspicAdapter, AspicInput, IndexSeries  # noqa: E402

WORK = Path(r"G:\assess\out\aspic\validate")
ASPIC_EXE = Path(r"D:\ASPIC7 Suite\aspic7.exe")

# 真值：一个中等寿命、被中度开发的种群
K_TRUE = 1.0e6
R_TRUE = 0.40
Q_TRUE = 1.0e-6
B1_TRUE = 0.80
MSY_TRUE = R_TRUE * K_TRUE / 4.0
BMSY_TRUE = K_TRUE / 2.0
YEARS = list(range(2000, 2021))

# 起始 0.8K（已开发但未过度），先加压到 B/Bmsy≈0.54，再减压回到 0.71。
# 让轨迹跨越 1.0 是刻意的：不跨越 Bmsy 的数据，ASPIC 的尺度识别会退化（见 L03）。
F_SEQ = [
    0.05, 0.08, 0.12, 0.16, 0.20, 0.24, 0.28, 0.30, 0.32, 0.34,
    0.35, 0.35, 0.34, 0.33, 0.31, 0.28, 0.25, 0.22, 0.20, 0.18, 0.16,
]

CRITERIA = {
    "E1_msy_rel_err_max": 0.05,
    "E1_bmsy_rel_err_max": 0.05,
    "E1_bbmsy_rel_err_max": 0.10,
    "E2_msy_median_rel_err_max": 0.20,
    "E2_convergence_rate_min": 0.90,
    "E3_bbmsy_shift_max": 0.15,
    "E6_bitwise_equal": True,
}


def forward(seed: int | None = None, cv: float = 0.0) -> dict:
    """Schaefer 正演。返回真值轨迹与观测序列。"""
    rng = random.Random(seed) if seed is not None else None
    b = K_TRUE * B1_TRUE
    traj = []
    for i, y in enumerate(YEARS):
        catch = F_SEQ[i] * b
        cpue = Q_TRUE * b
        obs = cpue
        if rng is not None and cv > 0:
            # 对数正态，CV 近似等于 sigma
            obs = cpue * math.exp(rng.gauss(0.0, cv) - 0.5 * cv * cv)
        traj.append({"year": y, "biomass_start": b, "catch": catch, "cpue": obs})
        b = b + R_TRUE * b * (1 - b / K_TRUE) - catch
        if b <= 0:
            raise SystemExit(f"{y} 年生物量跌破 0")
    last = traj[-1]
    bbmsy_true = last["biomass_start"] / BMSY_TRUE
    return {"traj": traj, "bbmsy_final_true": bbmsy_true}


def to_input(traj: list[dict], shape: str = "LOGISTIC", name: str = "survey") -> AspicInput:
    return AspicInput(
        years=[t["year"] for t in traj],
        catch=[t["catch"] for t in traj],
        indices=[IndexSeries(name=name, values=[t["cpue"] for t in traj])],
        model_shape=shape,
    )


def run_one(inp: AspicInput, tag: str, exe: Path, shape_override: str | None = None) -> dict:
    # 每次用全新目录：基类的 reuse=False 会先 rmtree(run_dir)，
    # 而批量删除在项目的安全钩子下会被拦（一次删除超过 50 个文件需要确认）。
    # 换名字比关掉保护更合适——验证脚本的产物本来就该逐个留档。
    work = WORK / f"{tag}_{uuid.uuid4().hex[:6]}"
    work.mkdir(parents=True, exist_ok=True)
    ad = AspicAdapter(work, exe=exe)
    if shape_override:
        inp.model_shape = shape_override
    art = ad.run(inp, timeout_s=180, max_attempts=1, reuse=False)
    res = ad.extract_results(art)
    diag = ad.diagnose(art)
    q = res["quantities"]
    return {
        "status": res["status"],
        "B_over_Bmsy": (q["stock_status"]["B_over_Bmsy"] or {}).get("value"),
        "F_over_Fmsy": (q["stock_status"]["F_over_Fmsy"] or {}).get("value"),
        "MSY": (q["reference_points"]["MSY"] or {}).get("value"),
        "Bmsy": (q["reference_points"]["Bmsy"] or {}).get("value"),
        "K": (q["reference_points"]["K"] or {}).get("value"),
        "usable": diag["usable"],
        "error_code": diag["error_code"],
        "failed_items": diag["failed_items"],
        "contrast_index": diag.get("contrast_index"),
        "run_dir": str(art.run_dir),
    }


def rel_err(est: float | None, true: float) -> float | None:
    if est is None:
        return None
    return (est - true) / true


def main() -> int:
    WORK.mkdir(parents=True, exist_ok=True)
    if not ASPIC_EXE.exists():
        print(f"缺少 {ASPIC_EXE}", file=sys.stderr)
        return 2

    out: dict = {"truth": {"K": K_TRUE, "r": R_TRUE, "q": Q_TRUE, "MSY": MSY_TRUE, "Bmsy": BMSY_TRUE},
                 "criteria": CRITERIA, "experiments": {}}

    # ---------------- E1 确定性回收 ----------------
    fwd = forward()
    r1 = run_one(to_input(fwd["traj"]), "e1_deterministic", ASPIC_EXE)
    e1 = {
        "MSY_rel_err": rel_err(r1["MSY"], MSY_TRUE),
        "Bmsy_rel_err": rel_err(r1["Bmsy"], BMSY_TRUE),
        "B_over_Bmsy_est": r1["B_over_Bmsy"],
        "B_over_Bmsy_true": fwd["bbmsy_final_true"],
        "B_over_Bmsy_rel_err": rel_err(r1["B_over_Bmsy"], fwd["bbmsy_final_true"]),
        "usable": r1["usable"],
        "error_code": r1["error_code"],
        "raw": r1,
    }
    e1["pass"] = (
        e1["MSY_rel_err"] is not None and abs(e1["MSY_rel_err"]) <= CRITERIA["E1_msy_rel_err_max"]
        and e1["Bmsy_rel_err"] is not None and abs(e1["Bmsy_rel_err"]) <= CRITERIA["E1_bmsy_rel_err_max"]
        and e1["B_over_Bmsy_rel_err"] is not None and abs(e1["B_over_Bmsy_rel_err"]) <= CRITERIA["E1_bbmsy_rel_err_max"]
    )
    out["experiments"]["E1_deterministic"] = e1

    # ---------------- E2 观测噪声 ----------------
    noise_runs = []
    for k in range(20):
        f2 = forward(seed=1000 + k, cv=0.10)
        r = run_one(to_input(f2["traj"]), f"e2_noise_{k:02d}", ASPIC_EXE)
        noise_runs.append({"seed": 1000 + k, "MSY": r["MSY"], "B_over_Bmsy": r["B_over_Bmsy"],
                           "usable": r["usable"], "error_code": r["error_code"],
                           "failed_items": r["failed_items"], "contrast_index": r["contrast_index"],
                           "bbmsy_true": f2["bbmsy_final_true"]})
    msy_errs = [abs(rel_err(x["MSY"], MSY_TRUE)) for x in noise_runs if x["MSY"] is not None]
    conv = sum(1 for x in noise_runs if x["usable"]) / len(noise_runs)
    e2 = {
        "n": len(noise_runs),
        "n_with_msy": len(msy_errs),
        "MSY_abs_rel_err_median": sorted(msy_errs)[len(msy_errs) // 2] if msy_errs else None,
        "MSY_abs_rel_err_max": max(msy_errs) if msy_errs else None,
        "convergence_rate": conv,
        "runs": noise_runs,
    }
    e2["pass"] = (
        e2["MSY_abs_rel_err_median"] is not None
        and e2["MSY_abs_rel_err_median"] <= CRITERIA["E2_msy_median_rel_err_max"]
        and conv >= CRITERIA["E2_convergence_rate_min"]
    )
    out["experiments"]["E2_observation_noise"] = e2

    # ---------------- E3 形状错配 ----------------
    r3 = run_one(to_input(fwd["traj"]), "e3_fox", ASPIC_EXE, shape_override="FOX")
    shift = None
    if r3["B_over_Bmsy"] is not None and r1["B_over_Bmsy"] is not None:
        shift = (r3["B_over_Bmsy"] - r1["B_over_Bmsy"]) / r1["B_over_Bmsy"]
    e3 = {
        "bbmsy_logistic": r1["B_over_Bmsy"],
        "bbmsy_fox": r3["B_over_Bmsy"],
        "bbmsy_relative_shift": shift,
        "MSY_fox": r3["MSY"],
        "usable_fox": r3["usable"],
    }
    e3["pass"] = shift is not None and abs(shift) <= CRITERIA["E3_bbmsy_shift_max"]
    out["experiments"]["E3_shape_misspecification"] = e3

    # ---------------- E4 B1/K 敏感性 ----------------
    b1k_rows = []
    for guess in (0.30, 0.50, 0.70, 0.90, 0.99):
        inp = to_input(fwd["traj"])
        inp.b1k_guess = guess
        inp.estimate_b1k = False          # 固定，看纯外生假设的杠杆
        r = run_one(inp, f"e4_b1k_{int(guess*100):02d}", ASPIC_EXE)
        b1k_rows.append({"b1k_fixed": guess, "B_over_Bmsy": r["B_over_Bmsy"], "MSY": r["MSY"],
                         "usable": r["usable"]})
    vals = [x["B_over_Bmsy"] for x in b1k_rows if x["B_over_Bmsy"] is not None]
    out["experiments"]["E4_b1k_sensitivity"] = {
        "rows": b1k_rows,
        "bbmsy_spread": (max(vals) - min(vals)) if vals else None,
        "bbmsy_ratio_max_min": (max(vals) / min(vals)) if vals and min(vals) > 0 else None,
    }

    # ---------------- E5 序列长度 ----------------
    len_rows = []
    for n in (21, 12, 8):
        traj = fwd["traj"][:n]
        r = run_one(to_input(traj), f"e5_len_{n:02d}", ASPIC_EXE)
        len_rows.append({"n_years": n, "B_over_Bmsy": r["B_over_Bmsy"], "MSY": r["MSY"],
                         "usable": r["usable"], "error_code": r["error_code"]})
    out["experiments"]["E5_series_length"] = {"rows": len_rows}

    # ---------------- E6 重复性 ----------------
    inp = to_input(fwd["traj"])
    a = run_one(inp, "e6_repeat_a", ASPIC_EXE)
    b = run_one(inp, "e6_repeat_b", ASPIC_EXE)
    keys = ("B_over_Bmsy", "F_over_Fmsy", "MSY", "Bmsy", "K")
    same = all(a[k] == b[k] for k in keys)
    out["experiments"]["E6_repeatability"] = {
        "run_a": {k: a[k] for k in keys},
        "run_b": {k: b[k] for k in keys},
        "bitwise_equal": same,
        "pass": same == CRITERIA["E6_bitwise_equal"],
    }

    # ---------------- 汇总 ----------------
    checks = {k: v.get("pass") for k, v in out["experiments"].items() if "pass" in v}
    out["summary"] = {"checks": checks, "all_pass": all(checks.values())}

    (WORK / "report.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{'实验':<28}{'判定':<8}关键数字")
    print("-" * 78)
    print(f"{'E1 确定性回收':<26}{'PASS' if e1['pass'] else 'FAIL':<8}"
          f"MSY {e1['MSY_rel_err']:+.2%}  Bmsy {e1['Bmsy_rel_err']:+.2%}  B/Bmsy {e1['B_over_Bmsy_rel_err']:+.2%}")
    print(f"{'E2 观测噪声 CV=10%':<26}{'PASS' if e2['pass'] else 'FAIL':<8}"
          f"MSY 中位偏差 {e2['MSY_abs_rel_err_median']:.2%}  收敛率 {conv:.0%}")
    print(f"{'E3 形状错配 FOX':<26}{'PASS' if e3['pass'] else 'FAIL':<8}"
          f"B/Bmsy 偏移 {shift:+.2%}（LOGISTIC {r1['B_over_Bmsy']:.3f} → FOX {r3['B_over_Bmsy']:.3f}）")
    print(f"{'E4 B1/K 敏感性':<26}{'—':<8}"
          f"B/Bmsy 极差 {out['experiments']['E4_b1k_sensitivity']['bbmsy_spread']:.3f}，"
          f"最大/最小 {out['experiments']['E4_b1k_sensitivity']['bbmsy_ratio_max_min']:.2f}×")
    print(f"{'E5 序列长度':<26}{'—':<8}"
          + "  ".join(f"{x['n_years']}y:{x['B_over_Bmsy']:.3f}" if x['B_over_Bmsy'] else f"{x['n_years']}y:NA"
                      for x in len_rows))
    print(f"{'E6 重复性':<26}{'PASS' if same else 'FAIL':<8}逐位一致={same}")
    print("-" * 78)
    print("全部通过" if out["summary"]["all_pass"] else "存在未通过项，见 report.json")
    return 0 if out["summary"]["all_pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
