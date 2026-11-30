#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA 端到端跑通：适配器 → 统一输出 → schemas/output.schema.json。

为什么需要这个脚本（而不是靠 tests/test_dbsra_adapter.py）：

那里的 41 项测试全是**离线**的——``test_matches_archived_key_quantities``
读的是 ``models/dbsra/validation/evidence/official/key_quantities.json``，
``LbspAdapter``/``DbsraAdapter`` 的 ``run()`` 从未被真正调用。这能证明
「解析与校验逻辑对」，证明不了「适配器能把 R 跑起来并产出这个文件」。

而 ``model.yaml`` 的 ``execution.status: tested`` 声称后者。纪律七要求
tested = 端到端跑通且产物符合 output.schema.json——没有本机运行产物时，
那个 ``tested`` 是自我认定。本脚本把这一步补上，产物落在 ``runs/``。

输入与参数都取自归档证据，不另写一份：
  - 渔获：``reference/official_example/catch.csv``（fishmethods::cowcod 导出）
  - 先验：``validation/evidence/official/input_used.json`` 的 ``priors`` 段
这样「这次跑的是什么」与「当初的证据是什么」不会悄悄分叉。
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

from adapters.dbsra_adapter import DbsraAdapter, DbsraInput  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

CATCH_CSV = ROOT / "models" / "dbsra" / "reference" / "official_example" / "catch.csv"
ARCHIVED_INPUT = ROOT / "models" / "dbsra" / "validation" / "evidence" / "official" / "input_used.json"
ARCHIVED_KEY = ROOT / "models" / "dbsra" / "validation" / "evidence" / "official" / "key_quantities.json"
OUTPUT_SCHEMA = ROOT / "schemas" / "output.schema.json"

# 重跑与归档的一致性容差。**不能用 1e-9**：dbsra() 内部按 nsims 抽随机数，
# 即使种子相同，R 版本或 RNG 实现的差异也会让抽样序列不同。
# 因此比对的是中位数这类稳健量，容差按「分位数估计的抽样波动」给：
# nsims=2000 时中位数的相对标准误在 1% 量级，5% 足以分辨「换了个解」与「抽样抖动」。
MEDIAN_REL_TOL = 0.05


def read_catch(path: Path) -> tuple[list[int], list[float]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    years = [int(r["year"]) for r in rows]
    catch = [float(r["catch"]) for r in rows]
    return years, catch


def build_input() -> tuple[DbsraInput, dict]:
    """把归档的 input_used.json 还原成 DbsraInput。"""
    years, catch = read_catch(CATCH_CSV)
    archived = json.loads(ARCHIVED_INPUT.read_text(encoding="utf-8"))
    priors = archived["priors"]

    return (
        DbsraInput(
            year=years,
            catch=catch,
            agemat=archived["agemat"],
            refyr=archived["refyr"],
            depletion_prior=priors["btk"],
            fmsym=priors["fmsym"],
            bmsyk=priors["bmsyk"],
            natural_mortality=priors["M"],
            k_bounds=priors["k"],
            nsims=archived["nsims"],
            seed=archived["seed"],
        ),
        archived,
    )


def compare_with_archive(results: dict) -> list[str]:
    """新跑的结果与归档证据的中位数比一遍。

    比的是中位数而不是均值/分位数端点：dbsra 的区间是先验分位数，
    端点由先验宽度决定、对抽样波动更敏感，拿它当「跑对了」的判据会误报。
    """
    if not ARCHIVED_KEY.exists():
        return [f"缺少归档产物 {ARCHIVED_KEY}，无法核对"]
    ref = json.loads(ARCHIVED_KEY.read_text(encoding="utf-8"))
    got = results["quantities"]
    pairs = [
        ("MSY", got["reference_points"]["MSY"]["value"], ref["MSY"]["median"]),
        ("Bmsy", got["reference_points"]["Bmsy"]["value"], ref["Bmsy"]["median"]),
        ("Fmsy", got["reference_points"]["Fmsy"]["value"], ref["Fmsy"]["median"]),
        ("K", got["reference_points"]["K"]["value"], ref["K"]["median"]),
        ("OFL", got["management"]["OFL"]["value"], ref["OFL"]["median"]),
    ]
    problems = []
    for name, now, then in pairs:
        if now is None or then in (None, 0):
            problems.append(f"{name}: 数值缺失（now={now}, archived={then}）")
            continue
        rel = abs(now - then) / abs(then)
        if rel > MEDIAN_REL_TOL:
            problems.append(f"{name}: 中位数偏离归档 {rel:.1%}（now={now:.4g}, archived={then:.4g}）")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeout", type=float, default=900.0)
    parser.add_argument("--reuse", action="store_true")
    parser.add_argument("--out", default="runs/dbsra_official_results.json")
    args = parser.parse_args()

    if not CATCH_CSV.exists():
        print(f"缺少官方示例数据：{CATCH_CSV}")
        print("请先运行: Rscript tools/export_dbsra_official_data.R")
        return 2

    data, archived = build_input()
    adapter = DbsraAdapter(ROOT / "runs")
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
        print("产物结构合法，但数值与归档证据偏离：")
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

    acc = results["acceptance"]
    print(f"trace_id: {artifact.trace_id}")
    print(f"耗时: {artifact.duration_s:.2f}s  复用: {artifact.reused}")
    print(f"接受率: {acc['accept_rate']}")
    print(f"诊断可用: {diagnostics['usable']}")
    print(f"MSY 中位数: {results['quantities']['reference_points']['MSY']['value']}")
    print(f"产物: {out_file.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
