#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CSV 入口的共享运行时：运行目录、输入校验、取结果、参数解析。

为什么单独抽出来：这四件事以前是 assess.py 里的私有函数（`_workdir`、
`_do_run`、`_split_pair`、`_read_age_csv`），五个模型的 `_run_*` 都在调它们。
一旦模型入口改成插件（models/<id>/csv_model.py 自注册），插件就不能再
`import assess`——那会形成循环，而且插件要依赖主程序内部私有名，
等于「可扩展」只是换了个说法的耦合。

所以把可复用的部分提到这里，插件只依赖这个模块和 adapters/。
这里没有任何模型名，加模型不需要改这个文件。
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from core.assessment_adapter import AdapterError


def workdir(opts: argparse.Namespace) -> Path:
    """适配器的运行目录放在 --out 下面，而不是仓库根的 runs/。

    理由：报告是交付物，产物是它的证据。证据留在交付物旁边，用户拷贝/删除
    整个目录时两者一起走；留在仓库根会出现「报告删了、runs 里还堆着几百兆
    半成品」的情况，而且无法判断哪个 run 对应哪份报告。

    必须 resolve() 成绝对路径：适配器把 run_dir 同时作为子进程的 cwd 和
    命令行参数传下去，相对路径会在 cwd 里再拼一次，变成
    `out/x/runs/k/out/x/runs/k/input/catch.csv`。这个错的表现是
    「cannot open the connection」——错误信息完全指不到路径拼接。
    """
    return Path(opts.out).resolve()



def split_pair(text: str | None) -> list[float] | None:
    """解析 "0.2,0.8" 这类二元参数。返回 None 表示用户没给。

    故意不做「只给一个数就自动补另一个」：CMSY 的窗口与 r 区间都是闭区间，
    半截默认值会让另一个端由内置规则决定，而用户看不到自己实际上给了什么。
    """
    if not text:
        return None
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"需要两个用逗号分隔的数值，收到 {text!r}")
    return [float(parts[0]), float(parts[1])]



def read_age_csv(path: str) -> tuple[tuple[tuple[int, int, float], ...], tuple[tuple[int, float], ...]]:
    """读年龄组成长表：year, age, count[, nsamp]。

    刻意要求长表而不是宽表：宽表的列是年龄，列名一改（比如 1+ 写成 1plus）
    就会静默丢箱；长表每行都自带年龄，丢不了。

    列名容错只做「同一件事的不同写法」，不做语义猜测：`n` 是本库里自己的样例
    都在用的写法（rceattle_comp_pollock.csv 就是 year,age,n），早先只认 `count`，
    于是用户拿一张完全正确的年龄组成表来，得到「年龄 CSV 缺列 ['count']」。
    这不是数据错，是入口太挑。
    """
    import csv

    # 尾数的常见写法。按顺序取第一个命中的，避免一张表里同时有 n 和 count 时不确定。
    n_aliases = ("count", "n", "number", "freq", "frequency", "nsamp_obs",
                 "catchno", "尾数", "数量", "频数")
    nsamp_aliases = ("nsamp", "sample_size", "samples", "n_samp", "样本量", "样品数")

    age_obs: list[tuple[int, int, float]] = []
    nsamp: dict[int, float] = {}
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip().lower(): c for c in (reader.fieldnames or [])}
        need = ("year", "age")
        miss = [c for c in need if c not in cols]
        n_key = next((a for a in n_aliases if a in cols), None)
        if n_key is None:
            miss.append("count")
        if miss:
            raise ValueError(
                f"年龄 CSV 缺列 {miss}，实际列：{list(cols)}"
                f"（要有 year、age 和尾数列，尾数写成 "
                f"{'/'.join(n_aliases[:3])} 都认）")
        nsamp_col = next((cols[a] for a in nsamp_aliases if a in cols), None)
        for row in reader:
            y = int(float(row[cols["year"]]))
            a = int(float(row[cols["age"]]))
            raw = row[cols[n_key]]
            c = float(raw) if raw not in (None, "") else 0.0
            age_obs.append((y, a, c))
            if nsamp_col and row[nsamp_col] not in (None, ""):
                nsamp[y] = float(row[nsamp_col])
    return tuple(age_obs), tuple(sorted(nsamp.items()))



def do_run(adapter, data, opts: argparse.Namespace) -> dict[str, Any]:
    try:
        env = adapter.preflight()
    except AdapterError as exc:
        # 环境没就绪（E_ENV_*）和模型跑挂是两件事：前者让人去装东西，后者让人去查模型。
        # 原来都记 failed、退出码一律 5，脚本里分不出来该往哪个方向修。
        status = "environment" if str(exc.code).startswith("E_ENV") else "failed"
        return {"status": status, "model_id": adapter.model_id,
                "error": f"[{exc.code}] {exc.message}", "detail": exc.detail}

    # 输入校验的问题全部收下：有阻断就不再往下跑，但把 warn 也带进报告
    issues = adapter.validate_input(data)
    blocking = [i for i in issues if i.severity == "block"]
    if blocking:
        return {
            "status": "failed",
            "model_id": adapter.model_id,
            "error": "输入未通过校验：" + "；".join(str(i) for i in blocking),
            "environment": env,
            "issues": [{"rule": i.rule_id, "level": i.severity, "message": i.message} for i in issues],
        }

    try:
        artifact = adapter.run(data, timeout_s=opts.timeout, reuse=opts.reuse)
    except AdapterError as exc:
        return {"status": "failed", "model_id": adapter.model_id,
                "error": f"[{exc.code}] {exc.message}", "detail": exc.detail, "environment": env}

    try:
        results = adapter.extract_results(artifact)
        diagnostics = adapter.diagnose(artifact)
    except AdapterError as exc:
        return {
            "status": "failed",
            "model_id": adapter.model_id,
            "error": f"拟合完成但产物读取失败：[{exc.code}] {exc.message}",
            "artifact": artifact.to_dict(),
            "environment": env,
        }

    return {
        "status": "ok",
        "model_id": adapter.model_id,
        "artifact": artifact.to_dict(),
        "environment": env,
        "results": results,
        "diagnostics": diagnostics,
        "warnings_from_validation": [
            {"rule": i.rule_id, "message": i.message}
            for i in issues if i.severity != "block"
        ],
    }
