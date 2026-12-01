# -*- coding: utf-8 -*-
"""数据侦察：给一个文件夹，自己找出能用的数据在哪里。

为什么需要它
------------
用户不会把文件整理成 `catch.csv` + `index.csv`。真实情况是
「我数据都在 D:\\项目\\蓝鳕，你自己看」——里面可能是
「2023年渔获.xlsx」「cpue汇总.csv」「底拖调查.csv」「旧版/」混在一起。
让用户逐个指明文件，等于把整理成本原样推回给他，而这个智能体要接手的
恰恰是这一步。

三条纪律（与 agent/tools.py 同源）
--------------------------------
1. **只读**。不改名、不移动、不删除、不往候选目录写任何东西。
2. **只报看到的**。列名、行数、年份跨度都是真读出来的；读不出来就记读不出来，
   不按文件名想象内容。
3. **不确定就标不确定**。分不清是渔获还是指数，就给低分并写清为什么，
   交给用户或 LLM 判断——绝不按文件名猜完了当结论用。

判据不另写一套：列名别名与数值解析直接复用 `core.data_probe`，
否则「侦察说这是渔获、体检说读不出 year」这种打架会变成最难查的一类 bug。
"""

from __future__ import annotations

import csv
import io
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 刻意复用私有函数：这是同一套判据的第二处使用，不是复制。
from core.data_probe import (  # noqa: E402
    CATCH_ALIASES,
    INDEX_ALIASES,
    YEAR_ALIASES,
    _match_column,
    _norm_header,
    _parse_number,
)

TEXT_SUFFIX = {".csv", ".txt", ".tsv", ".dat"}
EXCEL_SUFFIX = {".xlsx", ".xls", ".xlsm"}
# 这些目录进去只会浪费时间，且大概率扫到与本任务无关的产物
SKIP_DIRS = {".git", "__pycache__", "node_modules", "external", ".scratch",
             "dist", "build", ".venv", "venv", "runs", "out"}

# 体长/年龄组成的线索列名
LENGTH_ALIASES = {"length", "len", "lf", "lbar", "体长", "体长组", "length_class",
                  "length_mm", "length_cm", "size", "size_class"}
AGE_ALIASES = {"age", "ages", "年龄", "age_class", "agegroup"}
N_ALIASES = {"n", "num", "count", "frequency", "freq", "数量", "尾数", "频数"}

SAMPLE_BYTES = 96 * 1024
MAX_PREVIEW = 6


@dataclass
class Candidate:
    """一个「可能有用」的文件。score 是判断的可信度，不是文件的重要性。"""

    path: str
    filename: str
    role: str                    # catch | index | length_comp | age_comp | timeseries | unknown
    score: float                 # 0..1，越高越确定
    reason: str                  # 为什么这么判——必须能复述给用户
    # 相对扫描根的位置。同一目录树下常有多个同名文件（data/catch.csv 与
    # data/ss3/catch.csv），只报 filename 会让「用哪个」这句话没法说清。
    rel: str = ""
    columns: list[str] = field(default_factory=list)
    n_rows: int = 0
    year_min: int | None = None
    year_max: int | None = None
    issues: list[str] = field(default_factory=list)
    preview: list[list[str]] = field(default_factory=list)
    delimiter: str = ","

    @property
    def span(self) -> int:
        if self.year_min is None or self.year_max is None:
            return 0
        return self.year_max - self.year_min + 1

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["span"] = self.span
        return d


@dataclass
class ScanResult:
    root: str
    exists: bool = True
    n_files: int = 0
    n_scanned: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    skipped: list[dict[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def best_catch(self) -> Candidate | None:
        rows = [c for c in self.candidates if c.role == "catch"]
        return max(rows, key=lambda c: c.score) if rows else None

    @property
    def best_index(self) -> Candidate | None:
        rows = [c for c in self.candidates if c.role == "index"]
        return max(rows, key=lambda c: c.score) if rows else None

    def to_dict(self) -> dict[str, Any]:
        catch, index = self.best_catch, self.best_index
        return {
            "root": self.root,
            "exists": self.exists,
            "n_files": self.n_files,
            "n_scanned": self.n_scanned,
            "candidates": [c.to_dict() for c in self.candidates],
            "skipped": self.skipped[:20],
            "notes": self.notes,
            "suggested": {
                "catch": catch.path if catch else None,
                "index": index.path if index else None,
            },
        }


# --------------------------------------------------------------------------- #
# 读文件（只读头部，大文件不全读）
# --------------------------------------------------------------------------- #
def _read_head(path: Path) -> tuple[list[str], list[list[str]], str] | None:
    """读表头 + 前若干行。返回 (列名, 行, 分隔符)；读不出来返回 None。

    只读前 96 KB：真实渔获数据没有大到这个量级，而误扫到一个大日志时，
    全读会把整个扫描拖死。截断处可能切在半行，故丢掉最后一行。
    """
    try:
        # 用 with：扫描动辄几百个文件，不显式关闭会在 Windows 上积累句柄
        with path.open("rb") as fh:
            raw = fh.read(SAMPLE_BYTES)
    except OSError:
        return None
    text = raw.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()
    if len(raw) >= SAMPLE_BYTES and lines:
        lines = lines[:-1]          # 末行可能被截断，不用
    if not lines:
        return None

    # 表头不一定在第一行：真实文件常在前面加「# 某某单位提供」。
    # 判据与 data_probe 一致——找第一行含年份别名的。
    header_at = 0
    for i, line in enumerate(lines[:20]):
        cells = [c for c in re.split(r"[,\t;]", line) if c.strip()]
        if cells and _match_column(cells, YEAR_ALIASES) is not None:
            header_at = i
            break
    body = "\n".join(lines[header_at:])

    best: tuple[list[str], list[list[str]], str] | None = None
    for sep in (",", "\t", ";"):
        try:
            rows = [r for r in csv.reader(io.StringIO(body), delimiter=sep)
                    if any(c.strip() for c in r)]
        except csv.Error:
            continue
        if len(rows) < 1:
            continue
        width = len(rows[0])
        if width < 2:
            continue
        consistent = sum(1 for r in rows if len(r) == width)
        score = (consistent, width)
        if best is None:
            best = ([c.strip() for c in rows[0]], rows[1:], sep)
        else:
            prev_w = len(best[0])
            prev_consistent = sum(1 for r in best[1] if len(r) == prev_w)
            if score > (prev_consistent, prev_w):
                best = ([c.strip() for c in rows[0]], rows[1:], sep)
    return best


def _filename_hint(name: str) -> tuple[str | None, float]:
    """文件名只能给「加分」或「略降」，不能单独定角色——见过叫 catch.csv 的指数表。"""
    low = name.lower()
    if re.search(r"catch|landing|yield|removal|渔获|产量|捕捞|上岸", low):
        return "catch", 0.08
    if re.search(r"cpue|index|abundance|survey|biomass|指数|丰度|资源量|调查", low):
        return "index", 0.08
    if re.search(r"length|体长|lbar|size", low):
        return "length_comp", 0.06
    if re.search(r"\bage\b|年龄|agecomp", low):
        return "age_comp", 0.06
    return None, 0.0


def _year_span(rows: list[list[str]], ycol: int) -> tuple[int | None, int | None]:
    years: list[int] = []
    for r in rows:
        if ycol >= len(r):
            continue
        v = _parse_number(r[ycol])
        if v is None:
            continue
        y = int(v)
        if 1800 <= y <= 2200:
            years.append(y)
    if not years:
        return None, None
    return min(years), max(years)


def _inspect(path: Path) -> Candidate | None:
    got = _read_head(path)
    if got is None:
        return None
    headers, rows, sep = got
    if not headers:
        return None
    name = path.name
    hint_role, bonus = _filename_hint(name)
    issues: list[str] = []

    ycol = _match_column(headers, YEAR_ALIASES)
    if ycol == -2:
        issues.append("有多列像年份，无法确定用哪一列")
        ycol = None

    ymin, ymax = (None, None)
    if ycol is not None:
        ymin, ymax = _year_span(rows, ycol)

    # 数值列：去掉年份列后，能整列解析成数字的
    numeric_cols: list[int] = []
    for j in range(len(headers)):
        if j == ycol:
            continue
        vals = [_parse_number(r[j]) for r in rows[:60] if j < len(r)]
        got_vals = [v for v in vals if v is not None]
        if vals and len(got_vals) >= max(3, int(len(vals) * 0.7)):
            numeric_cols.append(j)

    catch_i = _match_column(headers, CATCH_ALIASES)
    index_i = _match_column(headers, INDEX_ALIASES)
    length_i = _match_column(headers, LENGTH_ALIASES)
    age_i = _match_column(headers, AGE_ALIASES)

    role, score, reason = "unknown", 0.15, "看不出是哪一类数据"
    if length_i is not None and len(numeric_cols) >= 3:
        role, score = "length_comp", 0.72
        reason = f"有体长列「{headers[length_i]}」+ {len(numeric_cols)} 个数值列，像体长频率分布表"
    elif age_i is not None and len(numeric_cols) >= 3:
        role, score = "age_comp", 0.70
        reason = f"有年龄列「{headers[age_i]}」+ {len(numeric_cols)} 个数值列，像年龄组成表"
    elif ycol is not None and ymin and catch_i is not None and catch_i >= 0:
        role, score = "catch", 0.92
        reason = f"年份列「{headers[ycol]}」+ 渔获列「{headers[catch_i]}」，{ymin}–{ymax} 共 {len(rows)} 行"
    elif ycol is not None and ymin and index_i is not None and index_i >= 0:
        role, score = "index", 0.90
        reason = f"年份列「{headers[ycol]}」+ 指数列「{headers[index_i]}」，{ymin}–{ymax} 共 {len(rows)} 行"
    elif ycol is not None and ymin and len(numeric_cols) == 1:
        role, score = "timeseries", 0.45
        reason = (f"有年份（{ymin}–{ymax}）和一个数值列「{headers[numeric_cols[0]]}」，"
                  f"但列名看不出是渔获还是指数")
        issues.append("列名不含 catch/index 类字样，需要确认这一列是什么")
    elif ycol is not None and ymin and len(numeric_cols) > 1:
        role, score = "timeseries", 0.40
        reason = f"有年份（{ymin}–{ymax}）和 {len(numeric_cols)} 个数值列，可能是合并表"
        issues.append("多列数值指标，需要确认取哪一列")
    elif ycol is not None and ymin is None:
        role, score = "unknown", 0.20
        reason = "有年份列但年份值读不出来（格式非常规？）"

    if hint_role and role in ("unknown", "timeseries"):
        # 文件名与内容冲突时，内容的权重更高：只加一点点，不改判据
        score = min(0.98, score + bonus)
        reason += f"；文件名暗示可能是{hint_role}"
    elif hint_role and hint_role != role and score >= 0.7:
        issues.append(f"文件名像{hint_role}，但列名判为{role}——以列名为准")

    if role == "catch" and len(rows) < 10:
        issues.append(f"只有 {len(rows)} 行，序列偏短")
    if ycol is not None and ymin and len(rows) > 0:
        n_year_cells = len(rows)
        if ymax and ymin and (ymax - ymin + 1) > n_year_cells:
            issues.append(f"年份跨度 {ymax - ymin + 1} 年但只有 {n_year_cells} 行，可能有缺年")

    return Candidate(
        path=str(path),
        filename=name,
        role=role,
        score=round(min(score, 0.98), 2),
        reason=reason,
        columns=headers[:12],
        n_rows=len(rows),
        year_min=ymin,
        year_max=ymax,
        issues=issues,
        preview=[r[:6] for r in rows[:MAX_PREVIEW]],
        delimiter=sep,
    )


# --------------------------------------------------------------------------- #
# 扫描
# --------------------------------------------------------------------------- #
def scan(root: str | Path, *, max_files: int = 400, max_depth: int = 5) -> ScanResult:
    """递归扫一个目录，返回按可信度排序的候选。不修改任何文件。"""
    base = Path(root).expanduser()
    res = ScanResult(root=str(base))
    if not base.exists():
        res.exists = False
        res.notes.append(f"路径不存在：{base}")
        return res
    if base.is_file():
        # 直接给了一个文件也算有效输入：就侦察它一个
        c = _inspect(base)
        res.n_files = 1
        res.n_scanned = 1
        if c:
            c.rel = base.name
            res.candidates = [c]
        return res
    if not base.is_dir():
        res.exists = False
        res.notes.append(f"不是文件也不是文件夹：{base}")
        return res

    visited = 0
    for p in sorted(base.rglob("*")):
        if visited >= max_files:
            res.notes.append(f"文件数超过 {max_files}，已停止扫描（先看前面的）")
            break
        rel = p.relative_to(base)
        if len(rel.parts) > max_depth:
            continue
        if any(part in SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if any(part.startswith(".") for part in rel.parts[:-1]):
            continue
        if not p.is_file():
            continue
        visited += 1
        res.n_files += 1

        suffix = p.suffix.lower()
        if suffix in EXCEL_SUFFIX:
            res.skipped.append({"path": str(p), "why": "Excel 暂不支持自动读；请另存为 CSV"})
            continue
        if suffix not in TEXT_SUFFIX:
            res.skipped.append({"path": str(p), "why": f"非数据文件（{suffix or '无扩展名'}）"})
            continue
        try:
            if p.stat().st_size < 32:
                continue
        except OSError:
            continue

        res.n_scanned += 1
        try:
            c = _inspect(p)
        except Exception as exc:              # 单个文件读崩不该让整次扫描失败
            res.skipped.append({"path": str(p), "why": f"读取失败：{type(exc).__name__}"})
            continue
        if c is None:
            continue
        c.rel = str(rel)
        if c.role != "unknown":
            res.candidates.append(c)
        else:
            res.skipped.append({"path": str(p), "why": c.reason})

    res.candidates.sort(key=lambda c: (-c.score, c.role != "catch", c.filename))
    if not res.candidates:
        res.notes.append("没找到像渔获/指数的时间序列文件。"
                         "如果数据在 Excel 里，请另存为 CSV 后重试。")
    elif len([c for c in res.candidates if c.role == "catch"]) > 1:
        res.notes.append("有多个像渔获的文件，需要确认用哪一个（不会自动挑）。")
    return res


# --------------------------------------------------------------------------- #
# LLM 辅助排序（可选，只排序不造数）
# --------------------------------------------------------------------------- #
def llm_rank(res: ScanResult, question: str = "") -> dict[str, str]:
    """让模型在**已扫出的文件**里排序/命名角色。返回 {文件名: role}。

    边界写死在这里：只接受输入清单里出现过的文件名；模型返回的新名字一律丢弃。
    这样即使它胡编一个 `catch_2024.csv`，也不会被当成真实文件用。
    """
    from agent import llm

    if not llm.available() or not res.candidates:
        return {}
    allowed = {c.filename: c for c in res.candidates}
    brief = [
        {"file": c.filename, "columns": c.columns[:8], "rows": c.n_rows,
         "years": [c.year_min, c.year_max], "idea": c.role}
        for c in res.candidates[:12]
    ]
    got = llm.json_chat([
        {"role": "system", "content":
         "你在帮渔业资源评估整理数据。下面是扫描到的文件清单（file/columns/rows/years 均为实测）。\n"
         "请判断每个文件最可能是：catch（逐年渔获量）、index（丰度/CPUE 指数）、"
         "length_comp（体长组成）、age_comp（年龄组成）、other。\n"
         "只输出 JSON：{\"assign\": {\"文件名\": \"角色\"}, \"catch\": \"文件名或空\", "
         "\"index\": \"文件名或空\", \"note\": \"一句话说明依据\"}。\n"
         "只能用清单里出现过的文件名，不许新增。不确定就给 other。"},
        {"role": "user", "content": f"用户想做的事：{question or '评估资源状态'}\n清单：{brief}"},
    ])
    if not got:
        return {}
    out: dict[str, str] = {}
    assign = got.get("assign") if isinstance(got.get("assign"), dict) else {}
    for name, role in assign.items():
        if name in allowed and role in {"catch", "index", "length_comp", "age_comp", "other"}:
            out[name] = role
    for key in ("catch", "index"):
        val = got.get(key)
        if isinstance(val, str) and val in allowed:
            out.setdefault(val, key)
    return out


def apply_llm_rank(res: ScanResult, mapping: dict[str, str]) -> None:
    """把模型的排序落到候选上。置信度按「规则与模型一致 / 模型改判」区分。"""
    for c in res.candidates:
        role = mapping.get(c.filename)
        if not role or role == "other" or role == c.role:
            continue
        c.issues.append(f"模型建议按 {role} 处理（原判 {c.role}）")
        c.role = role
        c.score = round(min(0.99, c.score + 0.05), 2)
        c.reason += f"；模型复核后按 {role} 采用"
    res.candidates.sort(key=lambda c: (-c.score, c.filename))


if __name__ == "__main__":  # 手工试跑：python -m agent.scout <目录>
    import json

    target = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "data")
    print(json.dumps(scan(target).to_dict(), ensure_ascii=False, indent=2))
