#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""构造一个「按定义就平衡」的合成 Ecopath 模型。

为什么需要它
------------
Ecopath 是确定性代数系统，没有似然、没有「真值 vs 估计」这一层。所以能验的只有两件事：

  1. **代数自洽**：给定 B、P/B、Q/B、食物矩阵与渔获，求解器给出的 EE 必须让
     每个功能群的「生产 = 被捕食 + 渔获 + 生物量积累」残差为零；
  2. **构造可回收**：先选定 EE，反解出渔获，再让求解器从渔获反推 EE——
     两者必须一致。这一条只有在反解用的方程与求解器一致时才能通过，
     所以它检验的是实现，不是概念（与 SPiCT 那轮「生成与估计同源」是同一个局限，
     已写进 models/rpath/model.yaml 的 known_limitations）。

本模块做的就是把 (1)(2) 需要的输入算出来，并把「反解出的 EE」作为期望值输出。

单位：生物量 t/km²，P/B 与 Q/B 为 /yr，渔获 t/km²/yr。
"""

from __future__ import annotations

import json
from pathlib import Path

# 功能群：名称、类型（0 消费者 / 1 生产者 / 2 碎屑）、B、P/B、Q/B
GROUPS = [
    # name            type   B      PB     QB
    ("Piscivore",      0,   1.20,   0.30,   2.00),
    ("Planktivore",    0,   6.00,   0.90,   4.50),
    ("Benthivore",     0,   4.00,   0.70,   3.00),
    ("Zooplankton",    0,   8.00,  25.00,  90.00),
    ("Benthos",        0,  10.00,   3.00,  12.00),
    ("Phytoplankton",  1,  15.00,  50.00,   None),
    # 碎屑给 B 而不是 P/B：Ecopath 的常规做法。碎屑的周转率由「流入 / 存量」
    # 反推，直接给 P/B 会让存量被流入量撑到几千 t/km²（第一次就撞上了：
    # 存量解出 7443 t/km²，而全部活体加起来才 44）。
    ("Detritus",       2,  30.00,   None,   None),
]

# 食物矩阵：捕食者 -> {被捕食者: 比例}，每行合计必须为 1
DIET = {
    "Piscivore":    {"Planktivore": 0.55, "Benthivore": 0.25, "Zooplankton": 0.05, "Benthos": 0.15},
    "Planktivore":  {"Zooplankton": 0.70, "Benthos": 0.30},
    "Benthivore":   {"Benthos": 0.60, "Zooplankton": 0.20, "Detritus": 0.20},
    "Zooplankton":  {"Phytoplankton": 0.90, "Detritus": 0.10},
    "Benthos":      {"Detritus": 0.70, "Phytoplankton": 0.30},
}

# 模拟渔业：按「捕捞死亡率」h = C/B (yr^-1) 设定，而不是直接给渔获量。
# 这样渔获随 B 自洽缩放，也避免出现「先定 EE 再反解出负渔获」的死角——
# 上一版就是这么撞墙的：浮游动物 EE 目标 0.12 反解出 −4.47 t/km²，
# 因为它的生产几乎全被捕食，再低就意味着「海里捞出了负的桡足类」。
HARVEST_RATE = {
    "Piscivore": 0.12,
    "Planktivore": 0.10,
    "Benthivore": 0.05,
    "Zooplankton": 0.00,
    "Benthos": 0.08,
}


def build_spec() -> tuple[dict, dict[str, float]]:
    """返回 (spec, expected_ee)。"""
    b = {n: bmass for n, t, bmass, p, q in GROUPS}
    pb = {n: p for n, t, bmass, p, q in GROUPS}
    qb = {n: q for n, t, bmass, p, q in GROUPS}

    # 被捕食损失：Σ_j DC_ij · B_j · QB_j
    predation = {n: 0.0 for n in b}
    for pred, diet in DIET.items():
        if qb[pred] is None:
            continue
        for prey, share in diet.items():
            predation[prey] += share * b[pred] * qb[pred]

    landings: dict[str, float] = {}
    expected_ee: dict[str, float] = {}
    for name, gtype, biomass, p_over_b, q_over_b in GROUPS:
        if gtype != 0:
            continue
        catch = HARVEST_RATE[name] * biomass
        if catch > 0:
            landings[name] = round(catch, 10)
        expected_ee[name] = (predation[name] + catch) / (biomass * p_over_b)

    # 生产者：不给渔获，EE 由被捕食量反解
    phyto = "Phytoplankton"
    expected_ee[phyto] = predation[phyto] / (b[phyto] * pb[phyto])

    groups = []
    for name, gtype, biomass, p_over_b, q_over_b in GROUPS:
        g = {"name": name, "type": gtype}
        if biomass is not None:
            g["B"] = biomass
        if p_over_b is not None:
            g["PB"] = p_over_b
        if q_over_b is not None:
            g["QB"] = q_over_b
        if gtype < 2:
            g["unassim"] = 0.2
            g["biomass_accumulation"] = 0.0
        if gtype == 2:
            g["det_input"] = 0.0
        # EE 一律留空：全部交给求解器解，才能检验「能不能解回来」
        g["EE"] = None
        groups.append(g)

    spec = {
        "ecosystem": "synthetic_ecopath_demo",
        "area_km2": 1000,
        "groups": groups,
        "fleets": ["Fishery"],
        "landings": {"Fishery": landings},
        "discards": {"Fishery": {}},
        "diet": DIET,
    }
    return spec, expected_ee


def main() -> None:
    out_dir = Path(__file__).resolve().parent
    spec, expected = build_spec()
    (out_dir / "synth_spec.json").write_text(
        json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "synth_expected_ee.json").write_text(
        json.dumps(expected, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("写到", out_dir / "synth_spec.json")
    print("期望 EE:")
    for k, v in expected.items():
        print(f"  {k:<14} {v:.10f}")
    print("渔获:")
    for k, v in spec["landings"]["Fishery"].items():
        print(f"  {k:<14} {v:.6f}")


if __name__ == "__main__":
    main()
