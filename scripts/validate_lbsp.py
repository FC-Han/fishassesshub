#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LBSPR L1 软件复现验证：官方数据跑两次、逐位比对、留证。

三件事必须分开：
  1. 软件能跑 —— 环境就绪、官方示例不出错；
  2. 数值可复现 —— 两次独立运行逐位一致；
  3. 统计上可信 —— 需要模拟-重估，**本脚本不做**。

本脚本只负责前两件，并把实际输出落盘供 validation.yaml 逐条引用。
第 3 件在 LBSPR 上没有官方验收工具（不像 SPiCT 有 validate.spict），
因此不做任何冒充：validation.yaml 里 validation_status 保持 l1。

用法：
  python scripts/validate_lbsp.py [--tolerance 0]
  python scripts/validate_lbsp.py --write-baseline   # 重新捕获基线数值

退出码：0 全部通过；2 环境未就绪；3 运行失败；4 可重复性不达标；5 与基线不符。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.lbsp_adapter import LbspAdapter, LbspInput  # noqa: E402

EVIDENCE = ROOT / "models" / "lbspr" / "validation" / "evidence"
BASELINE = EVIDENCE / "baseline.json"
R_SCRIPT = ROOT / "models" / "lbspr" / "reference" / "lbsp_fit.R"

# 官方示例（LBSPR 包内置 LFreq_MultiYrHead.csv + vignette 参数）的逐年 SPR。
# 数值来源：本机 2026-11-18 实跑，见 evidence/official/key_quantities.json
EXPECTED_SPR = [
    0.437238776510891,
    0.439079350906653,
    0.432217497624476,
    0.483012052931960,
    0.350710466323706,
    0.540465718612767,
]


def export_official(adapter: LbspAdapter) -> LbspInput:
    """用包内官方 CSV 构造输入，走我们自己的输入契约（不另开一条路径）。"""
    assert adapter.rscript
    code = (
        '.libPaths(c("%s", .libPaths())); library(jsonlite); library(LBSPR);'
        'd <- read.csv(file.path(DataDir(),"LFreq_MultiYrHead.csv"), check.names=FALSE);'
        'cat(toJSON(list(bins=as.numeric(d[[1]]), years=as.numeric(colnames(d)[-1]),'
        ' counts=lapply(seq_len(nrow(d)), function(i) as.numeric(d[i,-1])))))'
    ) % str((ROOT / ".rlib")).replace("\\", "/")
    proc = subprocess.run([adapter.rscript, "-e", code], capture_output=True, text=True)
    if proc.returncode != 0 or "{" not in (proc.stdout or ""):
        raise RuntimeError(f"导出官方示例失败: {(proc.stderr or '')[-400:]}")
    raw = json.loads(proc.stdout[proc.stdout.index("{") :])
    return LbspInput(
        linf=100.0,
        mk=1.5,
        l50=66.0,
        l95=70.0,
        years=[int(y) for y in raw["years"]],
        bins=[float(b) for b in raw["bins"]],
        counts=[[float(v) for v in row] for row in raw["counts"]],
        species="LBSPR official example (LFreq_MultiYrHead.csv)",
        l_units="mm",
        bin_width=5.0,
    )


def compare(actual: list[float], expected: list[float], tol: float) -> list[str]:
    problems = []
    if len(actual) != len(expected):
        return [f"长度不一致: 实际 {len(actual)}，基线 {len(expected)}"]
    for i, (a, e) in enumerate(zip(actual, expected)):
        if abs(a - e) > tol:
            problems.append(f"第 {i} 年 SPR: 实际 {a!r}，基线 {e!r}，差 {abs(a - e):.3e} > {tol}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tolerance", type=float, default=0.0, help="允许的绝对差，默认 0（逐位一致）")
    ap.add_argument("--write-baseline", action="store_true", help="把本次结果写成新基线")
    args = ap.parse_args()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    adapter = LbspAdapter(EVIDENCE / "_work")
    try:
        pre = adapter.preflight()
    except Exception as exc:  # noqa: BLE001 - 环境问题统一按 2 退出
        print(f"[环境未就绪] {exc}", file=sys.stderr)
        return 2
    print(f"R {pre['r_version']} / {pre['package']} {pre['package_version']} @ {pre['package_dir']}")

    data = export_official(adapter)
    issues = [str(i) for i in adapter.validate_input(data)]
    blocking = [s for s in issues if "/block]" in s]
    print(f"输入校验: {len(issues)} 项提示，{len(blocking)} 项阻断")
    if blocking:
        for s in blocking:
            print("  " + s, file=sys.stderr)
        return 3

    runs: list[dict] = []
    for tag in ("run1", "run2"):
        # 两次必须落在**不同**的 workdir：run 目录由输入哈希决定，
        # 同一 workdir 下第二次会写入同一目录并覆盖第一次的产物，
        # 「逐位一致」就成了拿自己跟自己比。
        worker = LbspAdapter(EVIDENCE / f"_work_{tag}")
        art = worker.run(data, reuse=False, timeout_s=300)
        key = json.loads(art.path("key_quantities.json").read_text(encoding="utf-8"))
        diag = worker.diagnose(art)
        runs.append({"tag": tag, "artifact": art, "key": key, "diag": diag})
        print(f"  {tag}: SPR[0]={key['spr'][0]!r}  usable={diag['usable']}  dir={art.run_dir.name}")

    a, b = runs[0]["key"], runs[1]["key"]
    reproducible = a["spr"] == b["spr"] and a["fm"] == b["fm"] and a["nll"] == b["nll"]
    print(f"两次运行逐位一致: {reproducible}")

    problems = compare(a["spr"], EXPECTED_SPR, args.tolerance)
    if problems:
        print("与基线不符:", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)

    summary = {
        "environment": pre,
        "spr": a["spr"],
        "fm": a["fm"],
        "nll": a["nll"],
        "spr_mean": a["spr_mean"],
        "reproducible": reproducible,
        "matches_baseline": not problems,
        "diagnostics_usable": runs[0]["diag"]["usable"],
        "spr_cv": runs[0]["diag"]["spr_cv"],
        "descriptive": runs[0]["diag"]["descriptive"],
    }
    (EVIDENCE / "validation_run.json").write_text(
        json.dumps(summary, ensure_ascii=True, indent=2), encoding="utf-8"
    )
    print(f"摘要已写入 {EVIDENCE / 'validation_run.json'}")

    if args.write_baseline:
        BASELINE.write_text(json.dumps(a, ensure_ascii=True, indent=2), encoding="utf-8")
        print(f"基线已更新 {BASELINE}")

    if not reproducible:
        return 4
    if problems:
        return 5
    if not runs[0]["diag"]["usable"]:
        print("诊断未通过，见 diagnostics.json", file=sys.stderr)
        return 3
    print("L1 软件复现：通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
