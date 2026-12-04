#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SS3 的 CSV 入口（插件）。

这个文件只做三件事：判断这份数据能不能喂给 SS3、把 SS3 的输入参数
从命令行选项里拼出来、交给适配器跑。它不开 CSV、不解析列名——那是
`core.data_probe` 的职责，两套判据并存迟早会打架。

SS3 是年龄结构模型，年龄组成由 --age-csv 以长表提供；没有组成数据时它的优势不存在。

注册方式：import 时调用 `register(...)`，`core.csv_registry` 扫描
`models/*/csv_model.py` 时自动加载。搬出来之后 `assess.py` 不再认识这个模型名——
以后加同类模型不用再碰主程序。
"""

from __future__ import annotations

import argparse
from typing import Any

from core import data_probe
from core.csv_api import do_run as _do_run
from core.csv_api import read_age_csv as _read_age_csv
from core.csv_api import workdir as _workdir
from core.csv_registry import CsvModel, register


def run(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.ss3_adapter import SS3Adapter, SS3Input

    if not getattr(opts, "age_csv", None):
        return {
            "status": "skipped",
            "model_id": "ss3",
            "reason": "SS3 是年龄结构模型，需要年龄组成：用 --age-csv 提供长表"
                      "（year, age, count[, nsamp]）。没有组成数据时它的优势不存在，"
                      "应改用 spict（渔获+指数）或 dbsra（仅渔获）。",
        }

    catch = bundle.catch
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "ss3",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。SS3 要求逐年渔获，"
                      "缺年会让 F 序列出现自由段——那段 F 由平滑先验决定，不是数据决定。",
        }

    try:
        age_obs, age_nsamp = _read_age_csv(opts.age_csv)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "model_id": "ss3", "error": f"年龄 CSV：{exc}"}

    idx = bundle.index
    index_year: tuple[int, ...] = ()
    index_value: tuple[float, ...] = ()
    if idx and idx.present():
        pairs = [(int(y), float(v)) for y, v in idx.present() if v is not None]
        index_year = tuple(y for y, _ in pairs)
        index_value = tuple(v for _, v in pairs)

    data = SS3Input(
        year=tuple(int(y) for y, _ in catch.present()),
        catch=tuple(float(v) for _, v in catch.present()),
        index_year=index_year,
        index_value=index_value,
        age_obs=age_obs,
        age_nsamp=age_nsamp,
        biology={k: float(getattr(opts, k)) for k in ("linf", "k", "m", "l50", "lw_a", "lw_b", "t0")
                 if getattr(opts, k, None) not in (None, "")},
    )
    adapter = SS3Adapter(_workdir(opts))
    return _do_run(adapter, data, opts)


register(CsvModel(
    model_id="ss3",
    title="SS3",
    handler=run,
    required_items=('catch_series', 'age_composition'),
    params=('--age-csv', '--linf', '--k', '--m', '--l50', '--lw-a', '--lw-b', '--t0'),
    note="SS3 是年龄结构模型，年龄组成由 --age-csv 以长表提供；"
         "L∞/K/M/L50/体重-体长不给就用模板鱼的值（报告会标明）",
    source=__file__,
))
