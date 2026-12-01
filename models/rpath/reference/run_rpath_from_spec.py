#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Rpath：吃**用户自己的 Ecopath 模型规格**（JSON）。

用法：
    python run_rpath_from_spec.py <spec.json> <out_dir> [--stock=名字]

spec.json 的形状（与 adapters/rpath_adapter.py 的 load_input 一致）：
    {
      "ecosystem": "黄海北部",
      "area_km2": 12000,
      "groups": [
        {"name": "鳀", "type": 0, "B": 12.5, "PB": 1.8, "QB": 6.2, "EE": 0.9},
        {"name": "浮游动物", "type": 0, "B": 30, "PB": 12, "QB": 40},
        {"name": "初级生产者", "type": 1, "B": 45, "PB": 90, "EE": 0.95},
        {"name": "碎屑", "type": 2, "B": 20, "det_input": 10}
      ],
      "fleets": ["拖网"],
      "landings": {"拖网": {"鳀": 3.2}},
      "discards": {"拖网": {"鳀": 0.4}},
      "diet": {"鳀": {"浮游动物": 0.8, "碎屑": 0.2}}
    }

    type：0 消费者 / 1 生产者 / 2 碎屑（Ecopath 约定）。
    diet[predator][prey] = 比例，每个捕食者那一行的合计必须为 1。
    EE 可以不给——那就是待解的量；给了则参与质量平衡并被求解器覆盖。

为什么吃 JSON 而不是「CSV + 参数」：
    Ecopath 的输入是「每个功能群的 B/P/B/Q/B、食物矩阵、渔获分配」组成的
    **一组互相约束的方程**，不是一张表。硬做成 CSV 就得发明一套列名约定，
    然后每次导入都在两个地方维护同一份含义。JSON 直接对应数据结构本身。

为什么这里的结论不能叫「资源评估」：
    Rpath 求解质量平衡，输出各功能群的 EE、营养级、系统总流量。
    它没有 B/Bmsy、没有时间维度、不估参考点。data_entry 里因此声明
    result_kind=ecosystem_model，报表标题也会随之变化——把生态系统总生物量
    标成「资源量」是本库最容易被截图误用的一种错。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.rpath_adapter import RpathAdapter, load_input  # noqa: E402
from core.entry_driver import fail, headline, metric, opt, two_paths, write_report  # noqa: E402

REPORT = "rpath_report.json"
USAGE = __doc__


def main(argv: list[str]) -> int:
    src, out = two_paths(argv, USAGE)
    stock = opt(argv, "stock", "USER") or "USER"

    if not src.exists():
        return fail(out, REPORT, {"model": "Rpath", "stock": stock,
                                  "need": ["Ecopath 规格 JSON"]}, f"输入文件不存在：{src}")
    if src.suffix.lower() != ".json":
        return fail(out, REPORT, {"model": "Rpath", "stock": stock},
                    f"Rpath 的输入应是 JSON 规格（收到 {src.name}）。"
                    "它不是渔获 CSV：Ecopath 要的是功能群的 B/P/B、食物矩阵与渔获分配。")

    try:
        data = load_input(src)
    except Exception as exc:  # noqa: BLE001 — 规格错要指出错在哪
        return fail(out, REPORT, {"model": "Rpath", "stock": stock,
                                  "input": {"spec": src.name}},
                    f"读不懂这份规格：{exc}。需要 ecosystem/groups/diet 三个键，"
                    "groups 里每项至少有 name 与 type（0 消费者 / 1 生产者 / 2 碎屑）。")

    adapter = RpathAdapter(out)
    try:
        art = adapter.run(data, {}, timeout_s=600.0, reuse=False)
        res = adapter.extract_results(art)
        diag = adapter.diagnose(art)
    except Exception as exc:  # noqa: BLE001
        return fail(out, REPORT, {"model": "Rpath", "stock": stock,
                                  "input": {"spec": src.name}},
                    f"Rpath 运行失败：{exc}")

    q = res["quantities"]
    eco = q.get("ecosystem") or {}
    tot = q.get("totals") or {}

    # headline：系统级流量 + 平衡残差。残差是**能否用这份模型说话的前提**，
    # 必须进首屏，不能藏在诊断里——不闭合的 Ecopath 模型给出的 EE 没有意义。
    head = headline([
        metric("total_biomass", "系统总生物量", tot.get("total_biomass"), "t/km²"),
        metric("total_catch", "系统总渔获", tot.get("total_catch"), "t/km²/yr"),
        metric("primary_production", "初级生产量", tot.get("primary_production"), "t/km²/yr"),
        metric("max_abs_residual", "质量平衡最大残差", eco.get("max_abs_residual"), "—"),
    ])

    report = {
        "model": "Rpath",
        "ok": True,
        "stock": stock,
        "result_kind": "ecosystem_model",
        "engine": {"package": "Rpath",
                   "version": (res.get("provenance") or {}).get("engine_version")},
        "input": {
            "spec": src.name,
            "ecosystem": eco.get("name"),
            "n_groups": eco.get("n_groups"),
            "n_living": eco.get("n_living"),
            "n_detritus": eco.get("n_detritus"),
            "n_fleets": eco.get("n_fleets"),
            "balanced": eco.get("balanced"),
        },
        "metrics": {
            "total_biomass": tot.get("total_biomass"),
            "total_catch": tot.get("total_catch"),
            "total_production": tot.get("total_production"),
            "primary_production": tot.get("primary_production"),
            "max_abs_residual": eco.get("max_abs_residual"),
            "groups": q.get("groups"),
        },
        "headline": head,
        # rpath_adapter 的诊断是 checks 列表 + status（与 sam 的 usable+dict 不同形），
        # 按 list 取；写成 .items() 会在最后一步炸掉，而前面的模型已经跑完了。
        "diagnostics": {
            "usable": None if diag.get("status") is None else (diag.get("status") == "pass"),
            "verdict": diag.get("status"),
            "checks": [
                {"check": c.get("check"), "pass": c.get("pass"), "value": c.get("value"),
                 "criterion": c.get("criterion")}
                for c in (diag.get("checks") or [])
            ],
        },
        "limitations": res.get("limitations"),
        "notes": ("Ecopath 是**稳态**质量平衡，没有时间维度：这份结果说的是"
                  "「在给定的 B/P/B/Q/B 与渔获下，各功能群需要多大的被捕食压力才平衡」，"
                  "不是「某个种群现在处于什么状态」。EE 由方程解出，既不是观测值也不是先验。"
                  "B、P/B、Q/B、食物矩阵、渔获全部由用户给定——它们错了，模型不会告诉你。"),
    }
    write_report(out, REPORT, report)

    print(f"\n==== Rpath（{eco.get('name') or stock}）====")
    print(f"功能群：{eco.get('n_groups')}（活体 {eco.get('n_living')} + 碎屑 {eco.get('n_detritus')}），"
          f"渔具 {eco.get('n_fleets')}，平衡={eco.get('balanced')}，"
          f"最大残差={eco.get('max_abs_residual'):.3e}" if isinstance(eco.get("max_abs_residual"), (int, float))
          else f"功能群：{eco.get('n_groups')}，平衡={eco.get('balanced')}")
    for h in head:
        print(f"  {h['label']:<20} = {h['value']}")
    print(f"诊断：verdict={diag.get('status')}（"
          + "、".join(f"{c.get('check')}={'通过' if c.get('pass') else '未过'}"
                      for c in (diag.get("checks") or [])) + "）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
