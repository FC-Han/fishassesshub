#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""按手里的数据反查候选模型。

这个工具回答的是「能跑什么」，不是「哪个最好」。
三件事刻意不做：
  1. 不给模型排名——排序会让「数据条件」悄悄变成「推荐结论」；
  2. 不隐藏缺口——缺哪些输入逐条列出，而不是用一个分数带过；
  3. 不越过 role——MSE 工具和参数估计工具不会被当成评估模型推荐。

用法：
  python tools/select_models.py --have catch_series,abundance_index
  python tools/select_models.py --have catch_series --want stock_status
  python tools/select_models.py --list-inputs
  python tools/select_models.py --model spict          # 看单个模型的完整要求

退出码：0 正常；2 文件缺失；3 输入词不认识。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
MATRIX = ROOT / "library" / "selection" / "matrix.yaml"
REGISTRY = ROOT / "registry" / "models.yaml"


def load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        print(f"缺少 {path}", file=sys.stderr)
        sys.exit(2)
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def main() -> int:
    ap = argparse.ArgumentParser(description="数据条件 → 候选模型")
    ap.add_argument("--have", default="", help="逗号分隔的输入 id，见 --list-inputs")
    ap.add_argument("--want", default="", help="逗号分隔的输出 id，过滤结果")
    ap.add_argument("--list-inputs", action="store_true")
    ap.add_argument("--model", help="查看某个模型的完整要求")
    args = ap.parse_args()

    matrix = load_yaml(MATRIX)
    registry = {m["model_id"]: m for m in load_yaml(REGISTRY)["models"]}
    inputs = {i["id"]: i for i in matrix["inputs"]}
    outputs = {o["id"]: o for o in matrix["outputs"]}

    if args.list_inputs:
        print("可用输入 id：")
        for k, v in inputs.items():
            print(f"  {k:<24} {v['label']}  — {v.get('note','')}")
        print("\n可用输出 id：")
        for k, v in outputs.items():
            print(f"  {k:<24} {v['label']}")
        return 0

    if args.model:
        row = next((m for m in matrix["models"] if m["model_id"] == args.model), None)
        if row is None:
            print(f"矩阵里没有 {args.model}")
            return 1
        print(f"{row['model_id']}  ({registry.get(row['model_id'], {}).get('role', '?')})")
        print(f"  requires: {', '.join(row['requires'])}")
        print(f"  optional: {', '.join(row.get('optional') or []) or '(无)'}")
        print(f"  outputs : {', '.join(row['outputs'])}")
        print(f"  confidence: {row['confidence']}")
        print(f"  evidence  : {row['evidence']}")
        print("  caveats:")
        for c in row.get("caveats") or []:
            print(f"    - {c}")
        return 0

    have = {s.strip() for s in args.have.split(",") if s.strip()}
    unknown = have - set(inputs)
    if unknown:
        print(f"不认识的输入 id：{', '.join(sorted(unknown))}")
        print("用 --list-inputs 看可用 id")
        return 3
    want = {s.strip() for s in args.want.split(",") if s.strip()}
    unknown_w = want - set(outputs)
    if unknown_w:
        print(f"不认识的输出 id：{', '.join(sorted(unknown_w))}")

    rows = []
    for row in matrix["models"]:
        require = set(row["requires"])
        missing = require - have
        if want and not (want & set(row["outputs"])):
            continue
        role = registry.get(row["model_id"], {}).get("role", "?")
        rows.append((len(missing), row, missing, role))

    # 只按「缺几个输入」分组，不在组内排名
    rows.sort(key=lambda r: r[0])

    ready = [r for r in rows if r[0] == 0]
    near = [r for r in rows if r[0] == 1]
    far = [r for r in rows if r[0] > 1]

    def show(title: str, group: list, note: str) -> None:
        if not group:
            return
        print(f"\n{title}")
        print(f"  {note}")
        for _, row, missing, role in group:
            flag = "" if role == "assessment_model" else f"  [role={role}，不是评估模型]"
            print(f"  - {row['model_id']:<12} confidence={row['confidence']:<6} 输出={','.join(row['outputs'])}{flag}")
            if missing:
                print(f"      还缺：{', '.join(sorted(missing))}")
            for c in (row.get("caveats") or [])[:2]:
                print(f"      ! {c}")

    print(f"手里有：{', '.join(sorted(have)) or '(空)'}")
    show("现在就能跑", ready, "输入齐了，但「能跑」不等于「该用」——看 caveats")
    show("补一项数据就能跑", near, "缺的那一项往往决定可行性")
    show("差距较大", far, "列出来是为了知道边界，不是待办清单")

    print("\n提醒：选择模型还需要检验假设是否成立（指数是否代表生物量、体长样本是否有代表性），")
    print("      这一步不能由数据清单代劳。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
