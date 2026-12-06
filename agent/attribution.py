# -*- coding: utf-8 -*-
"""结论不对，该怪谁：把「模型跑不出正确结果」拆成四层，逐层给证据。

为什么单开一层
--------------
「跑不出正确结果」在资源评估里至少是四件不同的事。混在一起说，必然得出
错误的处置：可能是去改模型，而真正该改的是一张映射表；也可能是去调参数，
而真正该做的是要一份调查年龄组成。

  1. 口径（definition）—— 比的是不是同一个量
     真值的分母是「序列内最大 SSB」，模型的分母是「未捕捞平衡 SSB」；
     真值的「末期」是 2019，模型报的是 2020；plus group 一边算了、一边没算。
     这类错看起来最像「模型估偏」，实际是两个不同的量在做差，差多少都正常。

  2. 传导（wiring）—— 输入真的进模型了吗
     参数声明了、界面能填、脚本也读，但中间那张 `.kv_map` 漏了一行，于是
     两次不同传参跑出逐字节相同的数，还被读成「这条假设不重要」。实测踩过。

  3. 模型有系统偏（selftest）—— 到这一层才轮到说「模型本身的问题」
     用模型自己的估计值当"真值"生成数据，再估回来（OM = EM）。估不回自己，
     才是估计器有偏。估得回而离散大，说明偏的是**数据能给的精度**，不是模型。

  4. 数据不够（resolution）—— 既不是 bug，也不是模型缺陷
     同一份结构、同一套数据设计，只因补充量重抽一次，末期耗竭率就摆 ±50%；
     而「与真值的差距」也在这个量级。这时该说的是「这份数据定不到这个精度」，
     而不是「模型跑错了」。

顺序是有意的：**1、2 不成立时，「模型不准」这句话本身没有意义。** 先证明
我们没比错、没漏数据，再谈模型。

与 validation.py 的分工
----------------------
· validation：这份结论能不能引用（回顾性、梯度、F 破界、指数拟合）——
  不看真值，只看数据自己能不能回答。
· 本模块：结论不对时该怪谁（口径、传导、自洽、分辨率）——只在有真值的
  时候才谈得上「不对」，所以它是事后归因，不参与搜索、不参与挑参数。

红线沿用：真值只用于事后评估，绝不参与选择。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

# 自洽闭环的系统偏。0.15 与 validation.RHO_OK 同一条线：都是「10–15% 以内
# 算可接受」，因为这两件事量的都是「同一份数据换个做法，结论会不会明显变」。
BIAS_OK = 0.15
BIAS_BAD = 0.30

# 分辨率：单次估计的离散跨度。0.5 是「重抽一次就能差一半」，到这个程度，
# 报两个小数位已经超出数据能支持的信息量。
SPREAD_BAD = 0.50

# 口径一致性：真值自己给的 (耗竭率, SSB, B0) 三者对不上时，容差 5%。
# 不是「骰子波动」，是同一条恒等式 dep = SSB / B0 该精确成立。
DEF_TOL = 0.05


@dataclass
class Layer:
    """一层证据。state：ok / suspect / bad / unknown / not_applicable。"""

    key: str
    zh: str
    state: str
    evidence: str
    blame: str = "none"        # ours / model / data / none
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "zh": self.zh, "state": self.state,
                "evidence": self.evidence, "blame": self.blame,
                "detail": self.detail}


@dataclass
class Attribution:
    layers: list[Layer] = field(default_factory=list)
    truth_dep: float | None = None
    est_dep: float | None = None
    blame: str = "unknown"
    verdict: str = ""

    @property
    def gap(self) -> float | None:
        """估计对真值的相对偏离。正值 = 估高。"""
        if self.truth_dep in (None, 0) or self.est_dep is None:
            return None
        return (float(self.est_dep) - float(self.truth_dep)) / abs(float(self.truth_dep))

    def to_dict(self) -> dict[str, Any]:
        return {"blame": self.blame, "verdict": self.verdict,
                "gap": _r(self.gap, 4),
                "truth_dep": _r(self.truth_dep), "est_dep": _r(self.est_dep),
                "layers": [x.to_dict() for x in self.layers]}


def _r(v: Any, nd: int = 6) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if f != f:
        return None
    return round(f, nd)


def _f(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


# --------------------------------------------------------------------------- #
# 第 1 层：口径
# --------------------------------------------------------------------------- #
def definition_layer(truth: dict[str, Any] | None,
                     est_dep: float | None) -> Layer:
    """检查「真值」这个比较对象自己是否自洽。

    只查一条恒等式：depletion = SSB / B0。看起来废话，但真值是生成脚本算出来的，
    而生成脚本常常用 `ssb / ssb.max()`（序列内最高）而不是 `/ B0`（未捕捞平衡）。
    这两者在「序列从平衡未捕捞态起步」时恰好相等，所以平时看不出来；
    一旦去掉 plus group、或序列不是从平衡态起步，它们就分叉——实测一份数据上
    分叉 13%（0.165 vs 0.120），足以把「差 1.3 倍」和「差 1.8 倍」混为一谈。

    参数
    ----
    truth : dict，可含 `dep` / `depletion`、`ssb`（或 `ssb_last`）、`B0`（或 `b0`）。
    est_dep : 模型报的末期耗竭率，只用来填 gap，不参与这一层的判断。
    """
    if not truth:
        return Layer("definition", "比的是同一个量", "unknown",
                     "没有给真值，这一层不适用：没有真值就谈不上「不对」，"
                     "只能谈「能不能引用」（那是 validation 的事）。")
    dep = _f(truth.get("dep", truth.get("depletion")))
    ssb = _f(truth.get("ssb", truth.get("ssb_last")))
    b0 = _f(truth.get("B0", truth.get("b0")))
    if dep is None or ssb is None or b0 in (None, 0):
        # 只给了耗竭率一个数也是这样：验分母需要 SSB 与 B0 两个绝对量，
        # 而「分母取的是哪个量」恰恰是这类错唯一能被查出来的地方。
        # 不给就诚实地停在 unknown——「没测」不能写成「通过」。
        lack = "、".join(k for k, v in (("耗竭率", dep), ("末期 SSB", ssb),
                                        ("B0", b0)) if v in (None, 0))
        return Layer("definition", "比的是同一个量", "unknown",
                     f"真值里缺 {lack}，验不了分母：耗竭率是 SSB 除以某个"
                     f"未捕捞水平，分母取「序列内最高 SSB」还是「平衡 B0」"
                     f"在这一层之外看不出来，而两者能让同一个数差 30% 以上。",
                     detail={"dep": dep, "ssb": ssb, "B0": b0})
    implied = ssb / b0
    rel = abs(implied - dep) / abs(dep) if dep else None
    ok = rel is not None and rel <= DEF_TOL
    if ok:
        return Layer("definition", "比的是同一个量", "ok",
                     f"真值自洽：SSB/B0 = {ssb:.4g}/{b0:.4g} = {implied:.4f}，"
                     f"与它报的耗竭率 {dep:.4f} 一致（差 {rel:.1%}）。"
                     f"所以「末期耗竭率」两边是同一个定义，可以直接比。",
                     detail={"implied": _r(implied), "reported": _r(dep),
                             "rel": _r(rel, 4)})
    return Layer("definition", "比的是同一个量", "bad",
                 f"真值自己不自洽：SSB/B0 = {implied:.4f}，但它报的耗竭率是 "
                 f"{dep:.4f}（差 {rel:.0%}）。这不是噪声，是分母取了别的量——"
                 f"多半是 `ssb/max(ssb)` 而不是 `ssb/B0`。先统一定义再谈谁估偏，"
                 f"否则差多少倍都说明不了问题。",
                 blame="ours",
                 detail={"implied": _r(implied), "reported": _r(dep),
                         "rel": _r(rel, 4), "ssb": _r(ssb), "B0": _r(b0)})


# --------------------------------------------------------------------------- #
# 第 2 层：传导
# --------------------------------------------------------------------------- #
def wiring_layer(report: dict[str, Any], files: dict[str, Any] | None = None) -> Layer:
    """数据与参数是否真的进了模型。

    这一层不重跑模型，只读报告里的自述——因为「没进去」在报告上是有痕迹的：
    · `data.n_*` 与传进来的行数对不上；
    · 关键假设的 `source` 全是 `default`（用户给了却没被采用）；
    · `fit.n_catch_rows` 为 0 或只有投影年的 0。
    """
    data = report.get("data") or {}
    fit = report.get("fit") or {}
    notes: list[str] = []
    bad = False

    n_year = data.get("n_year")
    n_index = data.get("n_index")
    if isinstance(n_year, int) and n_year <= 0:
        bad = True
        notes.append("报告里渔获年数为 0")
    if files:
        exp = files.get("n_index")
        if isinstance(exp, int) and exp > 0 and n_index == 0:
            bad = True
            notes.append(f"给了 {exp} 个指数点，报告里 n_index=0")
        exp_c = files.get("n_comp_rows")
        if isinstance(exp_c, int) and exp_c > 0 and (data.get("n_comp_rows") or 0) == 0:
            bad = True
            notes.append(f"给了 {exp_c} 行组成，报告里没读进去")

    # 用户给了值、报告里却写着 default —— 这是「参数没送到」的直接证据。
    given = set((files or {}).get("params") or [])
    assumes = report.get("assumptions") or []
    dropped = [a.get("key") for a in assumes
               if a.get("key") in given and str(a.get("source")) == "default"]
    if dropped:
        bad = True
        notes.append("用户给了却仍按默认值跑：" + "、".join(str(x) for x in dropped))

    ncr = fit.get("n_catch_rows")
    if bad:
        return Layer("wiring", "输入真的进了模型", "bad", "；".join(notes) + "。",
                     blame="ours",
                     detail={"n_year": n_year, "n_index": n_index,
                             "n_catch_rows": ncr, "dropped": dropped})

    used = sum(1 for a in assumes if str(a.get("source")) == "user")
    return Layer("wiring", "输入真的进了模型", "ok",
                 f"渔获 {n_year} 年、指数 {n_index} 点、组成 "
                 f"{data.get('n_comp_rows') or 0} 行都进了模型；"
                 f"{used} 条假设按用户给的值跑（其余是默认值，逐条登记在 assumptions 里）。",
                 detail={"n_year": n_year, "n_index": n_index,
                         "n_comp_rows": data.get("n_comp_rows"),
                         "n_catch_rows": ncr, "n_user_assumptions": used})


# --------------------------------------------------------------------------- #
# 第 3 层：自洽
# --------------------------------------------------------------------------- #
def selftest_layer(report: dict[str, Any]) -> Layer:
    """模型能不能复原自己。

    `--selftest=N` 让模型用自己的估计值生成 N 份数据、各自重估。这一层看两件事：
      · bias：N 次重估的均值对原估计的相对偏离（系统偏）；
      · spread：N 次重估的跨度（分辨率，交给下一层用）。
    没有跑 self_test 的模型返回 unknown ——「没测」不是「通过」。
    """
    st = report.get("selftest")
    if not st:
        return Layer("selftest", "模型能复原自己", "unknown",
                     "这个模型没有提供自洽闭环检验（--selftest）。"
                     "没有这项证据时，「模型有系统偏」这句话既不能证实也不能排除。")
    if st.get("error"):
        return Layer("selftest", "模型能复原自己", "unknown",
                     f"自洽闭环跑了但失败：{str(st.get('error'))[:160]}",
                     detail=st)
    bias = _f(st.get("bias"))
    spread = _f(st.get("spread"))
    n = st.get("n_ok") or st.get("nsim")
    if bias is None:
        return Layer("selftest", "模型能复原自己", "unknown",
                     "自洽闭环没有给出均值偏离，判断不了。", detail=st)
    a = abs(bias)
    ev = (f"用模型自己的估计（末期耗竭率 {_f(st.get('om_dep')):.3f}）生成 {n} 份数据再估，"
          f"估回 {min(st.get('sim_dep') or [0]):.3f}–{max(st.get('sim_dep') or [0]):.3f}，"
          f"均值偏离 {bias:+.1%}")
    if spread is not None:
        ev += f"，单次跨度 {spread:.0%}"
    if a <= BIAS_OK:
        return Layer("selftest", "模型能复原自己", "ok",
                     ev + f"（≤{BIAS_OK:.0%} 视为无系统偏）：估计器没有把自己的结论估偏。",
                     detail=st)
    if a <= BIAS_BAD:
        return Layer("selftest", "模型能复原自己", "suspect",
                     ev + f"（{BIAS_OK:.0%}–{BIAS_BAD:.0%}）：有可察觉的系统偏，"
                     f"但还不到「模型坏了」的程度。", blame="model", detail=st)
    return Layer("selftest", "模型能复原自己", "bad",
                 ev + f"（>{BIAS_BAD:.0%}）：模型连自己生成的数据都估不回，"
                 f"这是估计器层面的偏，与数据无关。", blame="model", detail=st)


# --------------------------------------------------------------------------- #
# 第 4 层：分辨率
# --------------------------------------------------------------------------- #
def resolution_layer(report: dict[str, Any], search: dict[str, Any] | None = None,
                     gap: float | None = None) -> Layer:
    """这份数据能给的精度，以及「与真值的差距」有没有超出它。

    两个来源取更宽的那个：
      · `selftest.spread`：同结构重抽的离散；
      · 敏感性/假设搜索的跨档跨度：换一条同样成立的假设，结论摆多少。
    后者是「结构不确定性」，前者是「抽样不确定性」，两次估计的差距该与
    这两者的合成相比——只比抽样会低估，只比结构会高估。
    """
    st = report.get("selftest") or {}
    s_spread = _f(st.get("spread"))
    sens = report.get("sensitivity") or []
    spans = [(_f(x.get("max_rel_change")), str(x.get("zh") or x.get("key")))
             for x in sens]
    spans = [(v, k) for v, k in spans if v is not None and v > 0]
    widest = max(spans, default=None)
    search_spread = _f((search or {}).get("spread"))

    cands: list[tuple[float, str]] = []
    if s_spread is not None:
        cands.append((s_spread, "同结构重抽"))
    if widest:
        cands.append((widest[0], f"换假设（{widest[1]}）"))
    if search_spread is not None:
        cands.append((search_spread, "假设搜索"))
    if not cands:
        return Layer("resolution", "数据能给的精度", "unknown",
                     "既没有自洽闭环，也没有敏感性跨度，说不清这份数据的分辨率。")
    val, why = max(cands)
    detail: dict[str, Any] = {"spread": _r(val, 4), "source": why,
                              "selftest_spread": _r(s_spread, 4),
                              "sens_spans": {k: _r(v, 4) for v, k in spans},
                              "search_spread": _r(search_spread, 4)}
    if val <= SPREAD_BAD:
        state, blame = "ok", "none"
        ev = f"同一份数据的合理变动（{why}）只让末期耗竭率摆 {val:.0%}"
    else:
        state, blame = "suspect", "data"
        ev = (f"同一份数据的合理变动（{why}）就让末期耗竭率摆 {val:.0%}"
              f"——这不是精度不够，是数据里没有这个信息")
    if gap is not None:
        ratio = abs(gap) / val if val > 1e-12 else None
        detail["gap_over_spread"] = _r(ratio, 3)
        if ratio is not None:
            if ratio <= 0.5:
                ev += f"；而与真值的差距 {gap:+.0%} 不到它的半倍，在分辨率之内。"
            elif ratio <= 1.0:
                ev += f"；与真值的差距 {gap:+.0%} 与它同量级，一次估计差这么多是正常的。"
            else:
                ev += (f"；但真值差距 {gap:+.0%} 是它的 {ratio:.1f} 倍——"
                       f"超出分辨率的那一部分还有结构没对上，不是抽样能解释的。")
    return Layer("resolution", "数据能给的精度", state, ev, blame=blame, detail=detail)


# --------------------------------------------------------------------------- #
# 合成
# --------------------------------------------------------------------------- #
def assess(report: dict[str, Any], *, truth: dict[str, Any] | None = None,
           files: dict[str, Any] | None = None,
           search: dict[str, Any] | None = None) -> Attribution:
    """四层跑一遍，给出「主要责任在谁」。

    判决规则（顺序即优先级）：
      · 口径坏 → ours：先统一比较对象，别的都别谈。
      · 传导坏 → ours：数据/参数没进去，结论是谁都无所谓。
      · 自洽坏 → model：这才轮到说模型本身。
      · 分辨率不足 → data：数据的问题，既不是 bug 也不是模型缺陷；
        但如果 gap 明显超出分辨率，说明还有结构没解释，要写成「未解释的残差」，
        不能只说「数据不够」就收尾。
    """
    raw = getattr(report, "raw", None) or report
    if not isinstance(raw, dict):
        raw = {}
    fit = raw.get("fit") or {}
    series = fit.get("dep_series") or []
    est = _f(series[-1]) if series else None
    if est is None:
        est = _f((raw.get("headline") or [{}])[0].get("value")
                 if raw.get("headline") else None)

    att = Attribution(truth_dep=_f((truth or {}).get("dep", (truth or {}).get("depletion"))),
                      est_dep=est)
    l1 = definition_layer(truth, est)
    l2 = wiring_layer(raw, files)
    l3 = selftest_layer(raw)
    l4 = resolution_layer(raw, search, gap=att.gap)
    att.layers = [l1, l2, l3, l4]

    if l1.state == "bad":
        att.blame = "ours"
        att.verdict = ("先别问模型：真值自己给的三个数对不上（SSB/B0 ≠ 它报的耗竭率），"
                       "说明分母取的不是同一个量。统一口径后重算，再看差多少。")
        return att
    if l2.state == "bad":
        att.blame = "ours"
        att.verdict = "先把数据/参数送进去，再谈模型：报告自己说输入没全用上。"
        return att
    if l3.state in ("bad", "suspect"):
        att.blame = "model"
        att.verdict = ("模型连自己生成的数据都估不回（系统偏 "
                       f"{_f((raw.get('selftest') or {}).get('bias')):+.0%}），"
                       "这是估计器层面的问题，换数据只能掩盖它。")
        return att

    if l4.state == "suspect":
        att.blame = "data"
        sd = l4.detail or {}
        ratio = _f(sd.get("gap_over_spread"))
        tail = ""
        if ratio is not None and ratio > 1.0:
            tail = (f" 而且真值差距是分辨率的 {ratio:.1f} 倍：数据不够解释了大部分，"
                    f"但还剩一段结构没对上（调查选择性未知、F 与补充量的分解不可辨识"
                    f"都会造成这一段）。")
        att.verdict = ("不是模型算错，也不是接口漏数据：这份数据的分辨率只有 "
                       f"±{sd.get('spread', 0):.0%}，报一个精确的点估计本身就超出信息量。"
                       "要收窄得加数据（绝对丰量指数、调查年龄组成、长度组成），"
                       "或者接受区间。" + tail)
        return att

    if att.gap is not None and abs(att.gap) > BIAS_OK:
        att.blame = "mixed"
        att.verdict = (f"四层都没查出问题，但估计与真值仍差 {att.gap:+.0%}："
                       "这次差距既不在任何一层能被证的缺陷里，也没有被分辨率覆盖，"
                       "只能说「未解释的残差」——把它记下来，别用一个说法盖住。")
        return att

    att.blame = "none"
    att.verdict = "四层都过，估计与真值一致：这次没有「跑不出正确结果」这回事。"
    return att


# --------------------------------------------------------------------------- #
# 执行：把 selftest 跑起来（需要跑模型）
# --------------------------------------------------------------------------- #
def run_with_selftest(model_id: str, *, files: dict[str, str],
                      params: dict[str, Any] | None = None,
                      outdir: str | Path, nsim: int = 8,
                      timeout_s: float = 1800.0) -> Any:
    """跑一次模型，并要求它附带自洽闭环（`--selftest=N`）。

    为什么走完整重跑而不是「只跑 self_test」：self_test 需要一个已拟合的对象，
    而那个对象不落盘。与其为了省 2 秒去序列化一个几十 MB 的 R 对象，
    不如重跑一次——顺便保证自洽检验与主结果出自**同一次运行、同一份参数**。
    """
    from agent import repair

    kw = dict(params or {})
    kw["selftest"] = int(nsim)
    return repair.run(model_id,
                      catch=files.get("catch"), index=files.get("index"),
                      comp=files.get("comp"), params=kw,
                      outdir=str(outdir), timeout_s=timeout_s)
