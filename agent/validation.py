# -*- coding: utf-8 -*-
"""把「这份结论能不能经受住检验」变成可计算的量。

为什么单开一层
--------------
上一轮的做法是「诊断通过 → 可以引用」。但诊断只回答「方程组解出来了」，
不回答「解对不对」。rceattle 与 sporc 都出现过同一种失败：收敛了、梯度小、
参数没贴界、指数对数残差 0.16，四项全过，而末期耗竭率在 0.12–0.38 之间摆。
这叫「一切正常的错」——它不会报错，只会让一个由假设决定的数看起来像估计。

所以这里不看真值（真值只有模拟数据才有），只看**数据自己能回答**的两件事：

1. 回顾性一致性（Mohn's rho）
   砍掉末尾 1..k 年重估，把截断模型对**某一年**的估计与完整模型对**同一年**
   的估计相比。数据够、模型对，少两年数据不该让那一年的估计翻倍。
   阈值有文献：|rho| ≤ 0.15 可接受，> 0.30 不可接受
   （Mohn 1999; Hurtado-Ferro et al. 2015 建议 0.15–0.20）。
   注意必须是**同一年**：截断模型的「末期」是 endyr−k，与完整模型的 endyr
   不是同一年，直接相减分不清「估计漂移」与「年份不同」。这是本模块要
   dep_series 的原因。

2. 数值可识别性
   max_gradient、F 贴物理上界、参数贴界、组成触地板。这是「解出来了但没解
   出来」的直接证据。

两条都是**数据说了算**，不偏好「拟合更好」。这正是它与「调到诊断通过」的
区别：后者用结果反选输入，写进论文审稿人一问就崩。

边界
----
· 只做检验，不改参数、不挑模型。挑模型是 hypothesis.py 的事，本模块只给分数。
· 跑不动的截断不中止整轮：记下失败原因。某一档跑不出来本身就是结论的一部分。
· 截断只在**时间末尾**做（retrospective 的标准做法）。随机留出年份会破坏
  年龄结构的时间连续性，那是交叉验证，不是回顾性检验，不要混。
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

# 砍掉末尾几年。3 年是 Mohn's rho 的常用深度：再深会砍掉整段下降期，
# 测到的就不是「结论稳不稳」而是「数据够不够」。要更深时显式传 cuts。
CUTS: tuple[int, ...] = (1, 2, 3)

# |rho| 的两条线。0.15 来自 Hurtado-Ferro et al. (2015) 的建议上限；
# 0.30 是「明显不稳」——到这一步已经不是「打折引用」，而是这个数由末尾
# 两年数据决定，不能当结论。
RHO_OK = 0.15
RHO_BAD = 0.30

# max_gradient 到多少算「没收敛到最优点」。Rceattle/SPoRC 内部用 1e-4 判收敛；
# 这里放到 1e-2 是因为我们要的是「梯度是不是还在明显推动参数」，不是
# 「有没有达到包自己的标准」——后者脚本已经判过了，重复一遍没有信息。
GRAD_BAD = 1e-2

# F=10 意味着一年捕掉 99.995% 的可捕群体。超过它就不是渔业，是数值病态。
F_MAX = 10.0

# 脚本自评不可用时，用它来分「拟合没成功」与「结论定不住」。前者这一组参数
# 就是坏的，后者正是搜索要解决的事，不能在这里判死。
# 这不是在猜语义：这些词只出现在脚本的数值/收敛失败消息里，而「定不住」
# 那类理由写的是「区间/摆动/分辨不出」。
_FIT_FAIL_HINTS = ("没跑完", "Error", "error", "gradient", "NaN", "NA/NaN",
                   "贴界", "没收敛", "不收敛", "singular", "Hessian")


@dataclass
class RetroStep:
    """一次截断的结果。"""

    cut: int                     # 砍掉末尾几年
    end_year: int                # 截断后序列的最后一年
    dep_at_end: float | None     # 截断模型对 end_year 的耗竭率估计
    dep_full_same: float | None  # 完整模型对**同一年**的估计
    rel: float | None            # (dep_at_end − dep_full_same) / dep_full_same
    seconds: float = 0.0
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"cut": self.cut, "end_year": self.end_year,
                "dep_at_end": _r(self.dep_at_end),
                "dep_full_same": _r(self.dep_full_same),
                "rel": _r(self.rel, 4),
                "seconds": round(self.seconds, 1),
                "error": self.error}


@dataclass
class Retro:
    """一条回顾性曲线。rho 为空表示一次都没跑成——那是「检验不了」，不是「通过」。"""

    steps: list[RetroStep] = field(default_factory=list)
    rho: float | None = None
    error: str = ""
    # 回顾性本身要跑一次完整模型。把它留在这里，调用方（搜索层）就不用为
    # 「这组参数到底跑出什么」再跑第二遍——一个组合少一次模型时间，
    # 12 个组合省下的就是十几分钟。不进 to_dict：它是运行时对象，不是结论。
    base: Any = None

    @property
    def n_ok(self) -> int:
        return sum(1 for s in self.steps if s.rel is not None)

    @property
    def level(self) -> str:
        """ok / warn / bad / unknown。"""
        if self.rho is None:
            return "unknown"
        a = abs(self.rho)
        if a <= RHO_OK:
            return "ok"
        return "warn" if a <= RHO_BAD else "bad"

    def to_dict(self) -> dict[str, Any]:
        return {"rho": _r(self.rho, 4), "level": self.level,
                "n_ok": self.n_ok, "steps": [s.to_dict() for s in self.steps],
                "error": self.error}


def _r(v: Any, nd: int = 6) -> float | None:
    """JSON 里给 None 而不是 NaN（NaN 不是合法 JSON，前端会整段解析失败）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f != f else round(f, nd)   # f != f 捕获 NaN


# --------------------------------------------------------------------------- #
# 纯计算部分：不碰模型，方便单测
# --------------------------------------------------------------------------- #
def mohn_rho(full: Sequence[float], cuts: Sequence[tuple[int, float]]) -> float | None:
    """Mohn's rho：`cuts` 是 [(砍掉几年, 截断模型对该年的估计)]，`full` 是完整序列。

    每一档都拿**同一年的两个估计**比，再取平均。取平均而不是取最大：
    rho 的文献惯例是平均（Mohn 1999），而且单档异常值不该决定整条判据——
    某一档恰好落在结构断点上很常见（比如那年正好是调查网具更换）。
    """
    n = len(full)
    if not n:
        return None
    rels: list[float] = []
    for cut, est in cuts:
        i = n - 1 - int(cut)          # 该年在完整序列里的下标
        if i < 0 or est is None:
            continue
        base = full[i]
        if base is None or not _finite(base) or abs(base) < 1e-12:
            continue
        rels.append((float(est) - float(base)) / float(base))
    if not rels:
        return None
    return sum(rels) / len(rels)


def _finite(v: Any) -> bool:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return False
    return f == f and abs(f) != float("inf")


def truncate_csv(src: str | Path, end_year: int, dst: str | Path) -> Path:
    """把一张 CSV 截到 year <= end_year，写进 dst。

    按 year 列截，不按行数：组成表一年有多行，按行数截会把某一年截掉一半，
    模型收到的是一份「年龄组不全」的组成——它不会报错，只会把选择性估偏。
    """
    src, dst = Path(src), Path(dst)
    with src.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise ValueError(f"{src} 是空表")
    key = "year" if "year" in rows[0] else ("yr" if "yr" in rows[0] else "")
    if not key:
        raise ValueError(f"{src} 里找不到 year 列，不能按年截断")
    keep = [r for r in rows if _int(r.get(key)) is not None and _int(r[key]) <= end_year]
    if not keep:
        raise ValueError(f"{src} 截到 {end_year} 之后没有数据")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(keep)
    return dst


def _int(v: Any) -> int | None:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return None


def dep_series(outcome: Any) -> tuple[list[float], int | None]:
    """从 Outcome 的报告里取耗竭率序列与起始年。

    `raw['fit']['dep_series']` 是脚本按年导出的序列；`years` 是 [styr, endyr]。
    没有序列就没有回顾性检验——不是「检验通过」，是「检验不了」，调用方要
    把这两件事区分开（Retro.rho 为 None 就是这么来的）。
    """
    raw = getattr(outcome, "raw", None) or {}
    fit = raw.get("fit") or {}
    series = fit.get("dep_series")
    if not isinstance(series, list) or len(series) < 3:
        return [], None
    try:
        vals = [float(x) for x in series]
    except (TypeError, ValueError):
        return [], None
    yrs = fit.get("years")
    styr = None
    if isinstance(yrs, list) and yrs:
        styr = _int(yrs[0])
    return vals, styr


def provenance(outcome: Any) -> dict[str, Any]:
    """数值可识别性的直接证据。只读报告，不重跑。

    每一项都对应一类「收敛了但不可信」：梯度还在推动参数、F 顶在物理上界、
    指数没拟合上、脚本自己说不可用。这些信号单看都可能有正当解释
    （比如 F_max 大是真实的高渔压），所以这里只收集、不下判断；
    判断在 screening() 里，且每条都要能说出为什么。
    """
    raw = getattr(outcome, "raw", None) or {}
    fit = raw.get("fit") or {}
    idx = fit.get("index_fit") or {}
    out: dict[str, Any] = {
        "max_gradient": _r(fit.get("max_gradient")),
        "F_max": _r(fit.get("F_max")),
        "F_end": _r(fit.get("F_end")),
        "index_rmse": _r(idx.get("log_rmse")),
        "index_trend": _r(idx.get("trend_shift") or idx.get("trend_cor")),
        "usable_self": raw.get("usable"),
        "why_not": [str(x) for x in (raw.get("why_not") or [])],
        "warnings": [str(x) for x in (raw.get("warnings") or [])],
    }
    return out


@dataclass
class Gate:
    """一道检验。hard=True 的项不通过时，结论不能当估计引用。"""

    key: str
    zh: str
    ok: bool
    value: Any = None
    detail: str = ""
    hard: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "zh": self.zh, "ok": self.ok,
                "value": self.value, "detail": self.detail, "hard": self.hard}


def gates(outcome: Any, retro: Retro | None = None,
          quantity: float | None = None) -> list[Gate]:
    """把三类证据合成一组检验。顺序即重要性：先「跑没跑通」，再「解出来没有」，
    最后「结论稳不稳」。用户读的时候按这个顺序读，所以顺序也是信息。

    `quantity` 是要引用的那个结论量（末期耗竭率）。它必须单独当一道硬检验：
    脚本可能「跑完了、报告也生成了」，但拟合并未成功（例如 recFun 构造就报错），
    此时报告里没有任何结论量，而 `ok` 仍是 True。不把这一条钉死，
    搜索会把「什么都没有」判成「通过」——实测踩到过一次：sr_fun=4 那格
    dep=None、rho=None，却被算进 n_passing。
    """
    prov = provenance(outcome)
    gs: list[Gate] = []

    gs.append(Gate("fit", "模型解出来了", bool(getattr(outcome, "ok", False))))
    if not getattr(outcome, "ok", False):
        return gs

    ## 脚本自己的 usable=false 与执行层的 ok=true 可以同时成立：脚本的意思是
    ## 「这批数据分辨不出模型」，执行层的意思是「进程跑完了、报告生成了」。
    ## 取与不取或，但**要分清是哪一种不可用**：
    ##
    ##   · 拟合层面失败（没跑完、梯度炸、参数贴界）—— 这一组参数就是坏的，
    ##     后面不必再看，直接判死；
    ##   · 结论层面定不住（敏感性摆动过半、区间太宽）—— 这正是搜索层要用
    ##     「换一条结构假设」去解决的，如果在这里也判死，搜索会一次都搜不进去。
    ##     所以记为 soft：保留理由，但不阻断。
    ##
    ## 早先不分流，结果是基准组合 pass=False、整个搜索永远 unusable——
    ## 而那个 false 恰恰是搜索存在的理由。
    self_ok = prov.get("usable_self")
    if self_ok is False:
        why = "；".join(prov.get("why_not") or [])[:200]
        fit_fail = any(h in why for h in _FIT_FAIL_HINTS)
        gs.append(Gate("self_verdict", "脚本自己认为拟合成立", False, why, why,
                       hard=fit_fail))
        if fit_fail:
            return gs

    if quantity is None or not _finite(quantity):
        gs.append(Gate("quantity", "有可引用的结论量", False, None,
                       "报告里没有末期耗竭率（拟合可能在中途就失败了）"))
        return gs

    grad = prov.get("max_gradient")
    if grad is not None:
        gs.append(Gate("gradient", "梯度已收敛", grad <= GRAD_BAD, grad,
                       f"max_gradient={grad:g}（阈值 {GRAD_BAD:g}）"))
    fmax = prov.get("F_max")
    if fmax is not None:
        gs.append(Gate("F_physical", "F 在物理范围内", fmax <= F_MAX, fmax,
                       f"最大瞬时 F={fmax:g}（阈值 {F_MAX:g}：一年捕掉 "
                       f"{100 * (1 - 2.718281828 ** -F_MAX):.3f}% 以上就不是渔业）"))
    rmse = prov.get("index_rmse")
    if rmse is not None:
        gs.append(Gate("index_fit", "指数拟合上了", rmse <= 0.5, rmse,
                       f"对数残差 {rmse:.2f}（>0.5 即平均偏 65%）"))

    if retro is not None:
        # 检验不了时判 warn 而不是 ok：没有证据不等于证据支持。这一条最容易
        # 被写成「跳过」，然后一条本该拦下的结论就过去了。
        if retro.rho is None:
            gs.append(Gate("retro", "回顾性一致", False, None,
                           retro.error or "没有耗竭率序列，做不了回顾性检验", hard=False))
        else:
            gs.append(Gate("retro", "回顾性一致", retro.level != "bad", retro.rho,
                           f"Mohn's rho={retro.rho:+.3f}（|rho|≤{RHO_OK} 可接受，"
                           f">{RHO_BAD} 不可接受）"))
    return gs


def passed(gs: Sequence[Gate]) -> bool:
    return all(g.ok for g in gs if g.hard)


def verdict(gs: Sequence[Gate]) -> str:
    """一句话，说明「能引用 / 只能当区间 / 不能用」以及卡在哪一条。"""
    bad = [g for g in gs if g.hard and not g.ok]
    if not gs or not gs[0].ok:
        return "没跑通，没有结论可言。"
    if not bad:
        soft = [g for g in gs if not g.ok and not g.hard]
        return ("检验全部通过，数可以引用。" if not soft
                else f"硬检验通过，但有一项没做成：{soft[0].zh}（{soft[0].detail}）。")
    return "不能当估计引用：" + "；".join(f"{g.zh}（{g.detail}）" for g in bad)


# --------------------------------------------------------------------------- #
# 执行部分：需要跑模型
# --------------------------------------------------------------------------- #
def run_retro(model_id: str, *, files: dict[str, str], params: dict[str, Any],
              outdir: str | Path, cuts: Sequence[int] = CUTS,
              timeout_s: float = 900.0, log: Any = None) -> Retro:
    """砍掉末尾 1..k 年重估，量「同一年的估计怎么变」。

    参数 `files` 用主表/指数/组成表的语义名（catch/index/comp），因为不同模型的
    参数名不同，由调用方先映射好——这一层只管「截断 + 重跑 + 比对」。

    失败的截断不中止：记 error。三档全失败时 Retro.rho 为 None，上层必须把它
    读成「检验不了」，不能读成「通过」。
    """
    from agent import repair

    full = files.get("catch")
    if not full:
        return Retro(error="没有渔获表，无法截断")

    # 完整模型的序列。不重跑：调用方已经跑过 base，直接传进来更省时间；
    # 但为了这一层能独立使用（自检、单测），还是支持自己跑一遍。
    base = _run(model_id, files, params, Path(outdir) / "_full", timeout_s)
    series, styr = dep_series(base)
    if not series:
        return Retro(base=base,
                     error="完整模型没有导出耗竭率序列（dep_series），做不了回顾性检验")

    end_full = (styr + len(series) - 1) if styr is not None else None
    if end_full is None:
        return Retro(base=base, error="报告里没有起始年，无法确定截断点")

    steps: list[RetroStep] = []
    for k in cuts:
        end_year = end_full - int(k)
        if end_year <= (styr or 0) + 4:
            steps.append(RetroStep(k, end_year, None, None, None,
                                   error="序列太短，截断后不足 5 年"))
            continue
        sub = Path(outdir) / f"cut{k}"
        try:
            paths = {key: str(truncate_csv(src, end_year, sub / Path(src).name))
                     for key, src in files.items() if src}
        except (ValueError, OSError) as exc:
            steps.append(RetroStep(k, end_year, None, None, None, error=str(exc)[:160]))
            continue
        # 参数名按模型映射：tools.run 收的是 catch/index/comp 三个具名参数。
        out = _run(model_id, {"catch": paths.get("catch"),
                              "index": paths.get("index"),
                              "comp": paths.get("comp")}, params, sub, timeout_s)
        if not out.ok:
            steps.append(RetroStep(k, end_year, None, None, None,
                                   error=str(out.error)[:160]))
            continue
        vals, _ = dep_series(out)
        dep_at_end = vals[-1] if vals else None
        dep_full_same = series[len(series) - 1 - k] if len(series) > k else None
        rel = None
        if dep_at_end is not None and dep_full_same not in (None, 0):
            rel = (dep_at_end - dep_full_same) / dep_full_same
        steps.append(RetroStep(k, end_year, dep_at_end, dep_full_same, rel,
                               seconds=getattr(out, "seconds", 0.0) or 0.0))
        if callable(log):
            try:
                log(k, end_year, dep_at_end, dep_full_same, rel)
            except Exception:
                pass

    pairs = [(s.cut, s.dep_at_end) for s in steps if s.rel is not None]
    rho = mohn_rho(series, pairs)
    err = "" if rho is not None else "所有截断都没跑成：" + "；".join(
        s.error for s in steps if s.error)[:300]
    return Retro(steps=steps, rho=rho, error=err, base=base)


def _run(model_id: str, files: dict[str, str | None], params: dict[str, Any],
         outdir: Path, timeout_s: float) -> Any:
    from agent import repair

    return repair.run(model_id, catch=files.get("catch"), index=files.get("index"),
                      comp=files.get("comp"), params=params,
                      outdir=str(outdir), timeout_s=timeout_s)
