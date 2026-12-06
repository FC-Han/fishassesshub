# -*- coding: utf-8 -*-
"""让系统自己试假设、自己评，而不是把默认值写死在脚本里。

为什么要有这一层
----------------
脚本里的默认值（rceattle 的 `--init-mode=FishedNonEquilibrium`、`--srv-sel-a50=4`、
sporc 的 `--sr-model=mean_rec`）看起来是「参数」，其实是**结构假设**。它们不是
从数据里估出来的，是写代码的人挑的。写死之后，报告上的数就带着一个看不见的
前提：换一条假设，末期耗竭率能从 0.12 变到 0.38，而两次运行的诊断一模一样。

用户的诉求是「让它自己去试、自己评、能找到经得住检验的最好，不能就如实说」。
这件事能做，但**只有一部分参数能做**。三类必须分开，混在一起就变成
「调到好看为止」，写进论文审稿人一问就崩：

  structural（可以搜）
      模型结构的选择：补充-亲鱼关系用哪种形式、序列开始前捕没捕过、
      选择性是不是允许随时间变、组成用不用。这些是**模型假设的比较**，
      标准做法就是用可检验的准则挑（回顾性、信息准则、样本外预测）。

  prior（不许搜来选择，只能报区间）
      M、σR、陡度、L∞、K。它们的正当来源是生物学与文献，不是似然。
      让它们去凑一个好看的耗竭率，等于把先验变成拟合出来的自由参数。
      实测：σR 从 0.4 改到 1.0，耗竭率 0.232→0.119，数据对 σR 没有信息。
      这类只能做敏感性、报区间，不能让搜索去挑。

  data（不许搜，必须问用户或由契约拦）
      指数是绝对丰度还是相对 CPUE、渔获单位。这是**数据的口径**，
      不是模型的假设。搜它等于让模型自己挑一个能让数好看的读法。
      契约层的 C15/C16 就是干这个的。

所以本模块只搜 structural。这不是「功能没做完」，是这一层最容易做错的地方，
写在这里免得下次又被当成待补的 TODO。

搜索策略
--------
轴少时全网格；轴多时用「一次一轴」（coordinate screening）：基准 + 每轴单独
变动。后者步数线性增长，而且天然回答「是哪条假设在驱动结论」——全网格跑到
30 个组合时，人已经看不出差异来自哪条轴了。

选优准则（这是全模块最要紧的一处）
--------------------------------
按**回顾性 |rho| 升序**挑，并列看指数残差。绝不按「耗竭率更接近某个值」挑——
那是拿结论反选。rho 小说明「结论不依赖末尾那两年数据」，**不说明结论对**；
这句保留必须跟着结果一起说，否则等于用「稳」冒充「准」。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Sequence

from agent import validation as V

# 一次搜索最多跑多少个组合。一个组合要跑 1（基准）+ 3（回顾性）= 4 次模型，
# 12 个组合就是 48 次；按 40 秒一次约半小时。超了就只跑「一次一轴」。
MAX_CANDIDATES = 12

KINDS = {
    "structural": "模型结构的选择（可变、要比较）",
    "prior": "先验（来源是文献，不许搜来选择）",
    "data": "数据口径（由数据决定，不许让模型挑）",
}


@dataclass
class Axis:
    """一条可试探的假设。"""

    key: str
    zh: str
    kind: str
    values: list[Any] = field(default_factory=list)
    why: str = ""
    # 基准值：不搜它的时候用哪个。空表示用脚本默认值。
    base: Any = None

    @property
    def searchable(self) -> bool:
        return self.kind == "structural" and len(self.values) >= 2

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "zh": self.zh, "kind": self.kind,
                "values": self.values, "why": self.why, "base": self.base,
                "searchable": self.searchable}


def axes_from_spec(spec: dict[str, Any]) -> list[Axis]:
    """从 registry 的 `search_space` 读轴。

    两个合法位置，与 param_ui 同一套约定：脚本入口写在 `data_entry.search_space`
    （跟着入口走），纯适配器写在顶层。只认一处的话，另一处的声明会被静默
    忽略——而「声明了却没生效」正是这一轮要消灭的那类错。

    读不出来就返回空——「这个模型没有声明可搜的假设」是正常状态（不是所有
    模型都有结构歧义），不能因此报错。
    """
    de = spec.get("data_entry") or {}
    raw = spec.get("search_space") or de.get("search_space") or []
    out: list[Axis] = []
    for item in raw:
        if not isinstance(item, dict) or not item.get("key"):
            continue
        out.append(Axis(
            key=str(item["key"]),
            zh=str(item.get("zh") or item["key"]),
            kind=str(item.get("kind") or "structural"),
            values=list(item.get("values") or []),
            why=str(item.get("why") or ""),
            base=item.get("base"),
        ))
    return out


def skipped_axes(axes: Sequence[Axis]) -> list[dict[str, Any]]:
    """没被搜的轴，以及为什么。必须报出来：用户说了「自己去试」，
    我们只试了一部分，这个取舍要交代，不能静默缩小搜索范围。"""
    out = []
    for a in axes:
        if a.kind == "structural" and len(a.values) < 2:
            out.append({"key": a.key, "zh": a.zh, "kind": a.kind,
                        "why": "只给了一个候选值，没有可比较的对象"})
        elif a.kind != "structural":
            out.append({"key": a.key, "zh": a.zh, "kind": a.kind,
                        "why": KINDS.get(a.kind, "") + "：搜它会用结论反选输入"})
    return out


def grid(axes: Sequence[Axis], base: dict[str, Any],
         *, max_candidates: int = MAX_CANDIDATES) -> list[dict[str, Any]]:
    """生成待跑的组合。第一个永远是基准（不改任何轴）。

    去重要按「基准值」算，不能按「指纹不同」算：轴的 base 与调用方给的 base
    都可能是字符串 '2' 或数字 2，两者传给脚本是同一件事。不按值去重的话，
    「把轴设回默认」会变成一个独立组合——白跑一次模型，还会在结果里显示成
    「这一档不影响结论」，而它根本没被施加过。
    """
    searchable = [a for a in axes if a.searchable]
    start = dict(base)
    base_of: dict[str, Any] = {}
    for a in axes:
        bv = start.get(a.key, a.base)
        if bv in (None, "") and a.base is not None:
            bv = a.base
        base_of[a.key] = bv
        if start.get(a.key) in (None, "") and bv is not None:
            start[a.key] = bv
    combos: list[dict[str, Any]] = [dict(start)]
    if not searchable:
        return combos

    def _same(key: str, v: Any) -> bool:
        return str(v) == str(base_of.get(key))

    full = 1
    for a in searchable:
        full *= len(a.values)
    if full <= max_candidates:
        cur = [dict(start)]
        for a in searchable:
            nxt = []
            for c in cur:
                for v in a.values:
                    d = dict(c)
                    d[a.key] = v
                    nxt.append(d)
            cur = nxt
        seen = {_sig(start)}
        for c in cur:
            s = _sig(c)
            if s not in seen:
                seen.add(s)
                combos.append(c)
        return combos[:max_candidates]

    # 一次一轴：基准 + 每轴单独变动。解释性更好，步数线性。
    for a in searchable:
        for v in a.values:
            if _same(a.key, v):
                continue
            d = dict(start)
            d[a.key] = v
            if _sig(d) not in {_sig(c) for c in combos}:
                combos.append(d)
    return combos[:max_candidates]


def _sig(d: dict[str, Any]) -> str:
    """组合的指纹。值可能是 '2' 与 2，字符串化后等同——它们传给脚本是一样的。"""
    return "|".join(f"{k}={d[k]}" for k in sorted(d) if d[k] is not None)


@dataclass
class Trial:
    """一个组合的完整交代。"""

    params: dict[str, Any]
    label: str                      # 人读的短名，如 "init=Equilibrium"
    ok: bool = False
    dep_end: float | None = None
    rho: float | None = None
    index_rmse: float | None = None
    gates: list[V.Gate] = field(default_factory=list)
    seconds: float = 0.0
    error: str = ""

    @property
    def passes(self) -> bool:
        # dep_end 必须存在：有组合「跑完了但没拟合出来」，gates 里那条
        # quantity 会拦下它，但这里再挡一道——Trial 也可能在没走 gates 的
        # 路径上被构造出来（单测、外部调用）。
        return self.ok and self.dep_end is not None and V.passed(self.gates)

    def rank_key(self) -> tuple:
        """排序键：先看「硬检验过没过」，再看 |rho|，最后看指数残差。

        |rho| 为 None（检验不了）排在所有有值的后面，但仍在「通过硬门槛」的
        组里——因为缺证据不等于坏证据，只是不能当最好的那个。
        """
        return (0 if self.passes else 1,
                abs(self.rho) if self.rho is not None else 9.9,
                self.index_rmse if self.index_rmse is not None else 9.9)

    def to_dict(self) -> dict[str, Any]:
        return {"params": self.params, "label": self.label, "ok": self.ok,
                "passes": self.passes, "dep_end": V._r(self.dep_end, 4),
                "rho": V._r(self.rho, 4),
                "index_rmse": V._r(self.index_rmse, 4),
                "seconds": round(self.seconds, 1), "error": self.error,
                "gates": [g.to_dict() for g in self.gates]}


@dataclass
class Report:
    """搜索结果。best 为 None 时，spread 才是要报的东西。"""

    model_id: str
    trials: list[Trial] = field(default_factory=list)
    best: Trial | None = None
    skipped: list[dict[str, Any]] = field(default_factory=list)
    axes: list[Axis] = field(default_factory=list)
    dir: str = ""                  # 这次搜索的落盘目录（每次独立，不覆盖）
    seconds: float = 0.0

    @property
    def passing(self) -> list[Trial]:
        return [t for t in self.trials if t.passes]

    @property
    def deps(self) -> list[float]:
        """**通过硬检验**的组合给出的末期耗竭率。

        不是所有组合：没通过检验的那些（回顾性漂 200%、F 破上界）不是「另一种
        可能的答案」，是「这一组解不出来」。把它们算进区间，会把一个真实的窄
        区间撑成假宽区间——而区间是这个模块唯一的产出，撑宽了就等于说
        「什么都没定住」，同样不诚实。
        """
        return [t.dep_end for t in self.passing
                if t.dep_end is not None and V._finite(t.dep_end)]

    @property
    def attempted_deps(self) -> list[float]:
        """所有跑出数的组合，含未过检验的。用于「连可试的都给不出可用估计」时的交代。"""
        return [t.dep_end for t in self.trials
                if t.dep_end is not None and V._finite(t.dep_end)]

    @property
    def spread(self) -> float | None:
        """末期耗竭率跨组合的相对摆动。这是「区间」，不是「精度」。"""
        d = self.deps
        if len(d) < 2:
            return None
        lo, hi = min(d), max(d)
        if abs(lo) < 1e-12:
            return None
        return (hi - lo) / abs(lo)

    @property
    def level(self) -> str:
        """estimate / range / unusable。

        estimate  —— 有组合过硬检验，且跨组合摆动 ≤ 25%：可以报点估计。
        range     —— 有组合过硬检验，但摆动 > 25%：结构假设的影响没被数据压住，
                     只能报区间。
        unusable  —— 没有任何组合过硬检验：这份数据在这组假设里定不住。
        """
        if not self.passing:
            return "unusable"
        s = self.spread
        return "estimate" if (s is not None and s <= 0.25) else "range"

    def verdict(self) -> str:
        n, p = len(self.trials), len(self.passing)
        if not self.trials:
            return "没有可试的组合（这个模型没有声明可搜的结构假设）。"
        if p == 1:
            b = self.passing[0]
            rho = "—" if b.rho is None else f"{b.rho:+.3f}"
            rmse = "—" if b.index_rmse is None else f"{b.index_rmse:.2f}"
            return (f"{n} 个组合里只有 1 个通过硬检验（{b.label}，末期耗竭率 "
                    f"{b.dep_end:.3f}，rho {rho}，指数残差 {rmse}）。"
                    f"只有一档可用时，没有第二个设定可比较，"
                    f"「换一条结构假设会不会改变结论」这件事说不出来——"
                    f"能引用的只有这一个数，加上它自己那条回顾性曲线。")
        if self.level == "estimate":
            b = self.best
            return (f"在 {n} 个组合里有 {p} 个通过硬检验，最好的那个（{b.label}）"
                    f"回顾性 |rho|={abs(b.rho):.3f}、指数残差 "
                    f"{b.index_rmse:.2f}；跨组合末期耗竭率摆动 {self.spread:.0%}"
                    f"（{min(self.deps):.3f}–{max(self.deps):.3f}），"
                    f"可以报点估计 {b.dep_end:.3f}，并附上这个区间。"
                    if b and b.rho is not None and b.index_rmse is not None and
                    self.spread is not None else
                    f"有 {p} 个组合通过硬检验，但样本太少，说不清跨组合摆动。")
        if self.level == "range":
            d = self.deps
            return (f"{p}/{n} 个组合通过了硬检验，但末期耗竭率在 "
                    f"{min(d):.3f}–{max(d):.3f} 之间移动（相对摆动 "
                    f"{self.spread:.0%}）：结构假设的影响没有被数据压住。"
                    f"能报区间，不能报单点。")
        a = self.attempted_deps
        r = (f"，连跑出来的数都跨了 {min(a):.3f}–{max(a):.3f}" if len(a) >= 2 else "")
        return (f"{n} 个组合没有一个通过硬检验{r}。这份数据在已声明的假设空间里"
                f"给不出可引用的估计——不是模型坏了，是它分辨不出这些结构。"
                f"要收窄需要一条外部锚（绝对丰量、已知 B0/SSB0、或独立的生物学先验）。")

    def to_dict(self) -> dict[str, Any]:
        return {"model_id": self.model_id, "level": self.level,
                "verdict": self.verdict(),
                "spread": V._r(self.spread, 4),
                "dep_range": (None if not self.deps else
                              [V._r(min(self.deps), 4), V._r(max(self.deps), 4)]),
                "best": None if self.best is None else self.best.to_dict(),
                ## best 是「其中回顾性最稳的一档」，不是推荐值。range / unusable
                ## 级别下把它当结论报出去，等于用「稳」冒充「准」——两个都过
                ## 不等于两个数都对。前端与答复都要看这个标记，不能只看 best。
                "best_is_reference": self.level != "estimate",
                "n_trials": len(self.trials), "n_passing": len(self.passing),
                "skipped": self.skipped,
                "axes": [a.to_dict() for a in self.axes],
                "dir": str(self.dir) if self.dir else "",
                "seconds": round(self.seconds, 1),
                "trials": [t.to_dict() for t in self.trials]}


def run(model_id: str, spec: dict[str, Any], *, files: dict[str, str],
        base: dict[str, Any], outdir: str | Path, cuts: Sequence[int] = V.CUTS,
        max_candidates: int = MAX_CANDIDATES, timeout_s: float = 900.0,
        log: Any = None) -> Report:
    """跑完整个假设空间，每个组合都带一遍回顾性检验。

    为什么每个组合都要做回顾性：只按「拟合好」挑组合，等于挑一个最能解释
    这批噪声的；回顾性看的是「它对同一年给出的估计稳不稳」，这才是能经受
    检验的意思。
    """
    import time
    from pathlib import Path as _P

    axes = axes_from_spec(spec)
    combos = grid(axes, base, max_candidates=max_candidates)
    ## 每次搜索用独立目录。同名目录会被执行层整目录重建（它的理由是
    ## 「别读到上一次半写的产物」，对单次运行对），但在这里会造成两件事：
    ## 一是同一组参数重跑会删掉上一轮的产物，而回顾性检验恰恰需要留着复核；
    ## 二是批量删除会触发宿主的安全策略、把进程打断（实测有一次跑到第 4 组
    ## 被拦下，日志里只剩半截，看起来像模型挂了）。
    out = _P(outdir) / f"search-{time.strftime('%Y%m%d-%H%M%S')}"
    t_all = time.monotonic()
    trials: list[Trial] = []

    for i, combo in enumerate(combos, 1):
        label = _label(axes, combos[0], combo, i)
        sub = out / f"{i:02d}"
        retro = V.run_retro(model_id, files=files, params=combo,
                            outdir=sub / "retro", cuts=cuts, timeout_s=timeout_s)
        # 回顾性里已经跑过一次完整模型，直接用它的产物——同一组参数再跑一遍
        # 不会得到新信息，只会让整轮搜索的时间翻倍。
        full_out = retro.base
        t = Trial(params=combo, label=label, seconds=retro_total(retro, full_out))
        if full_out is None or not getattr(full_out, "ok", False):
            t.error = "完整模型没跑通" + (
                f"：{getattr(full_out, 'error', '')}"[:200] if full_out else "")
            trials.append(t)
            if callable(log):
                try:
                    log(i, len(combos), label, t, retro)
                except Exception:
                    pass
            continue
        t.ok = True
        t.seconds = getattr(full_out, "seconds", 0.0) or 0.0
        series, _ = V.dep_series(full_out)
        t.dep_end = series[-1] if series else None
        t.rho = retro.rho
        t.index_rmse = V.provenance(full_out).get("index_rmse")
        t.gates = V.gates(full_out, retro, quantity=t.dep_end)
        trials.append(t)
        if callable(log):
            try:
                log(i, len(combos), label, t, retro)
            except Exception:
                pass

    rep = Report(model_id=model_id, trials=trials,
                 skipped=skipped_axes(axes), axes=axes, dir=str(out),
                 seconds=time.monotonic() - t_all)
    passing = sorted(rep.passing, key=lambda x: x.rank_key())
    rep.best = passing[0] if passing else None
    return rep


def retro_total(retro: V.Retro, full_out: Any) -> float:
    base = getattr(full_out, "seconds", 0.0) or 0.0 if full_out is not None else 0.0
    return float(base) + sum(s.seconds for s in retro.steps)


def _label(axes: Sequence[Axis], base: dict[str, Any], combo: dict[str, Any],
           i: int) -> str:
    """短名：只写与基准不同的轴。基准那格写「基准」。"""
    diff = [f"{a.key}={combo.get(a.key)}" for a in axes
            if a.searchable and combo.get(a.key) != base.get(a.key)]
    return "、".join(diff) if diff else "基准"
