"""对 SS3 的 control.ss 做最小、可核对的结构性改动。

为什么不能只改 data.ss
----------------------
SS3 的观测段与 control.ss 的设定是耦合的。实测踩到的两种死法：

1. data.ss 里没有某个 survey fleet 的观测，但 control.ss 里还留着它的 Q setup
   → fatal: "no survey obs for fleet 3 but Q setup was read"
2. 只删掉 Q setup 行、没删它的 LnQ_base 参数行
   → ADMB 直接越界: "Invalid index -7 used for array range [0, 50]"

第二条尤其值得记：删了 Q 的声明却留着参数，参数行的位置就和 fleet 对不上，
越界的报错信息完全指不到真正的原因（它报的是数组下标，不是「你的 fleet 多了一个」）。
所以「关掉一个 survey fleet」必须是**成对删除**：Q setup 一行 + 该 fleet 的所有
Q 参数行（LnQ_base、可能还有 Q_extraSD）。

本模块只做这一件事，不做通用编辑——control.ss 的每个字段都影响模型设定，
通用改写等于替用户做一堆他看不见的决定。
"""

from __future__ import annotations

import re
from pathlib import Path

Q_SETUP_ANCHOR = "#_Q_setup for fleets with cpue or survey or deviation data"
Q_PARAM_ANCHOR = "#_Q_parameters"
Q_TERMINATOR = "-9999"


def _section_rows(lines: list[str], anchor: str) -> tuple[int, int] | None:
    """返回 anchor 之后「连续数据行」的 [start, end) 区间。

    跳过紧跟锚点的注释/空行（列头），到下一个以 # 开头的行或 -9999 结束。
    """
    head = None
    for i, ln in enumerate(lines):
        if ln.strip().startswith(anchor):
            head = i
            break
    if head is None:
        return None
    start = head + 1
    while start < len(lines) and (not lines[start].strip() or lines[start].lstrip().startswith("#")):
        start += 1
    end = start
    while end < len(lines):
        s = lines[end].strip()
        if not s or s.startswith("#") or s.startswith(Q_TERMINATOR):
            break
        end += 1
    return (start, end) if end > start else None


def disable_survey_fleet(control_path: Path | str, fleet: int) -> list[str]:
    """关掉某个 survey fleet：删 Q setup 行 + 该 fleet 的所有 Q 参数行。

    返回被删掉的行（供调用方写进运行记录）。空列表表示本来就没有该 fleet 的
    设定——这可能是幂等重入，也可能是定位失败，调用方要自己判断。
    """
    p = Path(control_path)
    lines = p.read_text(encoding="utf-8", errors="replace").split("\n")
    removed: list[str] = []

    # --- 1. Q_setup 段：第一列是 fleet 号 ---
    bounds = _section_rows(lines, Q_SETUP_ANCHOR)
    if bounds is None:
        raise ValueError("control.ss 里找不到 Q setup 段的数据行")
    start, end = bounds
    kept: list[str] = []
    for k in range(start, end):
        toks = lines[k].split("#")[0].split()
        if toks and re.fullmatch(r"\d+", toks[0]) and int(toks[0]) == fleet:
            removed.append(lines[k].strip())
            continue
        kept.append(lines[k])
    if removed:
        lines[start:end] = kept

    # --- 2. Q_parameters 段：按注释里的 (fleet) 标记 ---
    bounds = _section_rows(lines, Q_PARAM_ANCHOR)
    if bounds is not None:
        start, end = bounds
        kept = []
        pat = re.compile(rf"\({fleet}\)\s*$")
        for k in range(start, end):
            tail = "#" + lines[k].split("#", 1)[1] if "#" in lines[k] else ""
            if pat.search(tail.strip()):
                removed.append(lines[k].strip())
                continue
            kept.append(lines[k])
        if len(kept) != (end - start):
            lines[start:end] = kept

    if removed:
        p.write_text("\n".join(lines), encoding="utf-8")
    return removed


def survey_fleets_in_q(control_path: Path | str) -> list[int]:
    """读出 Q setup 里配置了 Q 的 fleet 号，用于核对删了哪些、还剩哪些。"""
    lines = Path(control_path).read_text(encoding="utf-8", errors="replace").split("\n")
    bounds = _section_rows(lines, Q_SETUP_ANCHOR)
    if bounds is None:
        return []
    start, end = bounds
    out: list[int] = []
    for k in range(start, end):
        toks = lines[k].split("#")[0].split()
        if toks and re.fullmatch(r"\d+", toks[0]):
            out.append(int(toks[0]))
    return out
