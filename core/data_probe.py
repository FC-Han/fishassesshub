#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""数据体检：把用户手里的 CSV 翻译成「本库认识的数据项 + 年限」。

这一层存在的理由：
选型器要的是 `{catch_series: 30, abundance_index: 12}` 这样的抽象描述，
而用户手里是 `catch.csv / index.csv`。中间如果没有这一层，要么让用户
自己算年限再手敲参数（错一步就选错模型），要么让上层直接吃文件名
（文件名叫什么都能编，不可信）。

所以这里的规则是：**只从内容判定，不从文件名判定**。
列名要认得出、年份要能解析、量纲要能自查——任一条不成立就报出来，
而不是猜一个填上继续跑。猜出来的结果比没有结果更危险。

判定优先级：内容 > 列名 > 文件名。文件名只用来在报错时说「是哪个文件」。
"""

from __future__ import annotations

import csv
import io
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable


# --------------------------------------------------------------------------- #
# 列名别名表
# --------------------------------------------------------------------------- #
# 收录原则：只收真实数据里见过的写法，不做模糊匹配（fuzzy match 会把
# "catch_rate" 认成 "catch"，而这两者的量纲完全不同）。
YEAR_ALIASES = {
    "year", "yr", "years", "年份", "年", "年度", "time", "t", "date",
    # 「统计年」是国家统计年鉴的标准列名。它一直出现在 preprocess 的表头
    # 正则里（所以注释行里含它就会被误判成表头），却没进别名表——于是同一
    # 份年鉴表，表头认出来了、年份列却找不到，最后仍判「没有年份列」。
    "统计年", "统计年度",
}
CATCH_ALIASES = {
    "catch", "catches", "landings", "landing", "yield", "removals", "obsc",
    "渔获", "渔获量", "产量", "捕捞量", "上岸量", "c",
}
INDEX_ALIASES = {
    "index", "idx", "cpue", "abundance", "abund", "biomass", "survey", "obsi",
    "指数", "丰度", "资源量", "密度", "abundance_index", "cpue_index",
}

# 数值字段可能出现的千分位/货币/单位后缀，读之前先剥掉。
# 只剥已知的，不做宽松替换——"1,234" 是 1234，"1.234" 在中文语境可能是 1.234。
_NUM_CLEAN = re.compile(r"[,\s¥$€£元吨t]+$|^[,\s¥$€£]+")


def _norm_header(h: str) -> str:
    """列名归一：小写、去空白、去括号内容、去常见单位后缀。"""
    s = str(h or "").strip().lower()
    s = re.sub(r"[（(].*?[)）]", "", s)          # "渔获量（吨）" -> "渔获量"
    s = re.sub(r"[_\-\s]+", "", s)                # "abundance_index" -> "abundanceindex"
    return s


def _match_column(headers: Iterable[str], aliases: set[str]) -> int | None:
    """在表头里找第一个匹配的列。同名列重复出现时返回 None（歧义不猜）。"""
    norm = [_norm_header(h) for h in headers]
    alias_norm = {_norm_header(a) for a in aliases}
    hits = [i for i, h in enumerate(norm) if h in alias_norm]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        # 多个候选列 → 交给调用方报「歧义」，不按位置猜
        return -2
    return None


def _parse_number(raw: Any) -> float | None:
    """把单元格转成 float。空/NA/NaN 一律 None——本项目里 None 就是缺失，绝不当 0。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        v = float(raw)
        return None if math.isnan(v) or math.isinf(v) else v
    s = str(raw).strip()
    if not s or s.lower() in {"na", "n/a", "nan", "null", "none", "-", "--", ""}:
        return None
    s = s.replace("，", ",").replace("　", " ")
    s = _NUM_CLEAN.sub("", s).strip()
    # 千分位 VS 小数点：只有「逗号后恰好 3 位且不含点」才当千分位
    if "," in s and "." not in s and re.fullmatch(r"-?\d{1,3}(,\d{3})+", s):
        s = s.replace(",", "")
    else:
        s = s.replace(",", "")
    try:
        v = float(s)
    except ValueError:
        return None
    return None if math.isnan(v) or math.isinf(v) else v


# --------------------------------------------------------------------------- #
# 体检结果
# --------------------------------------------------------------------------- #
@dataclass
class Finding:
    """一条体检结论。level: block 阻断 / warn 需标注 / info 供参考。"""

    code: str
    level: str
    message: str
    where: str = ""

    def __str__(self) -> str:
        loc = f" @{self.where}" if self.where else ""
        return f"[{self.level.upper()}/{self.code}] {self.message}{loc}"


@dataclass
class Series:
    """一条时间序列。year 与 value 等长且同序。"""

    name: str
    year: list[int]
    value: list[float | None]
    source: str

    @property
    def n_years(self) -> int:
        return len(self.year)

    @property
    def span(self) -> int:
        return (max(self.year) - min(self.year) + 1) if self.year else 0

    def present(self) -> list[tuple[int, float]]:
        """有观测的 (年, 值)。"""
        return [(y, v) for y, v in zip(self.year, self.value) if v is not None]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "source": self.source,
            "n_years": self.n_years,
            "year_min": min(self.year) if self.year else None,
            "year_max": max(self.year) if self.year else None,
            "n_missing": sum(1 for v in self.value if v is None),
        }


@dataclass
class DataBundle:
    """体检的完整产出：本库认识的序列 + 判定出的数据项 + 全部发现。"""

    catch: Series | None = None
    index: Series | None = None
    findings: list[Finding] = field(default_factory=list)
    files: dict[str, str] = field(default_factory=dict)

    # ---------------- 数据项判定 ----------------
    def data_items(self) -> dict[str, int]:
        """翻译成选型器的 --have 语法：`{catch_series: 30, abundance_index: 12}`。

        年限用「有观测的年数」而不是跨度：跨度会把整段断档算成有效数据，
        而模型只认真正有观测的那些年。这是选型器判 min_years 的地基。
        """
        items: dict[str, int] = {}
        if self.catch and self.catch.present():
            items["catch_series"] = len(self.catch.present())
        if self.index and self.index.present():
            items["abundance_index"] = len(self.index.present())
        return items

    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "block"]

    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.level == "warn"]

    def ok(self) -> bool:
        return bool(self.catch and self.catch.present()) and not self.blocking()

    def to_dict(self) -> dict[str, Any]:
        return {
            "files": self.files,
            "catch": self.catch.to_dict() if self.catch else None,
            "index": self.index.to_dict() if self.index else None,
            "data_items": self.data_items(),
            "ok": self.ok(),
            "findings": [
                {"code": f.code, "level": f.level, "message": f.message, "where": f.where}
                for f in self.findings
            ],
        }


# --------------------------------------------------------------------------- #
# 读文件
# --------------------------------------------------------------------------- #
def _decode(raw: bytes) -> str:
    """按常见编码依次试，跟 agent/preprocess.py 的口径一致。

    中文渔业数据里 GBK 比 UTF-8 常见得多。原来这里固定 utf-8-sig +
    errors="replace"，表头整个变成替换符；形态路由（shaper 也走这个函数）
    当场认不出这张表，后面的 preprocess 就算会修编码也来不及——
    用户看到的是「找不到年份列」，而文件本身完全正常。
    """
    for enc in ("utf-8-sig", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _read_rows(path: Path) -> tuple[list[str], list[list[str]]]:
    """读 CSV，自动跳过表头之前的注释行/空行。

    真实数据里第一行常常是「# 某某单位提供」这种注释，直接 DictReader 会
    把注释当表头、把真表头当数据，然后所有列都解析失败。这里找第一行
    含 year 类字段的行当真表头。
    """
    raw = _decode(path.read_bytes())
    lines = raw.splitlines()
    header_at = 0
    # 有些报表前面挂着标题、单位、数据来源等 5～10 行说明，20 行不够。
    # 扫到 50 行仍在常量级成本内，却能救回最常见的「表头不在第一行」。
    for i, line in enumerate(lines[:50]):
        cells = [c for c in re.split(r"[,\t;]", line) if c.strip()]
        if _match_column(cells, YEAR_ALIASES) is not None:
            header_at = i
            break
    body = "\n".join(lines[header_at:])
    dialect_candidates = [",", "\t", ";"]
    best: list[list[str]] | None = None
    for sep in dialect_candidates:
        try:
            rows = list(csv.reader(io.StringIO(body), delimiter=sep))
        except csv.Error:
            continue
        rows = [r for r in rows if any(c.strip() for c in r)]
        if not rows:
            continue
        width = max(len(r) for r in rows)
        # 分隔符选「切出来的列数最接近且每行列数一致」的那个
        consistent = sum(1 for r in rows if len(r) == len(rows[0]))
        if best is None or (consistent, width) > (sum(1 for r in best if len(r) == len(best[0])), len(best[0])):
            best = rows
    if not best:
        raise ValueError(f"{path.name} 里没有可解析的行")
    return [c.strip() for c in best[0]], [r for r in best[1:]]


def _build_series(path: Path, aliases: set[str], name: str) -> tuple[Series | None, list[Finding]]:
    findings: list[Finding] = []
    headers, rows = _read_rows(path)
    ycol = _match_column(headers, YEAR_ALIASES)
    vcol = _match_column(headers, aliases)

    if ycol == -2:
        findings.append(Finding("E_AMBIGUOUS_YEAR", "block",
                                "表头里有多个年份列，无法确定用哪个", path.name))
        return None, findings
    if ycol is None:
        findings.append(Finding("E_NO_YEAR_COL", "block",
                                f"找不到年份列。表头是：{headers}", path.name))
        return None, findings
    if vcol == -2:
        findings.append(Finding("E_AMBIGUOUS_VALUE", "block",
                                f"表头里有多个 {name} 候选列，无法确定用哪个", path.name))
        return None, findings
    if vcol is None:
        findings.append(Finding("E_NO_VALUE_COL", "block",
                                f"找不到 {name} 列。表头是：{headers}", path.name))
        return None, findings

    years: list[int] = []
    values: list[float | None] = []
    bad_years = 0
    for idx, row in enumerate(rows):
        if ycol >= len(row) or vcol >= len(row):
            continue
        yraw = str(row[ycol]).strip()
        if not yraw:
            continue
        # 年份可能是 "2010"、可能是 "2010.0"、可能是 "2010-01-01"
        m = re.match(r"^(-?\d{4})(\.0+)?$", yraw) or re.match(r"^(\d{4})-\d{2}", yraw)
        if not m:
            bad_years += 1
            continue
        years.append(int(m.group(1)))
        values.append(_parse_number(row[vcol]))

    if bad_years:
        findings.append(Finding("W_YEAR_UNPARSED", "warn",
                                f"{bad_years} 行的年份无法解析为 4 位数字，已跳过", path.name))
    if not years:
        findings.append(Finding("E_NO_DATA_ROWS", "block", "没有解析出任何 (年, 值) 行", path.name))
        return None, findings

    # 按年份排序：CSV 常见从新到旧的写法，模型全部假定升序。
    # 在这里统一，比让每个适配器各排一次可靠。
    order = sorted(range(len(years)), key=lambda i: years[i])
    series = Series(name=name,
                    year=[years[i] for i in order],
                    value=[values[i] for i in order],
                    source=path.name)
    findings.extend(series_findings(series))
    return series, findings


# --------------------------------------------------------------------------- #
# 序列级体检：这些问题会让模型「跑得通但算错」
# --------------------------------------------------------------------------- #
def series_findings(s: Series) -> list[Finding]:
    out: list[Finding] = []

    if len(set(s.year)) != len(s.year):
        dup = sorted({y for y in s.year if s.year.count(y) > 1})
        out.append(Finding("E_YEAR_DUP", "block",
                           f"{s.name} 年份重复：{dup[:5]}。同一个年份有两条记录，"
                           "模型会当成两年递推，结果错但不报错", s.source))
        return out

    present = s.present()
    if not present:
        out.append(Finding("E_ALL_MISSING", "block", f"{s.name} 整列为空", s.source))
        return out

    neg = [(y, v) for y, v in present if v < 0]
    if neg:
        out.append(Finding("E_NEGATIVE", "block",
                           f"{s.name} 有 {len(neg)} 个负值（首个 {neg[0][0]} 年 = {neg[0][1]}）。"
                           "渔获与丰度不可能是负的，这通常是单位换算或占位符写错", s.source))

    n_missing = sum(1 for v in s.value if v is None)
    if n_missing:
        # 缺一个年份的渔获是最隐蔽的错误：补 0 等于宣布那一年没捕捞，
        # 跳过等于宣布相邻两年相连。dbsra/spict 都不替你区分。
        out.append(Finding("W_HAS_MISSING", "warn",
                           f"{s.name} 有 {n_missing} 个年份缺值。"
                           "本工具不会自动补 0 或跳过年份——请先决定怎么处理再跑", s.source))

    blanks = [y for y, v in present if v == 0]
    if s.name == "catch" and len(blanks) > max(2, len(present) // 3):
        out.append(Finding("W_MANY_ZEROS", "warn",
                           f"渔获里有 {len(blanks)} 个真 0（占 {len(blanks)/len(present):.0%}）。"
                           "整段 0 渔获会让剩余产量模型无法反解 K，先确认这些 0 是真的", s.source))
    if s.name == "index" and blanks:
        out.append(Finding("W_INDEX_ZERO", "warn",
                           f"指数里有 {len(blanks)} 个 0。相对丰度指数为 0 表示「调查抓不到」，"
                           "与「没调查」不是一回事——补 0 会把均值拉低", s.source))

    # 年份断档：不阻断（有些模型能吃断档），但必须报——选型器按「有观测年数」计，
    # 用户以为是连续 30 年、实际只有 18 年，结论强度完全不同
    ys = [y for y, _ in present]
    gaps = [(a, b) for a, b in zip(ys, ys[1:]) if b - a != 1]
    if gaps:
        head = "；".join(f"{a}→{b}（缺 {b-a-1} 年）" for a, b in gaps[:3])
        out.append(Finding("W_YEAR_GAP", "warn",
                           f"{s.name} 有 {len(gaps)} 处年份断档：{head}。"
                           f"实际有观测 {len(present)} 年 / 跨度 {s.span} 年；"
                           "选型按有观测年数算，不按跨度算", s.source))

    # 量级突变：相邻年变化超过 10 倍，十有八九是单位或小数点问题
    vals = [v for _, v in present if v > 0]
    if len(vals) >= 2:
        for (y1, v1), (y2, v2) in zip(present, present[1:]):
            if v1 and v2 and v1 > 0 and v2 > 0:
                ratio = max(v1, v2) / min(v1, v2)
                if ratio >= 10:
                    out.append(Finding("W_SCALE_JUMP", "warn",
                                       f"{s.name} 在 {y1}→{y2} 之间变化 {ratio:.0f} 倍"
                                       f"（{v1:g} → {v2:g}）。先确认不是单位/小数点不一致",
                                       s.source))
                    break

    span = s.span
    if span and span > 0 and all(v is None for v in s.value[-3:]):
        out.append(Finding("W_TAIL_MISSING", "warn",
                           f"{s.name} 末端 3 年无观测。终端年正是参考点最敏感的位置", s.source))
    return out


# --------------------------------------------------------------------------- #
# 交叉体检：两条序列之间的关系
# --------------------------------------------------------------------------- #
def cross_findings(catch: Series, index: Series) -> list[Finding]:
    """渔获与指数重叠期的对照。不做统计检验，只找「一定有问题」的形态。"""
    out: list[Finding] = []
    cmap = dict(catch.present())
    imap = dict(index.present())
    common = sorted(set(cmap) & set(imap))
    if not common:
        out.append(Finding("E_NO_OVERLAP", "block",
                           f"渔获（{min(cmap)}–{max(cmap)}）与指数（{min(imap)}–{max(imap)}）"
                           "没有重叠年份：模型无法把指数与渔获联系起来", "交叉检查"))
        return out
    if len(common) < 5:
        out.append(Finding("W_OVERLAP_SHORT", "warn",
                           f"重叠期只有 {len(common)} 年，q 与资源趋势难以分开", "交叉检查"))

    # 平直的指数：SPiCT 在这上面 K 与 Bmsy 不可识别，这是文献里明确的失效形态
    ivals = [imap[y] for y in common if imap[y] is not None]
    if len(ivals) >= 5:
        mean = sum(ivals) / len(ivals)
        if mean > 0:
            cv = (sum((v - mean) ** 2 for v in ivals) / len(ivals)) ** 0.5 / mean
            if cv < 0.08:
                out.append(Finding("W_INDEX_FLAT", "warn",
                                   f"指数在重叠期几乎平直（变异系数 {cv:.3f}）。"
                                   "此时模型只能靠渔获推断趋势，K/Bmsy 基本由先验决定", "交叉检查"))
    return out


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def probe(catch_path: str | Path | None, index_path: str | Path | None = None) -> DataBundle:
    """体检入口。任何一个文件读失败都记录成 block，不抛异常——
    调用方需要一次看到所有问题，而不是修一个跑一次。"""
    bundle = DataBundle()

    if catch_path:
        p = Path(catch_path)
        bundle.files["catch"] = str(p)
        if not p.exists():
            bundle.findings.append(Finding("E_FILE_MISSING", "block", "文件不存在", str(p)))
        elif p.stat().st_size == 0:
            bundle.findings.append(Finding("E_FILE_EMPTY", "block", "文件为空", str(p)))
        else:
            try:
                series, fs = _build_series(p, CATCH_ALIASES, "catch")
                bundle.catch = series
                bundle.findings.extend(fs)
            except Exception as exc:  # 解析失败必须显式记录，不能当成「没有渔获」
                bundle.findings.append(Finding("E_PARSE", "block", f"解析失败：{exc}", str(p)))
    else:
        bundle.findings.append(Finding("E_NO_CATCH", "block",
                                       "没有提供渔获序列。所有评估模型都以渔获为基准输入", "输入"))

    if index_path:
        p = Path(index_path)
        bundle.files["index"] = str(p)
        if not p.exists():
            bundle.findings.append(Finding("E_FILE_MISSING", "block", "文件不存在", str(p)))
        elif p.stat().st_size == 0:
            bundle.findings.append(Finding("E_FILE_EMPTY", "block", "文件为空", str(p)))
        else:
            try:
                series, fs = _build_series(p, INDEX_ALIASES, "index")
                bundle.index = series
                bundle.findings.extend(fs)
            except Exception as exc:
                bundle.findings.append(Finding("E_PARSE", "block", f"解析失败：{exc}", str(p)))

    if bundle.catch and bundle.index and not bundle.blocking():
        bundle.findings.extend(cross_findings(bundle.catch, bundle.index))
    return bundle
