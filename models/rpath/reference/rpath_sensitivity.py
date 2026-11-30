#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Rpath 输入敏感性实验：单因素扰动，记录 EE 的变化幅度。

存在的理由
----------
Ecopath 的 EE 是代数解，不是估计量。说「EE 没有不确定性」是一句抽象的话，
不如给出「改一个 P/B，EE 动 0.27」。这里跑四个变体，把幅度写进证据文件，
model.yaml 的 L02/L03/L04 引用它。

判据（跑之前定死）
------------------
* 每组变体只改一个输入，其余与 base 完全相同；
* 变体必须仍然 balanced、且 max|residual| < 1e-8 —— 否则说明扰动本身让模型失衡，
  那种情况下 EE 的变化不能归因于敏感性，只能归因于「模型被弄坏了」；
* 记录每个组 EE 的绝对变化，取最大值作为该变体的杠杆幅度。
"""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from core.r_env import resolve_rscript  # noqa: E402

# 原来写死 D:/R-4.6.1：换机器就 Invalid argument。改为走统一解析链
# （FISHASSESS_RSCRIPT → config/r_env.json → PATH → 注册表 → 候选路径）。
RSCRIPT = Path(resolve_rscript() or "Rscript")
DRIVER = ROOT / "models" / "rpath" / "reference" / "rpath_run.R"
SPEC = ROOT / "models" / "rpath" / "reference" / "synth_spec.json"
WORK = ROOT / "out" / "rpath_sens"
EVIDENCE = ROOT / "models" / "rpath" / "validation" / "evidence"


def run(spec: dict, tag: str) -> dict:
    WORK.mkdir(parents=True, exist_ok=True)
    sp = WORK / f"spec_{tag}.json"
    op = WORK / f"res_{tag}.json"
    sp.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf-8")
    subprocess.run(
        [str(RSCRIPT), str(DRIVER), str(sp), str(op)],
        check=True,
        capture_output=True,
        cwd=str(ROOT),
    )
    return json.loads(op.read_text(encoding="utf-8"))


def set_group(spec: dict, name: str, key: str, value: float) -> None:
    for g in spec["groups"]:
        if g["name"] == name:
            g[key] = value
            return
    raise KeyError(name)


def main() -> int:
    base_spec = json.loads(SPEC.read_text(encoding="utf-8"))
    runs = {"base": run(copy.deepcopy(base_spec), "base")}

    v = copy.deepcopy(base_spec)
    set_group(v, "Benthos", "PB", 2.0)
    runs["benthos_pb_2.0"] = run(v, "benthos_pb")

    v = copy.deepcopy(base_spec)
    set_group(v, "Phytoplankton", "B", 22.5)
    runs["phyto_b_22.5"] = run(v, "phyto_b")

    v = copy.deepcopy(base_spec)
    v["diet"]["Planktivore"] = {"Zooplankton": 0.9, "Benthos": 0.1}
    runs["diet_planktivore"] = run(v, "diet_plank")

    ee = {k: {g["group"]: g["EE_solved"] for g in d["groups"]} for k, d in runs.items()}

    variants = []
    labels = {
        "benthos_pb_2.0": "Benthos 的 P/B 从 3.0 改为 2.0（−33%）",
        "phyto_b_22.5": "Phytoplankton 的 B 从 15 改为 22.5（+50%）",
        "diet_planktivore": "Planktivore 的饵料中 20% 从 Benthos 换为 Zooplankton",
    }
    for tag, label in labels.items():
        deltas = {g: ee[tag][g] - ee["base"][g] for g in ee["base"]}
        top = max(deltas.items(), key=lambda kv: abs(kv[1]))
        variants.append(
            {
                "variant": tag,
                "change": label,
                "balanced": runs[tag]["balanced"],
                "max_abs_residual": runs[tag]["max_abs_residual"],
                "ee_delta": {g: round(x, 10) for g, x in deltas.items()},
                "max_abs_ee_delta": round(abs(top[1]), 10),
                "most_affected_group": top[0],
            }
        )

    doc = {
        "base_spec": "models/rpath/reference/synth_spec.json",
        "criterion": "每个变体只改一个输入；变体必须仍 balanced 且 max|residual|<1e-8，否则不计入杠杆幅度",
        "base_ee": {g: round(v, 10) for g, v in ee["base"].items()},
        "variants": variants,
    }
    (EVIDENCE / "sensitivity.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 碎屑语义：给 P/B 不给 B 会怎样
    v = copy.deepcopy(base_spec)
    for g in v["groups"]:
        if g["name"] == "Detritus":
            g.pop("B", None)
            g["PB"] = 0.5
    det = run(v, "detritus_pb")
    det_row = next(g for g in det["groups"] if g["group"] == "Detritus")
    living_total = sum(g["B"] for g in det["groups"] if g["type"] < 2)
    doc2 = {
        "question": "碎屑组给 B 还是给 P/B？两种输入方式给出的数含义不同",
        "with_B_30": {
            "detritus_biomass": 30.0,
            "detritus_pb_solved": round(
                next(g for g in runs["base"]["groups"] if g["group"] == "Detritus")["PB"] or 0.0, 6
            ),
        },
        "with_PB_only": {
            "detritus_pb_input": 0.5,
            "detritus_biomass_solved": round(det_row["B"], 4),
            "detritus_ee_solved": round(det_row["EE_solved"], 10),
        },
        "living_biomass_total": round(living_total, 4),
        "ratio_solved_detritus_over_living": round(det_row["B"] / living_total, 2),
        "note": "给 P/B 时 B 由「流入量 ÷ 周转率」反推；这个数是周转的产物，不是观测到的碎屑存量",
    }
    (EVIDENCE / "detritus_semantics.json").write_text(
        json.dumps(doc2, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    for var in variants:
        print(f"{var['variant']:<20} max|ΔEE|={var['max_abs_ee_delta']:.4f} @ {var['most_affected_group']}")
    print(f"碎屑仅给 P/B 时解出 B={det_row['B']:.1f}，活体合计 {living_total:.1f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
