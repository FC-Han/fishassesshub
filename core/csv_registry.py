#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CSV 模型的插件注册表：加一个模型不再改 assess.py。

## 为什么要有这个文件

2026-12-01 之前的写法是：`assess.py` 里一个 `CSV_MODELS = {...}` 集合、
一个 `execute()` 里的五连 `if`、加五个 `_run_*` 函数。想接第六个能吃
用户 CSV 的模型，必须打开 866 行的主程序改三处——漏一处的结果不是报错，
而是「明明支持却提示不在支持范围」或者「集合里算了它但没实现」。

这种耦合还有更坏的后果：`CSV_MODELS` 与 `execute()` 一旦漂移，网页层
（`web/catalog.py` 有自己的复述）就会说「能跑」而 CLI 不认，用户拿到的是
一句 argparse 报错，看起来像环境坏了。

所以改成：每个模型在自己的包里放一个 `csv_model.py`，import 时自注册；
`assess.py` 只保留一句「查表 + 调用」。加模型 = 新建一个文件。

## 插件契约（三条，不多）

1. **签名固定**：`handler(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict`。
   `opts` 是 `assess.py` 的 argparse 命名空间，插件只读它、不许改。
2. **不许抛异常，只许返回**：跑不了就返回
   `{"status": "skipped"|"failed", "model_id": ..., "reason"|"error": ...}`。
   异常会让整批评估中断，而一个模型的输入不满足不该拖垮别的模型。
   唯一允许的异常来源是适配器自己抛的 `AdapterError`，交给 `csv_api.do_run` 收。
3. **不许自己解析数据**：数据由 `data_probe` 读完再交给插件，插件的职责是
   「决定这份数据能不能喂给这个模型」+「构造适配器输入」。自己开 CSV 会出现
   两套列名判据，最后谁也不服谁。

## 怎么加一个

    python tools/new_model.py <model_id> --kind csv

它会生成 `models/<id>/csv_model.py` 骨架、登记项与自检。详见 docs/extend.md。
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
MODELS_DIR = ROOT / "models"

# 插件的固定签名。写成别名是为了在 dataclass 上标类型，也让契约在代码里可见。
Handler = Callable[[Any, argparse.Namespace], dict[str, Any]]


@dataclass(frozen=True)
class CsvModel:
    """一个能吃用户渔获 CSV 的模型入口。

    `required_items` 用的是选型词表（library/selection/dimensions.yaml）里的
    data_items id，不是自造的词。理由是同一件事只该有一套词汇：选型器说
    「这份数据有 catch_series」，插件也说 `required_items=("catch_series",)`，
    两边才能对得上；各写各的就会出现「选型推荐了、执行说缺数据」。
    """

    model_id: str
    title: str
    handler: Handler
    required_items: tuple[str, ...] = ()
    params: tuple[str, ...] = ()
    note: str = ""
    # 脚手架生成的占位插件必须 ready=False。否则它会进 CSV_MODELS，被选型器
    # 当成「能吃这份数据」，然后每次都返回一句「尚未实现」——用户看到的是
    # 「这个模型坏了」，而不是「这个模型还没接完」。
    ready: bool = True
    source: str = field(default="", compare=False)


_REGISTRY: dict[str, CsvModel] = {}
_LOADED = False
_PROBLEMS: list[dict[str, str]] = []


def register(spec: CsvModel) -> CsvModel:
    """由插件模块在 import 时调用。

    重复注册直接报错，不做「后者覆盖前者」：覆盖会让两个同名插件里
    有一个静默失效，而失效的那个可能才是能跑的那个。
    """
    exist = _REGISTRY.get(spec.model_id)
    if exist is not None and exist.handler is not spec.handler:
        raise ValueError(
            f"CSV 模型 {spec.model_id} 被注册了两次："
            f"{exist.source or '?'} 与 {spec.source or '?'}。"
            "同名插件必须只有一个，否则跑的是哪一个取决于 import 顺序。"
        )
    _REGISTRY[spec.model_id] = spec
    return spec


def _import_plugin(path: Path) -> None:
    mid = path.parent.name
    name = f"fah_csv_{mid}"
    if name in sys.modules:
        return
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法为 {path} 建立模块规格")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except Exception as exc:  # 单个插件炸掉不该让整个 CLI 起不来
        sys.modules.pop(name, None)
        raise exc


def discover(root: Path | None = None, force: bool = False) -> dict[str, CsvModel]:
    """扫描 models/*/csv_model.py 并执行其自注册。

    不抛异常：某个插件的 import 失败会被记进 `problems()`，其余模型照常可用。
    这一点是刻意的——接新模型的人正在改代码，他的插件坏了不该连累
    「用 spict 跑一份老数据」这件事。
    """
    global _LOADED
    if _LOADED and not force:
        return _REGISTRY
    base = Path(root or MODELS_DIR)
    if not base.is_dir():
        _LOADED = True
        return _REGISTRY

    for path in sorted(base.glob("*/csv_model.py")):
        try:
            _import_plugin(path)
        except Exception as exc:
            _PROBLEMS.append({
                "path": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
                "error": f"{type(exc).__name__}: {exc}",
            })
    _LOADED = True
    return _REGISTRY


def reload(root: Path | None = None) -> dict[str, CsvModel]:
    """测试与工具用：清空后重新发现。"""
    global _LOADED
    _REGISTRY.clear()
    _PROBLEMS.clear()
    for name in [n for n in sys.modules if n.startswith("fah_csv_")]:
        sys.modules.pop(name, None)
    _LOADED = False
    return discover(root)


def ids() -> set[str]:
    """能被调度、也真能跑的模型。占位插件不算。"""
    return {s.model_id for s in discover().values() if s.ready}


def get(model_id: str) -> CsvModel | None:
    return discover().get(model_id)


def specs() -> list[CsvModel]:
    return sorted(discover().values(), key=lambda s: s.model_id)


def problems() -> list[dict[str, str]]:
    discover()
    return list(_PROBLEMS)


def describe() -> list[dict[str, Any]]:
    """给 `--list-csv-models` 与文档用的自描述。"""
    return [
        {
            "model_id": s.model_id,
            "title": s.title,
            "ready": s.ready,
            "required_items": list(s.required_items),
            "params": list(s.params),
            "note": s.note,
        }
        for s in specs()
    ]
