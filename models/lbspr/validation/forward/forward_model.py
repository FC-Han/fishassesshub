"""LBSPR 独立正演模型：年龄结构、允许非平衡，不用 LBSPRsim。

设计与预注册判据见同目录 PLAN.md。

**两臂设计（2026-11-19 追加，理由见 PLAN.md 修订节）**

第一版只有 A 臂：每个龄组围绕平均体长做独立正态摆动。跑出来平衡态就系统性高估
SPR 6.2%-17.3%。诊断发现不是估计器的问题，而是 A 臂的生长核与 LBSPR 的假定不一致：

    LBSPR 的生长核是「Linf 取正态分布，每个生长类型沿自己的 VB 曲线走」
    （`gtgLinfs <- seq(Linf ± maxsd·CVLinf·Linf)`，见 LBSPRsim_ 源码），
    即慢生长的个体**终生都小**；A 臂允许一条鱼今年小、明年大。

两种组成在体长组上 L1 = 0.0395，差异集中在 >80mm 的尾端（A 臂偏高）。
SPR 恰好由尾端与大鱼比例驱动，于是产生系统性高估。真实鱼类的生长是终身性状，
持续性生长类型更接近实际，因此：

- **B 臂（linf_types，主判定臂）**：持续性生长类型，型内只剩很小的残余离散。
- **A 臂（age_normal，敏感性臂）**：各龄独立正态，用来量化「生长核错设」的代价。

两臂都仍然是独立实现：逐年年龄递推、plus group、自己算每补充量卵量，
不调用 LBSPRsim，也不用它的长度连续化积分。B 臂仅在与「生长是终身性状」这一
生物学假定上一致。

SPR 定义与 LBSPR 相同：Σ N·mat(L)·L^3 / 同量在 F=0 时（LBSPR 源码 `FecB` 默认 3）。

只用标准库：本项目至今只有 pyyaml / jsonschema 两个第三方依赖，不为一次验证引入 numpy。
"""

from __future__ import annotations

import argparse
import json
import math
import random
from pathlib import Path

# ---- 生物学参数：与包内官方示例同量级（见 PLAN.md 第 3 节）----------------
LINF = 100.0
MK = 1.5
M = 0.3                  # 1/yr
K = M / MK               # 0.2，每补充量结果只由 M/K 决定
T0 = 0.0
CV_LINF = 0.10
MAT_L50, MAT_L95 = 66.0, 70.0
SEL_L50, SEL_L95 = 50.0, 64.0
FEC_B = 3.0
AMAX = 40                # plus group
BIN_WIDTH = 5.0
N_BINS = 26
BIN_MIDS = [BIN_WIDTH * (i + 0.5) for i in range(N_BINS)]

N_SAMPLE = 500
N_REPS = 200
BURN_IN = 50
TOTAL_YEARS = 60

N_TYPES = 41             # B 臂的生长类型数
TYPE_SPAN = 2.5          # 类型覆盖 Linf ± 2.5·CV·Linf
WITHIN_SD_FRAC = 0.02    # B 臂型内残余离散（年龄判读/个体微环境）

ARM_A = "age_normal"
ARM_B = "linf_types"
ARMS = (ARM_A, ARM_B)

BASE_SCENARIOS = [
    ("EQ_02", {"kind": "eq", "fm": 0.2, "obs": "vuln"}),
    ("EQ_05", {"kind": "eq", "fm": 0.5, "obs": "vuln"}),
    ("EQ_10", {"kind": "eq", "fm": 1.0, "obs": "vuln"}),
    ("INC", {"kind": "ramp", "fm_start": 0.1, "fm_end": 1.0, "obs": "vuln"}),
    ("DEC", {"kind": "ramp", "fm_start": 1.0, "fm_end": 0.2, "obs": "vuln"}),
]
EXTRA_SCENARIOS = [("EQ_05_BARANOV", {"kind": "eq", "fm": 0.5, "obs": "baranov"})]


def logistic(x: float, l50: float, l95: float) -> float:
    """与 LBSPR 相同的形式：1/(1+exp(-ln19·(x-L50)/(L95-L50)))。"""
    if l95 == l50:
        return 1.0 if x >= l50 else 0.0
    return 1.0 / (1.0 + math.exp(-math.log(19.0) * (x - l50) / (l95 - l50)))


def mean_length(age: float, linf: float) -> float:
    return linf * (1.0 - math.exp(-K * (age - T0)))


def growth_types(arm: str) -> list[tuple[float, float]]:
    """返回 [(Linf_g, weight)]。A 臂只有一个类型（Linf=LINF），离散放在龄组内。"""
    if arm == ARM_A:
        return [(LINF, 1.0)]
    sd = CV_LINF * LINF
    lo, hi = LINF - TYPE_SPAN * sd, LINF + TYPE_SPAN * sd
    linfs = [lo + (hi - lo) * i / (N_TYPES - 1) for i in range(N_TYPES)]
    dens = [math.exp(-0.5 * ((x - LINF) / sd) ** 2) for x in linfs]
    total = sum(dens)
    return [(x, d / total) for x, d in zip(linfs, dens)]


def within_sd(age: int, linf_g: float, arm: str) -> float:
    """型内体长离散。A 臂的离散大（这就是它与 LBSPR 假定不同之处）。"""
    frac = CV_LINF if arm == ARM_A else WITHIN_SD_FRAC
    return max(frac * mean_length(age, linf_g), 1e-9)


def equilibrium_numbers(fm: float, arm: str) -> list[list[float]]:
    """恒定 F 下的平衡年龄结构，[类型][年龄]，每补充量 R0=1。"""
    out = []
    for linf_g, _w in growth_types(arm):
        nums: list[float] = []
        n = 1.0
        for a in range(AMAX):
            nums.append(n)
            z = M + fm * M * logistic(mean_length(a, linf_g), SEL_L50, SEL_L95)
            n *= math.exp(-z)
        z_last = M + fm * M * logistic(mean_length(AMAX, linf_g), SEL_L50, SEL_L95)
        nums.append(n / (1.0 - math.exp(-z_last)))
        out.append(nums)
    return out


def epr(nums: list[list[float]], arm: str) -> float:
    total = 0.0
    for (linf_g, w), ng in zip(growth_types(arm), nums):
        for a, na in enumerate(ng):
            L = mean_length(a, linf_g)
            total += w * na * logistic(L, MAT_L50, MAT_L95) * L ** FEC_B
    return total


def spr_at_fm(fm_val: float, arm: str, epr0: float) -> float:
    """当前 F 下的每补充量 SPR，真值口径。"""
    return epr(equilibrium_numbers(fm_val, arm), arm) / epr0


def simulate(fm_series: list[float], arm: str) -> list[list[float]]:
    """从**未捕捞**平衡态出发逐年递推。返回末年各类型各龄数量。"""
    state = equilibrium_numbers(0.0, arm)
    for fm_val in fm_series:
        new_state = []
        for (linf_g, _w), nums in zip(growth_types(arm), state):
            new = [1.0]  # 恒定补充
            for a in range(1, AMAX):
                z = M + fm_val * M * logistic(mean_length(a - 1, linf_g), SEL_L50, SEL_L95)
                new.append(nums[a - 1] * math.exp(-z))
            z39 = M + fm_val * M * logistic(mean_length(AMAX - 1, linf_g), SEL_L50, SEL_L95)
            z40 = M + fm_val * M * logistic(mean_length(AMAX, linf_g), SEL_L50, SEL_L95)
            new.append(nums[AMAX - 1] * math.exp(-z39) + nums[AMAX] * math.exp(-z40))
            new_state.append(new)
        state = new_state
    return state


def _norm_cdf(x: float, mu: float, sd: float) -> float:
    return 0.5 * (1.0 + math.erf((x - mu) / (sd * math.sqrt(2.0))))


def expected_composition(nums: list[list[float]], fm_val: float, arm: str, obs: str) -> list[float]:
    """把年龄结构摊到体长组，返回占比。

    obs="vuln"：权重 = 易捕数量（LBSPR 似然的 pLCatch 口径，声明的共享假定）。
    obs="baranov"：权重 = 当年渔获量 C = N·(F/Z)(1-e^{-Z})，已含选择性，不再乘。
    """
    probs = [0.0] * N_BINS
    for (linf_g, w), ng in zip(growth_types(arm), nums):
        for a in range(AMAX + 1):
            na = ng[a]
            if na <= 0:
                continue
            L = mean_length(a, linf_g)
            sel = logistic(L, SEL_L50, SEL_L95)
            if obs == "vuln":
                weight = w * na
            else:
                z = M + fm_val * M * sel
                fa = fm_val * M * sel
                weight = w * na * (fa / z) * (1.0 - math.exp(-z)) if z > 0 else 0.0
            if weight <= 0:
                continue
            sd = within_sd(a, linf_g, arm)
            for b in range(N_BINS):
                lo, hi = b * BIN_WIDTH, (b + 1) * BIN_WIDTH
                share = _norm_cdf(hi, L, sd) - _norm_cdf(lo, L, sd)
                if share <= 0:
                    continue
                mult = logistic(BIN_MIDS[b], SEL_L50, SEL_L95) if obs == "vuln" else 1.0
                probs[b] += weight * share * mult
    total = sum(probs)
    if total <= 0:
        raise ValueError("组成概率全为零：检查选择性或参数")
    return [p / total for p in probs]


def fm_series_for(spec: dict) -> tuple[list[float], float]:
    if spec["kind"] == "eq":
        return [spec["fm"]] * TOTAL_YEARS, spec["fm"]
    start, end = spec["fm_start"], spec["fm_end"]
    ramp = [start + (end - start) * (i + 1) / 10.0 for i in range(10)]
    return [start] * BURN_IN + ramp, end


def build_cases(reps: int, n_sample: int, arms: tuple[str, ...] = ARMS) -> dict:
    truth: dict[str, dict] = {}
    cases: list[dict] = []
    curves: dict[str, dict] = {}

    for arm in arms:
        epr0 = epr(equilibrium_numbers(0.0, arm), arm)
        assert abs(spr_at_fm(0.0, arm, epr0) - 1.0) < 1e-12, "未捕捞 SPR 必须为 1"
        scenarios = BASE_SCENARIOS + (EXTRA_SCENARIOS if arm == ARM_B else [])
        curves[arm] = {str(x): spr_at_fm(x, arm, epr0) for x in (0.0, 0.1, 0.2, 0.5, 0.8, 1.0, 1.5, 2.0)}
        for base, spec in scenarios:
            name = f"{'A' if arm == ARM_A else 'B'}_{base}"
            series, fm_end = fm_series_for(spec)
            assert len(series) == TOTAL_YEARS
            truth_spr = spr_at_fm(fm_end, arm, epr0)
            truth[name] = {"arm": arm, "fm": fm_end, "spr": truth_spr}
            probs = expected_composition(simulate(series, arm), fm_end, arm, spec["obs"])
            for rep in range(reps):
                # 种子用**基础情景名**而非带臂前缀的名字：A 臂首轮（PLAN 第 7 节记录的
                # +6.2/+11.3/+17.3）必须能原样复现，否则记录的数值不可复核。
                rng = random.Random(f"{base}:{rep}:20261119")
                counts = [0] * N_BINS
                for idx in rng.choices(range(N_BINS), weights=probs, k=n_sample):
                    counts[idx] += 1
                cases.append({
                    "case_id": f"{name}_r{rep:03d}",
                    "scenario": name,
                    "arm": arm,
                    "rep": rep,
                    "bins": BIN_MIDS,
                    "counts": counts,
                    "truth_spr": truth_spr,
                    "truth_fm": fm_end,
                    "obs_model": spec["obs"],
                })

    meta = {
        "generated_by": "models/lbspr/validation/forward/forward_model.py",
        "not_lbsprsim": True,
        "arms": {
            ARM_A: "各龄独立正态（生长核与 LBSPR 假定不一致，敏感性臂）",
            ARM_B: "持续性生长类型（Linf 取正态，主判定臂）",
        },
        "params": {
            "linf": LINF, "mk": MK, "m": M, "k": K, "t0": T0, "cv_linf": CV_LINF,
            "mat_l50": MAT_L50, "mat_l95": MAT_L95,
            "sel_l50": SEL_L50, "sel_l95": SEL_L95, "fec_b": FEC_B,
            "amax": AMAX, "bin_width": BIN_WIDTH, "n_bins": N_BINS,
            "n_sample": n_sample, "reps": reps, "burn_in": BURN_IN,
            "total_years": TOTAL_YEARS, "n_types": N_TYPES,
        },
        "truth": truth,
        "spr_curve": curves,
    }
    return {"meta": meta, "cases": cases}


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 LBSPR 独立正演验证用例")
    ap.add_argument("--out", required=True)
    ap.add_argument("--reps", type=int, default=N_REPS)
    ap.add_argument("--n-sample", type=int, default=N_SAMPLE)
    args = ap.parse_args()

    doc = build_cases(args.reps, args.n_sample)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "cases.json").write_text(json.dumps(doc, ensure_ascii=True), encoding="utf-8")

    m = doc["meta"]
    print(f"生成用例: {len(doc['cases'])}（{len(m['truth'])} 情景 × {args.reps} 次）")
    print(f"参数: Linf={m['params']['linf']} M={m['params']['m']} K={m['params']['k']:.3f} "
          f"SL50/SL95={m['params']['sel_l50']}/{m['params']['sel_l95']} n={args.n_sample}")
    for arm in ARMS:
        print(f"\n[{arm}] 理论 F/M → SPR（本项目生命表）")
        for k, v in m["spr_curve"][arm].items():
            print(f"  F/M={k:>4}  SPR={v:.6f}")
    print("\n各情景真值:")
    for name, t in m["truth"].items():
        print(f"  {name:<16} F/M={t['fm']:.2f}  SPR_true={t['spr']:.6f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
