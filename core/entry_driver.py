# -*- coding: utf-8 -*-
"""用户数据驱动脚本的公共小工具。

`models/<id>/reference/run_*_from_*.py` 这批脚本的活是同一件事：
**把用户的输入文件装配成适配器的输入对象，跑一次，把结果写成一份带 headline
的报告**。装配逻辑每个模型都不同，但外面那层簿记相同——参数解析、报告落盘、
失败也要留下可读产物。这一层抽出来，免得每个脚本各写一份、各踩一遍同样的坑。

两条约定在这里落地：

1. **只认 `--key=value`**。传成 `--key value` 会被静默忽略，调用方以为给了。
   调度层（agent/tools.py）一律发等号形式，这里也只认等号形式。
2. **失败也写报告**。脚本退出码非零时上层只看到「以退出码 1 结束」，
   真实原因在 stderr 尾巴里；先落一份带 error 字段的 JSON，
   事后追溯时报告和日志说的是同一件事。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


def opt(argv: list[str], name: str, default: str | None = None) -> str | None:
    """取 --name=value；没有就返回 default。"""
    for a in argv:
        if a.startswith(f"--{name}="):
            return a.split("=", 1)[1]
    return default


def fnum(argv: list[str], name: str) -> float | None:
    v = opt(argv, name)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except ValueError:
        sys.exit(f"--{name} 需要一个数，收到 {v!r}")


def positionals(argv: list[str]) -> list[str]:
    """非选项参数（按出现顺序）。"""
    return [a for a in argv[1:] if not a.startswith("--")]


def two_paths(argv: list[str], usage: str) -> tuple[Path, Path]:
    """取 `<输入> <输出目录>` 两个位置参数。

    输出目录一律 mkdir：调用方（ScriptAdapter）给的是一个新的 run_dir，
    它在某些路径上会自己建、有些不会，赌它建好了就是给未来的自己埋雷。
    """
    pos = positionals(argv)
    if len(pos) < 2:
        print(usage)
        sys.exit(2)
    src, out = Path(pos[0]).resolve(), Path(pos[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    return src, out


def write_report(out_dir: Path, name: str, report: dict[str, Any]) -> None:
    (out_dir / name).write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )


def fail(out_dir: Path, name: str, report: dict[str, Any], message: str) -> int:
    """写一份带 error 的报告，打印原因，返回非零码。

    为什么不在缺参数时直接 sys.exit：上层会把它记成「模型运行失败」，
    而真实原因是「输入不全」。报告里留下 need 字段，前端才能告诉用户
    该补什么，而不是一句「跑挂了」。
    """
    print(message, flush=True)
    payload = dict(report)
    payload.setdefault("ok", False)
    payload["error"] = message
    write_report(out_dir, name, payload)
    return 1


def headline(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """过滤掉没有值的条目。

    `value is None` 进 headline，前端会渲染成一个空格子，看起来像「模型没给出
    这个量」和「这个量是 0」之间的差别消失——两者必须区分，所以直接不收录。
    """
    return [h for h in items if h.get("value") is not None]


def metric(label: str, label_zh: str, value: Any, unit: str,
           lo: Any = None, hi: Any = None) -> dict[str, Any]:
    return {"label": label, "label_zh": label_zh, "value": value,
            "lo": lo, "hi": hi, "unit": unit}
