# -*- coding: utf-8 -*-
"""渔业资源评估模型知识库：给智能体查，不给用户直接看。

素材全部来自仓库里已有的三份事实：
  · registry/models.yaml            —— 模型身份、家族、核验状态、实测备注
  · registry/executables.yaml       —— 吃什么数据、有哪些参数、台账保留意见
  · models/<id>/model.yaml          —— 数据要求、适用性规则（含阻断级）
  · models/<id>/validation.yaml     —— 参考示例与验证等级

这里只做「检索与压缩」，不做判断。判断由选型智能体做，依据必须能追到
某个模型的某条规则/某段备注——否则就是模型在编。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
REG = ROOT / "registry"
MODELS = ROOT / "models"


def _yaml(path: Path) -> dict[str, Any]:
    try:
        d = yaml.safe_load(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, yaml.YAMLError):
        return {}


def _as_list(v: Any) -> list[str]:
    if not v:
        return []
    if isinstance(v, str):
        return [v]
    return [str(x) for x in v if x]


# 数据形态 → 中文关键词。检索时把用户的话映射到形态，不要求用户说术语。
SHAPE_WORDS = {
    "catch_series": ("渔获", "产量", "捕捞量", "catch", "landings", "吨"),
    "abundance_index": ("指数", "cpue", "丰度", "资源密度", "index", "调查"),
    "length_composition": ("体长", "长度", "叉长", "length", "频率"),
    "age_composition": ("年龄", "年龄组成", "age", "耳石"),
    "catch_at_age": ("年龄别渔获", "catch at age", "caa"),
    "geo": ("坐标", "经纬度", "分布", "栖息地", "环境", "温度", "盐度", "sdm"),
    "directory": ("目录", "文件夹", "ss3", "输出", "模型文件"),
    "query": ("物种名", "fishbase", "生活史", "参数查询"),
}

FAMILY_ZH = {
    "surplus_production": "剩余产量",
    "length_based": "体长-based",
    "age_structured_integrated": "年龄结构综合",
    "age_structured_vpa": "年龄结构 VPA",
    "delay_difference": "时滞差分",
    "ecosystem": "生态系统",
    "mse": "管理策略评估",
    "framework": "框架",
    "tooling": "工具",
    "data": "数据源",
    "advisory": "决策辅助",
}


def _norm(s: str) -> str:
    return re.sub(r"[\s_\-（）()、，,。.:：;；]+", "", str(s or "").lower())


def _terms(text: str) -> set[str]:
    """中英混排的轻量分词：英文按词，中文按 2-gram。

    不引第三方分词库：检索只需要「命中哪些概念」，不需要语法正确。
    """
    t = str(text or "").lower()
    out: set[str] = set(re.findall(r"[a-z][a-z0-9_]{1,}", t))
    zh = re.sub(r"[^\u4e00-\u9fff]+", " ", t)
    for seg in zh.split():
        if len(seg) <= 2:
            out.add(seg)
        else:
            out.update(seg[i:i + 2] for i in range(len(seg) - 1))
    return {x for x in out if len(x) >= 2}


@lru_cache(maxsize=1)
def cards() -> dict[str, dict[str, Any]]:
    """把四份事实合成一张卡。缓存一次，进程内不再读盘。"""
    reg = _yaml(REG / "models.yaml")
    exe = {m["model_id"]: m for m in (_yaml(REG / "executables.yaml").get("models") or [])
           if isinstance(m, dict) and m.get("model_id")}
    out: dict[str, dict[str, Any]] = {}
    for row in reg.get("models") or []:
        if not isinstance(row, dict) or not row.get("model_id"):
            continue
        mid = row["model_id"]
        mine = _yaml(MODELS / mid / "model.yaml")
        val = _yaml(MODELS / mid / "validation.yaml")
        ex = exe.get(mid) or {}
        de = ex.get("data_entry") or {}
        dr = mine.get("data_requirements") or {}
        params = []
        for it in (de.get("param_ui") or []):
            if isinstance(it, dict):
                params.append({k: it.get(k) for k in
                               ("arg", "zh", "required", "default", "choices", "unit")
                               if it.get(k) is not None})
        rules = []
        for r in (mine.get("applicability_rules") or []):
            if isinstance(r, dict) and r.get("statement"):
                rules.append({"id": r.get("rule_id") or "", "severity": r.get("severity") or "",
                              "statement": str(r["statement"])})
        limits = _as_list(mine.get("known_limitations") or val.get("known_limitations"))
        out[mid] = {
            "model_id": mid,
            "name_zh": row.get("name_zh") or mine.get("name_zh") or mid,
            "family": row.get("family") or mine.get("family") or "",
            "family_zh": FAMILY_ZH.get(row.get("family") or "", row.get("family") or ""),
            "role": row.get("role") or "",
            "engine": row.get("engine") or mine.get("engine") or "",
            "validation": row.get("validation_status") or mine.get("validation_status") or "",
            "execution": row.get("execution_status") or "",
            # agent_ready 的语义是「统计验证到 L2」，不是「有没有入口」。
            # 有入口但没到 L2 的模型照样能跑，只是结论要带保留意见——
            # 把两者混成一个布尔值，选型智能体会把能跑的模型当成不能跑。
            "validated": bool(row.get("agent_ready")),
            "runnable": bool(ex.get("entry") or ex.get("kind")),
            "data_input": _as_list(ex.get("data_input") or de.get("data_input")),
            "data_zh": de.get("data_zh") or "",
            "required": _as_list(dr.get("required")),
            "optional": _as_list(dr.get("optional")),
            "params": params,
            "rules": rules,
            "limits": limits[:6],
            "advisory": str(de.get("advisory") or ""),
            "notes": str(row.get("notes") or mine.get("notes") or "")[:1200],
        }
    return out


def shape_of(text: str) -> list[str]:
    """用户的话里提到了哪几种数据形态。只做提示，不替选型下结论。"""
    t = str(text or "").lower()
    return [k for k, words in SHAPE_WORDS.items() if any(w in t for w in words)]


def _hay(c: dict[str, Any]) -> str:
    return _norm(" ".join([
        c["model_id"], c["name_zh"], c["family_zh"], c["data_zh"],
        " ".join(c["data_input"]), " ".join(c["required"]),
        " ".join(c["optional"]), c["notes"], c["advisory"],
        " ".join(r["statement"] for r in c["rules"]),
    ]))


# 工具箱不是评估模型：openmse 能跑，但它要的是 OM 配置，不是一份渔获表。
# 用户没问 MSE / 投影时把它们放进候选，选型智能体就会挑一个「跑得起来但答非所问」的。
TOOL_ROLES = {"mse_toolkit", "framework", "tooling", "advisory", "data"}
TOOL_WORDS = ("mse", "管理策略", "投影", "工具箱", "工具", "框架", "工作流")


def _wants_tool(query: str) -> bool:
    t = str(query or "").lower()
    return any(w in t for w in TOOL_WORDS)


def search(query: str, *, shape: list[str] | None = None,
           top: int = 10) -> list[dict[str, Any]]:
    """按用户要求 + 数据形态检索候选。返回带 score 与命中理由的卡片。

    打分刻意简单、可解释：命中什么就加什么分，选型智能体能看到「为什么它进候选」，
    用户追问时也能复核。不用向量检索——这里的语料只有几十张卡，
    关键词命中已经够准，而且不依赖外部服务。

    两条硬过滤放在检索层，不指望提示词兜住：
      · 工具箱/框架（role 属于 TOOL_ROLES）不参与评估选型，除非用户明说要它；
      · 数据形态对不上的卡片不进候选——形态是硬条件，让 LLM 自己排除迟早出错。
    过滤后为空时退回不按形态过滤，避免因为形态识别偏差把候选全掐死。
    """
    qs = _terms(query)
    shapes = set(shape or []) | set(shape_of(query))

    def ranked(strict: bool) -> list[tuple[float, dict[str, Any], list[str]]]:
        out: list[tuple[float, dict[str, Any], list[str]]] = []
        for c in cards().values():
            if not c["data_input"] and not c["required"]:
                continue        # 不吃数据、只做后处理的工具不进选型池
            if c["role"] in TOOL_ROLES and not _wants_tool(query):
                continue
            if strict and shapes and c["data_input"] and not (shapes & set(c["data_input"])):
                continue        # 形态对不上
            hay = _hay(c)
            hits = sorted({t for t in qs if t in hay})
            score = float(len(hits))
            why = [f"命中「{h}」" for h in hits[:4]]
            if shapes & set(c["data_input"]):
                score += 6
                why.append("数据形态匹配：" + "、".join(sorted(shapes & set(c["data_input"]))))
            if c["runnable"]:
                score += 1.5
            if c["validation"].startswith("l2"):
                score += 1.0
            if c["advisory"]:
                score -= 0.5        # 有保留意见的排后面，但不剔除
            if score > 0:
                out.append((score, c, why))
        out.sort(key=lambda x: (x[0], x[1]["runnable"], x[1]["validated"]), reverse=True)
        return out

    scored = ranked(True) or ranked(False)
    out = []
    for score, c, why in scored[:top]:
        d = dict(c)
        d["score"] = round(score, 2)
        d["why_in"] = why
        out.append(d)
    return out


def brief(model_id: str, *, max_chars: int = 1600) -> str:
    """单张卡压成 LLM 可读的文本。只写事实，不写推荐语。"""
    c = cards().get(model_id)
    if not c:
        return ""
    lines = [f"### {c['model_id']}｜{c['name_zh']}",
             f"家族：{c['family_zh']}｜引擎：{c['engine']}｜验证：{c['validation']}"
             f"｜有入口：{'是' if c['runnable'] else '否'}"
             f"｜统计验证：{'到 L2' if c['validated'] else '未到 L2（结论需带保留）'}"]
    if c["data_zh"]:
        lines.append(f"吃什么：{c['data_zh']}")
    if c["data_input"]:
        lines.append("数据形态：" + "、".join(c["data_input"]))
    if c["required"]:
        lines.append("必需：" + "；".join(c["required"][:5]))
    if c["optional"]:
        lines.append("可选：" + "；".join(c["optional"][:4]))
    if c["params"]:
        ps = []
        for p in c["params"][:8]:
            req = "必填" if p.get("required") else "可选"
            ps.append(f"{p.get('arg')}（{p.get('zh') or ''}，{req}"
                      + (f"，默认 {p['default']}" if p.get("default") is not None else "")
                      + "）")
        lines.append("参数：" + "；".join(ps))
    blocks = [r for r in c["rules"] if r["severity"] == "block"]
    if blocks:
        lines.append("阻断规则：" + "；".join(f"{r['id']} {r['statement']}" for r in blocks[:4]))
    if c["limits"]:
        lines.append("已知限制：" + "；".join(c["limits"][:3]))
    if c["advisory"]:
        lines.append("台账保留意见：" + c["advisory"])
    if c["notes"]:
        lines.append("实测备注：" + c["notes"][:500])
    text = "\n".join(lines)
    return text[:max_chars]


def brief_many(ids: list[str], *, max_chars: int = 1400) -> str:
    return "\n\n".join(brief(m, max_chars=max_chars) for m in ids if m)


def digest() -> dict[str, Any]:
    """给前端/规划智能体的一页概览：多少模型、各形态几个、哪些能调度。"""
    cs = list(cards().values())
    by_shape: dict[str, list[str]] = {}
    for c in cs:
        for s in c["data_input"] or ["query"]:
            by_shape.setdefault(s, []).append(c["model_id"])
    return {
        "n": len(cs),
        "ready": sorted(c["model_id"] for c in cs if c["runnable"]),
        "validated": sorted(c["model_id"] for c in cs if c["validated"]),
        "by_shape": {k: sorted(v) for k, v in by_shape.items()},
        "families": sorted({c["family_zh"] for c in cs if c["family_zh"]}),
    }
