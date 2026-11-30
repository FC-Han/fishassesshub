#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""registry/models.yaml 结构校验。

为什么需要它：模型库最大的失败模式不是「漏了模型」，而是
「登记了一个看起来合理但根本不存在或不是官方的 URL」。
下游智能体会照着 repo 字段去 clone，错了就是整条链路的静默失败。
所以把「未核实 = 不带链接」写成可机检的规则，而不是靠人记。

依赖：pyyaml==6.0.3
运行：python tools/check_registry.py [registry/models.yaml]
退出码：0 全部通过；1 有违规。
"""

from __future__ import annotations

import io
import sys
from collections import Counter

import yaml

REQUIRED_FIELDS = (
    "id", "name", "family", "role", "engine", "batch",
    "repo", "docs", "license", "link_status", "notes",
)
ALLOWED_LINK_STATUS = {"verified", "partial", "unverified"}
ALLOWED_BATCH = {1, 2, 3}


def check(path: str) -> int:
    with io.open(path, encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)

    models = doc.get("models") or []
    errors: list[str] = []
    ids: list[str] = []

    allowed_family = set(doc["vocabularies"]["family"])
    allowed_role = set(doc["vocabularies"]["role"].keys())

    for idx, m in enumerate(models):
        tag = m.get("id") or f"#{idx}"

        missing = [f for f in REQUIRED_FIELDS if f not in m]
        if missing:
            errors.append(f"[{tag}] 缺字段: {', '.join(missing)}")
            continue

        ids.append(m["id"])

        if m["family"] not in allowed_family:
            errors.append(f"[{tag}] family 不在词表: {m['family']}")
        if m["role"] not in allowed_role:
            errors.append(f"[{tag}] role 不在词表: {m['role']}")
        if m["batch"] not in ALLOWED_BATCH:
            errors.append(f"[{tag}] batch 非法: {m['batch']}")
        if m["link_status"] not in ALLOWED_LINK_STATUS:
            errors.append(f"[{tag}] link_status 非法: {m['link_status']}")

        # 核心规则一：未核实的条目禁止携带任何 URL，防止被下游当成官方来源。
        if m["link_status"] == "unverified":
            for field in ("repo", "docs"):
                if m[field]:
                    errors.append(f"[{tag}] link_status=unverified 但 {field} 非空: {m[field]}")

        # 核心规则二：声明核实过的，至少得有一个可访问入口。
        if m["link_status"] in {"verified", "partial"} and not (m["repo"] or m["docs"]):
            errors.append(f"[{tag}] link_status={m['link_status']} 但 repo/docs 均为空")

        # 核心规则三：没有许可证信息时，notes 不允许出现「开源」「可自由分发」等结论式措辞。
        if not m["license"]:
            risky = ("开源可自由", "可自由分发", "无版权限制")
            for word in risky:
                if word in m["notes"]:
                    errors.append(f"[{tag}] license 为空但 notes 断言「{word}」")

    dup = sorted({i for i in ids if ids.count(i) > 1})
    if dup:
        errors.append(f"id 重复: {', '.join(dup)}")

    print(f"条目总数: {len(models)}")
    print(f"link_status 分布: {dict(Counter(m.get('link_status') for m in models))}")
    print(f"batch 分布: {dict(sorted(Counter(m.get('batch') for m in models).items()))}")
    print(f"已登记许可证: {sum(1 for m in models if m.get('license'))} / {len(models)}")
    print(f"角色分布: {dict(Counter(m.get('role') for m in models))}")

    if errors:
        print(f"\n发现 {len(errors)} 条违规:")
        for e in errors:
            print("  -", e)
        return 1

    print("\n通过：结构、词表与链接纪律均符合规范。")
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "registry/models.yaml"
    sys.exit(check(target))
