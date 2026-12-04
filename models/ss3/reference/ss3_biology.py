# -*- coding: utf-8 -*-
"""把 SS3 模板里的「模板鱼」换成用户的鱼——只改生物学参数，不碰别的设定。

为什么必须做这一步
------------------
SS3 适配器走「官方 simple 模板 + 换观测数据」的路线，这是对的：control.ss 里
几百个参数（选择性、相位、先验、SR 结构）从零生成等于替用户做几十个他看不见
的决定。但**生物学参数不能沿用模板**——模板的 simple 模型是一条 L∞≈73 cm、
K≈0.15、M=0.1、L50=55 的鱼，而用户可能在做 20 cm 的沙丁。

后果不是「结果差一点」，是直接崩：模板鱼配 120 万吨年渔获，初始 SSB 撑不住，
SS3 自己在 warning 里写 ssb(end)/ssb(start)=7e-8，梯度 5.48（判据 1e-4），
60 个参数里 15 个贴在边界上。

改哪几个参数
------------
只改 6 组，都是 `control.ss` 里有明确名字、含义单一的量：

    NatM_uniform_{Fem,Mal}_GP_1     自然死亡 M
    L_at_Amin_{Fem,Mal}_GP_1        1 岁体长（由 L∞、K、t0 算）
    L_at_Amax_{Fem,Mal}_GP_1        Amax 岁体长（同上）
    VonBert_K_{Fem,Mal}_GP_1        生长系数 K
    Mat50%_Fem_GP_1                 50% 成熟体长
    Wtlen_{1,2}_{Fem,Mal}_GP_1      体长-体重 a、b

为什么 L1/L2 要按公式算而不是直接填 L∞
--------------------------------------
SS3 的生长模型是「L1 & L2」参数化（GrowthModel=1），它不在参数里直接收 L∞：

    L(a) = L1 + (L2 − L1)·(1 − e^(−K(a−Amin))) / (1 − e^(−K(Amax−Amin)))

所以要把「L∞ = 71 cm」落进这个模型，得反解出 L1、L2：

    L1 = L∞(1 − e^(−K·(Amin−t0)))
    L2 = L1 + (L∞ − L1)(1 − e^(−K(Amax−Amin)))

直接把 L∞ 填进 L2 会让隐含 L∞ 偏大（Amax 岁到不了渐近值），把 L∞ 填进 L1
会让 1 岁鱼有三四十厘米。两种都不会报错，只会给出错的生长曲线。

R0 为什么也要标定
-----------------
这是同一件事的另一半。观测渔获是**绝对量**（本例年均 120 万吨），而种群规模
由 SR_LN(R0) 决定。模板的 R0≈6700 个体对上 120 万吨渔获，年 F 会是几十，
第一年就把种群打到 7e-8——SS3 那句 warning 就是这么来的。

所以用渔获量级反推一个 B0 初值，再换算成 R0：

    B0 ≈ 4·mean_catch / M        （Schaefer：MSY ≈ M·B0/4，设当前产量在 MSY 附近）
    R0 = B0 / (SPR0 · W(补充年龄))

这是**初值**，不是结论：SR_LN(R0) 的 phase 保持 1（会被估），B0 只是给优化器
一个和渔获相称的起点。假设写在 input_provenance 里，报告可以引用也可以质疑。
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

# 参数名 → 对应的生物学量。两个性别各一组，用 {sex} 展开。
_FEM_MAL = [
    ("NatM_uniform_Fem_GP_1", "NatM_uniform_Mal_GP_1", "m"),
    ("L_at_Amin_Fem_GP_1", "L_at_Amin_Mal_GP_1", "l1"),
    ("L_at_Amax_Fem_GP_1", "L_at_Amax_Mal_GP_1", "l2"),
    ("VonBert_K_Fem_GP_1", "VonBert_K_Mal_GP_1", "k"),
    ("Wtlen_1_Fem_GP_1", "Wtlen_1_Mal_GP_1", "lw_a"),
    ("Wtlen_2_Fem_GP_1", "Wtlen_2_Mal_GP_1", "lw_b"),
]
_ONE = [
    ("Mat50%_Fem_GP_1", "l50"),
]

_TAG = re.compile(r"#\s*([A-Za-z_0-9%()]+)\s*$")

# 未捕捞时每补充量生物量的算法见 per_recruit_biomass()，不再用单个常数近似。
# 之前这里写着「SPR0 ≈ 0.35·W(补充年龄)」，在 Amin=0 的模型里 W(0 岁) 只有
# 0.5 cm 那么点重，R0 被推到 1e16——常数近似在「补充年龄是 0 岁」时就失效了。


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def read_setup(lines: list[str]) -> dict[str, float]:
    """从 control.ss 头几行读出 Amin / Amax（L1、L2 的定义年龄）。"""
    out: dict[str, float] = {}
    for i, ln in enumerate(lines):
        if "Age(post-settlement) for L1" in ln:
            v = _num(ln.split("#")[0].split()[0]) if ln.split("#")[0].split() else None
            if v is not None:
                out["amin"] = v
        if "Age(post-settlement) for L2" in ln:
            v = _num(ln.split("#")[0].split()[0]) if ln.split("#")[0].split() else None
            if v is not None:
                out["amax"] = v
    out.setdefault("amin", 1.0)
    out.setdefault("amax", 25.0)
    return out


def growth_lengths(linf: float, k: float, t0: float, amin: float, amax: float) -> tuple[float, float]:
    """L∞、K → SS3 的 L1（Amin 岁体长）与 L2（Amax 岁体长）。

    L1 不套 von Bertalanffy 的 L(0)：SS3 的 Amin 是「post-settlement」的起点，
    即**补充后进入模型的那一刻**，不是受精卵。模板鱼就是 Amin=0、L1=21.66 cm
    ——它是 73 cm 的鱼，21.66/73 = 0.30。也就是说模板把「补充体长」定在 L∞ 的
    三成，而不是 0.5 cm。

    直接把 L(0)≈0.5 cm 填进去会撞上 SS3 的长度箱下界（模板最小长度箱 10 cm），
    warning.sso 里报 "parm min for Lmin: 0 should not be less than population
    min length bin 10"，随后 Lmin 被顶到 0、生长曲线整段失真。

    所以 L1 用「L∞ × 0.30」这个与模板同口径的比例（Amin≤1 时），
    Amin>1 时改用标准 VB 在 t0=-0.5 处的值——两种情况都在返回值里注明来源。
    """
    span = max(amax - amin, 1e-6)
    if amin <= 1.0:
        l1 = 0.30 * linf
    else:
        l1 = linf * (1.0 - math.exp(-k * (amin + 0.5)))
    l2 = l1 + (linf - l1) * (1.0 - math.exp(-k * span))
    return round(l1, 2), round(l2, 2)


def per_recruit_biomass(linf: float, k: float, t0: float, m: float,
                        lw_a: float, lw_b: float, *, max_age: int = 60) -> float:
    """未捕捞时「一个补充量折成的总生物量」（吨/个体）。

    直接算 Σ_a e^(−M·a)·W(a)，W(a)=a_w·L(a)^b，L(a) 用 von Bertalanffy。
    比「SPR0 取个常数」可靠：常数在补充年龄为 0 岁（模板就是 Amin=0）时
    会把 R0 推高十来个数量级，因为 W(0 岁) 几乎是 0。
    """
    tot = 0.0
    for a in range(max_age + 1):
        la = linf * (1.0 - math.exp(-k * (a - t0)))
        if la <= 0:
            continue
        tot += math.exp(-m * a) * lw_a * la ** lw_b
    return tot / 1e6          # a 是 cm-克 口径，g → t


def calibrate_r0(mean_catch: float, m: float, lw_a: float | None, lw_b: float | None,
                 linf: float, k: float, t0: float, *, b0_factor: float = 4.0) -> tuple[float, float]:
    """按渔获量级给 R0 初值。返回 (R0, B0)。

    近似写在返回值旁边，调用方要把它写进 provenance：
      · B0 ≈ b0_factor·mean_catch/M —— 假设这段渔获史的平均水平接近 MSY
        （Schaefer：MSY ≈ M·B0/4，反过来 B0 ≈ 4·MSY/M）
      · 每补充量生物量按 per_recruit_biomass() 数值积分，不套常数
    """
    if mean_catch <= 0 or m <= 0 or linf <= 0 or k <= 0:
        return float("nan"), float("nan")
    b0 = b0_factor * mean_catch / m
    if lw_a and lw_b:
        per_rec = per_recruit_biomass(linf, k, t0, m, lw_a, lw_b)
    else:
        per_rec = 0.0
    if per_rec <= 0:
        # 没有体重参数就没法把生物量折成个体数。给一个明确的失败，不硬猜。
        return float("nan"), b0
    return b0 / per_rec, b0


def _fmt(v: float) -> str:
    if v is None:
        return "0"
    if abs(v) >= 1e4 or (v != 0 and abs(v) < 1e-3):
        return f"{v:.6g}"
    return f"{v:.6f}".rstrip("0").rstrip(".") or "0"


def _set_row(line: str, init: float, *, lo: float | None = None, hi: float | None = None,
             prior: float | None = None) -> str | None:
    """改一行参数的 LO/HI/INIT/PRIOR，保留其余列（相位、先验类型、时变设定）。

    保留相位是有意的：M 与成熟在模板里是 phase<0（固定），生长是估的。
    这里只换数值，不改「估不估」——那是模型设定，不是生物学参数。
    """
    head, sep, tail = line.partition("#")
    toks = head.split()
    if len(toks) < 4:
        return None
    cur_lo, cur_hi = _num(toks[0]), _num(toks[1])
    lo = cur_lo if lo is None else lo
    hi = cur_hi if hi is None else hi
    if lo is not None and init < lo:
        lo = round(init * 0.5, 6)
    if hi is not None and init > hi:
        hi = round(init * 2.0, 6)
    toks[0], toks[1], toks[2] = _fmt(lo), _fmt(hi), _fmt(init)
    if prior is not None:
        toks[3] = _fmt(prior)
    return " ".join(f"{t:>12}" for t in toks) + " " + sep + tail


def apply(control_path: Path | str, bio: dict[str, float], *, mean_catch: float | None = None,
          extra: dict[str, Any] | None = None) -> dict[str, Any]:
    """把生物学先验写进 control.ss。返回改动清单（供 input_provenance 用）。

    bio 里没有的键就**不动**那个参数——不拿模板值冒充、也不编一个。
    """
    p = Path(control_path)
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    setup = read_setup(lines)
    extra = extra or {}
    t0 = float(bio.get("t0") or 0.0)

    linf, k = _num(bio.get("linf")), _num(bio.get("k"))
    want: dict[str, tuple[float, dict[str, Any]]] = {}

    if linf and k:
        l1, l2 = growth_lengths(linf, k, t0, setup["amin"], setup["amax"])
        want["l1"] = (l1, {"from": "Linf/K/t0", "amin": setup["amin"], "amax": setup["amax"]})
        want["l2"] = (l2, {"from": "Linf/K/t0"})
    for key in ("m", "k", "l50", "lw_a", "lw_b"):
        v = _num(bio.get(key))
        if v is not None:
            want[key] = (v, {})

    changed: list[dict[str, Any]] = []
    for i, ln in enumerate(lines):
        m = _TAG.search(ln)
        if not m:
            continue
        name = m.group(1)
        for fem, mal, key in _FEM_MAL:
            if name not in (fem, mal) or key not in want:
                continue
            val, info = want[key]
            # 男女同值：FishBase 给的是不分性别的中位数，没有理由给雄性编另一条曲线。
            new = _set_row(ln, val, prior=val)
            if new is None:
                continue
            lines[i] = new
            changed.append({"param": name, "key": key, "value": round(val, 4), **info,
                            "was": _num(ln.split("#")[0].split()[2])})
        for one, key in _ONE:
            if name != one or key not in want:
                continue
            val, info = want[key]
            lines[i] = _set_row(ln, val, prior=val) or ln
            changed.append({"param": name, "key": key, "value": round(val, 4), **info,
                            "was": _num(ln.split("#")[0].split()[2])})

    r0_note = {}
    if mean_catch and linf and k:
        r0, b0 = calibrate_r0(mean_catch, _num(bio.get("m")) or 0.2,
                              _num(bio.get("lw_a")), _num(bio.get("lw_b")),
                              linf, k, t0)
        if r0 == r0 and r0 > 1:
            ln_r0 = math.log(r0)
            for i, ln in enumerate(lines):
                m = _TAG.search(ln)
                if not m or m.group(1) != "SR_LN(R0)":
                    continue
                new = _set_row(ln, ln_r0, lo=max(ln_r0 - 3.0, 0.1), hi=ln_r0 + 3.0)
                if new:
                    lines[i] = new
                    r0_note = {
                        "R0": float(f"{r0:.4g}"), "ln_R0": round(ln_r0, 4),
                        "B0_rough_t": float(f"{b0:.4g}"),
                        "mean_catch": float(f"{mean_catch:.4g}"),
                        "assumption": ("B0≈4·均渔获/M（设这段渔获史接近 MSY）；"
                                       "每补充量生物量按 Σ e^(-Ma)·W(a) 数值积分。"
                                       "只用于定初值，SR_LN(R0) 仍由数据估（phase 1）。"),
                        "was_ln_R0": _num(ln.split("#")[0].split()[2]),
                    }
                break

    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"biology": changed, "r0": r0_note, "t0": t0,
            "amin": setup["amin"], "amax": setup["amax"]}
