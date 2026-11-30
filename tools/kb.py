#!/usr/bin/env python3
"""模型知识库查询：把 registry + 选型档案合成一个能查的视图。

为什么要单独一个工具：
  43 个模型的信息分散在两处——`registry/models.yaml`（状态、引擎、许可证）
  和 `library/selection/profiles/*.yaml`（科学问题、数据要求、不适用场景）。
  单看任一文件都答不了「我这份数据该用哪个、为什么」，而两个文件一起看
  需要人肉拼 5 个 YAML。这个工具就是把它们拼起来，且只拼不编——每个字段
  都能指回源文件。

一条纪律：**没实测过的事不许写成实测结论**。这里的可用性分类用规则推导
（角色 + 引擎 + 已记录状态），推导规则全部带依据注释，`--audit` 会检查
43 个模型是否都有归属。凡是「未排期」，终端与页面都写「未尝试」，
不写「装不上」——这两件事的区别就是一整轮返工。

用法：
  python tools/kb.py                      总览（分层 + 覆盖）
  python tools/kb.py show spict           单个模型全档
  python tools/kb.py --tier 2             按数据档位列模型
  python tools/kb.py --question rapid_diagnosis   按科学问题反查
  python tools/kb.py --runnable           只列能真跑的
  python tools/kb.py --audit              分类覆盖自检
  python tools/kb.py --html out/kb.html   生成可浏览页面
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "registry" / "models.yaml"
PROFILES = ROOT / "library" / "selection" / "profiles"
DIMENSIONS = ROOT / "library" / "selection" / "dimensions.yaml"


# --------------------------------------------------------------------------- #
# 可用性分类
#
# 五个类别回答的是不同的问题，不能合并成一个「能/不能」：
#   tested        真跑过，有产物与校验证据
#   env_blocked   真试过，被环境挡住。这个必须能指到证据
#   blocked       真试过、软件装上了、能跑起来，但取不到结论量，需外部条件
#   not_fit_model 不是拟合模型的条目（接口/数据源/决策树），"跑通"对它无意义
#   native_build  是拟合模型，但要 ADMB / 独立二进制 / 桌面程序，安装成本高
#   not_scheduled 是拟合模型，纯 R/TMB 理论上可装，但**没排期、没试过**
#
# native_build 与 not_scheduled 的界线来自 registry 的 engine 字段，那字段是
# 核实过的；两者都**不是**「装不上」的证据，区别只在预估成本。
#
# blocked 与 native_build 的界线更容易被抹平：前者已经装好、已经跑出中间产物，
# 卡的是「结果拿不到」，后者连装都没装。把 blocked 混进「未排期」，等于说
# 「还没试过」——那是把已经花掉的排查成本抹掉，也会让下一步（补参数 vs 装软件）
# 看起来是同一件事。
# --------------------------------------------------------------------------- #
AVAILABILITY = {
    "tested": ("已实测跑通", "有产物、有校验、可复现"),
    "env_blocked": ("实测被环境挡住", "试过且失败，原因已定位"),
    "blocked": ("实测卡住", "装好能跑，但取不到结论量"),
    "not_fit_model": ("非拟合模型", "角色决定，无需「跑通」"),
    "param_module": ("参数估算模块", "能跑，但不单独产出资源状态"),
    "native_build": ("未排期·需本地编译", "ADMB/独立二进制/桌面程序，未尝试"),
    "not_scheduled": ("未排期", "纯 R/TMB 包，未尝试"),
    "dropped": ("已决定不跑", "算过账不划算；理由与重启条件见 drop_reason"),
}

# --------------------------------------------------------------------------- #
# 展示用的四张表。
#
# 为什么要从代码里提出来：新增一个分桶时，这四处（总览顺序、档位表列、单档标记、
# HTML 徽标与筛选片）各自硬编码一份桶名，漏改任何一处都不会报错——
# 轻则某个桶在页面上消失，重则档位表两列加起来不等于该档总数（2026-11-30 就
# 撞上过：参数模块那 2 条一直没进档位表，T2 显示 7 而实际 9）。
# 提出来以后，tests/test_kb_display.py 能直接断言「四张表都覆盖了 AVAILABILITY」。
# --------------------------------------------------------------------------- #
BUCKET_ORDER = ["tested", "env_blocked", "blocked", "dropped", "param_module",
                "not_scheduled", "native_build", "not_fit_model"]

BUCKET_MARK = {"tested": "✓", "env_blocked": "×", "blocked": "!", "dropped": "d",
               "not_fit_model": "—", "param_module": "P", "native_build": "·",
               "not_scheduled": "·"}

BUCKET_BADGE = {"tested": "ok", "env_blocked": "bad", "blocked": "warn",
                "not_fit_model": "mute", "dropped": "mute", "param_module": "mute",
                "native_build": "warn", "not_scheduled": "warn"}

# (表头, 归入这一列的桶, 列宽)。各列互不重叠且并起来等于全部桶，
# 这样「每档各列之和 == 该档总数」才成立。
TIER_COLUMNS = [
    ("可跑", ("tested",), 5),
    ("阻塞", ("env_blocked", "blocked"), 5),
    ("已弃", ("dropped",), 5),
    ("参模", ("param_module",), 5),
    ("未排", ("not_scheduled", "native_build"), 5),
    ("非拟合", ("not_fit_model",), 7),
]

# 这几个模型的 engine 字段同时写了 R 路径与历史二进制路径，字面会命中
# NATIVE_HINTS 里的「独立程序」。但它们的 R 路径是真实存在的（XSA 走 FLR，
# 也有 stockassessment 生态里的实现），按「需编译」归类会把可做的工作藏起来。
R_PATH_OVERRIDE = {"xsa": "R (FLR) 路径，未尝试"}

# 环境阻塞的模型与依据。这四条来自 registry 的 environment_pending，
# 具体原因是 docs/v0.1-status.md §12 记录的 JAGS 安装失败
# （conda-forge 无 win-64 版 jim，源码构建被环境拦住）。
# 2026-11-28：JAGS 装好了（D:/JAGS，5.0），rjags 与 R2jags 已编译进项目私有库，
# 并用一个最小模型实测出后验（mu≈3.05 对真值 3，Rhat 0.998）。
# 所以原先记在这里的四条「JAGS 装不上」全部失效——环境不再是阻塞项。
# 这个字典刻意留空而不是删掉：留着才能一眼看出「这一类现在没有成员」，
# 而删掉只会让人以为从来没有过这个问题。
ENV_BLOCKED: dict[str, str] = {}

# 但环境就绪不等于能跑：这三条各自还需要装 R 包、写适配器、做校验。
# 它们现在的正确归类是「未排期」，不是「被环境挡住」——把这两件事混说，
# 会让下一步该做什么变得看不清（前者要写代码，后者要装软件）。
JAGS_READY = {
    "cmsypp": "JAGS 已就绪；未写适配器（bsm 分支需要单独的输入契约）",
    "jabba": "JAGS 已就绪；未写适配器（要 JABBA 包与 Schaefer/ Fox 先验设定）",
    "lbb": "JAGS 已就绪；未写适配器（社区实现分散，需要先定用哪一份）",
}

# registry 的 execution_status=blocked 的条目，与依据。
# 与 ENV_BLOCKED 分开的理由：那一条讲「装不上」，这一条讲「装上了但结不出来」，
# 下一步动作不同（前者找软件，后者补模型设定），混说会让人以为还没装。
BLOCKED: dict[str, str] = {
    "gadget3": "已装能跑；hist_* 全为 0，report 取不出",
}

# 角色 → 是否需要「跑通」这个动作
NON_FIT_ROLES = {"interface", "data_source", "decision_support", "assessment_interface"}

# 引擎里出现这些字样 → 需要本地编译或独立程序
NATIVE_HINTS = (
    "ADMB", "ADOL-C", "独立可执行", "独立程序", "桌面", "C++", "AUTODIF",
)


def load_registry() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    return {m["model_id"]: m for m in data["models"]}


def load_profiles() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in sorted(PROFILES.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for prof in data.get("profiles") or []:
            prof["_file"] = path.name
            prof["_group"] = data.get("group")
            out[prof["model_id"]] = prof
    return out


def load_dimensions() -> dict[str, dict[str, str]]:
    data = yaml.safe_load(DIMENSIONS.read_text(encoding="utf-8"))
    qs = {q["id"]: q["label"] for q in data["questions"]}
    ds = {d["id"]: d["label"] for d in data["data_items"]}
    return {"questions": qs, "data_items": ds}


def classify(model_id: str, reg: dict[str, Any]) -> tuple[str, str]:
    """返回 (类别, 依据)。依据必须能被复查，不能只写「未测试」。"""
    status = reg.get("execution_status")
    role = reg.get("role") or ""
    engine = str(reg.get("engine") or "")

    # 参数估算模块即便跑通了，也不该并进「已实测跑通」：它产出的仍是
    # 生长/死亡/选择性参数，不是资源状态。所以先判角色再判状态。
    # 2026-11-30 改：tropfishr / mlz 跑通后一度落进 tested，可用性表上
    # 与评估模型长得一模一样，「跑通 = 能做评估」的误读就是这么来的。
    if status == "runs_example" and role == "estimation_module":
        return ("param_module",
                f"已实测跑通（{reg.get('validation_status')}），但产出是参数不是资源状态")

    if status == "runs_example":
        return "tested", f"{reg.get('validation_status')}"

    if model_id in ENV_BLOCKED:
        return "env_blocked", ENV_BLOCKED[model_id]

    # 装好了、跑起来了、但结不出结论量：这一类必须自己一格，不能并进「未排期」
    if status == "blocked":
        return "blocked", BLOCKED.get(model_id, "registry 标为 blocked，依据见 notes")

    # 主动放弃的，先于角色判断返回。反过来的话 fishpath / frdc_toolbox 这类
    # 会先落进 not_fit_model——那读起来像「角色决定不用跑」，而实际结论是
    # 「我们判断过、算过成本、不做了」。两种说法对下一步的含义完全不同。
    if status == "dropped":
        reason = (reg.get("drop_reason") or {}).get("reason") or "已放弃，理由见 notes"
        return "dropped", reason

    # 环境已就绪、只差适配器：归类到「未排期」，但理由要说清是缺代码不是缺软件
    if model_id in JAGS_READY:
        return "not_scheduled", JAGS_READY[model_id]

    # 参数估算模块：能装能跑，但产出是「生长/死亡/选择性参数」，不是资源状态。
    # 把它和评估模型混在一句「能跑/不能跑」里，会让人以为跑通了就等于能做评估。
    if role == "estimation_module":
        if any(h in engine for h in NATIVE_HINTS):
            return "native_build", f"参数模块，引擎 {engine}"
        return "param_module", f"{engine}"

    if role in NON_FIT_ROLES:
        return "not_fit_model", f"角色 {role}"

    if model_id in R_PATH_OVERRIDE:
        return "not_scheduled", R_PATH_OVERRIDE[model_id]

    if any(h in engine for h in NATIVE_HINTS):
        return "native_build", f"引擎 {engine}"

    return "not_scheduled", f"引擎 {engine or '未知'}"


# --------------------------------------------------------------------------- #
# 数据档位
#
# 档位不是模型分类，是**用户数据状态的分类**。同档的模型互为备选，跨档不互为
# 备选——这正是选型要判的第一件事。判据只看 essential（少了就必跑不了），
# recommended 不影响档位。
# --------------------------------------------------------------------------- #
TIER_DEFS = [
    (0, "只有渔获 + 先验", {"catch_series", "stock_recruit_prior", "natural_mortality",
                          "depletion_prior", "maturity_selectivity", "growth_params"}),
    (1, "渔获 + 丰度指数", {"catch_series", "abundance_index", "abundance_index_multi",
                         "natural_mortality", "depletion_prior", "growth_params"}),
    (2, "渔获 + 体长组成", {"catch_series", "length_composition", "growth_params",
                        "natural_mortality", "maturity_selectivity"}),
    (3, "渔获 + 年龄组成 + 指数", {"catch_series", "age_composition", "abundance_index",
                              "abundance_index_multi", "natural_mortality",
                              "maturity_selectivity", "growth_params", "catch_at_age"}),
]


def tier_of(prof: dict[str, Any]) -> tuple[int, str]:
    """按 essential 判定最低数据档位。"""
    items = {it["id"] for it in (prof.get("data_requirements") or {}).get("essential") or []}
    if not items:
        return 9, "无需序列数据"

    if {"spatial_effort", "diet_composition", "environmental_covariate"} & items:
        return 4, "空间 / 生态 / 环境"
    if "existing_assessment" in items:
        return 8, "已有评估结果"
    if "length_composition" in items or "tagging_data" in items:
        return 2, "渔获 + 体长组成"
    if {"age_composition", "catch_at_age"} & items:
        return 3, "渔获 + 年龄组成 + 指数"
    if {"abundance_index", "abundance_index_multi"} & items:
        return 1, "渔获 + 丰度指数"
    return 0, "只有渔获 + 先验"


def merge() -> list[dict[str, Any]]:
    reg = load_registry()
    profs = load_profiles()
    dims = load_dimensions()
    rows: list[dict[str, Any]] = []

    for mid, r in reg.items():
        p = profs.get(mid) or {}
        tier, tier_label = tier_of(p)
        bucket, why = classify(mid, r)
        req = p.get("data_requirements") or {}
        scope = p.get("scope") or {}

        # 能直接回答的问题（level=primary）与连带产出
        primary = [(q["id"], q.get("outputs") or [])
                   for q in (p.get("questions") or []) if q.get("level") == "primary"]
        secondary = [q["id"] for q in (p.get("questions") or [])
                     if q.get("level") == "secondary"]
        unsupported = [q["id"] for q in (p.get("questions") or [])
                       if q.get("level") == "not_supported"]

        rows.append({
            "model_id": mid,
            "name": r.get("name"),
            "name_zh": r.get("name_zh"),
            "role": r.get("role"),
            "family": r.get("family"),
            "engine": r.get("engine"),
            "bucket": bucket,
            "bucket_label": AVAILABILITY[bucket][0],
            "bucket_why": why,
            "validation": r.get("validation_status"),
            "execution": r.get("execution_status"),
            "confidence": p.get("confidence"),
            "provenance": p.get("provenance"),
            "tier": tier,
            "tier_label": tier_label,
            "primary": [{"id": qid, "label": dims["questions"].get(qid, qid),
                         "outputs": outs} for qid, outs in primary],
            "secondary": [{"id": qid, "label": dims["questions"].get(qid, qid)}
                          for qid in secondary],
            "unsupported": [{"id": qid, "label": dims["questions"].get(qid, qid)}
                            for qid in unsupported],
            "essential": [{"id": it["id"], "label": dims["data_items"].get(it["id"], it["id"]),
                           "min_years": it.get("min_years"), "quality": it.get("quality")}
                          for it in req.get("essential") or []],
            "recommended": [{"id": it["id"], "label": dims["data_items"].get(it["id"], it["id"])}
                            for it in req.get("recommended") or []],
            "scope": scope.get("statement"),
            "not_suitable": scope.get("not_suitable_for") or [],
            "typical_use": scope.get("typical_use") or [],
            "assumptions": p.get("assumptions") or [],
            "caveats": p.get("caveats") or [],
            "evidence_count": len(p.get("evidence") or []),
            "notes": (r.get("notes") or "").strip(),
            "profile_file": p.get("_file"),
        })
    return rows


# --------------------------------------------------------------------------- #
# 终端输出
# --------------------------------------------------------------------------- #
def _w(s: str, width: int) -> str:
    """按显示宽度截断（中文占 2 列）。"""
    out, used = "", 0
    for ch in s:
        cw = 2 if "\u4e00" <= ch <= "\u9fff" or ch in "，。、；：（）—…" else 1
        if used + cw > width:
            break
        out += ch
        used += cw
    return out + " " * (width - used)


def overview(rows: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    total = len(rows)
    lines.append(f"模型知识库 · 共 {total} 条")
    lines.append("")

    # 分层
    order = BUCKET_ORDER
    for key in order:
        items = [r for r in rows if r["bucket"] == key]
        label, desc = AVAILABILITY[key]
        lines.append(f"  {label:<14} {len(items):>2} 条   {desc}")
        for r in sorted(items, key=lambda x: x["model_id"]):
            lines.append(f"      {r['model_id']:<18} {_w(r['bucket_why'], 44)}")
        lines.append("")

    # 角色分解——这一层是「别拿接口当模型」的护栏
    lines.append("  按角色：")
    by_role: dict[str, list[str]] = {}
    for r in rows:
        by_role.setdefault(r["role"] or "?", []).append(r["model_id"])
    for role, ids in sorted(by_role.items(), key=lambda kv: -len(kv[1])):
        lines.append(f"      {role:<22} {len(ids):>2}  {', '.join(sorted(ids)[:6])}"
                     + (" …" if len(ids) > 6 else ""))
    lines.append("")

    # 档位覆盖——这是「按数据选模型」的地基
    lines.append("  数据档位 × 可执行性：")
    header = f"      {'档':<4}{'数据状态':<24}"
    header += "".join(f"{label:>{w}}" for label, _, w in TIER_COLUMNS)
    lines.append(header)
    for tier in sorted({r["tier"] for r in rows}):
        sub = [r for r in rows if r["tier"] == tier]
        line = f"      T{tier:<3}{_w(sub[0]['tier_label'], 24)}"
        for _, buckets, w in TIER_COLUMNS:
            line += f"{sum(1 for r in sub if r['bucket'] in buckets):>{w}}"
        lines.append(line)
    return "\n".join(lines)


def show_one(row: dict[str, Any]) -> str:
    L: list[str] = []
    L.append(f"{row['model_id']}  ·  {row.get('name_zh') or ''}")
    L.append(f"{row.get('name') or ''}")
    L.append("=" * 74)
    L.append(f"角色      {row['role']}   家族 {row['family']}   引擎 {row['engine']}")
    L.append(f"状态      {row['bucket_label']}（{row['bucket_why']}）")
    L.append(f"验证等级  {row['validation'] or '—'}   档案置信度 {row['confidence'] or '—'}"
             f"   证据 {row['evidence_count']} 条")
    L.append(f"数据档位  T{row['tier']} {row['tier_label']}")
    L.append("")

    L.append("能回答什么")
    for q in row["primary"]:
        outs = "、".join(q["outputs"]) if q["outputs"] else "—"
        L.append(f"  ✓ {q['label']}  →  {outs}")
    for q in row["secondary"]:
        L.append(f"  ~ {q['label']}（有条件）")
    if row["unsupported"]:
        L.append(f"  ✗ 不支持：{ '、'.join(q['label'] for q in row['unsupported'][:5]) }"
                 + (" …" if len(row["unsupported"]) > 5 else ""))
    L.append("")

    L.append("最少需要什么数据")
    for it in row["essential"]:
        yrs = f"≥{it['min_years']} 年" if it.get("min_years") else "—"
        L.append(f"  · {it['label']:<16} {yrs:<9} {it.get('quality') or ''}")
    if row["recommended"]:
        L.append(f"  建议补充：{'、'.join(it['label'] for it in row['recommended'])}")
    L.append("")

    if row["scope"]:
        L.append("适用边界")
        for ln in re.findall(r".{1,66}[，。；]|.{1,66}$", row["scope"]):
            L.append(f"  {ln}")
        for t in row["typical_use"][:4]:
            L.append(f"  · 典型用途：{t}")
        for t in row["not_suitable"][:5]:
            L.append(f"  · 不适用：{t}")
        L.append("")

    if row["caveats"]:
        L.append("已知坑（引用结论前必须读）")
        for c in row["caveats"][:6]:
            txt = c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)
            L.append(f"  ! {txt}")
        L.append("")

    if row["notes"]:
        L.append("台账备注")
        for ln in re.findall(r".{1,66}[，。；]|.{1,66}$", row["notes"]):
            L.append(f"  {ln}")
    return "\n".join(L)


def by_tier(rows: list[dict[str, Any]], tier: int) -> str:
    sub = sorted([r for r in rows if r["tier"] == tier], key=lambda r: r["model_id"])
    L = [f"T{tier} · {sub[0]['tier_label'] if sub else ''}（{len(sub)} 个）", "=" * 74]
    for r in sub:
        mark = BUCKET_MARK[r["bucket"]]
        qs = "、".join(q["label"] for q in r["primary"][:2]) or "—"
        L.append(f"  {mark} {r['model_id']:<18} {_w(qs, 34)} {r['bucket_label']}")
    L.append("")
    L.append("  ✓ 能跑   ! 装好但结不出   × 被环境挡住   d 已决定不跑   · 未排期   — 非拟合模型")
    return "\n".join(L)


def by_question(rows: list[dict[str, Any]], qid: str) -> str:
    hit = [r for r in rows if any(q["id"] == qid for q in r["primary"])]
    L = [f"能直接回答「{qid}」的模型：{len(hit)} 个", "=" * 74]
    for r in sorted(hit, key=lambda r: (r["bucket"] != "tested", r["model_id"])):
        outputs = next((q["outputs"] for q in r["primary"] if q["id"] == qid), [])
        L.append(f"  {r['model_id']:<18} T{r['tier']}  {r['bucket_label']:<14} "
                 f"{'、'.join(outputs) or '—'}")
    return "\n".join(L)


def audit(rows: list[dict[str, Any]]) -> int:
    problems: list[str] = []
    for r in rows:
        if not r["profile_file"]:
            problems.append(f"{r['model_id']}: 在 registry 里但没有选型档案")
        if r["confidence"] not in ("high", "medium", "low"):
            problems.append(f"{r['model_id']}: 置信度缺失或非法（{r['confidence']}）")
        if r["bucket"] == "tested" and r["validation"] == "not_tested":
            problems.append(f"{r['model_id']}: 标成已跑通但验证等级是 not_tested")
        if r["bucket"] == "tested" and r["provenance"] != "tested_here":
            problems.append(f"{r['model_id']}: 标成已跑通但档案 provenance 不是 tested_here")
        # 参数估算模块跑通后仍然归在 param_module（不并进 tested），
        # 此时 provenance=tested_here 与 execution_status=runs_example 是自洽的，
        # 不能按「台账状态不是 runs_example」判它矛盾。
        proven_here = r["provenance"] == "tested_here"
        param_ran = r["bucket"] == "param_module" and r.get("execution") == "runs_example"
        if r["bucket"] != "tested" and proven_here and not param_ran:
            problems.append(f"{r['model_id']}: 档案说实测过但台账状态不是 runs_example")

    print(f"检查 {len(rows)} 条")
    if problems:
        print(f"发现 {len(problems)} 处不一致：")
        for p in problems:
            print("  ✗", p)
        return 1
    print("全部一致：每条都有档案、置信度合法、状态与 provenance 互不矛盾")
    return 0


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #
def build_html(rows: list[dict[str, Any]]) -> str:
    e = html.escape

    def card(r: dict[str, Any]) -> str:
        badge = BUCKET_BADGE[r["bucket"]]
        qs = "".join(
            f'<li><b>{e(q["label"])}</b><span>{e("、".join(q["outputs"]) or "—")}</span></li>'
            for q in r["primary"][:5]
        ) or '<li class="mute">—</li>'
        ess = "".join(
            f'<li><b>{e(it["label"])}</b><span>{e(("≥%d 年" % it["min_years"]) if it.get("min_years") else "—")}</span></li>'
            for it in r["essential"][:5]
        ) or '<li class="mute">—</li>'
        # 不适用场景只放第一条。它是防误用的最短路径——比「能回答什么」
        # 更容易被跳过，而错用模型往往就错在没看这一段。
        avoid = ""
        if r["not_suitable"]:
            avoid = (f'<p class="avoid"><b>不适用</b>{e(r["not_suitable"][0])}</p>')
        return f"""
<article class="c" data-b="{r['bucket']}" data-t="{r['tier']}" data-q="{' '.join(q['id'] for q in r['primary'])}">
  <header>
    <div class="cid">{e(r['model_id'])}</div>
    <div class="cn">{e(r.get('name_zh') or '')}</div>
    <span class="bg {badge}">{e(r['bucket_label'])}</span>
  </header>
  <p class="why">{e(r['bucket_why'])}</p>
  <div class="cols">
    <div><h4>能直接回答</h4><ul>{qs}</ul></div>
    <div><h4>最少需要</h4><ul>{ess}</ul></div>
  </div>
  {avoid}
  <footer>T{r['tier']} · {e(r['tier_label'])} · 置信 {e(r['confidence'] or '—')} · {e(r['role'] or '')}</footer>
</article>"""

    counts = {k: sum(1 for r in rows if r["bucket"] == k) for k in AVAILABILITY}
    chips = "".join(
        f'<button class="chip" data-f="{k}">{e(AVAILABILITY[k][0])} {counts[k]}</button>'
        for k in BUCKET_ORDER
    )
    tiers = "".join(
        f'<button class="chip" data-f="t{t}">T{t}</button>'
        for t in sorted({r["tier"] for r in rows})
    )
    cards = "".join(card(r) for r in sorted(rows, key=lambda r: (r["tier"], r["model_id"])))

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>模型知识库 · FishAssessHub</title>
<style>
:root{{--bg:#faf8f3;--panel:#fff;--ink:#1c1a17;--ink2:#4a453d;--ink3:#8b8378;
--line:#e8e3d8;--ok:#1f7a4d;--bad:#b3402f;--warn:#9a6b12}}
*{{box-sizing:border-box}}
body{{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.65 -apple-system,"Segoe UI","Noto Sans SC",sans-serif}}
.wrap{{max-width:1080px;margin:0 auto;padding:44px 26px 80px}}
h1{{font-size:26px;margin:0 0 6px;letter-spacing:-.01em}}
.sub{{color:var(--ink3);font-size:13.5px;margin:0 0 26px}}
.bar{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:22px;position:sticky;top:0;
background:var(--bg);padding:10px 0;z-index:2;border-bottom:1px solid var(--line)}}
.chip{{border:1px solid var(--line);background:var(--panel);color:var(--ink2);
padding:6px 13px;border-radius:20px;font-size:13px;cursor:pointer;font-family:inherit}}
.chip:hover{{border-color:var(--ink3)}}
.chip.on{{background:var(--ink);color:#fff;border-color:var(--ink)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:14px}}
.c{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px 17px}}
.c.hide{{display:none}}
.c header{{display:flex;align-items:baseline;gap:9px;flex-wrap:wrap;margin-bottom:5px}}
.cid{{font:600 15px ui-monospace,Menlo,monospace}}
.cn{{font-size:13px;color:var(--ink2)}}
.bg{{font-size:11.5px;padding:2px 8px;border-radius:4px;margin-left:auto;white-space:nowrap}}
.bg.ok{{background:#e7f4ec;color:var(--ok)}}
.bg.bad{{background:#fbeae7;color:var(--bad)}}
.bg.warn{{background:#fbf1dd;color:var(--warn)}}
.bg.mute{{background:#f0eee9;color:var(--ink3)}}
.why{{font-size:12.5px;color:var(--ink3);margin:0 0 11px;padding-bottom:10px;
border-bottom:1px dashed var(--line)}}
.cols{{display:grid;grid-template-columns:1fr 1fr;gap:14px}}
h4{{font-size:11.5px;color:var(--ink3);margin:0 0 6px;font-weight:600;
letter-spacing:.04em;text-transform:uppercase}}
ul{{margin:0;padding:0;list-style:none;font-size:12.5px}}
li{{margin-bottom:4px;display:flex;flex-direction:column}}
li b{{font-weight:500;color:var(--ink2)}}
li span{{color:var(--ink3);font-size:11.5px}}
li.mute{{color:var(--ink3)}}
.avoid{{margin:11px 0 0;padding:7px 10px;background:#fdf6ec;border-left:2px solid #c9862a;
font-size:12px;color:#7a5a1e;line-height:1.5;border-radius:0 4px 4px 0}}
.avoid b{{font-weight:700;margin-right:6px;font-size:10.5px;letter-spacing:.4px;
text-transform:uppercase;opacity:.75}}
footer{{margin-top:12px;padding-top:9px;border-top:1px solid var(--line);
font-size:11.5px;color:var(--ink3)}}
</style></head><body><div class="wrap">
<h1>模型知识库</h1>
<p class="sub">{len(rows)} 条登记 · 按数据档位编排 · 状态取自台账实测记录，非估计</p>
<div class="bar"><button class="chip on" data-f="all">全部 {len(rows)}</button>{chips}{tiers}</div>
<div class="grid">{cards}</div>
</div>
<script>
const chips=[...document.querySelectorAll('.chip')];
const cards=[...document.querySelectorAll('.c')];
chips.forEach(ch=>ch.onclick=()=>{{
  chips.forEach(c=>c.classList.remove('on'));
  ch.classList.add('on');
  const f=ch.dataset.f;
  cards.forEach(c=>{{
    const ok = f==='all' || c.dataset.b===f || c.dataset.t===f.replace('t','');
    c.classList.toggle('hide', !ok);
  }});
}});
</script></body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser(description="模型知识库查询")
    ap.add_argument("cmd", nargs="?", help="show <model_id>")
    ap.add_argument("model_id", nargs="?", help="模型 id")
    ap.add_argument("--tier", type=int, help="按数据档位列模型")
    ap.add_argument("--question", help="按科学问题 id 反查")
    ap.add_argument("--runnable", action="store_true", help="只列能真跑的")
    ap.add_argument("--audit", action="store_true", help="一致性自检")
    ap.add_argument("--html", help="生成可浏览页面")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    rows = merge()

    if args.audit:
        return audit(rows)

    if args.html:
        Path(args.html).parent.mkdir(parents=True, exist_ok=True)
        Path(args.html).write_text(build_html(rows), encoding="utf-8")
        print(f"已生成 {args.html}（{len(rows)} 条）")
        return 0

    if args.cmd == "show":
        mid = args.model_id or ""
        hit = next((r for r in rows if r["model_id"] == mid), None)
        if not hit:
            print(f"没有 {mid}。可查的 id：")
            print("  " + "  ".join(sorted(r["model_id"] for r in rows)))
            return 2
        print(show_one(hit))
        return 0

    if args.tier is not None:
        print(by_tier(rows, args.tier))
        return 0

    if args.question:
        print(by_question(rows, args.question))
        return 0

    if args.runnable:
        for r in sorted([r for r in rows if r["bucket"] == "tested"], key=lambda r: r["tier"]):
            print(f"  {r['model_id']:<18} T{r['tier']}  {r['validation']:<24} {r.get('name_zh') or ''}")
        return 0

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0

    print(overview(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
