#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 registry/input_contracts.yaml 渲染成一份人读的表：docs/input-contracts.md

为什么是生成而不是手写：
  这份文档已经被手写过一次，然后就漂了——YAML 里写过「rceattle 渔获用吨」，
  README 里还写着「统一按 kg」。同一件事两处说法，用户照着错的那处去准备数据，
  再回来问「为什么估不出来」。生成的东西不会漂：改 YAML、重跑脚本即可。

用法：
    python tools/contract_doc.py            # 写 docs/input-contracts.md
    python tools/contract_doc.py --check    # 只核对文件是否与 YAML 一致（CI 用）
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

OUT = ROOT / "docs" / "input-contracts.md"

ROLE_ZH = {
    "catch_series": "渔获序列", "abundance_index": "相对丰度指数",
    "age_composition": "年龄组成", "length_composition": "体长组成",
    "mean_length": "逐年平均体长", "catch_at_age": "逐年逐龄渔获",
    "geo_records": "带经纬度的逐条记录", "diet_composition": "食性/生态规格",
    "native": "原生输入（.dat / 运行目录）",
}


def _cols(role: str) -> str:
    from agent import input_contract as ic
    keys = ic.role_def(role).get("keys") or []
    if not keys:
        return "—"
    return "、".join(ic._KEY_ZH.get(k, k) for k in keys)


def build() -> str:
    from agent import input_contract as ic

    data = ic.load()
    models: dict = data.get("models") or {}
    rows: list[str] = []

    rows.append("# 每个模型要什么数据（自动生成）\n")
    rows.append("> 本文件由 `tools/contract_doc.py` 从 `registry/input_contracts.yaml` 生成，")
    rows.append("> 不要手改——改了也会被下一次生成覆盖。要改契约请改 YAML。\n")
    rows.append(f"> 生成时间基准：{data.get('updated') or '未标注'}\n")

    # 一、按数据形态分组
    rows.append("\n## 一、按「你手里有什么」查\n")
    groups: dict[str, list[str]] = {}
    for mid, spec in models.items():
        roles = [r for r in (spec.get("requires") or []) if r != "native"]
        key = "+".join(ROLE_ZH.get(r, r) for r in roles) or "原生输入"
        groups.setdefault(key, []).append(mid)
    rows.append("| 你有的表 | 能吃它的模型 |")
    rows.append("|---|---|")
    for key in sorted(groups, key=lambda k: (-len(groups[k]), k)):
        rows.append(f"| {key} | {'、'.join(sorted(groups[key]))} |")

    # 二、逐模型
    rows.append("\n## 二、逐个模型\n")
    rows.append("| 模型 | 必需 | 可选 | 渔获单位 | 最少年数 |")
    rows.append("|---|---|---|---|---|")
    for mid in sorted(models):
        spec = models[mid]
        req = [ROLE_ZH.get(r, r) for r in (spec.get("requires") or [])]
        opt = [ROLE_ZH.get(r, r) for r in (spec.get("optional") or [])]
        unit = (spec.get("unit") or {}).get("canonical") or "—"
        rows.append(f"| `{mid}` | {'、'.join(req) or '—'} | {'、'.join(opt) or '—'} | "
                    f"{str(unit).replace('|', '/')} | {ic.min_years(mid)} |")

    # 三、每张表的列
    rows.append("\n## 三、每张表要有哪些列\n")
    rows.append("| 数据项 | 列 | 说明 |")
    rows.append("|---|---|---|")
    for role, rdef in (data.get("roles") or {}).items():
        rows.append(f"| {ROLE_ZH.get(role, role)} | {_cols(role)} | "
                    f"{(rdef.get('layout') or '—')} |")

    # 四、表之外还要什么。这一节最容易被漏：用户以为「表齐了就能跑」，
    # 而这些模型的先验/边界不在表里，缺了要么报错、要么静默改变模型结构。
    noted = {mid: spec for mid, spec in models.items() if (spec.get("note") or "").strip()}
    if noted:
        rows.append("\n## 四、表之外还要什么（容易漏）\n")
        for mid in sorted(noted):
            note = " ".join(str(noted[mid]["note"]).split())
            rows.append(f"- **`{mid}`**：{note}")

    # 五、单位
    rows.append("\n## 五、单位：只有两个模型有硬性内部单位\n")
    rows.append("其余模型的单位由用户自定，**同一次运行内前后一致**即可。"
                "下面这两个不行——它们的脚本内部按固定单位运算：\n")
    for mid in sorted(models):
        unit = models[mid].get("unit") or {}
        if "accepted" not in unit:
            continue
        note = (unit.get("note") or "").replace("\n", " ").replace("  ", " ").strip()
        sib = unit.get("sibling") or {}
        rows.append(f"\n### `{mid}`\n")
        rows.append(f"- 官方单位：**{unit.get('canonical')}**")
        rows.append(f"- 接受：{'、'.join(map(str, unit['accepted']))}（脚本负责换算）")
        if sib:
            rows.append(f"- 同一份报告里混用：{ '；'.join(f'{k} 用 {v}' for k, v in sib.items()) }")
        if note:
            rows.append(f"- {note}")
    return "\n".join(rows) + "\n"


def main(argv: list[str]) -> int:
    text = build()
    if "--check" in argv:
        cur = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
        if cur != text:
            print("docs/input-contracts.md 与 registry/input_contracts.yaml 不一致，"
                  "请运行 python tools/contract_doc.py")
            return 1
        print("一致")
        return 0
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text, encoding="utf-8")
    print(f"写入 {OUT.relative_to(ROOT)}（{len(text)} 字符）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
