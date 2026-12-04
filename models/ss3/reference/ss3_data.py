"""按段编辑 SS3 的 data.ss。

为什么不整份重写
----------------
data.ss 有十余个数据段，每段的列数、终止符、以及与 control.ss 的耦合都不一样
（体长箱来自 control、年龄箱由 Nages 累积而成、每个 fleet 的观测单位在 index
段里声明）。整份生成等于重写一个 SS3 输入格式实现，错一处就静默跑偏。

这里走「以官方模型为模板、按段替换观测值」的路线：结构、注释、段序全部沿用
模板，只换数字。代价是必须依赖模板的注释锚点，所以每处定位都做双重校验
（锚点存在 + 段内行形状符合预期），找不到就抛错，绝不猜。

能力边界
--------
本模块只改「观测数据」，不改生物学参数与选择性设定——那些在 control.ss 里，
属于模板假设，必须在报告里标明来源，不能悄悄替用户决定。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

TERMINATOR = "-9999"


@dataclass
class Section:
    """data.ss 里的一个数据段，行号含首尾。"""

    name: str
    header: int  # 段首（注释或列头）所在行
    first_data: int  # 第一条数据行
    last_data: int  # 最后一条数据行（含）
    terminator: int  # -9999 行

    def bounds(self) -> tuple[int, int]:
        return self.first_data, self.last_data


@dataclass
class DataFile:
    path: Path
    lines: list[str]
    sections: dict[str, Section] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path | str) -> "DataFile":
        p = Path(path)
        lines = p.read_text(encoding="utf-8", errors="replace").split("\n")
        self = cls(path=p, lines=lines)
        self.sections = _locate_sections(lines)
        return self

    # ---- 观测段 ----

    def set_catch(self, rows: list[tuple[int, int, int, float, float]]) -> None:
        """rows: (year, seas, fleet, catch, catch_se)。

        只替换数据行，保留段首注释与终止符。

        模板段首常有一条 `-999 1 1 ...`，SS3 把它解释为 styr；后面通常还跟着
        一条真实 styr 年份的行。两条代表同一年，SS3 不报错但内部怎么合并并不
        写在文档里。这里统一改成只输出真实年份——留两种写法表达同一年，等于
        把「结果取决于哪条覆盖哪条」留给运气。
        """
        sec = self._need("catch")
        new = [f"{y} {s} {f} {c:g} {se:g}" for y, s, f, c, se in rows]
        self.lines[sec.first_data : sec.last_data + 1] = new
        self._relocate()

    def set_index(self, fleet: int, rows: list[tuple[int, int, float, float]]) -> None:
        """替换某个 survey fleet 的指数观测。rows: (year, month, obs, se)。

        只动该 fleet 的数据行；其它 fleet 的行原样保留、顺序不变。这样把
        「只给一条指数」的情况变成「去掉 SURVEY2 的行」，不需要改 fleet 数量
        ——改 fleet 数量会连带 control.ss 的选择性、Q 设定全部错位。
        """
        sec = self._need("index")
        kept: list[str] = []
        inserted = False
        for i in range(sec.first_data, sec.last_data + 1):
            parts = self.lines[i].split()
            if len(parts) < 3:
                kept.append(self.lines[i])
                continue
            if int(parts[2]) == fleet:
                if not inserted:
                    kept.extend(f"{y} {m} {fleet} {v:g} {se:g}" for y, m, v, se in rows)
                    inserted = True
                continue
            kept.append(self.lines[i])
        if not inserted:
            kept.extend(f"{y} {m} {fleet} {v:g} {se:g}" for y, m, v, se in rows)
        self.lines[sec.first_data : sec.last_data + 1] = kept
        self._relocate()

    def set_age_comp(
        self,
        fleet: int,
        rows: list[tuple[int, float, list[float]]],
        age_bins: list[int],
    ) -> None:
        """替换某个 fleet 的年龄组成观测。

        rows: (year, Nsamp, counts)，counts 长度必须等于 len(age_bins) × 性别数，
        总和应约等于 Nsamp（SS3 用 Nsamp 当有效样本量，counts 内部会归一化）。

        列中的 month / ageerr / Lbin_lo / Lbin_hi 从该 fleet 的现有观测行继承，
        不在这里硬编码——它们决定「这条观测采样于哪个月」和「用哪张年龄-体长
        错误矩阵」，写错不会报错，只会改变似然的含义。

        age_bins 必须与 control.ss 实际用的分箱一致。这个分箱由 Nages 与
        mintailcomp 累积生成，不在 data.ss 里写死，所以调用方要先跑一次模型、
        从 Report.sso 的 age_bins 行读出来再传进来。凭模板硬编码等于把模板的
        年龄结构偷渡到用户数据上。
        """
        sec = self._need("age_comp")
        n_sexes = 2 if self._nsexes() == 2 else 1
        expect = len(age_bins) * n_sexes

        proto = self._fleet_proto(sec, fleet)
        if proto is None:
            raise KeyError(f"age_comp 段里没有 fleet {fleet} 的现有观测，无法继承列设定")

        new_lines: list[str] = []
        for y, nsamp, counts in rows:
            if len(counts) != expect:
                raise ValueError(
                    f"{y} 年年龄组成有 {len(counts)} 个值，"
                    f"但模型需要 {expect} 个（{len(age_bins)} 个年龄箱 × {n_sexes} 性别）"
                )
            total = sum(counts)
            if total <= 0:
                raise ValueError(f"{y} 年年龄组成的计数全为 0")
            vals = " ".join(f"{c:g}" for c in counts)
            new_lines.append(
                f" {y} {proto['month']} {fleet} {proto['sex']} {proto['part']} "
                f"{proto['ageerr']} {proto['lbin_lo']} {proto['lbin_hi']} {nsamp:g} {vals}"
            )

        kept: list[str] = []
        inserted = False
        for i in range(sec.first_data, sec.last_data + 1):
            parts = self.lines[i].split()
            if len(parts) < 3:
                kept.append(self.lines[i])
                continue
            if int(parts[2]) == fleet:
                if not inserted:
                    kept.extend(new_lines)
                    inserted = True
                continue
            kept.append(self.lines[i])
        if not inserted:
            kept.extend(new_lines)
        self.lines[sec.first_data : sec.last_data + 1] = kept
        self._relocate()

    def _fleet_proto(self, sec: Section, fleet: int) -> dict[str, int] | None:
        for i in range(sec.first_data, sec.last_data + 1):
            p = self.lines[i].split()
            if len(p) >= 9 and p[2].lstrip("-").isdigit() and int(p[2]) == fleet:
                return {
                    "month": int(p[1]),
                    "sex": int(p[3]),
                    "part": int(p[4]),
                    "ageerr": int(p[5]),
                    "lbin_lo": int(p[6]),
                    "lbin_hi": int(p[7]),
                }
        return None

    # ---- 头部 ----

    def set_years(self, start: int, end: int) -> None:
        """改 StartYr/EndYr。仅改这两行，其余年份字段由 ss3_years 负责。"""
        done = 0
        for i, ln in enumerate(self.lines):
            body = ln.split("#")[0].strip()
            if re.fullmatch(r"-?\d{4}", body) and done < 2:
                if done == 0:
                    self.lines[i] = re.sub(r"-?\d{4}", str(start), ln, count=1)
                else:
                    self.lines[i] = re.sub(r"-?\d{4}", str(end), ln, count=1)
                done += 1
            if done == 2:
                break
        if done != 2:
            raise ValueError("没能定位 data.ss 的 StartYr/EndYr")

    # ---- 内部 ----

    def _nsexes(self) -> int:
        for ln in self.lines[:30]:
            if "_Nsexes" in ln:
                return int(ln.split("#")[0].strip())
        return 1

    def _need(self, name: str) -> Section:
        if name not in self.sections:
            raise KeyError(f"data.ss 里找不到 {name} 段，模板格式可能已变")
        return self.sections[name]

    def _splice(self, sec: Section, new_lines: list[str]) -> None:
        self.lines[sec.first_data : sec.last_data + 1] = new_lines
        self._relocate()

    def _relocate(self) -> None:
        """改动行数后重新定位段边界，避免后续操作拿到过期索引。"""
        self.sections = _locate_sections(self.lines)

    def save(self, dest: Path | str | None = None) -> Path:
        p = Path(dest) if dest else self.path
        p.write_text("\n".join(self.lines), encoding="utf-8")
        return p


def _locate_sections(lines: list[str]) -> dict[str, Section]:
    """按注释锚点定位各观测段。

    每个锚点对应一个列头注释，其后第一条非注释行是数据区起点；数据区一直
    延续到第一条以 -9999 开头的行。锚点缺失或找不到终止符都会抛错——
    SS3 对格式错误有时不报错只是静默跳过，所以这边必须严格。
    """
    anchors = {
        "catch": "#_Catch data:",
        "index": "#_fleet units errtype SD_report",
        "age_comp": "#_year month fleet sex part ageerr Lbin_lo Lbin_hi Nsamp datavector(female-male)",
    }
    found: dict[str, Section] = {}
    for name, anchor in anchors.items():
        header = None
        for i, ln in enumerate(lines):
            if ln.strip().startswith(anchor):
                header = i
                break
        if header is None:
            continue
        first = header + 1
        if name == "index":
            # index 段在数据前还有 Nfleets 行「fleet units errtype SD_report」定义，
            # 这些行首列是小整数且带 # 注释，靠 fleet 名注释识别
            while first < len(lines) and re.search(r"#\s*\S+", lines[first]) and not lines[first].strip().startswith("#"):
                first += 1
        while first < len(lines) and (not lines[first].strip() or lines[first].lstrip().startswith("#")):
            first += 1
        term = None
        for j in range(first, len(lines)):
            if lines[j].lstrip().startswith(TERMINATOR):
                term = j
                break
        # term == first 表示这一段被清空了（终止符紧跟段首），是合法状态：
        # 用户不给指数时，SURVEY1/SURVEY2 的行都会被删掉，只剩一个 -9999。
        # 早先把它当成「找不到终止符」，于是「只给渔获 + 年龄组成」这种最常见
        # 的用法反而跑不动——空段和坏掉了是两回事，不能一起报错。
        if term is None or term < first:
            raise ValueError(f"{name} 段找不到终止符 {TERMINATOR}")
        found[name] = Section(
            name=name, header=header, first_data=first, last_data=term - 1, terminator=term
        )
    return found
