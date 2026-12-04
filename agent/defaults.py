# -*- coding: utf-8 -*-
"""模型缺必填参数时，替用户推一个值——推得出来才推，推完必须把依据摊开。

为什么要有这一层：
  lbspr 要 Linf、M/K、L50、L95 四个生物学参数，xsa 要 M，mlz 要 Linf/K/t0/Lc。
  这些参数是**输入**，模型不估它们。此前的做法是停下来问用户一句「请填 Linf」——
  于是「自动选型」在最后一步卡死：系统能判断该用哪个模型，却跑不起来，
  因为判断模型该用谁的那份数据里，本来就推不出生长参数。

  但推不出来不等于一个都推不出来。有些参数与用户手里的数据有确定的经验关系，
  有文献、有公式、有区间。这类应该推；推完把依据、区间、这点把握有多大一起摆出来。

纪律（这一层最容易变成「编一个数让流程跑通」）：
  - **只推有文献关系的**，每条推断必须写明依据与出处，写不出出处的一律不推。
  - **推不出来就说推不出来**，不留「参考值」当台阶。lbb 的 K 需要 M 与 L∞ 两个
    条件，缺一个就是缺一个；拿 1.2 这种「常见值」顶上，等于替用户假设了一个种群，
    而报告上看不出来——这正是台账里那些 required 参数当初不加默认值的理由。
  - **抽样偏差要认**：Lmax 用最大值会被单个异常个体带偏，所以取 P99 而不是 max，
    并把区间放宽到 ±15%。
  - **推断值必须可替换**：用户随后说一句「Linf 设成 45」，就以他为准，
    推断记录仍留在 trace 里，报表上标注哪几个是推的。

一个反例，用来划边界：
  `resilience` 不是「推断」，是「缺省」。CMSY 官方做法是不确定时取 Medium 并做
  敏感性对比（Froese et al. 2017），所以我们取 Medium，但把它明确标成「这不是从
  你的数据看出来的」，并把三档扫描的命令给出来——因为这个档位动一下，B/Bmsy 可能
  就从 1.2 掉到 0.8，跨过 1 就是结论翻转。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# 文献关系。常数集中在这里，改公式时改一处；每条都注明出处，便于复核。
# --------------------------------------------------------------------------- #
# Froese & Binohlan (2000) J. Fish Biol. 56: 758-774，式(1)：
#   log10(L∞) = 0.044 + 0.9841 · log10(Lmax)
# 这是「从最大观测体长推渐近体长」的经典关系，跨鱼类的回归。
_A_LINF = 0.044
_B_LINF = 0.9841

# 同文，式(4)：log10(Lm) = 0.8979 · log10(L∞) − 0.0782
# Lm 是 50% 性成熟体长。lbspr 的 L50 要的是成熟体长（不是选择性），正好对应。
_A_LM = 0.8979
_B_LM = 0.0782

# Then, Hoenig & Hall (2015) 的 M/K 跨类群中位数约 1.5（n≈200 种）。
# 这条只给中位数、不给个体值，所以置信度只能是 low——它是「所有鱼的平均」，
# 不是「这条鱼的值」。
MK_MEDIAN = 1.5
MK_RANGE = (1.0, 2.0)

# Then et al. (2015) 由最大年龄估 M：M = 4.899 · tmax^-0.916
# 与 Hoenig (1983) 的 ln M = 1.46 − 1.01·ln tmax 给的两条独立估计构成区间。
_M_A, _M_B = 4.899, -0.916
_H_A, _H_B = 1.46, -1.01

# Pauly (1979) 由生长参数与水温估 t0；这里只用 L∞ 与 K 的部分：
#   log10(−t0) = −0.3922 − 0.2752·log10(L∞) − 1.038·log10(K)
# 温度项已并入常数，故估出的 t0 偏保守（偏负）。用作初值够，用于正式报告要复核。
_T0_A, _T0_B, _T0_C = -0.3922, -0.2752, -1.038

# 成熟曲线陡度的常见量级：L95/L50 多在 1.1~1.3。取 1.1（最陡的一端），
# 因为它对 SPR 的影响方向是「更保守地估计成熟」。
L95_OVER_L50 = 1.1


@dataclass
class Guess:
    """一个推断出来的参数值。字段本身就是「凭什么这么推」的完整交代。"""

    key: str
    value: Any
    low: float | None = None
    high: float | None = None
    basis: str = ""          # 用了什么数据、什么数
    source: str = ""         # 文献
    confidence: str = "low"  # low / medium / high
    unit: str = ""
    matters: str = ""        # 这个值动一下会影响什么——决定要不要建议做敏感性

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key, "value": self.value, "low": self.low, "high": self.high,
            "basis": self.basis, "source": self.source,
            "confidence": self.confidence, "unit": self.unit, "matters": self.matters,
        }


@dataclass
class Fill:
    """补齐结果：补了什么、凭什么、还有什么补不了。"""

    params: dict[str, Any] = field(default_factory=dict)
    guessed: list[Guess] = field(default_factory=list)
    unfilled: list[dict[str, Any]] = field(default_factory=list)   # 原样是 param_ui 的条目
    notes: list[str] = field(default_factory=list)

    @property
    def any(self) -> bool:
        return bool(self.guessed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "guessed": [g.to_dict() for g in self.guessed],
            "unfilled": [{"arg": u.get("arg"), "zh": u.get("zh")} for u in self.unfilled],
            "notes": self.notes,
        }


@dataclass
class Stats:
    """用户数据里能被用来推断的几个统计量。缺的就是缺，用 None 表示。"""

    lmax: float | None = None      # 体长上分位（P99），抗单个异常个体
    lmin: float | None = None      # 体长下分位（P5），用来卡 Lc 的上界
    tmax: float | None = None      # 最大年龄
    n_len: int = 0
    n_age: int = 0
    # 体长单位推断：(单位, 依据一句话, 把握)。读不到就 None。
    unit_hint: tuple[str, str, str] | None = None


def _quantile(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return s[0]
    pos = (len(s) - 1) * q
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _num(v: Any) -> float | None:
    try:
        f = float(str(v).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def collect(paths: list[str | None]) -> Stats:
    """把用户给的几张表扫一遍，取出体长与年龄的分布。

    只读、不改、不落盘。读不动就当没有——推断是锦上添花，绝不能因为它
    把一次本来能跑的执行弄挂。
    """
    st = Stats()
    lens: list[float] = []
    ages: list[float] = []
    seen: set[str] = set()
    for p in paths:
        if not p or p in seen:
            continue
        seen.add(p)
        f = Path(p)
        if not f.is_file():
            continue
        try:
            from core.data_probe import _read_rows
            from agent import shaper
            headers, rows = _read_rows(f)
        except Exception:
            continue
        if not headers:
            continue
        li = ai = None
        # 别名集合要跟着归一化：shaper._norm 会把下划线去掉（length_mm → lengthmm），
        # 而别名常量存的是带下划线的原形。直接 `norm(h) in LENGTH_ALIASES` 永远
        # 匹配不上 length_mm 这种列——而它恰恰是最常见的一列。
        len_alias = {shaper._norm(a) for a in shaper.LENGTH_ALIASES}
        age_alias = {shaper._norm(a) for a in shaper.AGE_ALIASES}
        for i, h in enumerate(headers):
            n = shaper._norm(h)
            if li is None and n in len_alias:
                li = i
            if ai is None and n in age_alias:
                ai = i
        if li is not None:
            col = [v for v in (_num(r[li]) for r in rows if len(r) > li) if v and v > 0]
            lens.extend(col)
            # 单位：先看用户自己在表头里写的，再退回数值量级。
            if st.unit_hint is None:
                raw = str(headers[li] or "").lower()
                if "mm" in raw or "毫米" in raw:
                    st.unit_hint = ("mm", f"表头写的是「{headers[li]}」", "high")
                elif "cm" in raw or "厘米" in raw:
                    st.unit_hint = ("cm", f"表头写的是「{headers[li]}」", "high")
        if ai is not None:
            col = [v for v in (_num(r[ai]) for r in rows if len(r) > ai) if v and v >= 0]
            ages.extend(col)
    if lens:
        st.lmax = _quantile(lens, 0.99)
        st.lmin = _quantile(lens, 0.05)
        st.n_len = len(lens)
        # 表头没写单位时，只剩数值量级这一条线索。鱼类上分位超过 150 基本是 mm；
        # 120 以上留个缝，避免把 130 mm 的幼鱼表误判成 cm。
        if st.unit_hint is None and st.lmax >= 150:
            st.unit_hint = ("mm", f"体长上分位 {st.lmax:g}——鱼类这个数几乎一定是 mm", "low")
    if ages:
        st.tmax = max(ages)
        st.n_age = len(ages)
    return st


# --------------------------------------------------------------------------- #
# 逐个参数的推断器。签名统一：(stats, 已有参数) -> Guess | None
# 返回 None 一律表示「推不出来」——上层会退回「问用户一句」。
# --------------------------------------------------------------------------- #

def _linf(st: Stats, p: dict[str, Any]) -> Guess | None:
    if not st.lmax:
        return None
    v = 10 ** (_A_LINF + _B_LINF * math.log10(st.lmax))
    return Guess(
        key="linf", value=round(v, 2),
        low=round(v * 0.85, 2), high=round(v * 1.15, 2),
        basis=f"你表里体长的上分位（P99）是 {st.lmax:g}，{st.n_len} 条记录",
        source="Froese & Binohlan 2000, J. Fish Biol. 56:758（L∞ 与 Lmax 的跨鱼类回归）",
        confidence="medium", unit="与表的体长单位一致",
        matters="Linf 直接改 SPR 的分母，动 15% 会让 SPR 动 10% 上下",
    )


def _mk(st: Stats, p: dict[str, Any]) -> Guess | None:
    # 这一条不需要用户数据——它是「所有鱼的中位数」。
    # 仍然推，因为 lbspr 缺它就跑不了，而它只影响 F/M 的换算比例。
    return Guess(
        key="mk", value=MK_MEDIAN,
        low=MK_RANGE[0], high=MK_RANGE[1],
        basis="跨鱼类 M/K 比的中位数（约 200 个种群）",
        source="Then, Hoenig & Hall 2015, Mar. Ecol. Prog. Ser. 517:177",
        confidence="low",
        matters="M/K 只影响 F/M 的换算，不影响 SPR 本身，但会改「F 超没超限」的判断",
    )


def _l50(st: Stats, p: dict[str, Any]) -> Guess | None:
    linf = _num(p.get("linf"))
    if not linf or linf <= 0:
        return None
    v = 10 ** (_A_LM * math.log10(linf) - _B_LM)
    return Guess(
        key="l50", value=round(v, 2),
        low=round(v * 0.8, 2), high=round(v * 1.2, 2),
        basis=f"由 Linf={linf:g} 按成熟体长与渐近体长的回归推",
        source="Froese & Binohlan 2000, 式(4)（Lm 与 L∞ 的关系）",
        confidence="low", unit="与表的体长单位一致",
        matters="L50 决定「多少体长算成鱼」，是 SPR 判读的基准线",
    )


def _l95(st: Stats, p: dict[str, Any]) -> Guess | None:
    l50 = _num(p.get("l50"))
    if not l50 or l50 <= 0:
        return None
    v = l50 * L95_OVER_L50
    return Guess(
        key="l95", value=round(v, 2),
        low=round(l50 * 1.05, 2), high=round(l50 * 1.3, 2),
        basis=f"按 L95/L50≈{L95_OVER_L50} 的成熟曲线常见陡度，由 L50={l50:g} 推",
        source="成熟曲线惯用区间（L95/L50 常见 1.1~1.3），非特定文献常数",
        confidence="low", unit="与表的体长单位一致",
        matters="只在 L50 与 L95 之间那一段影响选择性，量级小于 L50 本身",
    )


def _m(st: Stats, p: dict[str, Any]) -> Guess | None:
    if not st.tmax or st.tmax <= 0:
        return None
    a = _M_A * st.tmax ** _M_B                     # Then et al. 2015
    b = math.exp(_H_A + _H_B * math.log(st.tmax))  # Hoenig 1983，作交叉校验
    lo, hi = min(a, b), max(a, b)
    # 取两条独立估计的几何均值，而不是直接采信其中一条：两式在 tmax 较短时
    # 能差 30% 以上（tmax=7 时 0.82 vs 0.60），挑一个当答案等于把式子的偏差
    # 伪装成精度。几何均值落在两者中间，区间照实给两端。
    mid = math.sqrt(a * b)
    return Guess(
        key="m", value=round(mid, 3),
        low=round(lo, 3), high=round(hi, 3),
        basis=f"你年龄表里最大的年龄是 {st.tmax:g}（{st.n_age} 条记录）；"
              f"两条独立公式分别给 {a:.2f} 与 {b:.2f}，取其几何均值",
        source="Then et al. 2015（M=4.899·tmax^-0.916）；Hoenig 1983（ln M=1.46−1.01·ln tmax）",
        # 原来是 high，改 medium：两式本身很稳，但「样本最大年龄 = 寿命」这个
        # 前提在渔业样本里经常不成立，误差来自前提而不是公式。
        confidence="medium",
        matters="M 决定 VPA 回溯与 F 的绝对水平，是 xsa/vpa 里最敏感的一个输入。"
                "注意：样本最大年龄常小于寿命（网具挑大鱼），用它推 M 会偏高——"
                "FishBase 有原值或你手上有实测 M 时，以后者为准",
    )


def _t0(st: Stats, p: dict[str, Any]) -> Guess | None:
    linf, k = _num(p.get("linf")), _num(p.get("k"))
    if not linf or not k or linf <= 0 or k <= 0:
        return None
    v = -(10 ** (_T0_A + _T0_B * math.log10(linf) + _T0_C * math.log10(k)))
    return Guess(
        key="t0", value=round(v, 3),
        low=round(v * 1.5, 3), high=round(v * 0.5, 3),
        basis=f"由 Linf={linf:g}、K={k:g} 按 Pauly 的生长参数关系推（温度项已并入常数）",
        source="Pauly 1979, J. Cons. Int. Explor. Mer 39:175",
        confidence="low",
        matters="t0 只平移生长曲线的时间轴，对 MLZ 的 Z 估计影响小于 Linf 与 K",
    )


def _lc(st: Stats, p: dict[str, Any]) -> Guess | None:
    if not st.lmin:
        return None
    return Guess(
        key="lc", value=round(st.lmin, 2),
        low=round(st.lmin * 0.6, 2), high=round(st.lmin, 2),
        basis=f"你表里体长的下分位（P5）是 {st.lmin:g}——这是 Lc 的**上界**，"
              "网具真正开始留鱼的位置只会比它更小",
        source="由数据推断（无外部常数）：最小可捕体长不会大于观测到的最小个体",
        confidence="medium", unit="与表的体长单位一致",
        matters="Lc 定住选择性曲线的左端，MLZ 对它的敏感度通常低于 Linf",
    )


def _resilience(st: Stats, p: dict[str, Any]) -> Guess | None:
    # 不是推断，是缺省。依据是官方建议，不是用户数据。
    return Guess(
        key="resilience", value="Medium",
        basis="CMSY 官方对「不确定恢复力」的处理就是取 Medium，再与 High/Low 对比",
        source="Froese et al. 2017, Fish. Res. 186:506（CMSY 方法原文）",
        confidence="low",
        matters="档位一动 B/Bmsy 可能从 1.2 掉到 0.8，跨过 1 就是结论翻转——这条必须做敏感性",
    )


def _unit(st: Stats, p: dict[str, Any]) -> Guess | None:
    """体长单位。它不是必填参数（脚本默认 cm），但默认值错了，上面推的全都错。

    为什么这个必须推：lbspr / mlz 的脚本默认 `--unit=cm`。用户的表常常是 mm
    （列名就叫 length_mm），不传 unit 就等于把 300 mm 的鱼当 300 cm 的鱼，
    Linf 一起按 cm 读，网格建到 3 米开外——模型要么崩在校验上，要么给出
    一个「跑得通、数是假的」结果。

    判据按可信度排序，只用第一条能定的：
      1. 列名/表头写了单位（length_mm / 体长(cm)）——最硬，用户自己写的；
      2. 数值量级——鱼类体长的绝大多数落在 5~200 cm，上分位超过 150 基本就是 mm。
         这条会错在巨型鱼类（>1.5 m）上，所以只在列名没写时才用，且标成低把握。
    两条都不成立就不推，交给脚本默认值——宁可不补，也不要补一个说不清依据的。
    """
    if not st.unit_hint:
        return None
    by_name, why, conf = st.unit_hint
    return Guess(
        key="unit", value=by_name,
        basis=why,
        source="列名/表头（用户自己标注）" if conf != "low" else "数值量级推断",
        confidence=conf,
        matters="单位错 10 倍，Linf、L50、Lc 全跟着错，而模型多半不会报错",
    )


# 谁能推、按什么顺序推。顺序有意义：l50 要 linf，l95 要 l50，t0 要 linf 与 k。
_RULES: dict[str, Any] = {
    "linf": _linf,
    "mk": _mk,
    "k": None,          # 见 _k_deferred：需要 M 与 M/K，缺数据时推不出
    "l50": _l50,
    "l95": _l95,
    "lc": _lc,
    "m": _m,
    "t0": _t0,
    "resilience": _resilience,
}
_ORDER = ["linf", "m", "k", "mk", "l50", "l95", "lc", "t0", "lw_a", "lw_b", "resilience"]

# 这些参数**永远不猜**。写在这里是为了让「为什么没推」有据可查，
# 而不是被当成漏实现。
_NEVER = {
    "species": "物种名是你的研究对象，不是能推的量。推错等于评估了另一个种。",
}

# 入口实现里必需、但台账没声明成 required 的参数。
# cmsy 走 assess.py 的 CLI 分支，没有 data_entry.param_ui，于是「缺 r 先验」
# 只在插件入口校验时才暴露——跑了才说，虽然快，但仍是「先失败再解释」。
# 这类补齐不是替用户决定，是把一个本来要卡住的必要输入按官方惯例填上。
_IMPLICIT: dict[str, list[str]] = {
    "cmsy": ["resilience"],
}

# 脚本里有「静默默认值」的模型。这些参数不填也能跑——但跑的是别人的鱼：
# SPoRC 缺省 Linf=60 / K=0.25 / M=0.2，Rceattle 同类。默认值不报错、不进
# 报告的显眼处，用户看到的是一个「收敛了」的结果，实际结论由这几个数决定。
# 所以只要用户给了物种名，就主动去 FishBase 补，把 source 从 default 变 user。
# 没给物种名就不动——推不出来还硬填，等于替用户假设了一个种群。
_SILENT_DEFAULT: dict[str, list[str]] = {
    "sporc": ["linf", "k", "m"],
    "rceattle": ["linf", "k", "m"],
    # ss3 的生物学参数写在模板 control.ss 里，不给也能跑——跑的是模板那条鱼
    # （L∞≈72 cm、K≈0.15、M=0.1）。这正是「静默默认」里最危险的一类：
    # 不报错、不警告，报告里却写着另一个物种的生长曲线。给了物种名就换掉。
    "ss3": ["linf", "k", "m", "l50", "lw_a", "lw_b"],
}


# --------------------------------------------------------------------------- #
# FishBase 兜底。顺序是「用户表里的数据 > FishBase > 不填」，不能反。
#
# 为什么不反过来：FishBase 的 Loo/K 是别的海区、别的年份的鱼，用户表里的
# Lmax 至少是他自己那批样本。表里能推的必须先用表。
#
# 为什么不换算单位就完蛋：FishBase 一律 cm，而用户的表常常是 mm。
# 直接把 148 cm 填进「按 mm 读」的入口，等于 Linf=148 mm——比不填更糟，
# 因为模型不会报错，只会给一个荒唐的 SPR。
# --------------------------------------------------------------------------- #
def _to_table_unit(v_cm: float | None, unit: Any) -> float | None:
    if v_cm is None:
        return None
    u = str(unit or "").strip().lower()
    if u in ("mm", "millimeter", "millimetre"):
        return round(v_cm * 10, 2)
    if u in ("m", "meter", "metre"):
        return round(v_cm / 100.0, 2)
    return round(v_cm, 2)


def _prior_bits(lk: Any) -> str:
    """先验的「有多分散」：几条记录、区间多宽。

    不是误差棒。同一物种在 FishBase 里 L∞ 能差一倍（阿拉斯加鳕 51–127 cm），
    这是不同海区不同年代的鱼，不是一个数的置信区间。写进 basis 是为了让读者
    知道这个数有多不唯一，而不是为了显得精确。
    """
    n = getattr(lk, "n_records", 0) or 0
    if not n:
        return ""
    bits = f"，FishBase 该物种共 {n} 条生长参数记录"
    rng = getattr(lk, "linf_range", None)
    if rng:
        bits += f"，L∞ 跨文献 {rng[0]:g}–{rng[1]:g} cm"
    return bits


def _fishbase(key: str, working: dict[str, Any], lk: Any) -> Guess | None:
    """用 FishBase 的值补一个参数。只在表里推不出来时被调用。"""
    if lk is None:
        return None
    unit = working.get("unit")
    u_mm = str(unit or "").strip().lower().startswith("mm")
    prior = _prior_bits(lk)

    if key == "linf" and lk.linf_cm:
        v = _to_table_unit(lk.linf_cm, unit)
        return Guess(
            key="linf", value=v, low=round(v * 0.8, 2), high=round(v * 1.2, 2),
            basis=(f"你的表里推不出体长（没有体长列或全是空值），按物种「{lk.species}」"
                   f"取 FishBase 的 L∞={lk.linf_cm:g} cm" + ("，已换成 mm" if u_mm else "")
                   + f"{prior}。这是**先验**，不是本数据源的实测"),
            source=f"{lk.source}（popgrowth.Loo）",
            confidence="medium",
            unit=("cm（你的表里没有体长列，按 FishBase 的原单位）" if not unit
                  else "与表的体长单位一致"),
            matters="Linf 直接改 SPR 的分母；这条来自别的海区，建议 ±20% 扫一遍",
        )

    if key == "k" and lk.k:
        return Guess(
            key="k", value=round(lk.k, 3), low=round(lk.k * 0.7, 3), high=round(lk.k * 1.3, 3),
            basis=f"按物种「{lk.species}」取 FishBase 的 K={lk.k:g} /年{prior}。先验值",
            source=f"{lk.source}（popgrowth.K）",
            confidence="medium",
            matters="K 与 Linf 一起定生长曲线，MLZ 的年化死亡率对 K 敏感",
        )

    if key == "m" and lk.m:
        # 原值比推出来的硬：FishBase 有 M 就用，没有才用它推的（m_basis 写明是推的）。
        raw = bool(lk.m_basis.startswith("FishBase popgrowth"))
        return Guess(
            key="m", value=round(lk.m, 3),
            low=round(lk.m * 0.7, 3), high=round(lk.m * 1.3, 3),
            basis=f"按物种「{lk.species}」：{lk.m_basis or '取 FishBase 的 M'}{prior}。先验值",
            source=(f"{lk.source}（popgrowth.M）" if raw
                    else f"{lk.source}；M 本身是推的，不是 FishBase 原值"),
            confidence="medium" if raw else "low",
            matters="M 决定 F 的绝对水平与 VPA 回溯，是这类模型最敏感的一个输入",
        )

    if key == "l50" and lk.lm_cm:
        v = _to_table_unit(lk.lm_cm, unit)
        return Guess(
            key="l50", value=v, low=round(v * 0.85, 2), high=round(v * 1.15, 2),
            basis=(f"按物种「{lk.species}」取 FishBase 的 Lm={lk.lm_cm:g} cm（50% 成熟体长）"
                   + ("，已换成 mm" if u_mm else "")),
            source=f"{lk.source}（popgrowth.Lm）",
            confidence="medium", unit="与表的体长单位一致",
            matters="L50 决定「多少体长算成鱼」，是 SPR 判读的基准线",
        )

    if key in ("lw_a", "lw_b") and getattr(lk, "lw_a", None) and getattr(lk, "lw_b", None):
        # W = a·L^b。a 不是 FishBase 的原生字段，是由同一记录里的 W∞ 与 b 反解的：
        # a = W∞ / L∞^b。反解值只在这一条记录内部自洽，换条记录就变，所以
        # confidence 给 medium 而不是 high。
        if key == "lw_a":
            return Guess(
                key="lw_a", value=lk.lw_a, low=round(lk.lw_a * 0.7, 8), high=round(lk.lw_a * 1.3, 8),
                basis=(f"按物种「{lk.species}」由同一记录的 W∞={lk.lw_a * lk.linf_cm ** lk.lw_b:.0f} g"
                       f" 与 b={lk.lw_b:g} 反解 a=W∞/L∞^b"),
                source=f"{lk.source}（popgrowth.Winfinity, b）",
                confidence="medium", unit="与 L 的单位配套（L 用 cm 时 W 为 g）",
                matters="a 决定绝对生物量；它错不影响 B/Bmsy，但会把 MSY 的绝对值带偏",
            )
        return Guess(
            key="lw_b", value=lk.lw_b, low=round(lk.lw_b * 0.97, 4), high=round(lk.lw_b * 1.03, 4),
            basis=f"按物种「{lk.species}」取 FishBase 的体长-体重指数 b={lk.lw_b:g}",
            source=f"{lk.source}（popgrowth.b）",
            confidence="high", unit="—",
            matters="b 接近 3 表示等速生长；偏离 3 会改变大个体的权重",
        )
    return None


def fill(model_id: str, ex: dict[str, Any], params: dict[str, Any] | None,
         paths: list[str | None] | None = None, *,
         species: str | None = None, allow_network: bool = True) -> Fill:
    """把缺的必填参数尽量补上。不覆盖用户给的值，一个都不覆盖。

    paths 是这一轮用户给的所有表（主表、指数、组成表…）。推断只看这些，
    不去猜别的目录，也不从缓存里捡上一次的参数——那会把两个资源的数混在一起。

    species 是可选的物种学名。给了才去 FishBase 兜底，而且**只在表里推不出来
    的那几个参数上兜底**（见 _fishbase 上面的说明）。不给就不联网，
    行为与接这一层之前完全一样。
    """
    from agent import tools

    p = dict(params or {})
    out = Fill(params=p)
    need = tools.missing_params(ex, p)
    # unit 不是必填（脚本有默认值），所以它永远不在 `need` 里。但默认值是 cm，
    # 而用户的表常常是 mm——只补必填项会漏掉这个「有默认值、但默认值错的」参数。
    ui = tools.param_ui(ex)
    has_unit = any(tools._arg_key(x.get("arg")) == "unit" for x in ui)   # noqa: SLF001
    implicit = [k for k in _IMPLICIT.get(model_id, []) if p.get(k) in (None, "")]
    # 静默默认那几个只在「用户给了物种名」时才算「要补」：没有物种名就没有
    # 可查的来源，硬补只能编，而编出来的数正是这条链路要避免的东西。
    silent = [k for k in _SILENT_DEFAULT.get(model_id, [])
              if p.get(k) in (None, "") and species]
    if not need and not has_unit and not implicit and not silent:
        return out

    st = collect([x for x in (paths or []) if x])
    need = need or []
    keys = [tools._arg_key(x.get("arg")) for x in need]      # noqa: SLF001
    keys += [k for k in implicit if k not in keys]
    keys += [k for k in silent if k not in keys]
    by_key = {tools._arg_key(x.get("arg")): x for x in need}  # noqa: SLF001

    working = dict(p)
    # FishBase 只在「这一轮确实要补体长/生长/死亡参数」时才查。查缓存是毫秒级，
    # 但没缓存时要联网几分钟，所以不能不加条件地查。
    lk = None
    if species and any(k in keys for k in ("linf", "k", "m", "l50")):
        from agent import lifehistory as _lh
        lk = _lh.get(species, allow_network=allow_network)
    if species and lk is None and silent:
        # 给不出值就要说清「为什么给不出」。否则用户以为 FishBase 生效了，
        # 实际模型还在用 Linf=60 那种默认值——这比不接这一层更危险。
        out.notes.append(
            f"物种名「{species}」没有查到可用的生活史参数（本地无缓存且联网失败）。"
            f"{model_id} 的 {'、'.join(silent)} 仍在用脚本默认值，"
            "结论由这些默认值决定——请直接给出参数，或在能联网时再跑一次。")
    if has_unit and working.get("unit") in (None, ""):
        g = _unit(st, working)
        if g is not None:
            working["unit"] = g.value
            out.guessed.append(g)
    for key in _ORDER:
        if key not in keys:
            continue
        # 没有本地规则的键（lw_a / lw_b）不跳过：它们只能从 FishBase 拿，
        # 跳过等于「这一层声明了要补、实际永远补不上」。
        fn = _RULES.get(key)
        g = fn(st, working) if fn is not None else None
        # M 的顺序要反过来一次：年龄表里的「最大年龄」是**样本**最大年龄，
        # 被网具挑过大鱼，系统性低于寿命，用它推 M 会偏高（实测鳕鱼样本
        # tmax=12 → M=0.42；FishBase 的生长研究给 Loo=148、K=0.12 → M≈0.18）。
        # 所以 FishBase 有**原值** M 时优先用它；只有推算值时不抢。
        if key == "m" and lk is not None:
            raw_m = _fishbase("m", working, lk)
            if raw_m is not None and "popgrowth.M" in raw_m.source:
                g = raw_m
        # L50 同理：FishBase 的 Lm 是**实测**的成熟体长，而表推出来的那个
        # 是 L∞ 的回归产物（Then 2015 式 4）。实测胜过回归，即使实测来自别的海区。
        if key == "l50" and lk is not None and getattr(lk, "lm_cm", None):
            g = _fishbase("l50", working, lk) or g
        if g is None and lk is not None:
            # 表里推不出来才轮到 FishBase。顺序在代码里也是这个顺序。
            g = _fishbase(key, working, lk)
        if g is None:
            continue
        # 用户已经给过就不动。这里再判一次是因为 l50/l95 这类会读 working 里
        # 刚补进去的上游值，条件写在一处容易漏。
        if working.get(key) not in (None, ""):
            continue
        working[key] = g.value
        out.guessed.append(g)

    # K 单独处理：它需要 M（或 M/K 与 M），而 mlz 只吃 mean_length、没有年龄表，
    # 于是 M 推不出来、K 也就推不出来。**不拿「常见值」顶**——那等于替用户
    # 假设了一个种群，报告上还看不出来。
    if "k" in keys and working.get("k") in (None, ""):
        m, mk = _num(working.get("m")), _num(working.get("mk"))
        if m and mk:
            v = m / mk
            g = Guess(
                key="k", value=round(v, 3), low=round(v * 0.7, 3), high=round(v * 1.3, 3),
                basis=f"由 M={m:g} 与 M/K={mk:g} 折算（K = M ÷ (M/K)）",
                source="定义式；M 与 M/K 各自的出处见同表其它行",
                confidence="low",
                matters="K 与 Linf 一起决定生长曲线，MLZ 的年化死亡率对 K 敏感",
            )
            working["k"] = g.value
            out.guessed.append(g)
        elif lk is not None:
            # 没有年龄表、推不出 M，于是 M/K 折算也走不通——这时才用 FishBase
            # 的 K。它至少是「这个物种」的量级，比 M/K 中位数折算更贴。
            g = _fishbase("k", working, lk)
            if g is not None:
                working["k"] = g.value
                out.guessed.append(g)

    # 推不出来的，原样交回去让上层问用户。附一句为什么推不出——
    # 「我说不出来」和「我不肯说」对用户是两件事。
    for key, item in by_key.items():
        if working.get(key) not in (None, ""):
            continue
        out.unfilled.append(item)
        if key in _NEVER:
            out.notes.append(f"{item.get('zh') or key}：{_NEVER[key]}")
        elif key == "k":
            out.notes.append(
                "K（生长系数）：要它得先有 M，而 M 要么从年龄表的最大年龄推、"
                "要么要有生长参数——这份数据两样都没有。填一个「常见值」等于替"
                "你假设了一个种群，所以不填。")
        else:
            out.notes.append(f"{item.get('zh') or key}：这份数据里没有能推它的信息。")

    out.params = working
    return out


def reply_lines(fill: Fill) -> str:
    """把推断过程写成能直接读的几句话。不写成表格——表格会让人跳过依据。"""
    if not fill.any:
        return ""
    lines = [f"有 {len(fill.guessed)} 个参数是你没给、我从数据里推的：", ""]
    for g in fill.guessed:
        span = (f"，合理区间 {g.low:g}~{g.high:g}" if g.low is not None and g.high is not None else "")
        lines.append(f"· {g.key} = {g.value}{span}"
                     + (f"（{g.unit}）" if g.unit else ""))
        lines.append(f"  依据：{g.basis}")
        lines.append(f"  出处：{g.source}（把握：{ {'low': '低', 'medium': '中', 'high': '高'}[g.confidence] }）")
        if g.matters:
            lines.append(f"  影响：{g.matters}")
    lines.append("")
    lines.append("这些是**推断值**，不是你的参数。改哪个直接说一句"
                 "（例如「Linf 设成 45」），我按你的跑。")
    low = [g for g in fill.guessed if g.confidence == "low"]
    if low:
        lines.append("")
        lines.append("其中 " + "、".join(g.key for g in low)
                     + " 的把握偏低，建议扫一遍看结论会不会翻：")
        for g in low:
            if isinstance(g.value, str):
                lines.append(f"  --sweep {g.key}=High,Medium,Low")
            elif g.low is not None and g.high is not None:
                lines.append(f"  --sweep {g.key}={g.low:g}:{g.high:g}")
    return "\n".join(lines)
