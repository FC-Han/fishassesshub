#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CMSY 的 CSV 入口（插件）。

这个文件只做三件事：判断这份数据能不能喂给 CMSY、把 CMSY 的输入参数
从命令行选项里拼出来、交给适配器跑。它不开 CSV、不解析列名——那是
`core.data_probe` 的职责，两套判据并存迟早会打架。

CMSY 只吃渔获，但必须有 r 先验（恢复力分档或专家区间），否则 (r,k) 是等值线不是一个点。

注册方式：import 时调用 `register(...)`，`core.csv_registry` 扫描
`models/*/csv_model.py` 时自动加载。搬出来之后 `assess.py` 不再认识这个模型名——
以后加同类模型不用再碰主程序。
"""

from __future__ import annotations

import argparse
from typing import Any

from core import data_probe
from core.csv_api import do_run as _do_run
from core.csv_api import split_pair as _split_pair
from core.csv_api import workdir as _workdir
from core.csv_registry import CsvModel, register


def run(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.cmsy_adapter import CmsyAdapter, CmsyInput

    # r 先验二选一。缺它不是「跑得糙」，是跑不了：只凭渔获 (r,k) 是一条等值线
    if not opts.resilience and not opts.r_range:
        return {
            "status": "skipped",
            "model_id": "cmsy",
            "reason": "CMSY 需要 r 先验：给 --resilience（High/Medium/Low/Very low 四档）"
                      "或 --r-range（专家区间，如 0.2,0.8）。只凭渔获序列，"
                      "(r,k) 在 log 平面上是等值线而非一点，缺先验得到的是「没有结果」，"
                      "不是「结果更宽」。",
        }

    catch = bundle.catch
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "cmsy",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。CMSY 逐年递推，"
                      "缺一年不能被当成 0 渔获——补 0 恰好等于告诉模型「那年没捕捞」，"
                      "而低渔获年正是它推断生物量回升的证据。",
        }

    try:
        data = CmsyInput(
            year=[int(y) for y, _ in catch.present()],
            catch=[float(v) for _, v in catch.present()],
            resilience=opts.resilience,
            r_range=_split_pair(opts.r_range),
            startbio=_split_pair(opts.startbio),
            endbio=_split_pair(opts.endbio),
            n_points=int(opts.npoints),
            seed=int(opts.seed),
        )
    except ValueError as exc:
        return {"status": "failed", "model_id": "cmsy", "error": f"参数格式：{exc}"}

    adapter = CmsyAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


register(CsvModel(
    model_id="cmsy",
    title="CMSY",
    handler=run,
    required_items=('catch_series', 'stock_recruit_prior'),
    params=('--resilience', '--r-range', '--startbio', '--endbio', '--npoints', '--seed'),
    note="CMSY 只吃渔获，但必须有 r 先验（恢复力分档或专家区间），否则 (r,k) 是等值线不是一个点",
    source=__file__,
))
