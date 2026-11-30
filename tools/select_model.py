#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""按「要回答什么问题 + 手里有什么数据 + 资源什么结构」选模型。

设计原则（与 v0.1 的 select_models.py 一致，但判据更细）：
  1. 三档结论，不用总分：可以回答 / 有条件回答 / 不可行。总分一出现，
     「数据条件」就会悄悄变成「推荐结论」。
  2. 每一条排除都给具体原因（缺哪项、差几年、不回答哪个问题）。
  3. 排序键打印出来，谁都能复核为什么 A 排在 B 前面。
  4. 越过 role 的推荐直接拦掉：接口、数据源、决策支持工具不会被当成评估模型。
  5. 结论附「必须人工检验的假定」——数据齐不等于假设成立。

用法：
  python tools/select_model.py --list questions
  python tools/select_model.py --list data
  python tools/select_model.py --question status_vs_reference --have catch_series:30,abundance_index:12
  python tools/select_model.py --question mse_evaluation
  python tools/select_model.py --profile spict
  python tools/select_model.py --table
  python tools/select_model.py --question ... --have ... --json

退出码：0 正常；2 文件缺失或 schema 不合法；3 输入词不认识；4 无可行候选。
"""

from __future__ import annotations

import argparse
import glob
import io
import json
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "registry" / "models.yaml"
DIMENSIONS = ROOT / "library" / "selection" / "dimensions.yaml"
PROFILE_GLOB = str(ROOT / "library" / "selection" / "profiles" / "*.yaml")

LEVEL_RANK = {"primary": 2, "conditional": 1, "not_supported": 0}
CONF_RANK = {"high": 3, "medium": 2, "low": 1}
EXEC_RANK = {"runs_example": 3, "environment_pending": 2, "not_tested": 1, "failed": 0, "blocked": 0}
NON_ANSWER_ROLES = {"interface", "data_source", "decision_support"}


def setup_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def die(msg: str, code: int) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def load_yaml(path: Path) -> Any:
    if not path.exists():
        die(f"缺少 {path}", 2)
    with io.open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_all() -> tuple[dict, dict, list[dict]]:
    dims = load_yaml(DIMENSIONS)
    reg = load_yaml(REGISTRY)
    profiles: list[dict] = []
    for p in sorted(glob.glob(PROFILE_GLOB)):
        doc = load_yaml(Path(p))
        for item in doc.get("profiles") or []:
            item["_group"] = doc.get("group")
            profiles.append(item)
    if not profiles:
        die("没有读到任何选型档案（library/selection/profiles/*.yaml）", 2)
    by_id = {m["model_id"]: m for m in reg.get("models") or []}
    return dims, by_id, profiles


def parse_have(raw: str) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for chunk in (raw or "").split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" in chunk:
            key, _, yrs = chunk.partition(":")
            try:
                out[key.strip()] = int(yrs)
            except ValueError:
                die(f"年限不是整数：{chunk}", 3)
        else:
            out[chunk] = None
    return out


def evaluate(prof: dict, reg: dict, args, have: dict[str, int | None]) -> dict:
    """返回该模型在本查询下的判定结果。所有排除理由都可读，不做加权。"""
    qmap = {q["id"]: q for q in prof["questions"]}
    requested = args.questions
    reasons: list[str] = []

    # ---- 1. 问题契合度 ----
    if requested:
        levels = [qmap.get(q, {}).get("level", "not_supported") for q in requested]
        if all(LEVEL_RANK[l] == 0 for l in levels):
            reasons.append("不回答所问问题：" + "、".join(requested))
        best_level = max(levels, key=lambda l: LEVEL_RANK[l])
    else:
        best_level = None

    # ---- 2. 角色边界（防止把工具当模型推荐）----
    role = reg.get("role")
    if requested and role in NON_ANSWER_ROLES:
        prim = [q for q in requested if qmap.get(q, {}).get("level") == "primary"]
        if not prim:
            reasons.append(f"role={role}：本条目不是评估模型，不回答问题「{'、'.join(requested)}」")

    # ---- 3. 必需数据 ----
    # 未提供 --have 时不做可行性判定：用户此刻问的是「谁能回答这个问题」，
    # 用「没给数据」去否决全部候选，等于把问题查询变成了数据查询。
    missing, short = [], []
    if have:
        for item in prof["data_requirements"]["essential"]:
            if item["id"] not in have:
                missing.append(item)
                continue
            need, got = item.get("min_years"), have[item["id"]]
            if need and got is not None and got < need:
                short.append((item, got))
    missing_rec = [i for i in prof["data_requirements"]["recommended"] if i["id"] not in have] if have else []

    if missing:
        reasons.append("缺必需数据：" + "、".join(f"{m['id']}(≥{m['min_years']}年)" if m.get("min_years") else m["id"] for m in missing))
    # 年限不足不算不可行：模型能跑，只是结论站不住。归入「有条件」，并单独列出差在哪。
    shortfalls = [f"{i['id']} 需 {i['min_years']} 年、现有 {got} 年" for i, got in short]

    # ---- 4. 范围约束 ----
    scope = prof["scope"]
    if args.taxa and not (set(args.taxa) & set(scope["taxa"])):
        reasons.append(f"类群不匹配：仅适用 {'/'.join(scope['taxa'])}")
    if args.structure and not (set(args.structure) & set(scope["stock_structure"])):
        reasons.append(f"种群结构不匹配：仅适用 {'/'.join(scope['stock_structure'])}")
    if args.spatial and scope["spatial"] != args.spatial:
        reasons.append(f"空间处理不匹配：该模型为 {scope['spatial']}")

    # ---- 5. 成熟度门槛 ----
    if args.runnable and reg.get("execution_status") != "runs_example":
        reasons.append(f"未达可运行：execution_status={reg.get('execution_status')}")
    if args.min_confidence:
        order = ["low", "medium", "high"]
        if order.index(prof["confidence"]) < order.index(args.min_confidence):
            reasons.append(f"证据等级 {prof['confidence']} 低于门槛 {args.min_confidence}")

    # ---- 分档 ----
    # 只有「问题本身有条件」或「年限不达标」才算有条件；缺推荐项只是弱化，不降级，
    # 否则一个直接回答问题的模型会因为少一条锦上添花的指数而被排到「有条件」里去。
    if reasons:
        tier = "infeasible"
    elif best_level == "conditional" or short:
        tier = "conditional"
    else:
        tier = "ready"

    unknown_years = [i["id"] for i in prof["data_requirements"]["essential"]
                     if i.get("min_years") and have.get(i["id"]) is None and i["id"] in have]

    return {
        "model_id": prof["model_id"],
        "role": role,
        "group": prof.get("_group"),
        "tier": tier,
        "level": best_level,
        "confidence": prof["confidence"],
        "validation": reg.get("validation_status"),
        "execution": reg.get("execution_status"),
        "reasons": reasons,
        "shortfalls": shortfalls,
        "missing_recommended": [i["id"] for i in missing_rec],
        "unknown_years": unknown_years,
        "assumptions": prof["assumptions"],
        "caveats": prof.get("caveats") or [],
        "n_suitable_for": scope["not_suitable_for"],
        # 排序键四项，全部原样打印给用户复核：
        #   问题契合度 → 证据等级 → 可运行程度 → 缺推荐项数
        # 不把「模型是否更准」放进来——那需要基准测试，本库没有做过全模型对比。
        "sort": (LEVEL_RANK.get(best_level or "primary"), CONF_RANK[prof["confidence"]],
                 EXEC_RANK.get(reg.get("execution_status"), 0), len(missing_rec)),
    }


def fmt_row(r: dict, reg: dict) -> list[str]:
    name = reg.get("name", r["model_id"])
    lvl = {"primary": "直接回答", "conditional": "有条件", None: "未指定问题"}[r["level"]]
    head = f"  - {r['model_id']:<14} {lvl:<6} 证据={r['confidence']:<6} 验证={r['validation'] or '?':<24} {name[:40]}"
    out = [head]
    out.append(f"      排序键: 问题契合一{ {'primary': '直接', 'conditional': '有条件', None: '未指定'}[r['level']] } "
               f"证据={r['confidence']} 运行={r['execution']} 缺推荐项={len(r['missing_recommended'])}")
    if r["missing_recommended"]:
        out.append(f"      缺推荐项: {', '.join(r['missing_recommended'])}（缺了仍能跑，结论会变弱）")
    if r["shortfalls"]:
        out.append(f"      年限不足: {'；'.join(r['shortfalls'])}（模型能跑，但结论不成立）")
    if r["unknown_years"]:
        out.append(f"      年限未提供: {', '.join(r['unknown_years'])}（无法判断是否达到门槛）")
    for c in r["caveats"][:2]:
        out.append(f"      ! {c}")
    return out


def cmd_profile(prof_id: str, dims: dict, reg_by_id: dict) -> int:
    prof = next((p for p in load_all()[2] if p["model_id"] == prof_id), None)
    if prof is None:
        die(f"没有 {prof_id} 的档案", 3)
    reg = reg_by_id.get(prof_id, {})
    qlabel = {q["id"]: q["label"] for q in dims["questions"]}
    dlabel = {d["id"]: d["label"] for d in dims["data_items"]}

    print(f"{prof_id}  [{reg.get('role')} / {reg.get('family')}]  {reg.get('name')}")
    print(f"证据={prof['confidence']}  来源={prof['provenance']}")
    print(f"验证状态={reg.get('validation_status')}  运行状态={reg.get('execution_status')}  agent_ready={reg.get('agent_ready')}")
    print(f"\n适用范围：{prof['scope']['statement']}")
    print(f"  种群结构: {'/'.join(prof['scope']['stock_structure'])}   类群: {'/'.join(prof['scope']['taxa'])}")
    print(f"  空间: {prof['scope']['spatial']}   时间步: {'/'.join(prof['scope']['time_step'])}   平衡假定: {prof['scope']['equilibrium']}")
    print("  典型场景:")
    for t in prof["scope"]["typical_use"]:
        print(f"    · {t}")
    print("  明确不适用:")
    for t in prof["scope"]["not_suitable_for"]:
        print(f"    × {t}")

    print("\n能回答的问题：")
    for q in prof["questions"]:
        if q["level"] == "not_supported":
            continue
        tag = "直接" if q["level"] == "primary" else "有条件"
        print(f"  [{tag}] {qlabel.get(q['id'], q['id'])}  →  {', '.join(q['outputs'])}")
        if q.get("condition"):
            print(f"          条件：{q['condition']}")

    print("\n数据要求：")
    for item in prof["data_requirements"]["essential"]:
        yrs = f" ≥{item['min_years']} 年" if item.get("min_years") else ""
        print(f"  [必需] {dlabel.get(item['id'], item['id'])}{yrs}")
        print(f"         质量前提：{item['quality']}")
    for item in prof["data_requirements"]["recommended"]:
        print(f"  [建议] {dlabel.get(item['id'], item['id'])} — {item['note']}")
    print(f"  充分性判据：{prof['data_requirements']['sufficiency']}")

    print("\n必须人工检验的假定：")
    for a in prof["assumptions"]:
        print(f"  □ {a}")
    if prof.get("caveats"):
        print("\n选型提醒：")
        for c in prof["caveats"]:
            print(f"  ! {c}")
    print(f"\n依据：{prof['evidence']}")
    return 0


def cmd_table(dims: dict, reg_by_id: dict, profiles: list[dict], only_q: str | None) -> int:
    qids = [q["id"] for q in dims["questions"]] if not only_q else [only_q]
    if only_q and only_q not in {q["id"] for q in dims["questions"]}:
        die(f"不认识的问题 id：{only_q}", 3)
    short = {q["id"]: q["id"][:3] for q in dims["questions"]}

    if not only_q:
        print("图例：P=直接回答  C=有条件  ·=不回答        （列名为问题 id 前三字母，完整清单见 --list questions）")
        mid_w = max([len(p["model_id"]) for p in profiles] + [14]) + 2
        role_w = max([len(str(reg_by_id.get(p["model_id"], {}).get("role") or "?")) for p in profiles] + [10]) + 2
        header = "  ".join(f"{short[q]:>3}" for q in qids)
        print(f"{'model_id':<{mid_w}}{'role':<{role_w}}{header}")
        print("-" * (mid_w + role_w + 5 * len(qids)))
        for p in sorted(profiles, key=lambda x: x["model_id"]):
            qmap = {q["id"]: q["level"] for q in p["questions"]}
            cells = "  ".join(f"{ {'primary': 'P', 'conditional': 'C', 'not_supported': '·'}[qmap.get(q, 'not_supported')]:>3}" for q in qids)
            role = str(reg_by_id.get(p["model_id"], {}).get("role") or "?")
            print(f"{p['model_id']:<{mid_w}}{role:<{role_w}}{cells}")
        print("\n提示：P 只表示「设计目的就是回答它」，不表示结论一定可靠；可靠性看 --profile 里的 caveats 与 registry 的 validation_status。")
        return 0

    q = next(x for x in dims["questions"] if x["id"] == only_q)
    print(f"问题：{q['label']}（{q['id']}）")
    print(f"定义：{q['definition']}")
    print(f"常见输出：{', '.join(q['typical_outputs'])}\n")
    ans = []
    for p in profiles:
        qm = next((x for x in p["questions"] if x["id"] == only_q), None)
        if qm and qm["level"] != "not_supported":
            ans.append((LEVEL_RANK[qm["level"]], p, qm))
    ans.sort(key=lambda t: (-t[0], t[1]["model_id"]))
    print(f"能回答该问题的模型：{len(ans)} 个")
    for rank, p, qm in ans:
        tag = "直接" if qm["level"] == "primary" else "有条件"
        print(f"  [{tag}] {p['model_id']:<14} {', '.join(qm['outputs'])}")
        if qm.get("condition"):
            print(f"          条件：{qm['condition']}")
    print(f"\n不能回答该问题的模型：{len(profiles) - len(ans)} 个（详情用 --profile <id> 查）")
    return 0


def cmd_markdown(dims: dict, reg_by_id: dict, profiles: list[dict]) -> int:
    """输出可直接入库的 markdown 总表。由本工具生成，避免文档与档案手工同步漂移。"""
    qlabel = {q["id"]: q["label"] for q in dims["questions"]}
    dlabel = {d["id"]: d["label"] for d in dims["data_items"]}
    print("| model_id | 角色 | 能直接回答 | 有条件回答 | 最少需要 | 明确不适用（首条） | 证据 |")
    print("|---|---|---|---|---|---|---|")
    for p in sorted(profiles, key=lambda x: (x["_group"], x["model_id"])):
        qmap = p["questions"]
        primary = [qlabel.get(q["id"], q["id"]) for q in qmap if q["level"] == "primary"]
        cond = [qlabel.get(q["id"], q["id"]) for q in qmap if q["level"] == "conditional"]
        ess = []
        for item in p["data_requirements"]["essential"]:
            yrs = f" ≥{item['min_years']}年" if item.get("min_years") else ""
            ess.append(f"{dlabel.get(item['id'], item['id'])}{yrs}")
        role = reg_by_id.get(p["model_id"], {}).get("role") or "?"
        print(
            f"| {p['model_id']} | {role} | {'、'.join(primary) or '—'} | {'、'.join(cond) or '—'} | "
            f"{'；'.join(ess) or '—'} | {p['scope']['not_suitable_for'][0]} | {p['confidence']} |"
        )
    return 0


def main() -> int:
    setup_stdout()
    ap = argparse.ArgumentParser(description="问题 + 数据 → 候选模型")
    ap.add_argument("--question", default="", help="逗号分隔的问题 id，见 --list questions")
    ap.add_argument("--have", default="", help="逗号分隔的数据 id，可带年限，如 catch_series:30,abundance_index:12")
    ap.add_argument("--taxa", default="", help="类群：finfish,invertebrate,elasmobranch,mixed")
    ap.add_argument("--structure", default="", help="种群结构：single,multi_area,multispecies")
    ap.add_argument("--spatial", default="", choices=["", "implicit", "explicit"], help="空间处理")
    ap.add_argument("--runnable", action="store_true", help="只保留已实跑通过示例的模型")
    ap.add_argument("--min-confidence", default="", choices=["", "low", "medium", "high"],
                    help="证据门槛")
    ap.add_argument("--profile", help="查看单个模型的完整档案")
    ap.add_argument("--table", action="store_true", help="打印 43×13 全表")
    ap.add_argument("--markdown", action="store_true", help="输出 markdown 总表（写进 docs/model-matrix.md）")
    ap.add_argument("--list", choices=["questions", "data", "models"], help="列出词表")
    ap.add_argument("--json", action="store_true", help="机器可读输出（纯 ASCII）")
    args = ap.parse_args()

    dims, reg_by_id, profiles = load_all()

    if args.list:
        if args.list == "questions":
            print("科学问题 id：")
            for q in dims["questions"]:
                print(f"  {q['id']:<26} {q['label']} — {q['definition']}")
        elif args.list == "data":
            print("数据项 id：")
            for d in dims["data_items"]:
                print(f"  {d['id']:<24} {d['label']} — {d['note']}")
        else:
            print(f"{'model_id':<16}{'role':<24}{'family':<30}{'confidence'}")
            for p in sorted(profiles, key=lambda x: x["model_id"]):
                r = reg_by_id.get(p["model_id"], {})
                print(f"{p['model_id']:<16}{(r.get('role') or '?'):<24}{(r.get('family') or '?'):<30}{p['confidence']}")
        return 0

    if args.profile:
        return cmd_profile(args.profile, dims, reg_by_id)

    if args.table:
        return cmd_table(dims, reg_by_id, profiles, args.question.strip() or None)

    if args.markdown:
        return cmd_markdown(dims, reg_by_id, profiles)

    args.questions = [s.strip() for s in args.question.split(",") if s.strip()]
    qids = {q["id"] for q in dims["questions"]}
    unknown_q = [q for q in args.questions if q not in qids]
    if unknown_q:
        die(f"不认识的问题 id：{', '.join(unknown_q)}（用 --list questions 查）", 3)

    args.taxa = [s.strip() for s in args.taxa.split(",") if s.strip()]
    args.structure = [s.strip() for s in args.structure.split(",") if s.strip()]
    facets = dims.get("scope_facets") or {}
    for field, facet_key in (("taxa", "taxa"), ("structure", "stock_structure")):
        allowed = set(((facets.get(facet_key) or {}).get("values") or {}) or {})
        bad = [v for v in getattr(args, field) if allowed and v not in allowed]
        if bad:
            die(f"--{field} 取值不认识：{', '.join(bad)}（可选：{', '.join(sorted(allowed))}）", 3)
    have = parse_have(args.have)
    dids = {d["id"] for d in dims["data_items"]}
    unknown_d = sorted(set(have) - dids)
    if unknown_d:
        die(f"不认识的数据 id：{', '.join(unknown_d)}（用 --list data 查）", 3)
    if not args.questions and not have:
        die("至少给 --question 或 --have，或用 --table / --profile / --list", 4)

    results = [evaluate(p, reg_by_id.get(p["model_id"], {}), args, have) for p in profiles]
    buckets = {"ready": [], "conditional": [], "infeasible": []}
    for r in results:
        buckets[r["tier"]].append(r)
    for key in buckets:
        buckets[key].sort(key=lambda r: (-r["sort"][0], -r["sort"][1], -r["sort"][2], r["sort"][3], r["model_id"]))

    if args.json:
        payload = {
            "query": {"questions": args.questions, "have": have, "taxa": args.taxa,
                      "structure": args.structure, "runnable": args.runnable},
            "ready": buckets["ready"], "conditional": buckets["conditional"],
            "infeasible": buckets["infeasible"],
        }
        for group in ("ready", "conditional", "infeasible"):
            for item in payload[group]:
                item.pop("sort", None)
        print(json.dumps(payload, ensure_ascii=True, indent=2))
        return 0 if buckets["ready"] or buckets["conditional"] else 4

    print(f"问题：{', '.join(args.questions) or '（未指定，仅按数据筛）'}")
    print(f"手里有：{', '.join(f'{k}({v}年)' if v else k for k, v in sorted(have.items())) or '（未提供）'}")
    if args.taxa or args.structure or args.spatial:
        print(f"范围约束：类群={args.taxa or '不限'} 结构={args.structure or '不限'} 空间={args.spatial or '不限'}")

    labels = (("可以回答", "有条件回答", "不可行") if have
              else ("直接回答该问题", "有条件回答", "不回答该问题"))

    print(f"\n【{labels[0]}】{len(buckets['ready'])} 个")
    if not have:
        print("  未提供数据（--have），本节只判「模型设计上是否回答该问题」，可行性未评估")
    if not buckets["ready"]:
        print("  （无）")
    for r in buckets["ready"]:
        for line in fmt_row(r, reg_by_id.get(r["model_id"], {})):
            print(line)

    print(f"\n【{labels[1]}】{len(buckets['conditional'])} 个")
    print("  条件来自：该模型对所问问题只有条件性答案，或数据年限未达门槛（结论成立依赖这些条件）")
    if not buckets["conditional"]:
        print("  （无）")
    for r in buckets["conditional"]:
        for line in fmt_row(r, reg_by_id.get(r["model_id"], {})):
            print(line)

    print(f"\n【{labels[2]}】{len(buckets['infeasible'])} 个（只列前 8 条，全部理由用 --json 取）")
    for r in buckets["infeasible"][:8]:
        print(f"  - {r['model_id']:<14} {'；'.join(r['reasons'])}")

    top = buckets["ready"][:2] or buckets["conditional"][:2]
    if top:
        print("\n选定之前，这些假定必须逐条过一遍（数据齐 ≠ 假设成立）：")
        for r in top:
            print(f"  {r['model_id']}:")
            for a in r["assumptions"]:
                print(f"    □ {a}")
        print("\n完整档案（含不适用范围、数据质量前提、依据）用 --profile <model_id> 查看。")
    return 0 if (buckets["ready"] or buckets["conditional"]) else 4


if __name__ == "__main__":
    sys.exit(main())
