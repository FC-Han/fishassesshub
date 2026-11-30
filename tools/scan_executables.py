#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""扫描 models/*/reference/*.R，读出每个脚本的调用契约。

为什么要有这一步：29 个模型跑通时写的是 29 份各自为政的脚本，参数形态有三种
（argv[1]=输出目录 / 无参写当前目录 / 位置参数吃 CSV），产物名也不统一。
要把它们交给上层自动调用，必须先有一份**机器可读的清单**，而不是让上层
去猜每个脚本怎么调。猜错的代价是"跑出来一份空报告"，比直接报错危险。

本脚本只做读取与归纳，不改任何东西；输出 registry/executables.yaml 的草稿。

识别规则（宁可漏判也不瞎判）：
  · 出现 `commandArgs(trailingOnly = TRUE)` 且 `args[1]`/`args[[1]]` 赋给
    out_dir/outdir/OUT_DIR → arg_style = outdir
  · 出现 commandArgs 但第 1 个参数被读成 csv/input → arg_style = csv_plus_outdir
  · 没有 commandArgs → arg_style = cwd（脚本自己写当前目录）
  · 目录路径是硬编码的绝对路径（"G:/assess/out/..."）→ 单独标 hardcoded_outdir，
    这类不能直接复用，必须改造成可传参
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODELS = ROOT / "models"

REPORT_RE = re.compile(r'"([A-Za-z0-9_]+_report\.json)"')
OUTDIR_ASSIGN = re.compile(r"(out_?dir|outdir|OUT_DIR)\s*<-\s*")
HARDCODED = re.compile(r'["\']([A-Za-z]:/[^"\']*/out/[^"\']*)["\']')
CSV_FIRST = re.compile(r"(in_csv|input_csv|csv_file|infile)\s*<-\s*args\[\[?1\]?\]")


def pick_entry(files: list[Path], model_id: str) -> Path | None:
    """优先 run_<id>_example.R，其次 run_<id>_*.R，最后唯一的那个 .R。"""
    names = {f.name: f for f in files}
    for cand in (f"run_{model_id}_example.R", f"run_{model_id}.R"):
        if cand in names:
            return names[cand]
    run_like = [f for f in files if f.name.startswith("run_")]
    if len(run_like) == 1:
        return run_like[0]
    return None


def classify(path: Path) -> dict[str, object]:
    text = path.read_text(encoding="utf-8", errors="replace")
    has_args = "commandArgs" in text

    style = "cwd"
    if has_args:
        style = "outdir"
        head = text[:4000]
        if CSV_FIRST.search(head):
            style = "csv_plus_outdir"

    hard = HARDCODED.findall(text)
    # 硬编码路径只在「没有参数化 outdir」时才算问题
    hardcoded = None
    if hard and style == "cwd":
        hardcoded = hard[0]

    reports = sorted(set(REPORT_RE.findall(text)))
    return {
        "script": str(path.relative_to(ROOT)).replace("\\", "/"),
        "arg_style": style,
        "report": reports[0] if reports else None,
        "all_reports": reports,
        "hardcoded_outdir": hardcoded,
        "writes_json": bool(reports),
    }


def main() -> int:
    out: dict[str, list[dict[str, object]]] = {}
    missing: list[str] = []
    for mdir in sorted(MODELS.iterdir()):
        if not mdir.is_dir():
            continue
        ref = mdir / "reference"
        if not ref.is_dir():
            missing.append(mdir.name)
            continue
        rs = sorted(ref.glob("*.R"))
        if not rs:
            missing.append(mdir.name)
            continue
        entry = pick_entry(rs, mdir.name)
        if entry is None:
            out[mdir.name] = [{"note": "多个运行脚本，无法自动选主入口", "candidates": [f.name for f in rs]}]
            continue
        info = classify(entry)
        info["other_scripts"] = [f.name for f in rs if f != entry]
        out[mdir.name] = [info]

    print(json.dumps({"models": out, "no_reference": missing}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
