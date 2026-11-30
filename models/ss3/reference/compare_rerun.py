#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""比较两次 SS3 运行的 Report.sso，把「实质差异」与「未初始化内存」分开算。

为什么不能直接 sha256 或 diff：
本机实测同一份 data/control/forecast/starter 连跑两遍，Report.sso 的 sha256 不同、
文本 diff 有 8 行差异。逐行看清后只有两类，都不是模型差异：
  1. StartTime / EndTime 两行（时间戳，必然不同）；
  2. Growth_Parameters 表里 natM_amin / natM_max 两列，值在 1e-311 附近——
     这是 double 的 denormal 区，SS3 在这两个「参数位」写的是未初始化内存，
     每次运行内容不同（实测 1.4251e-311 vs 1.3033e-311）。

所以「逐位相同」这个说法在 Report.sso 文本层面是**假的**。真正成立的是：
排除时间戳与 denormal 之后，所有数值的相对差 < 1e-10。
本脚本把这个区分做成可执行的判断，而不是靠人眼看 diff 得出的印象。

用法：
  python models/ss3/reference/compare_rerun.py <dirA> <dirB>

退出码：0 = 无实质差异；1 = 有实质差异（会打印前 20 处）。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

# 时间戳与墙钟耗时行的前缀。这几行必然不同，不算模型差异。
# 'This run took' 是第三类：实测两次分别是 52 秒与 42 秒，差 10 属于正常波动，
# 但它出现在 Report.sso 的正文里，不排除就会被当成「数值不一致」。
TIMESTAMP_RE = re.compile(r"^(StartTime|EndTime):|^This run took:")

# denormal 阈值：小于它的数按「未初始化内存」处理，不参与数值比较。
# 1e-300 远低于任何有物理意义的量，同时远高于 denormal 的最小值（约 4.9e-324）。
DENORMAL_FLOOR = 1e-300

RTOL = 1e-10
ATOL = 1e-12


def is_float(tok: str) -> bool:
    try:
        float(tok)
        return True
    except ValueError:
        return False


def compare_line(la: str, lb: str) -> list[tuple[int, str, str, str]]:
    """比较两行，返回实质差异列表 [(列序, a, b, 说明)]。"""
    ta, tb = la.split(), lb.split()
    diffs: list[tuple[int, str, str, str]] = []

    if len(ta) != len(tb):
        # 结构差异（列数不同）本身就是要报的：说明输出结构变了，不是数值噪声
        diffs.append((-1, f"{len(ta)} tokens", f"{len(tb)} tokens", "列数不一致"))
        return diffs

    for i, (x, y) in enumerate(zip(ta, tb)):
        if x == y:
            continue
        if is_float(x) and is_float(y):
            fx, fy = float(x), float(y)
            # 两边都在 denormal 区：未初始化内存，单独归类，不算实质差异
            if abs(fx) < DENORMAL_FLOOR and abs(fy) < DENORMAL_FLOOR:
                continue
            scale = max(abs(fx), abs(fy))
            if abs(fx - fy) <= max(ATOL, RTOL * scale):
                continue
            diffs.append((i, x, y, f"数值差 {abs(fx - fy):.3e}（相对 {abs(fx - fy) / scale:.3e}）"))
        else:
            diffs.append((i, x, y, "非数值差异"))
    return diffs


def compare(a_dir: Path, b_dir: Path) -> int:
    fa, fb = a_dir / "Report.sso", b_dir / "Report.sso"
    for f in (fa, fb):
        if not f.exists():
            print(f"缺少 {f}", file=sys.stderr)
            return 2

    lines_a = fa.read_text(encoding="utf-8", errors="replace").splitlines()
    lines_b = fb.read_text(encoding="utf-8", errors="replace").splitlines()

    print(f"A: {a_dir}")
    print(f"B: {b_dir}")
    print(f"行数: {len(lines_a)} vs {len(lines_b)}")

    if len(lines_a) != len(lines_b):
        print("行数不同 —— 输出结构变了，先查控制文件差异，不要往下比数值")
        return 1

    skipped_ts = 0
    real: list[tuple[int, list]] = []
    for n, (la, lb) in enumerate(zip(lines_a, lines_b), start=1):
        if TIMESTAMP_RE.match(la):
            skipped_ts += 1
            continue
        d = compare_line(la, lb)
        if d:
            real.append((n, d))

    print(f"跳过时间戳行: {skipped_ts}")
    print(f"有实质差异的行: {len(real)}")

    if real:
        print("\n前 20 处实质差异：")
        for n, d in real[:20]:
            for col, x, y, why in d:
                print(f"  行 {n} 列 {col}: {x} != {y}  [{why}]")
        print(f"\n结论：FAIL —— {len(real)} 行有实质差异")
        return 1

    print("\n结论：PASS —— 排除时间戳与 denormal 后，全部数值在 "
          f"rtol={RTOL:g} / atol={ATOL:g} 内一致")
    print("注意：这不等于「逐位相同」。Report.sso 的 Growth_Parameters 表里")
    print("      natM_amin / natM_max 是未初始化内存（约 1e-311），每次运行都不同；")
    print("      它们被本脚本按 denormal 排除，不当作模型差异。")
    return 0


def main() -> int:
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    return compare(Path(sys.argv[1]), Path(sys.argv[2]))


if __name__ == "__main__":
    raise SystemExit(main())
