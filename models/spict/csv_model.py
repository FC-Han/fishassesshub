#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT 的 CSV 入口（插件）。

这个文件只做三件事：判断这份数据能不能喂给 SPiCT、把 SPiCT 的输入参数
从命令行选项里拼出来、交给适配器跑。它不开 CSV、不解析列名——那是
`core.data_probe` 的职责，两套判据并存迟早会打架。

SPiCT 用连续时间把渔获当区间观测、指数当时点观测；只有渔获时 q 与趋势不可分。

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
    from adapters.spict_adapter import SpictAdapter, SpictInput

    if not bundle.index or not bundle.index.present():
        return {
            "status": "skipped",
            "model_id": "spict",
            "reason": "SPiCT 需要一条丰度指数：只有渔获时它无法分开 q 与资源趋势。"
                      "用 --index 提供指数，或改用 dbsra（纯渔获）。",
        }

    catch = bundle.catch
    index = bundle.index

    # SPiCT 的渔获是区间观测 [t, t+dtc)，时间轴必须连续等步长（适配器 R01 会拦）。
    # 在这里先判一次，是为了给出「断在哪年」这种能直接动手改的信息，
    # 而不是让用户拿到一句 R01 再自己回去数年份。
    years = [y for y, _ in catch.present()]
    gaps = [(a, b) for a, b in zip(years, years[1:]) if b - a != 1]
    if gaps:
        head = "；".join(f"{a}→{b}" for a, b in gaps[:3])
        return {
            "status": "skipped",
            "model_id": "spict",
            "reason": f"渔获序列有断档（{head}）。SPiCT 的时间轴必须连续等步长，"
                      "断档不能自动补齐——补 0 等于宣布那年没捕捞。请在数据里补齐或改用支持断档的方法。",
        }

    # 缺失值同样是阻断：适配器的 flag=-1 表示缺失，但「缺失」和「0 渔获」是两件事，
    # 交给人决定比替人决定安全。
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "spict",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。"
                      "先决定是补 0 还是按缺失处理（flag=-1），本工具不替你选。",
        }

    data = SpictInput(
        catch_time=[float(y) for y, _ in catch.present()],
        catch=[float(v) for _, v in catch.present()],
        catch_flag=[0] * len(catch.present()),
        index_time=[float(y) for y, _ in index.present()],
        index=[float(v) for _, v in index.present()],
        index_flag=[0] * len(index.present()),
        dtc=1.0,
        dti=1.0,
    )
    adapter = SpictAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


register(CsvModel(
    model_id="spict",
    title="SPiCT",
    handler=run,
    required_items=('catch_series', 'abundance_index'),
    params=('--index',),
    note="SPiCT 用连续时间把渔获当区间观测、指数当时点观测",
    source=__file__,
))
