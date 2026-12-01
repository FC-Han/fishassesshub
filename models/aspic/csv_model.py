#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ASPIC 的 CSV 入口（插件）。

这个文件只做三件事：判断这份数据能不能喂给 ASPIC、把 ASPIC 的输入参数
从命令行选项里拼出来、交给适配器跑。它不开 CSV、不解析列名——那是
`core.data_probe` 的职责，两套判据并存迟早会打架。

ASPIC 用整年、渔获是一年一个数；它需要一条丰度指数来定位尺度，否则 MSY 与 q 不可分。

注册方式：import 时调用 `register(...)`，`core.csv_registry` 扫描
`models/*/csv_model.py` 时自动加载。搬出来之后 `assess.py` 不再认识这个模型名——
以后加同类模型不用再碰主程序。
"""

from __future__ import annotations

import argparse
from typing import Any

from core import data_probe
from core.csv_api import do_run as _do_run
from core.csv_api import workdir as _workdir
from core.csv_registry import CsvModel, register


def run(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    """ASPIC 与 spict 吃同样的东西（渔获 + 一条相对丰度指数），但时间语义相反：

    spict 用连续时间、渔获是区间观测；ASPIC 用整年、渔获是那一年一个数。
    所以这里不做 dtc/dti 的构造，只要求「年份是整数、两表都对得上」。
    """
    from adapters.aspic_adapter import AspicAdapter, AspicInput, IndexSeries

    if not bundle.index or not bundle.index.present():
        return {
            "status": "skipped",
            "model_id": "aspic",
            "reason": "ASPIC 需要一条相对丰度指数来定位尺度：只有渔获时 MSY 与 q 不可分。"
                      "用 --index 提供指数，或改用 dbsra（纯渔获）。",
        }

    catch_map = {int(y): float(v) for y, v in bundle.catch.present()}
    index_map = {int(y): float(v) for y, v in bundle.index.present()}
    years = sorted(set(catch_map) & set(index_map))

    if len(years) < 8:
        return {
            "status": "skipped",
            "model_id": "aspic",
            "reason": f"两表共同年份只有 {len(years)} 个。ASPIC 的参考点要靠足够长的"
                      "生物量轨迹来约束；实测截到 8 年时 B/Bmsy 会偏 +28%（见 model.yaml#L04）。"
                      "至少给 15 年，少于 8 年不建议跑。",
        }

    gaps = [(a, b) for a, b in zip(years, years[1:]) if b != a + 1]
    if gaps:
        head = "；".join(f"{a}→{b}" for a, b in gaps[:3])
        return {
            "status": "skipped",
            "model_id": "aspic",
            "reason": f"年份有缺口（{head}）。ASPIC 要求年份连续：缺口会被当成「那年渔获为 0」，"
                      "看起来像休渔，实际是缺数据。请补齐或改用支持断档的方法。",
        }

    data = AspicInput(
        years=years,
        catch=[catch_map[y] for y in years],
        indices=[IndexSeries(name="index", values=[index_map[y] for y in years])],
    )
    adapter = AspicAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


register(CsvModel(
    model_id="aspic",
    title="ASPIC",
    handler=run,
    required_items=('catch_series', 'abundance_index'),
    params=('--index',),
    note="ASPIC 用整年、渔获是一年一个数",
    source=__file__,
))
