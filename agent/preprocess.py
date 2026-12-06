# -*- coding: utf-8 -*-
"""数据预处理：把「用户手里那张表」变成「本库认得的表」。

为什么需要这一层：
  体检（core/data_probe）只认 `year,catch` 这种干净两列。真实数据是
  「2023年渔获（吨）.xlsx」「CSV 前两行是说明」「从新到旧排」「1,234」。
  这些都不该让用户手工改——但也不能由模型猜。这里的做法是：
  **每一步改动都写下来，原文件一个字节都不动**，产物另存一份标准 CSV。

三条硬边界：
  1. 只读原文件。任何写入都发生在 outdir 里，文件名带来源前缀。
  2. 不猜业务口径。同一年出现多行（多物种/多船队）不自动求和，直接报出来——
     求和是个业务决定，猜错会让整条序列偏一个量级。
  3. 改完必须自检。产物要通过 core.data_probe 的体检才算成功，否则如实报失败。
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from core import data_probe

# 单文件上限：再大就不是「一张渔获表」，多半是原始数据库导出。
MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 200_000

SUPPORTED = {".csv", ".tsv", ".txt", ".xlsx"}

# 年龄组成表的列名。data_probe 不认这一类（它只做渔获/指数），所以在这里补。
AGE_ALIASES = {"age", "ages", "ageclass", "age_class", "年龄", "龄", "年龄组"}
COUNT_ALIASES = {"count", "counts", "number", "n", "frequency", "freq",
                 "数量", "尾数", "频数", "个体数"}
NSAMP_ALIASES = {"nsamp", "n_sample", "sample", "samples", "样本数", "取样数"}

_NUM_JUNK = re.compile(r"[\s,，'\"¥$€£元吨t千克kg]+")
_HEADER_NOISE = re.compile(r"^[#;%]+|^//")


@dataclass
class NormResult:
    """一次预处理的结果。changes 是给人看的，必须能逐条对上。"""

    ok: bool = False
    role: str | None = None            # catch | index | age | unknown
    path: str | None = None            # 标准化后的文件；失败时为 None
    source: str = ""
    changes: list[str] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)
    n_rows: int = 0
    years: tuple[int, int] | None = None
    columns: list[str] = field(default_factory=list)
    skipped_rows: int = 0
    # 这份产物是「换了个角色重试」后才成的。报表和答复要提一句：
    # 用户有权知道系统把这份表当成了渔获还是指数，这一步改过口径。
    repaired: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok, "role": self.role, "path": self.path,
            "source": self.source, "changes": self.changes,
            "blocking": self.blocking, "n_rows": self.n_rows,
            "years": list(self.years) if self.years else None,
            "columns": self.columns, "skipped_rows": self.skipped_rows,
            "repaired": self.repaired,
        }


# --------------------------------------------------------------------------- #
# 读：编码、分隔符、表头位置
# --------------------------------------------------------------------------- #
def _read_text(path: Path) -> tuple[str, str]:
    """按常见编码依次试。中文数据里 GBK 比 UTF-8 更常见——
    直接 utf-8 读会得到一堆替换符，然后「找不到年份列」，用户以为数据坏了。"""
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "gb18030", "utf-16", "latin-1"):
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def _read_xlsx(path: Path) -> list[list[str]]:
    """最小 xlsx 读取：只取第一张表，只用标准库。

    为什么自带一个：项目依赖只有 pyyaml + jsonschema，为读一张表装 openpyxl
    不划算；而 xlsx 本质是个 zip + 两个 XML，读法固定、可测。
    """
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

    def col_of(letters: str) -> int:
        idx = 0
        for ch in letters:
            idx = idx * 26 + (ord(ch) - 64)
        return idx - 1

    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            head = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in head.findall("m:si", {"m": ns[1:-1]}):
                shared.append("".join(t.text or "" for t in si.iter(ns + "t")))
        sheets = sorted(n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheets:
            raise ValueError("xlsx 里没有工作表")
        root = ET.fromstring(z.read(sheets[0]))

    # 合并单元格在 xlsx 里只存左上角那一格的值，其余格是空的。表头一合并
    # （很常见：A1:C1 写「年份」，下面三列分别是 year/catch/index），
    # 读出来就缺列，角色识别认不出 year，整张表被判 unknown。
    # 把左上角的值填回合并区域里的空格，只填空的，不动有内容的格。
    merges: list[tuple[int, int, int, int]] = []
    for mc in root.iter(ns + "mergeCell"):
        m = re.match(r"([A-Z]+)(\d+):([A-Z]+)(\d+)", mc.get("ref") or "")
        if m:
            merges.append((int(m.group(2)) - 1, col_of(m.group(1)),
                           int(m.group(4)) - 1, col_of(m.group(3))))

    rows: list[list[str]] = []
    row_at: dict[int, int] = {}      # xlsx 行号 → rows 下标
    for row in root.iter(ns + "row"):
        cells: dict[int, str] = {}
        for c in row:
            m = re.match(r"([A-Z]+)", c.get("r") or "")
            if not m:
                continue
            idx = col_of(m.group(1))
            t = c.get("t")
            val = ""
            if t == "s":
                v = c.find(ns + "v")
                if v is not None and v.text and v.text.isdigit():
                    i = int(v.text)
                    val = shared[i] if i < len(shared) else ""
            elif t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(ns + "t"))
            else:
                v = c.find(ns + "v")
                if v is not None and v.text is not None:
                    val = v.text
            cells[idx] = val
        if cells:
            row_at[int(row.get("r") or (len(rows) + 1)) - 1] = len(rows)
            width = max(cells) + 1
            rows.append([str(cells.get(i, "")).strip() for i in range(width)])

    for r1, c1, r2, c2 in merges:
        i1 = row_at.get(r1)
        if i1 is None or c1 >= len(rows[i1]):
            continue
        src = rows[i1][c1]
        if not src:
            continue
        for r in range(r1, r2 + 1):
            i = row_at.get(r)
            if i is None:
                continue
            # 合并区可能超出这一行实际写出来的格子（A1:C1 只写了 A1、B1，
            # C1 连空 cell 都没有）。按合并区宽度补齐，否则补不进去。
            if c2 >= len(rows[i]):
                rows[i].extend([""] * (c2 + 1 - len(rows[i])))
            for c in range(c1, c2 + 1):
                if not rows[i][c]:
                    rows[i][c] = src
    return rows


def _sniff_delimiter(lines: list[str]) -> str:
    """按「切出来列数是否稳定」挑分隔符，而不是按出现次数。
    逗号在带引号的字段里很常见，按次数会选中逗号。"""
    best, best_score = ",", -1.0
    for sep in (",", "\t", ";", "|"):
        counts = [len(csv.reader([ln], delimiter=sep).__next__()) for ln in lines[:30] if ln.strip()]
        if not counts:
            continue
        mode = max(set(counts), key=counts.count)
        score = counts.count(mode) / len(counts) + (mode >= 2) * 0.5
        if mode >= 2 and score > best_score:
            best, best_score = sep, score
    return best


def _split_rows(text: str) -> tuple[list[list[str]], str]:
    lines = text.splitlines()
    sep = _sniff_delimiter(lines)
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=sep)]
    rows = [[str(c).strip() for c in r] for r in rows if any(str(c).strip() for c in r)]
    return rows, {",": "逗号", "\t": "制表符", ";": "分号", "|": "竖线"}[sep]


def _looks_like_header(cells: list[str]) -> bool:
    joined = " ".join(cells).lower()
    if data_probe._match_column(cells, data_probe.YEAR_ALIASES) is not None:
        return True
    # 有些表年份列叫「统计年」「年份(年)」，_norm_header 会去掉括号，这里再兜一层
    return bool(re.search(r"年份|年度|统计年|\byear\b|\byr\b", joined))


def _find_header(rows: list[list[str]]) -> int | None:
    """在文件头部找真正的表头行，返回最后一个合格候选。

    判据三条，都是「格式事实」，任一条都不需要猜业务口径：

      1. **注释行不是表头**。`# ; % //` 开头的是说明。`_HEADER_NOISE` 一直
         定义在本文件顶部却没被用——于是「# 数据来源：2023 年统计年鉴」
         因为含「统计年」三个字被当成表头，整张表判死：
         「找不到渔获数值列：表头是 ['# 数据来源：…']」。而统计年鉴恰恰是
         渔获数据最常见的来源，这条几乎必踩。

      2. **单列不是表头**。认得出的表头至少要有两列（year + 一个数值列），
         只有一列的行必定是说明文字。实测那份表第 2 行就是单列。

      3. **命中多条时取最后一条**。说明行在前、真表头紧挨数据；取第一个
         会选中最上面那句说明。

    这三条都不改变「找不到就如实报」：三条都不满足时仍然返回 None，
    由调用方说清楚它看到了什么。
    """
    cands: list[int] = []
    for i, r in enumerate(rows[:50]):
        cells = [c for c in r if c.strip()]
        if len(cells) < 2:                       # 说明行/空行
            continue
        if _HEADER_NOISE.search(" ".join(cells).strip()):
            continue
        if _looks_like_header(r):
            cands.append(i)
    return cands[-1] if cands else None


# --------------------------------------------------------------------------- #
# 判定角色与清洗
# --------------------------------------------------------------------------- #
def guess_role(headers: list[str], filename: str = "") -> str:
    if data_probe._match_column(headers, data_probe.CATCH_ALIASES) is not None:
        return "catch"
    if data_probe._match_column(headers, data_probe.INDEX_ALIASES) is not None:
        return "index"
    if data_probe._match_column(headers, AGE_ALIASES) is not None:
        return "age"
    low = filename.lower()
    if re.search(r"catch|landing|yield|渔获|产量|捕捞", low):
        return "catch"
    if re.search(r"cpue|index|abund|survey|指数|丰度|密度", low):
        return "index"
    return "unknown"


def _num(raw: Any) -> float | None:
    s = str(raw or "").strip()
    if not s:
        return None
    # 括号表示负数（会计写法），先转成负号再清洗
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    s = _NUM_JUNK.sub("", s)
    if not s or s in {"-", "—", "NA", "N/A", "na", "null", "NULL", "nan"}:
        return None
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def _year(raw: Any) -> int | None:
    s = str(raw or "").strip()
    m = re.match(r"^(-?\d{4})(?:\.0+)?$", s) or re.match(r"^(\d{4})[-/年]\d{1,2}", s)
    return int(m.group(1)) if m else None


def _write_csv(path: Path, header: list[str], rows: list[list[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


def normalize(src: str | Path, outdir: str | Path, *, role_hint: str | None = None,
              name: str | None = None, extra_header_rows: int = 0) -> NormResult:
    """把一份不规则表整理成标准 CSV。

    返回的 changes 里每一行都对应一次真实发生的动作；没发生的动作不会写进去，
    所以「什么都不用改」时 changes 是空的，而不是一句「已优化」。

    extra_header_rows：表头下面还有「单位行」「备注行」时，多跳几行再当数据读。
    默认 0（行为与以前完全一致），只在重试时用——见 normalize_with_retry。
    """
    p = Path(src)
    res = NormResult(source=str(p), role=role_hint)
    if not p.exists():
        res.blocking.append(f"文件不存在：{p}")
        return res
    if p.suffix.lower() not in SUPPORTED:
        res.blocking.append(
            f"不支持的格式 {p.suffix or '(无扩展名)'}。支持 {', '.join(sorted(SUPPORTED))}；"
            "Excel 请存成 .xlsx，不要另存为 HTML 伪装的 .xls")
        return res
    if p.stat().st_size > MAX_BYTES:
        res.blocking.append(f"文件 {p.stat().st_size / 1e6:.1f} MB，超过 {MAX_BYTES // 1024 // 1024} MB 上限")
        return res
    if p.stat().st_size == 0:
        res.blocking.append("文件是空的")
        return res

    # ---- 读成二维表 ----
    if p.suffix.lower() == ".xlsx":
        try:
            rows = _read_xlsx(p)
            res.changes.append("Excel 首张工作表已转成 CSV（只取第一张表）")
        except (zipfile.BadZipFile, ET.ParseError, ValueError, KeyError) as exc:
            res.blocking.append(f"读不了这个 xlsx：{exc}")
            return res
    else:
        text, enc = _read_text(p)
        rows, sep_zh = _split_rows(text)
        if enc not in ("utf-8-sig", "utf-8"):
            res.changes.append(f"编码识别为 {enc}，已转成 UTF-8")
        if sep_zh != "逗号":
            res.changes.append(f"分隔符是{sep_zh}，已按{sep_zh}切分并输出逗号 CSV")

    if not rows:
        res.blocking.append("表里没有任何内容")
        return res
    if len(rows) > MAX_ROWS:
        res.blocking.append(f"行数 {len(rows)} 超过 {MAX_ROWS}，拒绝处理")
        return res

    # ---- 表头 ----
    h = _find_header(rows)
    if h is None:
        sample = " / ".join(rows[0][:4])
        res.blocking.append(
            f"前 50 行里找不到年份列（表头示例：{sample}）。"
            "需要一列 4 位年份，列名可以是 year / 年份 / 年度 / 统计年")
        return res
    if h > 0:
        res.changes.append(f"跳过前 {h} 行说明/空行，第 {h + 1} 行是表头")
    if extra_header_rows:
        # 表头下面还有一行「(吨)」「(万尾)」这类单位行。不跳掉的话，数据区第一行
        # 全是文字，解析结果会是「0 行有效数据」——而文件明明是好的。
        h += extra_header_rows
        res.changes.append(f"表头下还有 {extra_header_rows} 行非数据行（单位/备注），已跳过")
    if h >= len(rows):
        res.blocking.append(f"跳过表头后没有数据行（共 {len(rows)} 行）")
        return res
    headers = [c.strip() for c in rows[h]]
    body = rows[h + 1:]
    res.columns = headers

    role = role_hint or guess_role(headers, p.name)
    res.role = role

    ycol = data_probe._match_column(headers, data_probe.YEAR_ALIASES)
    if ycol is None or ycol < 0:
        # _match_column 用归一后的列名匹配，认不出时再按「内容像 4 位年份」兜一次
        for i in range(len(headers)):
            vals = [r[i] for r in body[:12] if i < len(r)]
            if vals and sum(1 for v in vals if _year(v)) >= max(2, len(vals) * 0.6):
                ycol = i
                res.changes.append(f"年份列按内容识别为第 {i + 1} 列「{headers[i]}」")
                break
    if ycol is None or ycol < 0:
        res.blocking.append(f"找不到年份列。表头是：{headers}")
        return res

    # ---- 按角色选值列 ----
    if role == "age":
        acol = data_probe._match_column(headers, AGE_ALIASES)
        ccol = data_probe._match_column(headers, COUNT_ALIASES)
        if acol is None or acol < 0 or ccol is None or ccol < 0:
            # 宽表：年份为行、年龄为列。年鉴导出的组成表多半长这样——年龄不在
            # 某一列里，而是写在列头上。以前这里直接报「需要年龄+数量两列」，
            # 用户手里那张表其实是完整的，只是要熔开。
            wide = _wide_age_cols(headers, ycol)
            if len(wide) >= 2:
                table = _age_wide(body, ycol, wide, res)
                if res.blocking:
                    return res
            else:
                res.blocking.append(f"年龄组成表需要「年龄 + 数量」两列。表头是：{headers}")
                return res
        else:
            table = _age_long(headers, body, ycol, acol, ccol, res)
    else:
        aliases = data_probe.CATCH_ALIASES if role == "catch" else data_probe.INDEX_ALIASES
        vcol = data_probe._match_column(headers, aliases)
        if vcol is None or vcol < 0:
            vcol = _guess_value_col(headers, body, ycol)
            if vcol is not None:
                res.changes.append(f"数值列按内容识别为第 {vcol + 1} 列「{headers[vcol]}」")
        if vcol is None or vcol < 0:
            res.blocking.append(
                f"找不到{'渔获' if role == 'catch' else '指数'}数值列。表头是：{headers}。"
                "把「哪一列是数量」告诉我，我直接用")
            return res
        if headers[vcol] and headers[vcol] != ("catch" if role == "catch" else "index"):
            res.changes.append(f"列「{headers[vcol]}」→ {'catch' if role == 'catch' else 'index'}")
        table = _series_long(body, ycol, vcol, res)

    if not table:
        res.blocking.append("没有解析出任何有效行（年份或数值都读不出来）")
        return res

    # 年份重复：不自动求和。多物种/多船队混在一张表里，求和与取平均是两种业务口径，
    # 猜错的代价是整条序列偏一个量级。
    # 年龄组成例外：同一年本来就有多个年龄，那不是重复，是长表该有的样子。
    years = [t[0] for t in table]
    dup = [] if role == "age" else sorted({y for y in years if years.count(y) > 1})
    if dup:
        res.blocking.append(
            f"{len(dup)} 个年份出现多行（如 {', '.join(map(str, dup[:5]))}）。"
            "可能是多物种/多船队/多海域混在一起——按什么口径合并（求和、取平均、只留一个）"
            "是业务决定，我不替你选。请先拆成一张表一个序列")
        return res

    # 排序：模型全部假定升序；年龄表还要按年龄排，否则同一年的箱是乱序的
    if years != sorted(years):
        res.changes.append("原表从新到旧排列，已按年份升序重排")
    table.sort(key=lambda t: tuple(t[:2]) if role == "age" else (t[0],))

    header_out = (["year", "age", "count"] if role == "age"
                  else ["year", "catch" if role == "catch" else "index"])
    out = Path(outdir) / (name or f"norm-{p.stem}-{role}.csv")
    _write_csv(out, header_out, [[str(x) if not isinstance(x, float) else f"{x:g}" for x in t]
                                 for t in table])

    res.n_rows = len(table)
    res.years = (int(table[0][0]), int(table[-1][0]))
    res.path = str(out)

    # ---- 自检：产物必须过体检，否则不算成功 ----
    check = _selfcheck(out, role)
    if check:
        res.blocking.append(check)
        return res
    res.ok = True
    return res


def peek_header(src: str | Path) -> list[str] | None:
    """只读表头，不写任何文件。读不到就返回 None。

    用来回答一个体检答不了的问题：**这份表模型能不能直接吃**。
    体检（core.data_probe）认「统计年」「年份」这类中文列名，判它 ok；
    而模型适配器只认 `year, catch`。两边口径不同时，体检放行会把一份
    「体检通过、模型缺列」的表直接送进执行，最后报「找不到年份列」——
    用户会以为系统连自己刚检查过的东西都没看清。
    """
    p = Path(src)
    if not p.is_file() or p.suffix.lower() not in SUPPORTED:
        return None
    try:
        if p.suffix.lower() == ".xlsx":
            rows = _read_xlsx(p)
        else:
            text, _enc = _read_text(p)
            rows, _sep = _split_rows(text)
    except (OSError, ValueError, zipfile.BadZipFile, ET.ParseError):
        return None
    h = _find_header(rows)
    return [c.strip() for c in rows[h]] if h is not None else None


# normalize 写出来的列名。模型适配器认的就是这两个，所以「要不要整理」
# 的判据是「表头是不是已经长这样」，而不是「体检过不过」。
STANDARD_COLS = {"catch": ("year", "catch"), "index": ("year", "index"),
                 "age": ("year", "age", "count")}


def model_ready(src: str | Path, role: str) -> bool:
    """这份文件能不能**直接**交给模型：体检通过 + 列名已是标准名。

    两个条件缺一不可：
      · 体检不过 → 年份缺、有重复、数值读不出，必须先整理；
      · 体检过但列名不是 year/catch → 模型适配器读不到，照样报缺列。
    只判第一个是这次实测踩到的坑：补上「统计年」别名后体检就通过了，
    于是整理被跳过，模型拿着一份列名是「统计年、渔获量」的表报缺年份列。
    """
    from core import data_probe as dp

    # 组成表不走体检：data_probe 的两套检查都是给「年份-数值」序列用的
    # （缺渔获会报 E_NO_CATCH）。拿它判组成表，健康的组成表也会被判不合格，
    # 于是每次都被重写一遍。这里只问一件模型真正在意的事：列名对不对。
    if role == "age":
        head = peek_header(src)
        if head is None:
            return False
        names = {dp._norm_header(h) for h in head}
        return ({"year", "age"} <= names
                and bool(names & {dp._norm_header(c) for c in COUNT_ALIASES}))

    try:
        if role == "catch":
            ok = dp.probe(str(src), None).ok()
        else:
            b = dp.probe(None, str(src))
            ok = not [f for f in b.blocking() if f.code != "E_NO_CATCH"]
    except Exception:
        return False
    if not ok:
        return False
    head = peek_header(src)
    if head is None:
        return False
    names = {dp._norm_header(h) for h in head}
    return set(STANDARD_COLS.get(role, ())).issubset(names)


def normalize_with_retry(src: str | Path, outdir: str | Path, *, role_hint: str | None = None,
                         name: str | None = None) -> NormResult:
    """整理失败时，按「原因确定、改法唯一」再做一次。最多一次。

    只对这几种失败重试，每一种都对应一个真实见过、且改法是唯一的情形：

      · **表头下面还有单位行** → 数据区第一行是「(吨)」，解析出 0 行。
        改法唯一：多跳一行。（实测：从统计年鉴里导出的表几乎都这样）
      · **角色对不上** → 按指数找不到数值列，按渔获就能找到。改法唯一：换角色。

    其它失败一概不重试。尤其是「同一年出现多行」——那不是格式问题，是业务口径
    问题（多物种/多船队混在一起）。换角色重试只会让人以为系统能猜对，
    最后端出一份求和或平均过的序列，而用户并不知道是哪一种。
    """
    res = normalize(src, outdir, role_hint=role_hint, name=name)
    if res.ok:
        return res

    joined = " ".join(res.blocking)

    # ① 双行表头：数据区被单位行顶掉了
    if "没有解析出任何有效行" in joined:
        again = normalize(src, outdir, role_hint=role_hint, name=name, extra_header_rows=1)
        if again.ok:
            again.repaired = True
            again.changes.insert(0, "第一遍解析不出数据行（表头下像是单位/备注行），"
                                    "多跳一行后成功")
            return again
        return res                     # 还是不行就以第一遍的原因为准，别把话说乱

    # ② 角色对不上：文件名与内容不符
    other = None
    if "找不到渔获数值列" in joined:
        other = "index"
    elif "找不到指数数值列" in joined:
        other = "catch"
    if not other or other == res.role:
        return res

    # 产物名字交给角色决定（不传 name）：第一次那份可能已经落盘了，
    # 换个名字才不会让「按渔获整理的表」被命名成 catch.csv 却装着指数。
    retry = normalize(src, outdir, role_hint=other, name=None)
    if not retry.ok:
        # 两次都失败：两份原因都留着。只报第二次的会让人以为系统一开始
        # 就按另一个角色在看。
        retry.changes.append(
            f"先按「{res.role}」整理失败（{res.blocking[0] if res.blocking else '未通过自检'}），"
            f"换「{other}」也没成功")
        return retry

    retry.repaired = True
    retry.changes.insert(
        0, f"按「{res.role}」找不到数值列，改按「{other}」整理才通——"
           "文件名和内容对不上，以内容为准")
    return retry


def _guess_value_col(headers: list[str], body: list[list[str]], ycol: int) -> int | None:
    """列名认不出时，找「几乎每行都能读成数字」的那一列。只认唯一一列，
    两列都像数值就返回 None（例如「产量」和「产值」并排，猜错就是量纲错）。"""
    cands: list[int] = []
    for i in range(len(headers)):
        if i == ycol:
            continue
        vals = [r[i] for r in body[:20] if i < len(r)]
        if len(vals) >= 3 and sum(1 for v in vals if _num(v) is not None) >= len(vals) * 0.9:
            cands.append(i)
    return cands[0] if len(cands) == 1 else None


def _series_long(body: list[list[str]], ycol: int, vcol: int,
                 res: NormResult) -> list[tuple[int, float]]:
    out: list[tuple[int, float]] = []
    bad_year = bad_val = 0
    for r in body:
        if max(ycol, vcol) >= len(r):
            bad_year += 1
            continue
        y = _year(r[ycol])
        if y is None:
            # 合计行、脚注行常落在这一支：静默跳过，但要计数
            bad_year += 1
            continue
        v = _num(r[vcol])
        if v is None:
            bad_val += 1
            out.append((y, float("nan")))
            continue
        out.append((y, v))
    if bad_year:
        res.skipped_rows += bad_year
        res.changes.append(f"跳过 {bad_year} 行（年份不是 4 位数字，多为合计行/脚注）")
    if bad_val:
        res.changes.append(f"{bad_val} 行有年份但数值为空——体检会把它们算成缺年，不补 0")
    return out


def _age_long(headers: list[str], body: list[list[str]], ycol: int, acol: int,
              ccol: int, res: NormResult) -> list[tuple[int, int, int]]:
    out: list[tuple[int, int, int]] = []
    bad = 0
    for r in body:
        if max(ycol, acol, ccol) >= len(r):
            bad += 1
            continue
        y, a, c = _year(r[ycol]), _num(r[acol]), _num(r[ccol])
        if y is None or a is None or c is None:
            bad += 1
            continue
        out.append((y, int(a), int(round(c))))
    if bad:
        res.skipped_rows += bad
        res.changes.append(f"跳过 {bad} 行（年份/年龄/数量不完整）")
    return out


def _wide_age_cols(headers: list[str], ycol: int) -> list[tuple[int, int]]:
    """列头是年龄数字的那几列，返回 [(列号, 年龄)]。

    只认 1–2 位纯数字（可带「龄 / 岁 / age」后缀）：4 位数是年份，3 位数以上
    更像编号或体长组。年龄组不会超过 40，超出的一律不认——认错一列，
    整张表的年龄轴就错位了，而错位的组成表照样能跑出结果。
    """
    cols: list[tuple[int, int]] = []
    for i, h in enumerate(headers):
        if i == ycol:
            continue
        s = str(h or "").strip()
        s = re.sub(r"^(?:年龄?|龄)\s*", "", s)
        s = re.sub(r"\s*(?:龄|岁|age|yr)$", "", s, flags=re.I).strip()
        if not re.fullmatch(r"\d{1,2}", s):
            continue
        age = int(s)
        if 0 <= age <= 40:
            cols.append((i, age))
    cols.sort(key=lambda t: t[1])
    return cols


def _age_wide(body: list[list[str]], ycol: int,
              cols: list[tuple[int, int]], res: NormResult) -> list[tuple[int, int, int]]:
    """把「年份为行、年龄为列」的宽表熔成长表。

    比例宽表不换算：行内合计约 1 说明这是组成比例，而模型拿它当**计数**用
    （样本量决定每个年龄组的分量）。乘多少是业务口径，猜错了整条组成曲线的
    权重都是错的——所以这里报出来，不替用户选。
    """
    out: list[tuple[int, int, int]] = []
    bad = prop = counted = 0
    for r in body:
        if ycol >= len(r):
            bad += 1
            continue
        y = _year(r[ycol])
        if y is None:
            bad += 1
            continue
        vals: list[tuple[int, float]] = []
        for i, a in cols:
            if i >= len(r):
                continue
            v = _num(r[i])
            if v is None or v < 0:
                continue
            vals.append((a, v))
        if not vals:
            bad += 1
            continue
        total = sum(v for _, v in vals)
        if total <= 1.0000001:
            prop += 1
            continue
        counted += 1
        for a, v in vals:
            out.append((y, a, int(round(v))))
    if prop and not counted:
        res.blocking.append(
            "这张组成表是**比例**（每行合计约 1），不是计数。模型用样本量算每个"
            "年龄组的分量，比例要先乘上一个样本量，而那是业务口径——我不替你选。"
            "请给计数表，或说明每年的样本量。")
        return []
    if prop:
        res.blocking.append(
            f"同一张表里 {prop} 行是比例、{counted} 行是计数，两种口径混在一起"
            "没法一起换算。请统一成一种。")
        return []
    if bad:
        res.skipped_rows += bad
        res.changes.append(f"跳过 {bad} 行（年份缺失或整行无数据）")
    if out:
        res.changes.append(
            f"按列头熔成「年份-年龄-数量」长表：{len(cols)} 个年龄列"
            f"（{cols[0][1]}–{cols[-1][1]}）")
    return out


def _selfcheck(path: Path, role: str) -> str:
    """用体检层复核产物。这不是形式主义：预处理自己写出来的文件如果体检不认，
    后面整条链路会以「数据不合格」告终，而用户会以为是自己的数据有问题。"""
    if role == "age":
        rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
        if not rows:
            return "产物为空"
        if not all(r.get("year") and r.get("age") and r.get("count") for r in rows[:5]):
            return "产物缺 year/age/count 列"
        return ""
    bundle = data_probe.probe(str(path), None)
    if role == "index":
        bundle2 = data_probe.probe(None, str(path))
        blocking = [str(f) for f in bundle2.blocking() if f.code not in ("E_NO_CATCH",)]
        return "；".join(blocking[:2])
    return "；".join(str(f) for f in bundle.blocking()[:2])
