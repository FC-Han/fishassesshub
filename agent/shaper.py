# -*- coding: utf-8 -*-
"""形态路由：先看「这份数据长什么样」，再决定交给谁。

为什么需要这一层：模型库里有 15 条能跑用户数据的入口，但它们吃的形态完全不同——
渔获+指数、体长频率、逐年平均体长、SS3 输出目录、ICES .dat 文件集、Ecopath 规格。
而编排层此前只认一种形态：`year,catch`。后果实测过：

    用户附上一份 `year,length_mm,count` 的体长频率表，说「帮我评估这份数据」
    → 数据管家按渔获口径体检 → `[BLOCK/E_NO_VALUE_COL] 找不到 catch 列`
    → 停在这里。

这条死路最难解释：lbb / lbspr 就是吃这张表的，系统「知道」却没用上。用户看到的
是「你的数据不合格」，而事实是「你给的东西很好，只是我拿错了尺子」。

所以路由放在体检之前：先认形态，再按形态选模型，最后才谈体检口径。
认不出来的时候也要说清「我认成了什么、还差什么列」——这比一句「不合格」有用。

一条纪律：**形态是数据的事实，不是猜测。** 每个判定都带 evidence（匹配到的列名 /
目录里的关键文件），认不准就退成 unknown，不硬猜。猜错形态的代价是一份用错数据
却看着正常的报告——比不做更坏。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# 形态 id。刻意与 registry 的 data_input 词汇对齐，但**不相等**：
# data_input 是「模型要什么数据项」，形态是「这份文件实际是什么」。
# 二者之间靠 FIT_TABLE 显式对应，而不是靠字符串恰好同名——同名巧合一旦被人
# 改名，路由会静默失效，然后所有体长表又回到「找不到 catch 列」。
CATCH_SERIES = "catch_series"
INDEX_ONLY = "index_only"
LENGTH_COMP = "length_composition"
MEAN_LENGTH = "mean_length"
CATCH_AT_AGE = "catch_at_age"
GEO_RECORDS = "geo_records"
SS3_OUTPUT = "ss3_output"
ICES_DAT = "ices_dat"
ASAP_DAT = "asap_dat"
ECOPATH = "ecopath_spec"
NATIVE_DIR = "native_input_dir"
UNKNOWN = "unknown"

SHAPE_ZH = {
    CATCH_SERIES: "渔获序列",
    INDEX_ONLY: "只有指数",
    LENGTH_COMP: "体长频率表",
    MEAN_LENGTH: "逐年平均体长",
    CATCH_AT_AGE: "逐年逐龄渔获表",
    GEO_RECORDS: "带经纬度的逐条取样记录",
    SS3_OUTPUT: "SS3 输出目录",
    ICES_DAT: "ICES .dat 文件集",
    ASAP_DAT: "ASAP3 .dat 文件",
    ECOPATH: "Ecopath 规格",
    NATIVE_DIR: "模型自己的输入目录",
    UNKNOWN: "认不出来",
}

# 「输入就是一整个目录」的形态。用户说「数据在 D:\xx」时，命中这些就不该再去
# 目录里找渔获文件——SS3 输出目录里通常也躺着一份 catch.csv，按渔获跑会得到
# 一份与用户所给数据无关的评估。
DIR_SHAPES = frozenset({SS3_OUTPUT, ICES_DAT, ASAP_DAT, ECOPATH, NATIVE_DIR})

# 列名别名。只收真实数据里见过的写法，不做模糊匹配——把 `catch_rate` 认成
# `catch` 会让一张捕捞率表被当成渔获量送进模型，产出一份量级全错的报告。
YEAR_ALIASES = {"year", "yr", "years", "年份", "年", "年度", "time"}
CATCH_ALIASES = {"catch", "catches", "landings", "yield", "removals", "obsc",
                 "渔获", "渔获量", "产量", "捕捞量", "上岸量"}
INDEX_ALIASES = {"index", "idx", "cpue", "abundance", "abund", "biomass",
                 "survey", "density", "指数", "丰度", "资源量", "密度", "密度kg_km2"}
LENGTH_ALIASES = {"length", "len", "lf", "lbar", "length_mm", "length_cm",
                  "size", "size_class", "length_class", "体长", "体长组",
                  "体长mm", "体长cm", "叉长", "肛长"}
COUNT_ALIASES = {"count", "counts", "n", "number", "freq", "frequency",
                 "n_ind", "individuals", "尾数", "数量", "频数", "个体数"}
MEAN_LEN_ALIASES = {"mean_length", "meanlen", "mean_len", "lbar", "l_mean",
                    "ml", "平均体长", "meanlength"}
SAMPLE_ALIASES = {"sample_size", "n_sample", "samples", "ns", "采样数", "样本数"}
AGE_ALIASES = {"age", "ages", "age_class", "ageclass", "龄", "年龄", "年龄组", "日龄"}
# 空间坐标。x/y 也收：调查数据导出来常是 utm_x/utm_y 或直接 x/y。
LON_ALIASES = {"lon", "long", "longitude", "x", "easting", "经度", "utm_x", "utm_e"}
LAT_ALIASES = {"lat", "latitude", "y", "northing", "纬度", "utm_y", "utm_n"}

# 形态 → 能吃它的模型，按「该先试谁」排序。
# 顺序是有理由的，不是字母序：排在前面的是**直接产出状态量**的那个。
#   ss3 目录：r4ss 能读出 SSB/Bratio，ss3diags 只做诊断 → r4ss 先
#   体长表：lbb 零必填能立刻跑，lbspr 要四个先验 → lbb 先
FIT_TABLE: dict[str, list[dict[str, str]]] = {
    LENGTH_COMP: [
        {"model_id": "lbb", "default": True,
         "gives": "用体长频率直接估 Lmax/K/Z 与相对生物量趋势",
         "asks": "这张表就是它的全部输入，不用补参数"},
        {"model_id": "lbspr", "gives": "算 SPR（产卵潜力比），判捕捞压力相对参考点",
         "asks": "要 Linf、M/K、L50、L95 四个数"},
        # 与 LBB 吃同一张表，但回答的是另一个问题：LBB 给「相对生物量怎么变」，
        # TropFishR 给「这鱼长多快、能长多大」。不问用户要参数，所以它一直是
        # 可跑的那个；问的只是「你想看趋势还是想看生长」。
        {"model_id": "tropfishr",
         "gives": "从体长频率估生长参数 phi'、Linf、K 与总死亡 Z（不拆 F）",
         "asks": "至少 3 个取样样本；有月份就带上，生长速度靠它"},
    ],
    MEAN_LENGTH: [
        {"model_id": "mlz", "gives": "用平均体长推 Z、F、M，判死亡与捕捞压力",
         "asks": "要 Linf、K、t0"},
    ],
    CATCH_AT_AGE: [
        {"model_id": "xsa", "gives": "调谐 VPA：逐年 Fbar、SSB、补充量",
         "asks": "要 M，还要一套逐年调查指数（XSA 靠指数定 F 的水平）"},
    ],
    GEO_RECORDS: [
        # 这张表的回答者只能是时空模型：坐标一旦给出来，「在哪」就是信息的一部分，
        # 而渔获类模型会把坐标扔掉只用值列，等于把分层取样当成了同一资源的时间序列。
        {"model_id": "sdmtmb", "default": True,
         "gives": "时空模型：年度丰度指数标准化 + 分布重心（十秒级）",
         "asks": "year/lon/lat/值四列就够；网格与时空结构我自动定，并把它们的代价测出来给看"},
        # 与 sdmtmb 吃同一张表，但换来的不是「更快」而是「更完整」：有效面积、
        # 空间场诊断、带 check_fit 的收敛判据，代价是一次约 5 分钟、网格节点
        # 是收敛开关（实测 36/60/80 被拒收，100 通过）。默认仍走 sdmtmb，
        # 要更完整的诊断才用这个。
        {"model_id": "vast",
         "gives": "时空模型：年度指数 + 有效面积 + 分布重心（约 5 分钟，带 check_fit）",
         "asks": "同样 year/lon/lat/值；有扫海面积就带上，没有只出相对指数"},
    ],
    SS3_OUTPUT: [
        {"model_id": "r4ss", "gives": "读出 SSB、Bratio、F/Fmsy 这些评估量",
         "asks": "读现成的 Report.sso，不用重跑模型"},
        {"model_id": "ss3diags", "gives": "做 SS3 诊断：回顾性、收敛、在ssb0附近的表现",
         "asks": "同样只读 Report.sso"},
    ],
    ICES_DAT: [
        {"model_id": "sam", "gives": "ICES 年龄结构状态评估",
         "asks": "要完整 .dat 文件集（cn/cw/lf/sw/mo…）"},
    ],
    ASAP_DAT: [
        {"model_id": "asap", "native": True,
         "gives": "原样跑你的 ASAP 输入：逐年 SSB、可捕生物量、Fbar、目标函数",
         "asks": "这份 .dat 就是它的全部输入"},
        {"model_id": "wham", "gives": "拿同一份 .dat 换 WHAM 重估（带不确定性与参考点）",
         "asks": "不用补参数；注意这是换模型重估，结论不会与 ASAP 逐位相同"},
    ],
    ECOPATH: [
        {"model_id": "rpath", "gives": "生态模型：功能群间能量流与渔获影响",
         "asks": "要 Ecopath 规格 JSON（功能群 B/PB/QB + 食物矩阵）"},
    ],
    # 「模型自己的输入」：ADMB / CASAL2 这一族不吃 CSV，吃的是 .dat/.ctl/.csl2。
    # 这不算「缺装配」——它们的输入本来就是配置文件，用户手里常常就有。
    # 谁匹配谁靠 markers（目录里的关键文件名），不靠猜。
    NATIVE_DIR: [
        {"model_id": "asap", "native": True,
         "markers": ["asap3.dat"],
         "gives": "原样跑你的 ASAP 输入：逐年 SSB、可捕生物量、Fbar",
         "asks": "目录里有 asap3.dat"},
        {"model_id": "gmacs", "native": True,
         "markers": ["gmacs.dat", "gmacs.pin"],
         "gives": "跑你的 GMACS 模型（似然结构与是否收敛）",
         "asks": "目录里有 gmacs.dat / .ctl / .prj"},
        {"model_id": "amak", "native": True,
         "markers": ["amak*.dat", "amak*.ctl"],
         "gives": "跑你的 AMAK 模型：总生物量时序、B100、MSY",
         "asks": "目录里有控制文件 + 它第一行指的数据文件"},
        {"model_id": "casal", "native": True,
         "markers": ["config.csl2"],
         "gives": "跑你的 CASAL2 模型：B0、SSB 轨迹、末期 SSB/SSB0",
         "asks": "目录里有 config.csl2 与 config/*.csl2"},
    ],
}


# 有些形态本来就没有模型能吃，但「为什么不能」是可以讲清楚的。
# 这种情况不该说「库里还没接上」——那是把「数据缺一半」说成「系统缺功能」。
HINTS = {
    INDEX_ONLY: ("只有指数、没有渔获量。库里能定量（B/Bmsy、MSY、F）的入口都要渔获序列"
                 "当分母：指数只说明「相对变多还是变少」，说不出「捕了多少」。"
                 "把同一年份范围的渔获量补上就能跑；只有指数的话，能做的只有趋势描述。"),
    CATCH_AT_AGE: ("这是年龄结构，不是渔获总量。它能做的事比 year,catch 多"
                   "（可以估逐年 F 与补充量），但 XSA 必须有调查指数当调谐；"
                   "没有指数就只能用 cmsy/dbsra 这类不需要指数的模型。"),
    MEAN_LENGTH: ("注意这是**逐年平均体长**，不是体长频率分布。两者不能互换："
                  "平均体长丢掉了分布形状，LBB/LBSPR 那类按体长档计数的模型吃不了它。"),
}


@dataclass
class Shape:
    """一次形态判定的结论。evidence 是给人复核的，不是给程序用的。"""

    kind: str = UNKNOWN
    label_zh: str = ""
    evidence: str = ""
    confidence: float = 0.0
    columns: list[str] = field(default_factory=list)
    first_row: list[str] = field(default_factory=list)
    path: str = ""
    is_dir: bool = False

    @property
    def ok(self) -> bool:
        return self.kind != UNKNOWN

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind, "label_zh": self.label_zh or SHAPE_ZH.get(self.kind, self.kind),
                "evidence": self.evidence, "confidence": self.confidence,
                "columns": self.columns[:12], "path": self.path, "is_dir": self.is_dir}


@dataclass
class Fit:
    """某个模型对这份数据的匹配情况：能不能立刻跑，差什么。"""

    model_id: str
    gives: str = ""
    asks: str = ""
    missing: list[dict[str, Any]] = field(default_factory=list)
    runnable: bool = False     # manifest 里真有入口，且没被标成不可调度
    why_not: str = ""
    # 除了参数之外的**文件**要求。xsa 就是这种：M 是参数，调查指数是第二个附件。
    # 不写出来，用户补齐 M 之后仍会卡在「没有指数」，而前面的话看起来已经齐了。
    also: list[str] = field(default_factory=list)
    # 「这份数据本来就是它的输入格式」。原生格式交给原生模型，是唯一不用
    # 换模型的答案；wham 读 ASAP dat 也能跑，但那是另一套似然结构，
    # 结论不会与 ASAP 相同，得由用户点头，不能替他选。
    native: bool = False
    matched: bool = True       # 目录里的关键文件是否真对这个模型（见 markers）
    # 「同一形态里默认先试它」。不设它就会在多个零必填候选之间停下来问用户，
    # 而用户面对「LBB 还是 TropFishR」时其实没有信息可依——两张牌回答的
    # 不是同一个问题，但他要的是「先给我一个能看的结论」。
    default: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"model_id": self.model_id, "gives": self.gives, "asks": self.asks,
                "missing": self.missing, "runnable": self.runnable, "why_not": self.why_not,
                "also": self.also, "native": self.native, "matched": self.matched,
                "default": self.default}


# --------------------------------------------------------------------------- #
# 认形态
# --------------------------------------------------------------------------- #
def _norm(h: str) -> str:
    import re
    s = str(h or "").strip().lower()
    s = re.sub(r"[（(].*?[)）]", "", s)
    return re.sub(r"[_\-\s]+", "", s)


def _hit(cols: list[str], aliases: set[str]) -> list[int]:
    norm = [_norm(c) for c in cols]
    want = {_norm(a) for a in aliases}
    return [i for i, c in enumerate(norm) if c in want]


def _read_head(path: Path) -> tuple[list[str], list[str]]:
    """只读表头和第一行。

    复用 data_probe 的读取器：编码（utf-8-sig / cp936 兜底）、表头前注释行、
    分隔符（, \\t ;）这些坑它已经处理过一遍，这里再写一份迟早两边不一致。
    """
    from core.data_probe import _read_rows
    headers, rows = _read_rows(path)
    return headers, (rows[0] if rows else [])


def detect_file(path: str | Path) -> Shape:
    p = Path(str(path))
    sh = Shape(path=str(p), is_dir=False)
    if not p.exists():
        sh.evidence = "文件不存在"
        return sh
    if p.suffix.lower() in (".json",):
        return _detect_json(p)
    if p.suffix.lower() in (".dat", ".inp"):
        return _detect_dat_file(p)
    try:
        headers, first = _read_head(p)
    except Exception as exc:
        sh.evidence = f"读不出表头：{exc}"
        return sh
    sh.columns, sh.first_row = list(headers), list(first)
    n = len(headers)
    has_year = bool(_hit(headers, YEAR_ALIASES))
    if not has_year:
        sh.evidence = f"前 12 列里没有年份列（表头：{', '.join(headers[:6])}）"
        return sh
    # 顺序有讲究：体长在前。`year,length,count` 里 count 也像「渔获量」的候选
    # （有的数据把渔获写成 n），先判体长能避免把体长频率表认成渔获序列——
    # 那正是这条链路要修的那个错。
    len_cols = _hit(headers, LENGTH_ALIASES)
    mean_cols = _hit(headers, MEAN_LEN_ALIASES)
    cnt_cols = _hit(headers, COUNT_ALIASES)
    age_cols = _hit(headers, AGE_ALIASES)
    catch_cols = _hit(headers, CATCH_ALIASES)
    # 经纬度优先于一切：`year,lon,lat,catch` 里 catch 也命中渔获别名，但这份表
    # 的真正信息是「在哪取的样」。送进渔获类模型，它会只读 catch 列、把坐标扔掉，
    # 然后把「不同海区的取样」当成「同一资源的时间序列」——结论毫无意义却不报错。
    lon_cols = _hit(headers, LON_ALIASES)
    lat_cols = _hit(headers, LAT_ALIASES)
    idx_cols = _hit(headers, INDEX_ALIASES)
    if lon_cols and lat_cols and (catch_cols or cnt_cols or idx_cols):
        vals = catch_cols or idx_cols or cnt_cols
        sh.kind = GEO_RECORDS
        sh.evidence = (f"有年份 + 经度「{headers[lon_cols[0]]}」+ 纬度"
                       f"「{headers[lat_cols[0]]}」+ 值列「{headers[vals[0]]}」")
        sh.confidence = 0.9
        return sh
    # 年龄在体长之前判：`year,age,count` 里 count 既像体长频数也像渔获尾数，
    # 但它有一列 age 说明这是年龄结构，不是体长分布。认成体长表会把它送进 LBB，
    # 而 LBB 对「长度列」取值 1..25 也照样能算出东西——一个安静的错答案。
    if age_cols and (catch_cols or cnt_cols):
        sh.kind = CATCH_AT_AGE
        sh.evidence = (f"有年份 + 年龄列「{headers[age_cols[0]]}」+ "
                       f"值列「{headers[(catch_cols or cnt_cols)[0]]}」")
        sh.confidence = 0.9 if catch_cols else 0.8
    elif mean_cols and not (len_cols and cnt_cols):
        sh.kind = MEAN_LENGTH
        sh.evidence = f"有年份 + 平均体长列「{headers[mean_cols[0]]}」，没有体长分组 + 计数"
        sh.confidence = 0.85 if _hit(headers, SAMPLE_ALIASES) else 0.75
    elif len_cols and cnt_cols:
        sh.kind = LENGTH_COMP
        sh.evidence = (f"有年份 + 体长列「{headers[len_cols[0]]}」+ 计数列"
                       f"「{headers[cnt_cols[0]]}」")
        sh.confidence = 0.9
    elif len_cols:
        sh.kind = LENGTH_COMP
        sh.evidence = f"有年份 + 体长列「{headers[len_cols[0]]}」，但没找到计数列（每行算一条？）"
        sh.confidence = 0.55
    else:
        c = _hit(headers, CATCH_ALIASES)
        i = _hit(headers, INDEX_ALIASES)
        if c:
            sh.kind = CATCH_SERIES
            sh.evidence = f"有年份 + 渔获列「{headers[c[0]]}」" + (
                f"，另有指数列「{headers[i[0]]}」" if i else "")
            sh.confidence = 0.95
        elif i:
            sh.kind = INDEX_ONLY
            sh.evidence = f"有年份 + 指数列「{headers[i[0]]}」，但没有渔获量列"
            sh.confidence = 0.8
    if sh.kind == UNKNOWN:
        sh.evidence = ("有年份列，但认不出值列。表头："
                       + "、".join(headers[:8])
                       + (f"；首行：{'、'.join(str(x) for x in sh.first_row[:6])}" if sh.first_row else ""))
    return sh


def _detect_json(p: Path) -> Shape:
    import json
    sh = Shape(path=str(p))
    try:
        d = json.loads(p.read_text(encoding="utf-8-sig", errors="replace"))
    except Exception as exc:
        sh.evidence = f"JSON 解析失败：{exc}"
        return sh
    keys = {str(k).lower() for k in (d or {})} if isinstance(d, dict) else set()
    # Ecopath 规格的特征键：功能群表 + 食物矩阵。只认这两个，不认泛泛的
    # "data"/"groups"——那太宽，任何配置文件都会被认成生态模型。
    if ({"groups", "diet", "dietmatrix", "foodmatrix"} & keys) and (
            {"groups", "model", "ecopath"} & keys):
        sh.kind = ECOPATH
        sh.evidence = f"JSON 里有功能群与食物矩阵（键：{', '.join(sorted(keys)[:6])}）"
        sh.confidence = 0.8
        return sh
    sh.evidence = f"JSON 里没有 Ecopath 规格该有的键（现有：{', '.join(sorted(keys)[:8]) or '空'}）"
    return sh


def _detect_dat_file(p: Path) -> Shape:
    sh = Shape(path=str(p))
    try:
        head = p.read_text(encoding="utf-8-sig", errors="replace")[:8000].lower()
    except Exception as exc:
        sh.evidence = f"读不出来：{exc}"
        return sh
    sh.kind, sh.evidence, sh.confidence = _sniff_dat(head)
    return sh


def _sniff_dat(text: str) -> tuple[str, str, float]:
    """在一段文本里认 ICES / ASAP3 的痕迹。

    两者都是纯文本 .dat，但写法差得远：ICES 用「# cn」「# cw」这种带井号的
    块名，ASAP3 用「#nages」「styr」「endyr」这种关键词。认不出来就退出
    unknown——两个模型吃不同格式，猜错会得到一份解析到一半的错误报告。
    """
    ices = sum(text.count(k) for k in ("# cn", "# cw", "# mo", "# nm", "# lf",
                                      "# sw", "# pf", "# pm", "# survey"))
    # ASAP3 的 .dat 是「# 说明 + 值」的问答式写法，没有 styr/endyr 这些变量名
    # （那是 WHAM 转出来的格式）。最早的版本只认前者，于是官方 Simple.dat
    # 被判成「认不出来」——用户手里最标准的 ASAP 输入反而走不进 asap。
    asap = sum(text.count(k) for k in (
        "#nages", "styr", "endyr", "nages", "#_styr", "#_endyr", "steepness",
        "# asap version", "# number of ages", "# natural mortality",
        "# number of fleets", "# first year", "# number of survey indices",
    ))
    if ices and ices >= asap * 2:
        return ICES_DAT, f"出现 {ices} 处 ICES 块名（# cn / # cw / # lf …）", 0.85
    if asap and asap >= ices * 2:
        return ASAP_DAT, f"出现 {asap} 处 ASAP3 关键词（#nages / styr / endyr…）", 0.8
    return UNKNOWN, "既是 ICES 写法不像，也不像 ASAP3——不敢认，猜错会解析出一份错报告", 0.0


def _native_owner(p: Path) -> str:
    """目录里那份「说明这是哪个模型的输入」的关键文件（没有则空串）。

    判据是文件名而不是内容：ADMB 的 .dat 里没有可辨认的自描述，而
    gmacs.dat / asap3.dat / config.csl2 这些名字是模型生态里固定的约定。
    """
    names = {}
    try:
        for f in p.rglob("*"):
            if f.is_file():
                names.setdefault(f.name.lower(), f.name)
    except OSError:
        return ""
    for key in ("gmacs.dat", "gmacs.pin", "asap3.dat", "amak.dat", "amak1.dat",
                "config.csl2"):
        if key in names:
            return names[key]
    if any(n.endswith(".ctl") for n in names):
        return next(n for n in names if n.endswith(".ctl"))
    return ""


def detect_dir(path: str | Path) -> Shape:
    p = Path(str(path))
    sh = Shape(path=str(p), is_dir=True)
    if not p.exists() or not p.is_dir():
        sh.evidence = "目录不存在"
        return sh
    # SS3 的判据只有一个硬旗标：Report.sso。有它就不用猜。
    for cand in list(p.rglob("Report.sso"))[:3]:
        sh.kind = SS3_OUTPUT
        sh.evidence = f"目录里有 {cand.relative_to(p)}"
        sh.confidence = 0.95
        return sh
    # 模型自己的输入目录（ADMB 的 .dat/.ctl、CASAL2 的 .csl2）先判：
    # gmacs.dat 这类文件名是硬证据，比「内容里有没有某些关键词」可靠——
    # GMACS 的 .dat 里也有 ICES 那种「# lf」块名，按内容投票会把它认成 ICES 文件集，
    # 然后派给 SAM，跑出一份「用错模型」的报告而没有任何报错。
    native = _native_owner(p)
    if native:
        sh.kind, sh.confidence = NATIVE_DIR, 0.9
        sh.evidence = f"目录里有 {native}——这是模型自己的输入，不是原始数据表"
        return sh
    dats = [f for f in p.rglob("*.dat") if f.is_file()][:40]
    if dats:
        # 多份 .dat 时按总体票数认，不按第一个文件——目录里常混着别的 .dat。
        votes: dict[str, int] = {}
        for f in dats:
            try:
                head = f.read_text(encoding="utf-8-sig", errors="replace")[:8000].lower()
            except OSError:
                continue
            k, _, _ = _sniff_dat(head)
            if k != UNKNOWN:
                votes[k] = votes.get(k, 0) + 1
        if votes:
            kind = max(votes, key=lambda k: votes[k])
            sh.kind, sh.confidence = kind, 0.8
            sh.evidence = f"{len(dats)} 份 .dat 里 {votes[kind]} 份像 {SHAPE_ZH[kind]}"
            return sh
    jsons = [f for f in p.rglob("*.json") if f.is_file()][:40]
    for f in jsons:
        j = _detect_json(f)
        if j.kind == ECOPATH:
            sh.kind, sh.evidence, sh.confidence = ECOPATH, f"{f.name}：" + j.evidence, 0.75
            return sh
    names = [f.name for f in list(p.iterdir())[:10]]
    sh.evidence = ("目录里没有 Report.sso，也没有像 ICES/ASAP3 的 .dat 或 Ecopath 的 JSON。"
                   f"看到的是：{'、'.join(names) or '空目录'}")
    return sh


def detect(path: str | Path) -> Shape:
    p = Path(str(path))
    if p.is_dir():
        return detect_dir(p)
    return detect_file(p)


# --------------------------------------------------------------------------- #
# 认形态之后：谁能吃，差什么
# --------------------------------------------------------------------------- #
def _required(ex: dict[str, Any]) -> list[dict[str, Any]]:
    from agent import tools
    return list(tools.required_params(ex))


def _dir_has(path: str | Path | None, markers: list[str]) -> bool:
    """目录里有没有这些关键文件（只下探两层，够用且不会扫全盘）。"""
    if not path:
        return True                        # 没有路径可比对，就不拦
    p = Path(str(path))
    if not p.is_dir():
        return True
    names: set[str] = set()
    for depth, pat in ((0, "*"), (1, "*/*"), (2, "*/*/*")):
        try:
            names |= {f.name.lower() for f in p.glob(pat) if f.is_file()}
        except OSError:
            continue
    import fnmatch
    for m in markers:
        m = m.lower()
        if any(fnmatch.fnmatch(n, m) for n in names):
            return True
    return False


def fits(shape: str, provided: dict[str, Any] | None = None,
         path: str | Path | None = None) -> list[Fit]:
    """这份形态能交给谁，各自还差什么参数。

    provided 里已经有的参数不算「差」。这一步必须做：用户可能已经在参数区
    填了 Linf，此时还说「缺 Linf」会让他以为没生效。

    path 用于「原生输入目录」：同一种形态下 asap / gmacs / amak / casal 都吃
    目录，但只有关键文件对得上的那个才是这份数据的模型。不比对的话，
    一个 gmacs 目录会同时给出四个候选，用户得自己挑——而他不知道自己挑错在哪。
    """
    from agent import tools
    provided = provided or {}
    execs = tools.load_exec()
    out: list[Fit] = []
    for row in FIT_TABLE.get(shape, []):
        mid = row["model_id"]
        ex = execs.get(mid) or {}
        f = Fit(model_id=mid, gives=row.get("gives", ""), asks=row.get("asks", ""),
                native=bool(row.get("native")), default=bool(row.get("default")))
        markers = row.get("markers") or []
        if markers and not _dir_has(path, markers):
            # 目录里没有它的关键文件：这个候选不是给这份数据的。保留在列表里
            # （说明「我们见过这个模型」），但标成跑不了，并写明缺什么。
            f.matched = False
            f.runnable = False
            f.why_not = f"这个目录里没有 {' / '.join(markers)}——它不是这个模型的输入"
            out.append(f)
            continue
        if not ex:
            f.why_not = "台账里没有这个模型"
        elif not ex.get("kind") or ex.get("kind") == "none":
            f.why_not = "没有可执行入口"
        elif (ex.get("pool") or "auto") != "auto":
            f.why_not = "被标记为不参与自动调度"
        elif not tools.has_user_entry(ex):
            # 台账里有它、也能跑示例，但没有吃用户数据的入口。这种候选摆出来
            # 会让上层以为「选中它就能跑」，实际走到 tools.run 才失败。
            # 这一条是补的：sdmtmb 刚加进 FIT_TABLE 时没登记 data_entry，
            # route() 照样把它当可跑的选中了。
            f.why_not = "还没有吃用户数据的入口（只跑包内示例）"
        else:
            f.runnable = True
        need = []
        for p in _required(ex):
            key = str(p.get("arg") or "").lstrip("-").replace("-", "_")
            if key and provided.get(key) not in (None, ""):
                continue
            need.append(p)
        f.missing = need
        # 目录形态的模型（sam/wham）把渔获、年龄组成、指数全装在一个 .dat 里，
        # 再说「另需指数」是重复要求；只有「一张表 + 一个附件」的形态才需要点名。
        if shape not in DIR_SHAPES:
            de = ex.get("data_entry") or {}
            for item in (de.get("data_input") or []):
                if item == "abundance_index" and shape != CATCH_SERIES:
                    f.also.append("一套调查指数表（year,index）——作为第二个附件给它")
        out.append(f)
    return out


def ready(fits_: list[Fit]) -> list[Fit]:
    """不用补任何参数就能跑的。空表示「得先问用户要几个数」。"""
    return [f for f in fits_ if f.runnable and not f.missing]


def route(shape: Shape, provided: dict[str, Any] | None = None,
          path: str | Path | None = None
          ) -> tuple[str | None, list[Fit]]:
    """形态 → 首选模型。返回 (model_id | None, 全部候选)。

    只在**唯一一个候选能立刻跑**时才自动定下来。两个都能跑时交给上层问一句：
    r4ss 与 ss3diags 读同一份 Report.sso 但回答的问题不同（状态量 vs 诊断），
    替用户选等于替他换问题。

    唯一的例外是「原生格式」：ASAP 的 .dat 有 asap 与 wham 两个入口都能跑，
    但这份数据是 ASAP 的输入格式，原样跑 ASAP 才是「你的模型说了什么」；
    wham 重估是换模型，得用户点头。这类按 native 优先，不再问。
    """
    cand = fits(shape.kind, provided, path or shape.path)
    ok = ready(cand)
    if len(ok) == 1:
        return ok[0].model_id, cand
    natives = [f for f in ok if f.native]
    if len(natives) == 1:
        return natives[0].model_id, cand
    # 有「默认先试」的候选时用它：同形态多张牌能跑，不代表用户该被问一次。
    # 只认唯一一个 default，两个都标 default 说明设计有问题，仍交回上层问。
    defaults = [f for f in ok if f.default]
    if len(defaults) == 1:
        return defaults[0].model_id, cand
    return None, cand
