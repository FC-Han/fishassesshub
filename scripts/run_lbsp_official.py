#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LBSPR 端到端跑通：适配器 → 统一输出 → schemas/output.schema.json。

为什么单独写这个脚本，而不是复用 ``scripts/validate_lbsp.py``：
那个脚本验的是「R 参考脚本跑两遍是否逐位一致」，属于 L1 软件复现，
全程不经过 ``LbspAdapter``。不适配器跑通，``execution.status`` 就只能停在
``implemented``（纪律七），``agent_ready`` 永远是 false。

本脚本做的是另一件事：把同一份官方示例**喂给适配器**，让
``run() → extract_results() → diagnose()`` 这条链真的走一遍，
产物必须过 output schema。过了才有资格把 status 写成 ``tested``。

输入取自 ``models/lbspr/validation/evidence/official/input_used.csv``
——那是 ``lbsp_fit.R --official`` 从 LBSPR 包里原样落盘的，
不是另抄一份，避免「脚本读的数据」与「证据里的数据」悄悄分叉。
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

from adapters.lbsp_adapter import LbspAdapter, LbspInput  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

INPUT_CSV = ROOT / "models" / "lbspr" / "validation" / "evidence" / "official" / "input_used.csv"
OUTPUT_SCHEMA = ROOT / "schemas" / "output.schema.json"

# 与 lbsp_fit.R --official 的 pars 逐项一致。写死在这里而不是读 JSON，
# 是为了让「脚本用了什么参数」在本文件里一眼可见；不一致会被下面的
# 断言当场抓住（见 check_against_reference_evidence）。
OFFICIAL_PARS = {
    "linf": 100.0,
    "mk": 1.5,
    "l50": 66.0,
    "l95": 70.0,
    "bin_width": 5.0,
    "cv_linf": 0.1,
}


def read_composition(path: Path) -> tuple[list[int], list[float], list[list[float]]]:
    """读「Length × 年份」矩阵，返回 (years, bins, counts[bins][years])。

    方向必须与 ``LbspInput.counts`` 一致（行=体长组，列=年份）。
    转置不会报错，只会让年份与体长组对调后算出看似合理的 SPR——
    所以这里不做任何自动转置猜测，读进来是什么方向就传什么方向。
    """
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    header = rows[0]
    year_cols = header[1:]
    if not year_cols:
        raise SystemExit(f"输入表缺少年份列：{path}")
    years = [int(y) for y in year_cols]

    bins: list[float] = []
    counts: list[list[float]] = []
    for row in rows[1:]:
        if not row or not row[0].strip():
            continue
        bins.append(float(row[0]))
        counts.append([float(v) for v in row[1:]])
    if not bins:
        raise SystemExit(f"输入表没有体长组：{path}")
    return years, bins, counts


def check_against_reference_evidence(results: dict) -> list[str]:
    """把适配器产物与 R 参考脚本的产物对一遍。

    适配器跑通 ≠ 适配器算对。``execution.status = tested`` 的含义是
    「端到端跑通且产物符合 schema」，但如果只验 schema，一个把 SPR 全填 0
    的实现也能过。所以这里额外要求：同一份数据、同一组参数，
    适配器的逐年 SPR 与 ``lbsp_fit.R`` 的结果在 1e-6 内一致。

    1e-6 而不是逐位相等：两边都调 LBSPR 的 C++ 例程，理论上应逐位相同；
    留 1e-6 是为了容纳 CSV 落盘时的有效位截断（写到 10 位有效数字，
    对 0.4 量级的值约 1e-10 的量化步长），不是给算法差异留余地。
    """
    ref_path = ROOT / "models" / "lbspr" / "validation" / "evidence" / "official" / "per_year.csv"
    if not ref_path.exists():
        return [f"缺少参考产物 {ref_path}，无法核对适配器是否算对"]
    with ref_path.open(encoding="utf-8", newline="") as fh:
        ref = list(csv.DictReader(fh))
    ref_spr = [float(r["SPR"]) for r in ref]

    # quantities.series.SPR 的 value 是纯数值列表（不是带 name/unit 的对象列表），
    # 与 spict/dbsra 的逐点结构不同——这里按它的实际形状读。
    got_vals = ((results["quantities"].get("series") or {}).get("SPR") or {}).get("value") or []
    if len(got_vals) != len(ref_spr):
        return [f"逐年 SPR 长度不一致：适配器 {len(got_vals)}，参考 {len(ref_spr)}"]
    diffs = [abs(a - b) for a, b in zip(got_vals, ref_spr)]
    if max(diffs) > 1e-6:
        worst = max(range(len(diffs)), key=lambda i: diffs[i])
        return [
            "逐年 SPR 与参考脚本不一致：最大差 %.3e（第 %d 年，适配器 %.9f vs 参考 %.9f）"
            % (diffs[worst], worst, got_vals[worst], ref_spr[worst])
        ]
    return []


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=600.0)
    parser.add_argument("--reuse", action="store_true", help="复用同一输入的历史运行")
    parser.add_argument("--out", default="runs/lbsp_official_results.json")
    args = parser.parse_args()

    if not INPUT_CSV.exists():
        print(f"缺少官方示例数据：{INPUT_CSV}")
        return 2

    years, bins, counts = read_composition(INPUT_CSV)
    data = LbspInput(
        years=years,
        bins=bins,
        counts=counts,
        species="LBSPR official example",
        l_units="mm",
        **OFFICIAL_PARS,
    )

    adapter = LbspAdapter(ROOT / "runs")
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

    # 1) 结构：必须过 output schema。
    # 校验对象是 results 本身，不是外面那层 {artifact, environment, ...}——
    # output.schema.json 的根就是 {status, model_id, quantities, provenance, limitations}，
    # 即 extract_results() 的返回值。把包装层丢进去校验会报「缺 status」，
    # 那是脚本拼错，不是产物不合格。
    schema = json.loads(OUTPUT_SCHEMA.read_text(encoding="utf-8"))
    errors = [f"{list(e.path)}: {e.message}" for e in jsonschema.Draft7Validator(schema).iter_errors(results)]
    if errors:
        print("产物不符合 output.schema.json：")
        for e in errors[:10]:
            print("  -", e)
        return 4

    # 2) 数值：必须与 R 参考脚本一致（跑通 ≠ 算对）
    mismatches = check_against_reference_evidence(results)
    if mismatches:
        print("产物结构合法，但数值与参考实现不一致：")
        for m in mismatches:
            print("  -", m)
        return 5

    out_file = ROOT / args.out
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"trace_id: {artifact.trace_id}")
    print(f"耗时: {artifact.duration_s:.2f}s  复用: {artifact.reused}")
    print(f"诊断可用: {diagnostics['usable']}")
    print(f"SPR 最新: {results['quantities']['stock_status']['SPR_latest']['value']}")
    print(f"产物: {out_file.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
