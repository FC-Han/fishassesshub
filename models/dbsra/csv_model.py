#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA 的 CSV 入口（插件）。

这个文件只做三件事：判断这份数据能不能喂给 DB-SRA、把 DB-SRA 的输入参数
从命令行选项里拼出来、交给适配器跑。它不开 CSV、不解析列名——那是
`core.data_probe` 的职责，两套判据并存迟早会打架。

DB-SRA 只吃渔获，但必须给成熟年龄：它在实现里是产量函数的滞后项，缺了会静默偏 8%。

注册方式：import 时调用 `register(...)`，`core.csv_registry` 扫描
`models/*/csv_model.py` 时自动加载。搬出来之后 `assess.py` 不再认识这个模型名——
以后加同类模型不用再碰主程序。
"""

from __future__ import annotations

import argparse
import math
from typing import Any

from core import data_probe
from core.csv_api import do_run as _do_run
from core.csv_api import workdir as _workdir
from core.csv_registry import CsvModel, register


def run(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.dbsra_adapter import DbsraAdapter, DbsraInput

    if opts.agemat is None:
        return {
            "status": "skipped",
            "model_id": "dbsra",
            "reason": "DB-SRA 必须给成熟年龄（--agemat）。它在实现里是产量函数的滞后项，"
                      "不传不会报错、但会静默去掉滞后项，实测 OFL 偏 8%。",
        }

    catch = bundle.catch
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "dbsra",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。DB-SRA 按年递推，"
                      "缺一年不能被当成 0 渔获，也不能被静默跳过。",
        }

    data = DbsraInput(
        year=[int(y) for y, _ in catch.present()],
        catch=[float(v) for _, v in catch.present()],
        agemat=int(opts.agemat),
        nsims=int(opts.nsims),
        # 种子必须固定：dbsra 自己不设种子，不设就没有任何可复现性
        seed=int(opts.seed),
    )
    if opts.depletion:
        lo, _, hi = str(opts.depletion).partition(",")
        if not hi.strip():
            # 只给一个数时早先是 float("") 直接崩，用户看到的是 Python 堆栈。
            # 而 DB-SRA 的结论对耗竭先验极敏感（文档先验 0.10→0.40，OFL 中位数
            # 差 2.35 倍），拿单点硬凑一个区间等于替用户编一个范围。
            return {
                "status": "skipped",
                "model_id": "dbsra",
                "reason": f"--depletion 要给区间（低,高），例如 0.3,0.5；"
                          f"只给 {lo} 一个数说不清范围。这个先验直接决定结论，不替你猜。",
            }
        data.depletion_prior = {"dist": "unif", "low": float(lo), "up": float(hi)}

    if opts.m_prior:
        med, _, sdlog = str(opts.m_prior).partition(",")
        if not sdlog.strip():
            return {
                "status": "skipped",
                "model_id": "dbsra",
                "reason": f"--m-prior 要给「中位数,对数标准差」，例如 0.4,0.6；"
                          f"只给 {med} 一个数时不知道离散程度。",
            }
        # DB-SRA 的 M 以 lnorm 给出，参数是**对数尺度**的 mean/sd。
        # 用户给的是生物学习惯的中位数（0.055/yr 这种），这里换成 meanlog。
        # 直接让用户填 meanlog=-2.90 会算错——负号容易被 argparse 当成选项。
        data.natural_mortality = {
            "dist": "lnorm",
            "mean": math.log(float(med)),
            "sd": float(sdlog),
        }

    adapter = DbsraAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


register(CsvModel(
    model_id="dbsra",
    title="DB-SRA",
    handler=run,
    required_items=('catch_series',),
    params=('--agemat', '--depletion', '--m-prior', '--nsims', '--seed'),
    note="DB-SRA 只吃渔获，但必须给成熟年龄：它在实现里是产量函数的滞后项，缺了会静默偏 8%",
    source=__file__,
))
