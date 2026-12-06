# -*- coding: utf-8 -*-
"""输入契约的执行层：把「某模型要什么数据」变成开跑前就能失败的检查。

为什么要有这个文件：
  `registry/input_contracts.yaml` 是声明，这里是执行。没有执行层，声明就只是
  文档——而文档不会在用户把吨填成千克的时候拦住他。

  两次真实事故都是这么发生的：
    · sporc 渔获按 kg 传（内部是千吨）→ singular convergence，报「不收敛」；
    · rceattle 渔获按 kg 传（内部是吨）→ 40 年 F 顶在上界，报「参数贴界」。
  两个模型都跑了、都产出了数、诊断都说了实话，但**没有一处**在开跑前问过
  「你这份表填的是哪个单位」。契约层补的就是这一问。

设计上的三条取舍：
  1. 列名不在这里定义。别名表在 `agent/shaper.py`（YEAR_ALIASES 等），这里只
     引用。两处各写一份，迟早漂移成两套——那正是这套系统最容易出的错。
  2. 阻断项要少。只有「给错了必然得出错结论」的才 block（缺必需列、年份重复、
     单位不在允许集里）。年数偏少、对比度偏低这类是「结论要打折」，只 warn：
     模型自己会诊断，契约层不替它下科学结论。
  3. 查不动就放行。文件读不了、编码怪、没有表头，一律交给下游报——契约层的
     职责是拦住「明确的错」，不是把所有不确定都变成拒绝。
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Any

import yaml

from agent import shaper

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "registry" / "input_contracts.yaml"

# 角色的列 → shaper 里的别名组。键名必须与 input_contracts.yaml 的 roles.*.keys 对齐。
_KEY_ALIASES: dict[str, set[str]] = {
    "year": shaper.YEAR_ALIASES,
    "catch": shaper.CATCH_ALIASES,
    "index": shaper.INDEX_ALIASES,
    "length": shaper.LENGTH_ALIASES,
    "count": shaper.COUNT_ALIASES,
    "mean_length": shaper.MEAN_LEN_ALIASES,
    "sample_size": shaper.SAMPLE_ALIASES,
    "age": shaper.AGE_ALIASES,
    # 逐龄渔获的「数量」列。XSA 这类模型要的是**尾数**，写成 catch 也对，
    # 但用户手里常常是从组成表直接转过来的 n/count。两者都认。
    "catch_numbers": shaper.CATCH_ALIASES | shaper.COUNT_ALIASES,
    "lon": shaper.LON_ALIASES,
    "lat": shaper.LAT_ALIASES,
    # 空间模型的响应值：密度/生物量/CPUE/每网渔获都可能，纯数值列名也收
    "value": (shaper.INDEX_ALIASES | shaper.CATCH_ALIASES
              | {"value", "obs", "observation", "观测值", "值", "数值"}),
}

# 中文名，用于报错时说人话（「缺 year 列」不如「缺年份列」）
_KEY_ZH = {
    "year": "年份", "catch": "渔获", "index": "指数", "length": "体长",
    "count": "尾数", "mean_length": "平均体长", "sample_size": "样本量",
    "age": "年龄", "catch_numbers": "渔获数量", "lon": "经度", "lat": "纬度",
    "value": "观测值",
}


@functools.lru_cache(maxsize=1)
def load() -> dict[str, Any]:
    if not CONTRACT_PATH.exists():
        return {}
    return yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8")) or {}


def role_def(name: str) -> dict[str, Any]:
    return ((load().get("roles") or {}).get(name)) or {}


def model_spec(model_id: str) -> dict[str, Any] | None:
    return ((load().get("models") or {}).get(model_id))


def required(model_id: str) -> list[str]:
    return list((model_spec(model_id) or {}).get("requires") or [])


def optional(model_id: str) -> list[str]:
    """给了就更好、不给也能跑的数据项。

    区分必需与可选很重要：`jabba` 有 CPUE 时拟合更稳，但只给渔获也能跑出结果。
    把它写进 requires，契约层就会在用户只给渔获时拦下一条本来能跑的请求。
    """
    return list((model_spec(model_id) or {}).get("optional") or [])


def min_years(model_id: str) -> int:
    spec = model_spec(model_id) or {}
    default = ((load().get("defaults") or {}).get("min_years")) or 10
    return int(spec.get("min_years") or default)


def unit_spec(model_id: str) -> dict[str, Any]:
    return (model_spec(model_id) or {}).get("unit") or {}


def known(model_id: str) -> bool:
    return model_spec(model_id) is not None


# ---------------------------------------------------------------- 读表

def _read_table(path: Path) -> tuple[list[str], list[list[str]]] | None:
    """读表头与数据行。读不动返回 None（交给下游报，不在这里拒绝）。"""
    try:
        from core.data_probe import _read_rows
        headers, rows = _read_rows(path)
        return ([str(h) for h in headers], [[str(c) for c in r] for r in rows])
    except Exception:
        return None


def _col_index(headers: list[str], key: str) -> int | None:
    aliases = _KEY_ALIASES.get(key) or set()
    norm = [shaper._norm(h) for h in headers]
    for i, h in enumerate(norm):
        if h in {shaper._norm(a) for a in aliases}:
            return i
    return None


def _as_num(raw: str) -> float | None:
    try:
        return float(str(raw).strip().replace(",", ""))
    except (TypeError, ValueError):
        return None


def _as_year(raw: str) -> int | None:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        v = float(s.replace(",", ""))
    except ValueError:
        # "2010-01-01" 这类整串日期
        head = s[:4]
        return int(head) if head.isdigit() else None
    if not (v == int(v)):
        return None
    y = int(v)
    return y if 1800 <= y <= 2200 else None


# ---------------------------------------------------------------- 检查

def _issue(rule: str, severity: str, message: str, where: str = "") -> dict[str, Any]:
    """severity: block（不给跑）| warn（能跑，但结论要打折）"""
    return {"rule": rule, "severity": severity, "message": message, "where": where}


def check(model_id: str, files: dict[str, str | None],
          params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """按契约检查这一轮交给模型的表。

    files 的键是**角色名**（catch_series / abundance_index / age_composition …），
    不是 tools.run 的参数名。两者分开：角色是科学语义，参数名是各脚本的行话，
    混用会让「组成表」在某几个模型上被当成渔获。

    返回的每一项都能直接给用户看：说清哪张表、哪一列、该长什么样。
    """
    issues: list[dict[str, Any]] = []
    spec = model_spec(model_id)
    params = params or {}

    # 没登记契约的模型（新增的、或只跑示例的）不拦——契约缺失是仓库的事，不是用户的错
    if spec is None:
        return issues

    need = list(spec.get("requires") or [])

    # 1) 必需角色有没有给
    for role in need:
        if role == "native":
            continue          # 原生格式：给的是目录/dat，存在性由下游查
        if not files.get(role):
            # 只警告不阻断：多数脚本对缺表有自己的处理（例如 rceattle 没有组成表
            # 就固定选择性、照样出报告）。契约层越权拒绝，会让「本来能跑但结论要
            # 打折」的情况变成「跑不起来」——那是另一种失真。
            issues.append(_issue(
                "C01", "warn",
                f"{model_id} 需要{role_def(role).get('zh') or role}，但这一轮没有把对应的表交给它。",
                role))

    # 2) 逐表查列与年份
    years_by_role: dict[str, set[int]] = {}
    for role, path in files.items():
        if not path or role == "native":
            continue
        rdef = role_def(role)
        layout = rdef.get("layout")
        if layout in ("json", "native"):
            continue
        p = Path(path)
        if not p.exists():
            issues.append(_issue("C02", "block", f"表不存在：{p.name}", str(p)))
            continue
        got = _read_table(p)
        if got is None:
            continue          # 读不动就不拦
        headers, rows = got
        if not rows:
            issues.append(_issue("C03", "block", f"{p.name} 只有表头，没有数据行", str(p)))
            continue

        # 2a) 必需列
        idx: dict[str, int] = {}
        missing: list[str] = []
        for key in rdef.get("keys") or []:
            i = _col_index(headers, key)
            if i is None:
                missing.append(_KEY_ZH.get(key, key))
            else:
                idx[key] = i
        if missing:
            issues.append(_issue(
                "C04", "block",
                f"{p.name} 缺{ '、'.join(missing) }列。"
                f"现有列：{ '、'.join(headers[:8]) }{'…' if len(headers) > 8 else '' }",
                str(p)))
            continue

        # 2b) 年份能解析、不重复、年数够
        if "year" in idx:
            ys = [_as_year(r[idx["year"]]) for r in rows if len(r) > idx["year"]]
            parsed = [y for y in ys if y is not None]
            if not parsed:
                issues.append(_issue(
                    "C05", "block",
                    f"{p.name} 的年份列一行都解析不出 4 位年份（示例："
                    f"{rows[0][idx['year']][:12]!r}）", str(p)))
                continue
            years_by_role[role] = set(parsed)
            # 只有「一年一行」的表才谈得上年份重复。年龄/体长组成与带坐标的
            # 逐条记录天然一年多行（每个龄、每个体长档、每个采样点一行），
            # 按一年一行去查会把每一份这样的表都判错——曾经就是这样误拦了 sdmtmb。
            one_row_per_year = not ({"age", "length", "lon", "lat"} & set(idx))
            dup = {y for y in parsed if parsed.count(y) > 1} if one_row_per_year else set()
            if dup:
                sample = "、".join(str(y) for y in sorted(dup)[:5])
                issues.append(_issue(
                    "C06", "block",
                    f"{p.name} 里有重复年份（{sample}）。同一个年份有两条记录，"
                    "模型会取其一或相加——两种都不是你要的，先决定留哪条。",
                    str(p)))
            span = len(set(parsed))
            need_y = min_years(model_id)
            if span < need_y:
                issues.append(_issue(
                    "C07", "warn",
                    f"{p.name} 只有 {span} 个年份（{model_id} 的建议下限是 {need_y}）。"
                    "年数太少时趋势项估不稳，结论要打折。", str(p)))

        # 2e) 空间记录全是正数：δ（delta）模型把观测拆成「遇到率 × 正密度」，
        # 全靠零与非零的比例估第一段。全为正时遇到率被钉在 1，VAST 会直接停:
        # 「Some years and/or categories have 100% encounters」。这不是包坏了，
        # 是数据里没有「没捕到」这件事——而空网本来就是拖网数据的一部分。
        if role == "geo_records" and "value" in idx:
            vals = [_as_num(r[idx["value"]]) for r in rows if len(r) > idx["value"]]
            vals = [v for v in vals if v is not None]
            if vals and min(vals) > 0:
                issues.append(_issue(
                    "C12", "warn",
                    f"{p.name} 里没有一个 0（最小值 {min(vals):g}）。空间模型多半用 "
                    "δ 结构：先估「有没有遇到」，再估遇到时有多大。所有站点都有正值会让"
                    "前者无从估计，VAST 这类模型会直接停掉。空网请记 0，不要删行。",
                    str(p)))
        # 2c) 组成表的年份必须是渔获年份的子集
        align = (spec.get("alignment") or {}).get(role) or {}
        target = align.get("years_subset_of")
        if target and target in years_by_role and role in years_by_role:
            extra = years_by_role[role] - years_by_role[target]
            if extra:
                sample = "、".join(str(y) for y in sorted(extra)[:5])
                issues.append(_issue(
                    "C08", "warn",
                    f"{p.name} 有 {len(extra)} 个年份不在渔获表里（{sample}）。"
                    "这些年份的组成不会被用上——要么渔获缺了年份，要么组成该对齐。",
                    str(p)))

        # 2d) 逐龄渔获被当成「抽样组成」用了。两者都叫 numbers-at-age，
        # 但一份是逐年总渔获（几十万尾），一份是抽样（两三百尾）。模型照单全收，
        # 算出来的绝对生物量就差两三个量级，而它不会报错——只会给出一个
        # 「看起来合理」的错数。判据：各年合计几乎相等 = 抽样的特征。
        if role == "catch_at_age" and "catch_numbers" in idx and "year" in idx:
            tot: dict[int, float] = {}
            for r in rows:
                y = _as_year(r[idx["year"]]) if len(r) > idx["year"] else None
                v = _as_num(r[idx["catch_numbers"]]) if len(r) > idx["catch_numbers"] else None
                if y and v is not None:
                    tot[y] = tot.get(y, 0.0) + v
            vals = [v for v in tot.values() if v > 0]
            if len(vals) >= 3:
                mean = sum(vals) / len(vals)
                spread = (max(vals) - min(vals)) / mean if mean else 0.0
                if spread < 0.05:
                    issues.append(_issue(
                        "C11", "warn",
                        f"{p.name} 每年的尾数合计几乎相同（{mean:,.0f} 尾，最大最小只差 "
                        f"{spread * 100:.1f}%）。这更像一份**抽样组成**，不像逐年总渔获："
                        "模型会把它当绝对渔获量，估出来的生物量会偏小几个量级。"
                        "如果这确实是抽样，请换算成该年的总渔获尾数再给。",
                        str(p)))

    # 2f) 年龄结构模型的选择性靠年龄组成才能估。没有组成时模型会把选择性固定成
    # 一条假设曲线，渔获就没东西约束 F——实测 rceattle 在这种情形下把 40 年的 F
    # 整段顶到上界（「一年把鱼捕光」），sporc 干脆给「没被捕过」的耗竭率。
    # 这不是缺一张「可选」表那么简单：它改变的是**能不能估出 F**，所以单列一条。
    if spec.get("selectivity_needs_comp") and not files.get("age_composition"):
        issues.append(_issue(
            "C13", "warn",
            f"{model_id} 的选择性要吃年龄组成才能估。这一轮没给组成表，它只能把"
            "选择性固定成一条假设曲线，渔获就失去了约束捕捞强度的能力"
            "（实测 F 会整段顶在上界、耗竭率被算成 0 或 1）。给一份 year/age/n 的"
            "组成表，这条就消失。",
            "age_composition"))

    # 2g) 补充-补充关系（SR 函数）。这是第三类「结构假设没说」的错：
    # 两个年龄结构模型的默认都是「平均补充量」——它不承认「亲鱼少 → 补充少」，
    # 于是长年高渔获的序列被压平。同一份已知真值的模拟数据（BH h=0.7、
    # 末期耗竭 0.127）：mean 报 0.357/0.288，差 2.8 倍。报告里没有任何一项
    # 会为此发红——它只会在「耗竭率」那一格上悄悄偏低。
    # 不阻断：mean 是合法模型（短期、低渔获时够用）。但超过 15 年的序列
    # 用它，耗竭率的含义就变了，必须说出来。
    if spec.get("sr_selection") and len(years_by_role.get("catch_series") or ()) >= 15:
        sr = str(params.get("sr_fun") or params.get("sr_model") or "").strip().lower()
        if sr in ("", "0", "mean", "mean_rec"):
            issues.append(_issue(
                "C14", "warn",
                f"{model_id} 现在用的是「平均补充量」（不承认亲鱼量影响补充量）。"
                "这条序列超过 15 年，用它会把衰退压平：同一份真值已知的模拟数据里，"
                "末期耗竭被报成 0.36，真值 0.13。若序列有明显的下降段，"
                "请显式选 Beverton-Holt 或 Ricker 再跑一次。",
                "sr_fun"))

    # 2h) 指数是绝对丰度还是相对 CPUE。这一条不是「格式问题」，它决定的是
    # **能不能定出绝对量级**：声明 absolute 时 q 固定为 1，指数被当作绝对尾数；
    # 声明 relative 时 q 放开估，指数的形状能定住，但绝对量级要靠别的东西。
    # 实测两头的错法完全相反、都不报错：
    #   · 该选 relative 却按 absolute 跑（指数是几百到几千的 CPUE）：模型只能把
    #     种群缩到指数那个量级去配渔获，40 年的 F 整段顶在上界（exp(10)=22030），
    #     末期耗竭率被算成 0.000。
    #   · 选对了 relative，耗竭率也定不住：只换「序列开始前捕没捕过」，同一份
    #     数据末期耗竭率在 0.235–0.362 之间，指数残差不变（见
    #     docs/2026-12-06-rceattle-identifiability.md）。所以这一条要在跑之前说，
    #     不能等报告出来再解释。
    if spec.get("index_scale_choice") and files.get("abundance_index"):
        scale = str(params.get("index_scale") or "").strip().lower()
        if not scale:
            issues.append(_issue(
                "C15", "warn",
                f"{model_id} 没声明指数是**绝对丰度**还是**相对 CPUE**，"
                "模型按默认的绝对处理、把 q 钉在 1。若这份指数其实是相对 CPUE"
                "（几百到几千，不是与资源同量级的尾数），绝对尺度会被锁死："
                "实测 F 整段顶到 22030、末期耗竭率被算成 0.000，而诊断只会说"
                "「参数贴界」。指数是调查/渔业 CPUE 就请选 relative。",
                "abundance_index"))
        elif scale in ("relative", "rel", "cpue", "相对", "相对cpue"):
            issues.append(_issue(
                "C16", "warn",
                f"{model_id} 按**相对指数**跑（q 放开估）。相对指数只约束形状、"
                "不约束绝对量级——但实测比「只差尺度」更糟：**连「降了多少」也定不住**。"
                "同一份数据只换「序列开始前捕没捕过」，末期耗竭率在 0.235–0.362 "
                "之间（跨度 54%），而指数残差全程不变；调查渔具没有年龄组成时"
                "选择性只能固定，跨度能到 69%。所以引用时只能带区间。"
                "要报单点，需要一条绝对锚（绝对丰量指数、已知 B0/SSB0）"
                "或一份调查年龄组成——不是在优化器上再试几次。",
                "abundance_index"))

    # 3) 单位
    uspec = spec.get("unit") or {}
    accepted = uspec.get("accepted")
    # 声明的东西得叫什么名字：体长模型的 --unit 是「cm/mm」，不是「吨」。
    # 措辞错了用户会去查渔获单位，然后发现问题不在那儿。
    what = unit_what(model_id)
    if accepted:
        declared = str(params.get("unit") or "").strip().lower()
        if declared and declared not in {str(a).lower() for a in accepted}:
            issues.append(_issue(
                "C09", "block",
                f"{model_id} 的{what}只能是 { '、'.join(map(str, accepted)) }，"
                f"这一轮给的是「{declared}」。",
                "unit"))
        elif not declared:
            # 说明里可能带 markdown 强调，取第一行并去掉 ** —— 这句话要进用户答复的正文
            note_first = (uspec.get("note") or "").splitlines()[0].replace("**", "").strip()
            issues.append(_issue(
                "C10", "warn",
                f"{model_id} 没有声明{what}，将按它的默认（{uspec.get('canonical')}）理解。"
                + (f"内部约定：{note_first}" if note_first else ""),
                "unit"))

    return issues


def unit_what(model_id: str) -> str:
    """这个模型的 `--unit` 声明的是渔获单位，还是体长单位？

    两种都叫 `--unit`，但差一个量纲。契约层按它要查的数据项判断，
    不按模型名硬编码——新加的体长类模型不用再补一条 if。
    """
    roles = set(required(model_id)) | set(optional(model_id))
    if "length_composition" in roles and "catch_series" not in roles:
        return "体长单位"
    return "渔获单位"


def blocking(issues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [i for i in issues if i.get("severity") == "block"]


def render(issues: list[dict[str, Any]]) -> str:
    """一句话版本，给 Outcome.error / 答复正文用。"""
    if not issues:
        return ""
    head = blocking(issues)
    if head:
        return head[0]["message"] + (f"（另有 {len(issues) - 1} 处）" if len(issues) > 1 else "")
    return issues[0]["message"] + (f"（另有 {len(issues) - 1} 处提示）" if len(issues) > 1 else "")


# ---------------------------------------------------------------- 与 tools.run 的桥

# tools.run 的几个参数 → 契约角色。第一个角色永远吃 `catch` 这个参数：
# 脚本类的「主表」就是它，至于主表是渔获还是体长频率，由模型自己决定。
_PRIMARY_ROLES = ("catch_series", "length_composition", "mean_length",
                  "catch_at_age", "geo_records", "diet_composition", "native")


def files_from_run(model_id: str, *, catch: str | None = None, index: str | None = None,
                   comp: str | None = None, data_dir: str | None = None) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    # 可选角色也要进来：`jabba` 的指数是可选的，给了就得照样查列，否则
    # 「可选的表」永远不受检查——而它一旦填错，结论照样是错的。
    for role in required(model_id) + optional(model_id):
        if role in _PRIMARY_ROLES:
            out[role] = catch or data_dir
        elif role == "abundance_index":
            out[role] = index
        elif role == "age_composition":
            out[role] = comp
    return out
