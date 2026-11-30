#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""跑 SPiCT 官方示例（pol$albacore）并落盘结果与诊断。

前置：
  1. 已安装 R + Rtools + TMB + spict；
  2. 已运行 `Rscript tools/export_official_example.R` 生成 CSV。

用法：python scripts/run_official_example.py [--timeout 900]
退出码：0 成功；2 环境未就绪；3 模型或诊断失败。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402

from adapters.spict_adapter import SpictAdapter, SpictInput  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

# 官方示例数据由运行时导出（core/official_inputs.py），不入库：
# 它是 pol$albacore 的副本，入库就是再分发第三方数据。
EXAMPLE_DIR = ROOT / "runs" / "inputs" / "spict_official"


def read_catch(path: Path) -> tuple[list[float], list[float], list[int]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return (
        [float(r["time"]) for r in rows],
        [float(r["obsC"]) for r in rows],
        [int(float(r["flag"])) for r in rows],
    )


def read_index(path: Path) -> tuple[list[float], list[float], list[int]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return (
        [float(r["time"]) for r in rows],
        [float(r["obsI"]) for r in rows],
        [int(float(r["flag"])) for r in rows],
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--reuse", action="store_true", help="复用同一输入的历史运行")
    args = parser.parse_args()

    catch_file = EXAMPLE_DIR / "catch.csv"
    index_file = EXAMPLE_DIR / "index.csv"
    if not catch_file.exists() or not index_file.exists():
        print(f"官方示例数据未导出，正在从已安装的 spict 包导出到 {EXAMPLE_DIR} ...")
        try:
            from core.official_inputs import ensure

            ensure("spict", EXAMPLE_DIR)
        except Exception as exc:
            print(f"导出失败：{exc}")
            print("可用 Rscript tools/export_official_example.R <目录> 手工导出")
            return 2

    c_time, c_obs, c_flag = read_catch(catch_file)
    i_time, i_obs, i_flag = read_index(index_file)

    data = SpictInput(
        catch_time=c_time,
        catch=c_obs,
        catch_flag=c_flag,
        index_time=i_time,
        index=i_obs,
        index_flag=i_flag,
        dtc=1.0,
        dti=1.0,
    )

    adapter = SpictAdapter(ROOT / "runs")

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

    payload = {
        "artifact": artifact.to_dict(),
        "environment": env,
        "results": results,
        "diagnostics": diagnostics,
    }

    # 校验对象是 results 段，不是外面这层包装。
    # output.schema.json 的根就是 {status, model_id, quantities, provenance, limitations}，
    # 即 extract_results() 的返回值。此前本脚本只 dump 不校验，导致
    # 「产物到底合不合规」没人知道——把包装层丢进校验器会稳定报「缺 status」，
    # 那不是产物不合格，是校验对象错了。
    schema = json.loads((ROOT / "schemas" / "output.schema.json").read_text(encoding="utf-8"))
    errors = [f"{list(e.path)}: {e.message}" for e in jsonschema.Draft7Validator(schema).iter_errors(results)]
    if errors:
        print("产物不符合 output.schema.json：")
        for e in errors[:10]:
            print("  -", e)
        return 4

    out_file = ROOT / "runs" / "official_example_results.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"trace_id: {artifact.trace_id}")
    print(f"耗时: {artifact.duration_s:.2f}s  复用: {artifact.reused}")
    print(f"诊断可用: {diagnostics['usable']}  (收敛={diagnostics['convergence']}, sd有限={diagnostics['sd_finite']})")
    print(f"B/Bmsy: {results['quantities']['stock_status']['B_over_Bmsy']['value']}")
    print(f"F/Fmsy: {results['quantities']['stock_status']['F_over_Fmsy']['value']}")
    print(f"产物: {out_file}")
    print("\n下一步：把上面的关键量回填 models/spict/validation.yaml 的 reference_example.expected，")
    print("       并把 execution_status 改为 runs_example、validation_status 改为 l1_software_repro，")
    print("       同时在 version_pin.commit 填写当前 spict 源码提交号（Schema 会强制校验）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
