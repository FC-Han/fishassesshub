#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 extern 的 FishBase 导出表裁成项目要用的列，落到 data/fishbase/。

为什么要有这一步
----------------
FishBase 的原始导出（rfishbase 的底层表）一共 59 MB：

    species.csv     25 MB   36 132 行   学名 ↔ SpecCode、最大体长、寿命
    popgrowth.csv  5.7 MB   13 426 行   L∞ / K / M / tmax / Lm / 出处 / 海区
    maturity.csv   1.9 MB    9 532 行   体长成熟
    ecology.csv    7.7 MB              食性、栖息地（评估模型不用）
    ecosystem.csv   19 MB              生态模型用

其中 90% 的列与资源评估无关：图片文件名、养殖状况、钓具代码、水族箱适养性。
整个塞进仓库换来的只是 clone 变慢，换不来任何可核对性——真正要核对的是
「L∞=94.4 出自哪篇文献」，而那一列（PopGrowthRef）我们留着。

所以这里做一次**只减列、不减行**的裁剪：行一行不丢（丢行就没法说
「这个物种查不到」），列只留评估链路真正读的那些。原文件 md5 与行数写进
meta.json，任何人拿原始导出重跑本脚本应当得到逐字节相同的输出。

用法
----
    python tools/import_fishbase.py --src I:/fishbase
    python tools/import_fishbase.py --src I:/fishbase --check   # 只核对，不写

重建后 `agent/lifehistory.py` 会自动读 data/fishbase/ 下的表。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "data" / "fishbase"

# 只保留评估链路真正读的列。加列请同时改 agent/lifehistory.py 的解析，
# 否则会变成「表里有、代码看不见」的死列。
TABLES: dict[str, list[str]] = {
    "species.csv": [
        "SpecCode", "Genus", "Species", "FBname", "Length", "LTypeMaxM",
        "LongevityWild", "FamCode", "DemersPelag", "Fresh", "Brack", "Saltwater",
    ],
    "popgrowth.csv": [
        "SpecCode", "Sex", "Loo", "K", "to", "tmax", "M", "MethodM", "Mquality",
        "Lm", "LmLoo", "Winfinity", "b", "Locality", "YearStart", "YearEnd",
        "PopGrowthRef", "C_Code", "E_CODE", "Temperature", "Number", "r2",
    ],
    "maturity.csv": [
        "Speccode", "Sex", "Lm", "LCL_Lm", "UCL_Lm", "LmaxStudy", "Locality",
        "MaturityRefNo", "AgeMatMin",
    ],
}

# 原表的列名大小写不一致（species 用 SpecCode、maturity 用 Speccode），
# 输出一律小写，读表只要认一套名字。
OUT_NAMES = {
    "spec_code": "speccode", "genus": "genus", "species": "species",
}


def _md5(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _lower_row(row: dict[str, str]) -> dict[str, str]:
    return {(k or "").strip().lower(): (v if v is not None else "") for k, v in row.items()}


def trim(src: Path, cols: list[str]) -> tuple[str, int]:
    """只减列不减行。返回 (csv 文本, 行数)。"""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    want = [c.lower() for c in cols]
    w.writerow(want)
    n = 0
    with src.open("r", encoding="utf-8", errors="replace", newline="") as f:
        for row in csv.DictReader(f):
            low = _lower_row(row)
            w.writerow([low.get(c, "NA") for c in want])
            n += 1
    return buf.getvalue(), n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="裁剪 FishBase 导出表并落到 data/fishbase/")
    ap.add_argument("--src", required=True, help="原始导出目录，如 I:/fishbase")
    ap.add_argument("--out", default=str(OUT_DIR), help="输出目录，默认 data/fishbase")
    ap.add_argument("--check", action="store_true", help="只核对现有产物，不重写")
    args = ap.parse_args(argv)

    src = Path(args.src)
    if not src.is_dir():
        print(f"源目录不存在：{src}", file=sys.stderr)
        return 2
    out = Path(args.out)

    meta_path = out / "meta.json"
    if args.check:
        if not meta_path.is_file():
            print(f"没有 {meta_path}，先不带 --check 跑一次", file=sys.stderr)
            return 1
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        bad = []
        for t in meta.get("tables", []):
            p = out / t["file"]
            if not p.is_file():
                bad.append(f"{t['file']} 缺失")
                continue
            if _md5(p) != t["md5"]:
                bad.append(f"{t['file']} 内容变了（md5 不符）")
        print("核对通过" if not bad else "；".join(bad))
        return 0 if not bad else 1

    out.mkdir(parents=True, exist_ok=True)
    tables = []
    for name, cols in TABLES.items():
        p = src / name
        if not p.is_file():
            print(f"缺少源表 {p}", file=sys.stderr)
            return 2
        text, n = trim(p, cols)
        dst = out / name
        dst.write_text(text, encoding="utf-8", newline="")
        tables.append({
            "file": name,
            "rows": n,
            "bytes": dst.stat().st_size,
            "md5": _md5(dst),
            "source_md5": _md5(p),
            "source_rows_checked": n,
            "columns": [c.lower() for c in cols],
        })
        print(f"{name}: {n} 行 → {dst.stat().st_size / 1e6:.2f} MB")

    meta = {
        "dataset": "FishBase（rfishbase 底层表导出）",
        "note": (
            "只减列、不减行。原始导出在项目外（I:/fishbase，59 MB），"
            "这里保留评估链路读到的列；source_md5 是原文件指纹，"
            "拿同一份导出重跑 tools/import_fishbase.py 应得到逐字节相同的表。"
        ),
        "discipline": (
            "FishBase 是二次汇编，跨海区、跨年份、跨文献。用途是**先验**："
            "给参数一个量级与范围，不是本数据源的实测值。报告里引用时必须写明"
            "「来自 FishBase，n 条记录，中位数 X（范围 a–b）」，不能写成「实测」。"
        ),
        "imported_at": datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "tables": tables,
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"meta → {meta_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
