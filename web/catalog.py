#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把散在四个地方的模型元数据装配成一份「网页能直接吃」的目录。

来源与分工（不重复真相，只做合并）：
  registry/models.yaml                     —— 身份与状态（许可、执行、验证、ready）
  library/selection/profiles/*.yaml        —— 能力档案（能答什么问题、要什么数据、假定与坑）
  library/selection/dimensions.yaml        —— 词表（问题/数据项的标签与含义）
  models/<id>/validation.yaml              —— 逐条检查项与证据
  library/catalog.yaml                     —— 文档条目（标题、URL、什么时候该读）

一条硬规矩：**本文件不做任何判断**。哪些模型「能跑」是注册表里 execution 与
adapter 文件事实的复述，不是这里猜的；缺 profile 就如实返回 None，不补默认值。
补默认值的后果是网页上 43 个模型看起来一样齐整，而其中 26 个从没被测过。
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]

REGISTRY = ROOT / "registry" / "models.yaml"
DIMENSIONS = ROOT / "library" / "selection" / "dimensions.yaml"
PROFILE_DIR = ROOT / "library" / "selection" / "profiles"
DOC_CATALOG = ROOT / "library" / "catalog.yaml"

FAMILY_ZH = {
    "surplus_production": "剩余产量模型",
    "age_structured_integrated": "年龄结构综合评估",
    "age_structured_vpa": "年龄结构 VPA",
    "length_based": "体长/体长频率",
    "ecosystem": "生态系统模型",
    "mse": "管理策略模拟",
    "framework": "建模框架",
    "advisory": "决策支持",
    "tooling": "后处理与工具链",
    "data": "数据源",
}

ROLE_ZH = {
    "assessment_model": "评估模型",
    "estimation_module": "估计模块",
    "framework": "框架",
    "mse_toolkit": "MSE 工具包",
    "index_model": "指数模型",
    "decision_support": "决策支持",
    "interface": "接口",
    "data_source": "数据源",
    "assessment_interface": "评估接口",
}

LICENSE_ZH = {"clear": "许可明确", "unknown": "许可未知", "review_required": "需复核"}
EXEC_ZH = {
    "runs_example": "跑通官方示例",
    "not_tested": "未实测",
    "blocked": "受阻",
    "environment_pending": "环境待装",
    "failed": "执行失败",
}
VALID_ZH = {
    "l1_software_repro": "L1 软件复现",
    "l2_statistical_validated": "L2 统计验证",
    "not_tested": "未实测",
    "failed": "未通过",
}
# 这两个状态以前只在台账里，页面上一个字都没有。不显示不是「简洁」：
# 来源空着时，读者分不清「本库没登记入口」和「页面漏了」；文档状态同理，
# 看到没有文档，会被读成「这个模型没有官方文档」。
SOURCE_STATUS_ZH = {
    "verified": "官方入口已实测可达",
    "partial": "主源待定（同名仓库或入口分裂）",
    "unverified": "未核实 URL（只确认了名称/文献）",
    "deprecated": "入口已废弃",
}
DOC_STATUS_ZH = {
    "not_started": "本站文档未开始",
    "in_progress": "本站文档进行中",
    "complete": "本站文档已完成",
}

# assess.py 这条确定性流水线能直接吃的模型。以前这里是硬编码的复述，
# 靠一条单测和 assess.py 的 CSV_MODELS 比对防漂移；2026-12-01 起 CSV 入口
# 改成插件自注册（models/<id>/csv_model.py），这里直接问注册表，
# 复述这件事本身就没有存在的必要了。
try:
    from core import csv_registry as _csv_registry

    WEB_PIPELINE_MODELS = sorted(_csv_registry.ids())
except Exception:  # 网页层不该因为插件目录暂时不可读就整个起不来
    WEB_PIPELINE_MODELS = []


def _read_yaml(path: Path) -> Any:
    with path.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


# sources 是字典（repo/docs/website/license_evidence），不是列表。前端却对它
# 调 .map()——字典上没有 length，整段「来源」于是从来没渲染过，包括我上一轮
# 刚加进去的 docs_read。这里摊成列表，只重排字段名、不判断内容。
SOURCE_FIELDS: tuple[tuple[str, str], ...] = (
    ("repo", "代码仓库"),
    ("docs", "官方文档"),
    ("website", "项目主页"),
    ("license_evidence", "许可依据"),
)

_SOURCE_NOTE = {
    "license_evidence": "指向 library/licenses.yaml 里的条目（# 后是模型 id）",
}


def _sources_view(src: Any) -> list[dict[str, Any]]:
    """把 sources 摊成逐条可渲染的列表；空值不占位。

    docs_read=false 必须落到一条可见的话上：schema 要求「未读」显式标注，
    若这个标记只活在 yaml 里，网页上就只剩一个干净的网址——读者会当成核过。
    """
    if not isinstance(src, dict):
        return []
    out: list[dict[str, Any]] = []
    for key, label in SOURCE_FIELDS:
        val = src.get(key)
        if not val:
            continue
        text = str(val)
        href = text if text.startswith(("http://", "https://")) else None
        if key == "docs" and src.get("docs_read") is False:
            note = "入口已核，正文未读：能引用「文档在这」，不能引用「文档这么说」"
        else:
            note = _SOURCE_NOTE.get(key) or ("" if href else "仓库内路径，随代码一同检出")
        out.append({"key": key, "label": label, "value": text, "href": href, "note": note})
    return out


def _mtime(*paths: Path) -> tuple:
    out = []
    for p in paths:
        try:
            out.append(p.stat().st_mtime)
        except OSError:
            out.append(0.0)
    for p in PROFILE_DIR.glob("*.yaml"):
        out.append(p.stat().st_mtime)
    for p in (ROOT / "models").glob("*/validation.yaml"):
        out.append(p.stat().st_mtime)
    return tuple(out)


class Catalog:
    """带 mtime 失效的缓存。改任何一个 yaml 都会让下一次请求重新装配。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stamp: tuple | None = None
        self._models: list[dict[str, Any]] | None = None
        self._dims: dict[str, Any] | None = None

    # ------------------------------------------------------------------ #
    # 装配
    # ------------------------------------------------------------------ #
    def _load(self) -> None:
        stamp = _mtime(REGISTRY, DIMENSIONS, DOC_CATALOG)
        with self._lock:
            if self._stamp == stamp and self._models is not None:
                return

            reg = _read_yaml(REGISTRY)["models"]
            dims = _read_yaml(DIMENSIONS)

            profiles: dict[str, dict[str, Any]] = {}
            for f in sorted(PROFILE_DIR.glob("*.yaml")):
                doc = _read_yaml(f) or {}
                for p in doc.get("profiles") or []:
                    p = dict(p)
                    p["_group"] = doc.get("group")
                    profiles[p["model_id"]] = p

            docs_by_model: dict[str, list[dict[str, Any]]] = {}
            cat = _read_yaml(DOC_CATALOG) or {}
            for d in cat.get("documents") or []:
                docs_by_model.setdefault(d.get("model_id"), []).append({
                    "doc_id": d.get("doc_id"),
                    "title": d.get("title"),
                    "doc_type": d.get("doc_type"),
                    "url": d.get("url"),
                    "access": d.get("access"),
                    "use_when": d.get("use_when"),
                    "note": d.get("note"),
                    "link_status": d.get("link_status"),
                })

            models = []
            for m in reg:
                mid = m["model_id"]
                prof = profiles.get(mid)
                vpath = ROOT / "models" / mid / "validation.yaml"
                vsum = _validation_summary(vpath)
                adapter = (m.get("execution") or {}).get("adapter")
                adapter_exists = bool(adapter) and (ROOT / adapter).exists()

                models.append({
                    "id": mid,
                    "name": m.get("name"),
                    "name_zh": m.get("name_zh"),
                    "role": m.get("role"),
                    "role_zh": ROLE_ZH.get(m.get("role"), m.get("role")),
                    "family": m.get("family"),
                    "family_zh": FAMILY_ZH.get(m.get("family"), m.get("family")),
                    "engine": m.get("engine"),
                    "batch": m.get("batch"),
                    "implements_model": m.get("implements_model"),
                    "version_pin": m.get("version_pin"),
                    "license_status": m.get("license_status"),
                    "license_zh": LICENSE_ZH.get(m.get("license_status"), m.get("license_status")),
                    "source_status": m.get("source_status"),
                    "source_status_zh": SOURCE_STATUS_ZH.get(m.get("source_status"),
                                                              m.get("source_status")),
                    "documentation_status": m.get("documentation_status"),
                    "documentation_status_zh": DOC_STATUS_ZH.get(m.get("documentation_status"),
                                                                 m.get("documentation_status")),
                    "execution_status": m.get("execution_status"),
                    "execution_zh": EXEC_ZH.get(m.get("execution_status"), m.get("execution_status")),
                    "validation_status": m.get("validation_status"),
                    "validation_zh": VALID_ZH.get(m.get("validation_status"), m.get("validation_status")),
                    "agent_ready": bool(m.get("agent_ready")),
                    # 能不能在网页上直接跑：只有走 assess.py 通路的那几个
                    "web_runnable": mid in WEB_PIPELINE_MODELS and adapter_exists,
                    # 有没有适配器（决定是不是「本库已接入」）
                    "has_adapter": adapter_exists,
                    "notes": m.get("notes"),
                    "sources": _sources_view(m.get("sources")),
                    "docs": docs_by_model.get(mid, []),
                    "validation": vsum,
                    "profile": _profile_digest(prof, dims),
                })

            self._models = models
            self._dims = dims
            self._stamp = stamp

    # ------------------------------------------------------------------ #
    # 对外
    # ------------------------------------------------------------------ #
    def dimensions(self) -> dict[str, Any]:
        self._load()
        assert self._dims is not None
        d = self._dims
        return {
            "questions": [
                {
                    "id": q["id"], "label": q["label"], "definition": q.get("definition"),
                    "typical_outputs": q.get("typical_outputs") or [], "note": q.get("note"),
                }
                for q in d.get("questions") or []
            ],
            "data_items": [
                {
                    "id": q["id"], "label": q["label"], "definition": q.get("definition"),
                    "shape": q.get("shape"), "note": q.get("note"),
                }
                for q in d.get("data_items") or []
            ],
            "answer_levels": d.get("answer_levels") or [],
            "confidence": d.get("confidence") or [],
        }

    def models(self) -> list[dict[str, Any]]:
        """列表用的精简版：去掉 profile 全文（占整体 63%），详情接口再给。"""
        self._load()
        assert self._models is not None
        out = []
        for m in self._models:
            m = dict(m)
            p = m.get("profile")
            if p:
                m["profile"] = {
                    "group": p.get("group"),
                    "questions": p.get("questions"),
                    "primary": p.get("primary"),
                    "conditional": p.get("conditional"),
                    "confidence": p.get("confidence"),
                    "caveat_n": len(p.get("caveats") or []),
                }
            m.pop("sources", None)
            out.append(m)
        return out

    def models_full(self) -> list[dict[str, Any]]:
        self._load()
        assert self._models is not None
        return list(self._models)

    def model(self, model_id: str) -> dict[str, Any] | None:
        for m in self.models_full():
            if m["id"] == model_id:
                out = dict(m)
                out["validation_detail"] = _validation_detail(
                    ROOT / "models" / model_id / "validation.yaml")
                out["commands"] = _commands(model_id)
                return out
        return None

    def overview(self) -> dict[str, Any]:
        models = self.models()
        dims = self.dimensions()

        fams: dict[str, dict[str, Any]] = {}
        for m in models:
            f = m["family"]
            e = fams.setdefault(f, {"id": f, "label": m["family_zh"], "n": 0,
                                    "web_runnable": 0, "tested": 0, "ready": 0})
            e["n"] += 1
            e["web_runnable"] += 1 if m["web_runnable"] else 0
            e["tested"] += 1 if m["execution_status"] == "runs_example" else 0
            e["ready"] += 1 if m["agent_ready"] else 0

        return {
            "counts": {
                "models": len(models),
                "families": len(fams),
                "web_runnable": sum(1 for m in models if m["web_runnable"]),
                "tested": sum(1 for m in models if m["execution_status"] == "runs_example"),
                "ready": sum(1 for m in models if m["agent_ready"]),
                "lic_clear": sum(1 for m in models if m["license_status"] == "clear"),
                "l1": sum(1 for m in models if m["validation_status"] == "l1_software_repro"),
                "l2": sum(1 for m in models if m["validation_status"] == "l2_statistical_validated"),
                "docs": sum(len(m["docs"]) for m in models),
                "questions": len(dims["questions"]),
                "data_items": len(dims["data_items"]),
            },
            "families": sorted(fams.values(), key=lambda x: -x["n"]),
            "pipeline_models": WEB_PIPELINE_MODELS,
        }


# --------------------------------------------------------------------------- #
# profile / validation 的摘要与细节
# --------------------------------------------------------------------------- #
def _profile_digest(prof: dict[str, Any] | None, dims: dict[str, Any]) -> dict[str, Any] | None:
    """把一份能力档案压成「问题 → 档位」的字典，网页可直接渲染矩阵。"""
    if not prof:
        return None
    qmap = {}
    for q in prof.get("questions") or []:
        qmap[q["id"]] = {"level": q.get("level"), "outputs": q.get("outputs") or []}

    dr = prof.get("data_requirements") or {}
    return {
        "group": prof.get("_group"),
        "questions": qmap,
        "primary": [k for k, v in qmap.items() if v["level"] == "primary"],
        "conditional": [k for k, v in qmap.items() if v["level"] == "conditional"],
        "scope": prof.get("scope") or {},
        "data_requirements": {
            "essential": dr.get("essential") or [],
            "recommended": dr.get("recommended") or [],
            "sufficiency": dr.get("sufficiency"),
        },
        "assumptions": prof.get("assumptions") or [],
        "caveats": prof.get("caveats") or [],
        "provenance": prof.get("provenance"),
        "evidence": prof.get("evidence"),
        "confidence": prof.get("confidence"),
    }


def _validation_summary(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        doc = _read_yaml(path) or {}
    except Exception:  # noqa: BLE001 - 坏的 yaml 由 check_registry 负责报错，这里不阻断页面
        return {"error": "无法解析"}
    checks = doc.get("checks") or []
    by_status: dict[str, int] = {}
    for c in checks:
        s = c.get("status", "unknown")
        by_status[s] = by_status.get(s, 0) + 1
    # 只留参考示例的标称信息。expected 里是上游产物的逐位期望值，
    # 页面用不到，塞进列表里会让 43 个模型的响应多出几百 KB。
    ref = doc.get("reference_example") or {}
    return {
        "overall_status": doc.get("overall_status"),
        "overall_zh": VALID_ZH.get(doc.get("overall_status"), doc.get("overall_status")),
        "n": len(checks),
        "pass": by_status.get("pass", 0),
        "fail": by_status.get("fail", 0),
        "skip": by_status.get("skip", 0) + by_status.get("not_run", 0),
        "gating_fail": sum(1 for c in checks if c.get("gating") and c.get("status") != "pass"),
        "plan_version": doc.get("plan_version"),
        "reference_example": ({"name": ref.get("name"), "dataset": ref.get("dataset")}
                              if ref else None),
    }


def _validation_detail(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        doc = _read_yaml(path) or {}
    except Exception:  # noqa: BLE001
        return None
    rows = []
    for c in doc.get("checks") or []:
        rows.append({
            "id": c.get("check_id"),
            "benchmark": c.get("benchmark"),
            "category": c.get("category"),
            "description": c.get("description"),
            "pass_criteria": c.get("pass_criteria"),
            "status": c.get("status"),
            "gating": bool(c.get("gating")),
            "evidence": c.get("evidence"),
        })
    return {"checks": rows, "overall_status": doc.get("overall_status"),
            "plan_version": doc.get("plan_version")}


def _commands(model_id: str) -> list[dict[str, str]]:
    """网页上给出「复制即可跑」的命令。只用仓库里真实的入口，不编造。"""
    cmds: list[dict[str, str]] = []
    if model_id in WEB_PIPELINE_MODELS:
        extra = ""
        if model_id == "dbsra":
            extra = " --agemat 4 --depletion 0.2,0.7 --m-prior 0.055,0.4"
        elif model_id == "cmsy":
            extra = " --resilience Medium"
        cmds.append({
            "label": "走流水线（体检 → 选型 → 跑 → 报告）",
            "cmd": f"python assess.py --catch data/catch.csv --index data/index.csv{extra} --model {model_id} --out out/run_{model_id}",
        })
    ref = ROOT / "models" / model_id / "reference"
    if ref.is_dir():
        for f in sorted(ref.iterdir()):
            if f.suffix.lower() in (".r", ".py") and ("example" in f.name or f.name.endswith("_run.R")):
                runner = "Rscript" if f.suffix.lower() == ".r" else "python"
                cmds.append({
                    "label": f"跑参考脚本 {f.name}",
                    "cmd": f'{runner} models/{model_id}/reference/{f.name}',
                })
    return cmds


_CATALOG = Catalog()


def catalog() -> Catalog:
    return _CATALOG


def to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=None, default=str)
