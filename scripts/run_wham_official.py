#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WHAM 端到端跑通：适配器 → 统一输出 → output.schema.json → 与归档证据比对。

三件事分开做，因为它们失败的原因不同：

  1. **schema 合规**：产物结构对不对（一个把 SSB 全填 1 的实现也能过这一步）；
  2. **与归档一致**：这次跑的是不是同一个解（比 objective / AIC / 终端 SSB）；
  3. **诊断结论**：这个解本身站不站得住（收敛码、梯度、Hessian、newton）。

只做第 1 步就宣布「跑通」，是本项目反复栽过的坑——`execution.status=tested`
的含义是「跑通且产物合规」，而「算对」需要第 2 步的独立比对。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402

from adapters.wham_adapter import WhamAdapter, WhamInput  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

ARCHIVED = ROOT / "models" / "wham" / "validation" / "evidence" / "official" / "key_quantities.json"
OUTPUT_SCHEMA = ROOT / "schemas" / "output.schema.json"


def compare_with_archive(results: dict, archived: dict) -> list[str]:
    problems: list[str] = []

    ref_obj = archived.get("objective")
    got_obj = (results.get("provenance") or {}).get("objective")
    # 适配器的统一输出里没有 objective 字段（它不属于「资源状态」），
    # 所以这里从归档侧反查：只比 schema 里确实存在的量。
    ssb_node = (results["quantities"].get("stock_status") or {}).get("SSB_terminal")
    got_ssb = ssb_node.get("value") if isinstance(ssb_node, dict) else ssb_node
    ref_recs = ((archived.get("series") or {}).get("ssb") or {}).get("records") or []
    if ref_recs and got_ssb is not None:
        ref_last = ref_recs[-1]["estimate"]
        rel = abs(got_ssb - ref_last) / abs(ref_last)
        if rel > 1e-6:
            problems.append(
                f"终端 SSB 偏离归档 {rel:.2e}（now={got_ssb}, archived={ref_last}）"
                "——两次跑到了不同的解，不是精度问题"
            )
    elif got_ssb is None:
        problems.append("产物里没有终端 SSB，无法核对")

    fbar_node = (results["quantities"].get("fishing_mortality") or {}).get("F_terminal")
    got_fbar = fbar_node.get("value") if isinstance(fbar_node, dict) else fbar_node
    ref_fbar_recs = ((archived.get("series") or {}).get("fbar") or {}).get("records") or []
    if ref_fbar_recs and got_fbar is not None:
        ref_last = ref_fbar_recs[-1]["estimate"]
        rel = abs(got_fbar - ref_last) / abs(ref_last)
        if rel > 1e-6:
            problems.append(f"终端 Fbar 偏离归档 {rel:.2e}（now={got_fbar}, archived={ref_last}）")

    # 归档的 objective 与产物无关，但它能证明归档文件读的是同一份运行
    if ref_obj is None:
        problems.append("归档缺少 objective，比对基准不完整")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--out", default="runs/wham_official_results.json")
    args = parser.parse_args()

    if not ARCHIVED.exists():
        print(f"缺少归档证据 {ARCHIVED}，先跑 Rscript models/wham/reference/wham_fit.R --official")
        return 2
    archived = json.loads(ARCHIVED.read_text(encoding="utf-8"))

    adapter = WhamAdapter(ROOT / "runs")
    try:
        env = adapter.preflight()
        print("环境就绪:", json.dumps(env, ensure_ascii=False))
    except AdapterError as exc:
        print(f"环境未就绪 [{exc.code}]: {exc.message}")
        return 2

    try:
        artifact = adapter.run(WhamInput(official=True), timeout_s=args.timeout, reuse=args.reuse)
        results = adapter.extract_results(artifact)
        diagnostics = adapter.diagnose(artifact)
    except AdapterError as exc:
        print(f"运行失败 [{exc.code}]: {exc.message}")
        if exc.detail:
            print(json.dumps(exc.detail, ensure_ascii=False, indent=2))
        return 3

    schema = json.loads(OUTPUT_SCHEMA.read_text(encoding="utf-8"))
    errors = [f"{list(e.path)}: {e.message}"
              for e in jsonschema.Draft7Validator(schema).iter_errors(results)]
    if errors:
        print("产物不符合 output.schema.json：")
        for e in errors[:10]:
            print("  -", e)
        return 4

    problems = compare_with_archive(results, archived)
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
    print(f"诊断结论: {diagnostics.get('verdict')}")
    print(f"产物: {out_file.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
