#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT 独立正演模型：年度离散化的 Schaefer 剩余产量 + 观测误差。

这个文件存在的唯一目的是**不使用 spict 的任何代码**去生成数据。
它不 import 任何 R 接口，不调用 sim.spict，不认识 SPiCT 的数据结构——
只输出三样东西：catch、index、真值。

三条与 SPiCT 的实现差异（见 PLAN.md §2）：
  1. 语言与代码路径完全独立（Python 标准库 vs R）
  2. 积分方法不同：月度子步的中点法（RK2），不是 int_pella 的解析/欧拉积分
  3. 过程误差施加在年度增长的末尾（年末一次乘性扰动），不是每个欧拉步都扰动

仍然共享的（刻意的，见 PLAN.md）：
  - 产量函数族（logistic，m=1）
  - 观测误差的对数正态形式
  - Bmsy=K/2、Fmsy=r/2 的定义

真值的定义：
  B_over_Bmsy[t] = B_t / (K/2)
  F_over_Fmsy[t] = F_t / (r/2)
  两者都直接来自模拟过程的状态，不是我事后反推的。

用法：
  python models/spict/validation/forward/forward_schaefer.py \\
      --out <dir> --scenario RAMP --reps 100 --seed 20261122
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Callable

# --------------------------------------------------------------------------- #
# 参数：全部取自已发布的 pol$albacore MLE（见 PLAN.md §3），不自造
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Params:
    r: float = 0.2556          # /yr
    K: float = 201.48          # 生物量单位
    q: float = 0.3513          # 可捕系数
    sigma_p: float = 0.0128    # 过程误差，per sqrt(year)，主臂
    sigma_i: float = 0.15      # 观测误差（对数尺度）
    b0_ratio: float = 0.9      # 初始耗竭 B_1/K
    n_years: int = 40
    substeps: int = 12         # 年内子步数；12 = 月度

    @property
    def bmsy(self) -> float:
        return self.K / 2.0

    @property
    def fmsy(self) -> float:
        return self.r / 2.0


@dataclass(frozen=True)
class Scenario:
    name: str
    # F_t / Fmsy 的轨迹。长度必须等于 n_years。
    f_ratio: Callable[[int, int], float]
    description: str


def _linear(lo: float, hi: float) -> Callable[[int, int], float]:
    def f(t: int, n: int) -> float:
        return lo + (hi - lo) * (t / max(1, n - 1))
    return f


SCENARIOS = {
    "FLAT": Scenario("FLAT", lambda t, n: 0.6,
                     "F 恒定在 0.6·Fmsy，40 年"),
    "RAMP": Scenario("RAMP", _linear(0.2, 1.6),
                     "F 从 0.2·Fmsy 线性升到 1.6·Fmsy"),
    "PULSE": Scenario("PULSE", lambda t, n: 0.3 if t < n - 10 else 1.5,
                      "前 30 年 0.3·Fmsy，后 10 年 1.5·Fmsy"),
    # 2026-11-23 追加：SPiCT 的 F 是**无漂移随机游走**，恒定 F 才落在它的模型类内。
    # F_HI / F_CRASH 都是恒定 F，但显著高于 Fmsy，让生物量真正下降——FLAT 在
    # 0.6·Fmsy 下 40 年只从 0.90K 降到 0.70K，几乎不提供识别信息（实测：q 自由时
    # 目标函数沿 (r,K) 的脊只差 0.22 个对数单位）。
    "F_HI": Scenario("F_HI", lambda t, n: 1.4, "F 恒定在 1.4·Fmsy，40 年（持续下降）"),
    "F_CRASH": Scenario("F_CRASH", lambda t, n: 2.2, "F 恒定在 2.2·Fmsy，40 年（强下降）"),
}


def _growth(b: float, p: Params) -> float:
    """Schaefer 的 dB/dt（未扣捕捞）。"""
    return p.r * b * (1.0 - b / p.K)


def _integrate_year(b: float, f: float, p: Params) -> tuple[float, float]:
    """一年内用中点法积 dB/dt = g(B) - F·B。

    返回 (年末生物量, 全年实际移除量)。

    为什么用中点法而不是欧拉：r=0.256、F 可达 0.6 量级时，一年一步的欧拉
    会有明显偏差，那会把离散化误差混进「模型错配」里。月度子步 + 中点法的
    局部误差是 O(dt³)，一年累积到 1e-5 量级，可以当作「就是 ODE 的解」。

    为什么单独返回移除量（2026-11-22 修）：第一版把 `C = F·B_年初` 当作渔获写出去，
    而实际从种群里拿走的量是 ∫F·B dt。B 在年内下降，∫F·B dt < F·B_年初，两者
    相差约 8%（r=0.256、F≈0.2 时）。SPiCT 把 obsC 当作**精确移除量**（不拟合渔获误差），
    所以这 8% 会变成一份「怎么调参数都消不掉」的系统性残差——正是冒烟测试要拦的东西。
    """
    dt = 1.0 / p.substeps
    removed = 0.0
    for _ in range(p.substeps):
        k1 = _growth(b, p) - f * b
        b_mid = b + 0.5 * dt * k1
        k2 = _growth(b_mid, p) - f * b_mid
        removed += f * b_mid * dt          # 中点值积 ∫F·B dt
        b = b + dt * k2
        if b <= 0.0:
            return 0.0, removed
    return b, removed


def simulate(seed: int, sc: Scenario, p: Params) -> dict:
    """跑一次正演。返回 catch / index / 真值序列。"""
    rng = random.Random(seed)

    n = p.n_years
    b = p.b0_ratio * p.K
    catch: list[float] = []
    index: list[float] = []
    b_start: list[float] = []
    b_end: list[float] = []
    f_series: list[float] = []

    for t in range(n):
        f = sc.f_ratio(t, n) * p.fmsy
        b_next, removed = _integrate_year(b, f, p)

        # 过程误差：年末一次性乘性扰动。这是与 sim.spict 的关键差异之一——
        # 它在每个内部欧拉步都乘 exp(rnorm(0, sdb*sqrt(dt)))，我在年界只乘一次。
        eps = rng.gauss(0.0, p.sigma_p)
        b_next = max(1e-9, b_next * math.exp(eps))

        b_start.append(b)
        b_end.append(b_next)
        f_series.append(f)
        # 渔获 = 本年实际移除量（∫F·B dt），不是 F·B_年初（见 _integrate_year 注释）
        catch.append(max(0.0, removed))

        # 观测：本年生物量的对数正态观测（时点在年中，用年初年末的几何平均近似）
        b_obs = math.sqrt(max(1e-12, b * b_next))
        index.append(max(1e-12, p.q * b_obs * math.exp(rng.gauss(0.0, p.sigma_i))))

        b = b_next

    return {
        "seed": seed,
        "scenario": sc.name,
        "catch": catch,
        "index": index,
        "truth": {
            "B_start": b_start,
            "B_end": b_end,
            # 与 SPiCT 报告的时点对齐：第 t 年（t=1..40）的真值是**年末**状态 B(t)，
            # 因为 SPiCT 的渔获区间是 [t-1, t)，t 时刻正是该区间结束、下一区间开始的时点。
            "B_over_Bmsy": [x / p.bmsy for x in b_end],
            "F_over_Fmsy": [x / p.fmsy for x in f_series],
            "F": f_series,
        },
    }


def write_case(case: dict, out_dir: Path, p: Params) -> None:
    """按 SPiCT 的输入约定写 CSV：渔获是区间观测，指数是时点观测。

    timeC 是**区间左端点**（第 t 年 = t-1），dtc = 1；timeI 是时点观测（年中 = t-0.5）。

    这个时间语义是 SPiCT 的硬约定，不属于「独立实现」的部分——写错会直接偏。
    **2026-11-22 实测更正**：第一版写成 `timeC = 第几年（1..40）`，偏了一整年。
    依据是 `spict:::check.inp` 里构造渔获索引的那三行（第 928-929 行）：

        inds <- which(inp$time >= inp$timeC[i] & inp$time < (inp$timeC[i] + inp$dtc[i]))

    即渔获 i 作用在 **[timeC[i], timeC[i]+dtc[i])** 这一段欧拉步上，`timeC` 是左端点。
    所以第 1 年（区间 [0,1)）必须写 timeC=0，否则 SPiCT 会把第 1 年的渔获算到第 2 年，
    而年中指数仍在第 1 年——渔获与指数错开一年，正演数据在模型里根本不自洽。
    """
    rep = out_dir / f"rep{case['seed']:04d}"
    rep.mkdir(parents=True, exist_ok=True)

    with (rep / "catch.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "obsC", "flag"])
        for i, c in enumerate(case["catch"]):
            w.writerow([i, f"{c:.10g}", 0])        # 第 i+1 年 → 区间 [i, i+1)

    with (rep / "index.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["time", "obsI", "flag"])
        for i, v in enumerate(case["index"]):
            w.writerow([i + 0.5, f"{v:.10g}", 0])   # 第 i+1 年的年中

    # 真值里只留与 SPiCT 输出可比的量。年份对齐：第 t 年（t=1..40）的渔获区间是 [t-1, t)，
    # 年末状态 B(t) 就是 SPiCT 在时刻 t 报告的状态，所以 B_over_Bmsy[t] 用 B_end[t-1]。
    truth = {
        "scenario": case["scenario"],
        "seed": case["seed"],
        "params": asdict(p),
        "years": list(range(1, p.n_years + 1)),
        "time_c": [i for i in range(p.n_years)],                 # 渔获区间左端点
        "time_i": [i + 0.5 for i in range(p.n_years)],           # 指数时点
        "B_over_Bmsy": case["truth"]["B_over_Bmsy"],
        "F_over_Fmsy": case["truth"]["F_over_Fmsy"],
        "true_fmsy": p.fmsy,
        "true_bmsy": p.bmsy,
        "terminal": {
            "B_over_Bmsy": case["truth"]["B_over_Bmsy"][-1],
            "F_over_Fmsy": case["truth"]["F_over_Fmsy"][-1],
        },
    }
    (rep / "truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--scenario", required=True, choices=sorted(SCENARIOS))
    ap.add_argument("--reps", type=int, default=100)
    ap.add_argument("--seed", type=int, default=20261122)
    ap.add_argument("--sigma-p", type=float, default=None,
                    help="覆盖过程误差（敏感性臂用 0.10）")
    args = ap.parse_args()

    p = Params()
    if args.sigma_p is not None:
        p = Params(sigma_p=args.sigma_p)

    sc = SCENARIOS[args.scenario]
    out_dir = Path(args.out) / sc.name
    if p.sigma_p != Params().sigma_p:
        out_dir = Path(args.out) / f"{sc.name}_sp{p.sigma_p}"
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest = {
        "scenario": sc.name,
        "description": sc.description,
        "params": asdict(p),
        "reps": args.reps,
        "base_seed": args.seed,
        "generator": "forward_schaefer.py（纯 Python，不调用 spict）",
        "seeds": [args.seed + i for i in range(args.reps)],
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    for i in range(args.reps):
        case = simulate(args.seed + i, sc, p)
        write_case(case, out_dir, p)

    print(f"{sc.name}: {args.reps} 例 → {out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
