#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM 端到端跑通：适配器 → 统一输出 → schemas/output.schema.json。

为什么补这个脚本：``model.yaml`` 早就写着 ``execution.status: tested``，
注释还写「--official 与 --dir 两条路径均已实跑」，但 ``runs/`` 下至今
没有任何 sam 产物。真跑过（当时的产物落在 .scratch 里，没进仓库），
可**留下的证据为零**。纪律九要的正是这件事：tested 必须能指出是哪一次。

比对基准是 ``models/sam/validation/evidence/official/key_quantities.json``
（此前用 R 参考脚本跑的归档产物）。SAM 走 TMB 优化，同一版本、同一输入
应当逐位复现；留 1e-6 相对容差是为了容纳 JSON 落盘的有效位截断，
不是给优化器差异留余地——若真超了，说明两次跑到了不同的解，必须查。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402

from adapters.sam_adapter import SamAdapter, SamInput  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

ARCHIVED_KEY = ROOT / "models" / "sam" / "validation" / "evidence" / "official" / "key_quantities.json"
OUTPUT_SCHEMA = ROOT / "schemas" / "output.schema.json"


def compare_with_archive(results: dict) -> list[str]:
    if not ARCHIVED_KEY.exists():
        return [f"缺少归档产物 {ARCHIVED_KEY}"]
    ref = json.loads(ARCHIVED_KEY.read_text(encoding="utf-8"))
    problems: list[str] = []

    # 1) 目标函数值：最能反映「跑到了同一个解」
    got_obj = ((results.get("diagnostics") or {}).get("objective")
               or (results.get("provenance") or {}).get("objective"))
    ref_obj = ref.get("objective")
    if got_obj is None:
        problems.append("产物里找不到目标函数值，无法核对是否跑到同一个解")
    elif ref_obj:
        rel = abs(got_obj - ref_obj) / abs(ref_obj)
        if rel > 1e-6:
            problems.append(
                f"目标函数值偏离归档 {rel:.2e}（now={got_obj}, archived={ref_obj}）"
                "——两次跑到了不同的解，不是精度问题"
            )

    # 2) 终端 SSB：结论层面的可比量
    # stock_status.SSB_terminal 是裸数值（不是带 name/unit 的对象），
    # 与 spict 的结构不同；这里两种都容忍，避免字段形状一变就静默跳过比对。
    ssb_node = (results["quantities"].get("stock_status") or {}).get("SSB_terminal")
    got_ssb = ssb_node.get("value") if isinstance(ssb_node, dict) else ssb_node
    ref_recs = ((ref.get("series") or {}).get("ssb") or {}).get("records") or []
    if ref_recs and got_ssb is not None:
        ref_last = ref_recs[-1]["estimate"]
        rel = abs(got_ssb - ref_last) / abs(ref_last)
        if rel > 1e-6:
            problems.append(f"终端 SSB 偏离归档 {rel:.2e}（now={got_ssb}, archived={ref_last}）")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--out", default="runs/sam_official_results.json")
    args = parser.parse_args()

    data = SamInput(official=True)
    adapter = SamAdapter(ROOT / "runs")
    try:
        env = adapter.preflight()
        print("环境就绪:", json.dumps(env, ensure_ascii=False))
    except AdapterError as exc:
        print(f"环境未就绪 [{exc.code}]: {exc.message}")
        return 2

    try:
        artifact = adapter.run(data, timeout_s=args.timeout, reuse=args.reuse)
        results = adapter.extract_results(artifact)
        diagnostics = adapter.diagnose(artifact)
    except AdapterError as exc:
        print(f"运行失败 [{exc.code}]: {exc.message}")
        if exc.detail:
            print(json.dumps(exc.detail, ensure_ascii=False, indent=2))
        return 3

    schema = json.loads(OUTPUT_SCHEMA.read_text(encoding="utf-8"))
    errors = [f"{list(e.path)}: {e.message}" for e in jsonschema.Draft7Validator(schema).iter_errors(results)]
    if errors:
        print("产物不符合 output.schema.json：")
        for e in errors[:10]:
            print("  -", e)
        return 4

    problems = compare_with_archive(results)
    if problems:
        print("产物结构合法，但数值与归档证据不一致：")
        for p in problems:
            print("  -", p)
        return 5

    payload = {
        "artifact": artifact.to_dict(),
        "environment": env,
        "results": results,
        "diagnostics": diagnostics,
    }
    out_file = ROOT / args.out
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"trace_id: {artifact.trace_id}")
    print(f"耗时: {artifact.duration_s:.2f}s  复用: {artifact.reused}")
    print(f"诊断可用: {diagnostics.get('usable')}")
    print(f"产物: {out_file.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
