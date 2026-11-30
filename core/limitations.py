#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 ``model.yaml`` 的 known_limitations 接到输出层。

为什么需要这个模块
------------------
``known_limitations`` 原本只是文档：适配器跑完返回 ``{"B_Bmsy": 0.62}``，
调用方（人或智能体）看不到「这个 0.62 有 27.6% 的中位偏差」「这个区间实际覆盖率
只有 0.78」。文档写得再清楚，只要不进产物就等于没写——因为下游信任的是产物。

这里做三件事：

1. **把限制按「会不会影响本次输出」分成两级**。``run_scope`` 是这次数据触发的
   （产物里真有 B_Bmsy，L01 的偏差才与本次结论有关）；``model_scope`` 是模型固有
   边界（「没做过真实资源验证」跟这次跑什么数据无关）。混在一起的结果是每次
   输出都糊上五条，用户读两条就学会忽略整个字段。
2. **把限制挂到具体的输出字段上**。``affects: ["B_Bmsy"]`` 与产物键
   ``quantities.stock_status.B_over_Bmsy`` 之间原来没有任何映射，所以「哪条限制
   管哪个数」只能靠人读。这里用 JSON 指针做映射，取不到值的限制不会被算作命中。
3. **把「不能怎么说」变成可判定的**。区间的语义（置信区间 / 先验分位数 / 无区间）
   是一个可以被写错的字符串，写错了没人拦。这里给每个模型声明一份区间政策，
   并在产物上做一次措辞扫描：出现「95% 置信区间」而该模型并未通过覆盖率校准，
   直接抛错而不是照样返回数字。

三个词表都是封闭的。词表外的 token 立即抛 ``UnknownAffectsToken``，不静默降级——
``affects`` 里拼错一个词，后果是那条限制永远不触发，而这种缺失没有任何症状。
"""

from __future__ import annotations

import copy
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import yaml

from core.assessment_adapter import AdapterError

logger = logging.getLogger("fishassesshub.limitations")

MODELS_ROOT = Path(__file__).resolve().parents[1] / "models"


# --------------------------------------------------------------------------- #
# 词表一：字段级 token → 产物里的 JSON 指针
#
# 一个 token 可以指多个位置（SPR 在 lbspr 里既有均值也有逐年序列）。
# 只要有一个指针取到非空值，就认为该限制与本次输出有关。
# --------------------------------------------------------------------------- #
FIELD_TOKENS: dict[str, tuple[str, ...]] = {
    "B_Bmsy": ("/quantities/stock_status/B_over_Bmsy",),
    "F_Fmsy": ("/quantities/stock_status/F_over_Fmsy",),
    "reference_points": ("/quantities/reference_points",),
    "SPR": (
        "/quantities/stock_status/SPR_mean",
        "/quantities/stock_status/SPR_latest",
        "/quantities/series/SPR",
    ),
    "F_over_M": ("/quantities/fishing_mortality/F_over_M", "/quantities/series/F_over_M"),
    "SL50": ("/quantities/fishing_mortality/SL50",),
    "SL95": ("/quantities/fishing_mortality/SL95",),
    "smoothed_series": ("/quantities/smoothed",),
    "all_quantities": ("/quantities",),
    # dbsra：接台账时才发现它的五条限制一条都没指向具体数字，全落在「用途」上。
    # 但 OFL 中位数随先验从 42.3 变到 99.5 是实测事实，不挂到 OFL 上，
    # 最该被看到的那条限制就藏在一句与数字无关的说明里了。
    "OFL": ("/quantities/management/OFL",),
    "B_over_B0": ("/quantities/stock_status/depletion",),
    # sam：接适配器时发现 L02（区间覆盖率未知）只指向「用途」，一个字段都没有。
    # 但它约束的恰恰是 SSB/Fbar/Rec 这三条序列的 Low/High——不挂上去，
    # 这条限制就会以「一句与数字无关的说明」的形式待在三张表旁边。
    "ssb_series": ("/quantities/series/ssb",),
    "fbar_series": ("/quantities/series/fbar",),
    "recruitment_series": ("/quantities/series/recruitment",),
    # rpath：Ecopath 的结果不是「一个数」，是一张逐功能群的表（EE / 营养级 / B）。
    # 指针只能指到整张表，因为分组名由调用方给定、事先不知道。
    # 粒度变粗的代价是「EE 那条限制」与「这张表里任意一行」都算命中，
    # 但这比「限制全部落到 model_scope、与数字脱钩」要好——后者等于没挂。
    "ecotrophic_efficiency": ("/quantities/groups",),
    "trophic_level": ("/quantities/groups",),
    "primary_production": ("/quantities/totals/primary_production",),
}

# --------------------------------------------------------------------------- #
# 词表二：约束「这份产物能拿来做什么」的 token。
# 出现在限制里 → 该限制跟着本次输出走（run_scope）。
# --------------------------------------------------------------------------- #
OUTPUT_USE_TOKENS: frozenset[str] = frozenset(
    {
        "management_advice",
        "TAC_setting",
        "absolute_quota",
        "risk_assessment",
        "precautionary_advice",
        "management_targets",
        "threshold_comparison",
        "stock_status_advice",
        "exploitation_status_advice",
        "trend_judgement",
        "reference_point_comparison",
        "human_interpretation",
        "interval_interpretation",
        "all_uncertainty_statements",
        "fit_acceptance",
    }
)

# --------------------------------------------------------------------------- #
# 词表三：关于「这个模型本身」的断言，与本次数据无关。
# 出现在限制里 → 归入 model_scope，每次输出都带（但只带一次，不随数据增减）。
# --------------------------------------------------------------------------- #
MODEL_CLAIM_TOKENS: frozenset[str] = frozenset(
    {
        "validation_claim",
        "validation_ceiling",
        "accuracy_claims",
        "agent_readiness",
        "usability_for_new_datasets",
        "applicability_to_real_stocks",
        "selection_fitness",
        "reproducibility_across_environments",
        "reproducibility_across_implementations",
    }
)


class UnknownAffectsToken(ValueError):
    """``affects`` 里出现了词表外的 token。

    不能只是警告：拼错的 token 会让那条限制永远匹配不上任何输出字段，
    产物看起来完好无损，限制却静默消失了。
    """


class OutputContractError(AdapterError):
    """产物本身违反输出契约（措辞越界、区间语义与证据不符）。适配器 bug，不是数据问题。"""

    code = "E_CONTRACT"


# --------------------------------------------------------------------------- #
# 区间政策：每个模型对「我的区间是什么」必须给一个可判定答案
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class IntervalPolicy:
    """区间语义声明。

    semantics:
      * ``confidence``      —— 频率学区间，名义覆盖率有定义
      * ``prior_quantile``  —— 先验分位数，不存在覆盖率
      * ``none``            —— 本模型不产出区间
    calibrated:
      只有在模拟-重估里实测覆盖率达标才能为 True。为 False 时，
      「95% 置信」这类措辞被列为禁止项——名义 95% 与实际覆盖率是两件事。
    """

    semantics: str
    calibrated: bool
    label: str
    forbidden: tuple[str, ...]
    reason: str

    def __post_init__(self) -> None:
        if self.semantics not in ("confidence", "prior_quantile", "none"):
            raise ValueError(f"未知的区间语义: {self.semantics!r}")
        if self.semantics == "confidence" and not self.forbidden:
            # 声明为置信区间就必须说明哪些措辞不许用（要么已校准，要么给出禁止项）
            raise ValueError("semantics=confidence 时必须显式给出 forbidden 或 calibrated=True")

    def to_dict(self) -> dict[str, Any]:
        return {
            "semantics": self.semantics,
            "calibrated": self.calibrated,
            "label": self.label,
            "reason": self.reason,
        }


# 声明来源：models/<id>/validation.yaml 的对应检查项，见 tests/test_output_contract.py
INTERVAL_POLICIES: dict[str, IntervalPolicy] = {
    "spict": IntervalPolicy(
        semantics="confidence",
        calibrated=False,
        label="名义 95% 区间（实测覆盖率 0.776-0.880，不得表述为「95% 置信」）",
        forbidden=(
            "95% 置信",
            "95% confidence",
            "置信区间",
            "confidence interval",
            "覆盖率为 95%",
            "95% coverage",
        ),
        reason="models/spict/model.yaml#L03：nobs=60 时 8 个参数里 6 个覆盖率显著低于 0.95",
    ),
    "lbspr": IntervalPolicy(
        semantics="none",
        calibrated=False,
        label="本模型输出点估计，不含区间",
        forbidden=("置信", "confidence interval", "credible interval", "覆盖率为"),
        reason="adapters/lbsp_adapter.py 只解析 @SPR/@FM 点估计，未输出区间",
    ),
    "dbsra": IntervalPolicy(
        semantics="prior_quantile",
        calibrated=False,
        label="p025-p975 是先验分位数，不是置信区间；本模型没有似然，不存在覆盖率",
        forbidden=("置信", "confidence", "credible", "覆盖率", "coverage"),
        reason="models/dbsra/validation.yaml#interval_semantics_declared",
    ),
    "cmsy": IntervalPolicy(
        # 与 dbsra 同为 prior_quantile，但机制不同，所以理由单独写：
        # dbsra 的分位来自「先验抽样后被接受准则筛过」，cmsy 的分位来自
        # 「r-k 平面上所有能穿出渔获序列的点」。两者都不是频率学区间，
        # 但 cmsy 的宽度主要由生物量窗口决定（实测换窗口 B/Bmsy 变 20%）。
        semantics="prior_quantile",
        calibrated=False,
        label="p025-p975 是可行解分位数（给定 r 先验与生物量窗口后可穿过渔获序列的轨迹集合），"
              "既不是置信区间，也不衡量真值落入的概率",
        forbidden=("置信", "confidence", "credible", "可信区间", "覆盖率", "coverage"),
        reason="models/cmsy/model.yaml#L03",
    ),
    "aspic": IntervalPolicy(
        # ASPIC 的不确定性来自非参数 bootstrap（BOT 模式），是另一次独立运行，
        # 不是主拟合的副产物。v1 只跑 FIT 模式，所以这里不是「区间没校准」，
        # 而是「本次产物里根本没有区间」。两者对措辞的约束不同，不能混写。
        semantics="none",
        calibrated=False,
        label="点估计；SSE 模式不产出参数标准误。ASPIC 的区间要另跑 BOT 模式（bootstrap），v1 未接",
        forbidden=("置信区间", "confidence interval", "95% 置信", "可信区间", "显著低于", "显著高于", "覆盖率为"),
        reason="models/aspic/model.yaml#known_limitations（L02）",
    ),
    "ss3": IntervalPolicy(
        # 与 sam 同为 sdreport 派生，但 ss3 的情况更弱：Bratio 这一列在 Report.sso 里
        # 根本没有配对的标准误，只有参数和参考点有。所以这里不是「区间没校准」，
        # 而是「结论量压根没有区间」——两者在措辞上的约束不同，不能混写。
        semantics="none",
        calibrated=False,
        label="B/Bmsy 是点估计，无配对区间；参考点（SSB_MSY、annF_MSY）有 delta 法标准误，"
              "但那是参数不确定性的传播，不是对结论的覆盖保证",
        forbidden=("置信区间", "confidence interval", "可信区间", "显著低于", "显著高于", "覆盖率为"),
        reason="models/ss3/model.yaml#known_limitations（L02）",
    ),
    "sam": IntervalPolicy(
        # 2026-11-22 接适配器时改：原来写 semantics="none"「不产出任何区间」，
        # 那是因为当时没有适配器。现在 extract_results 会输出 ssbtable/fbartable 的
        # Low/High，它们来自 sdreport 的沃尔德区间，名义上就是 95% 置信区间。
        # 但本库没做过模拟-重估，覆盖率未知，所以 calibrated=False——
        # 两个字段分开写，是为了让下游能区分「名义是」和「实测过」。
        semantics="confidence",
        calibrated=False,
        label="名义 95% 区间（sdreport 沃尔德区间，未做校准，不得表述为「95% 置信」）",
        forbidden=(
            "95% 置信",
            "95% confidence",
            "置信区间",
            "confidence interval",
            "覆盖率为 95%",
            "95% coverage",
        ),
        reason="models/sam/model.yaml#L02：只做到 L1，未做模拟-重估，区间覆盖率未知",
    ),
    "wham": IntervalPolicy(
        # 与 sam 同一档，但倍率不同：WHAM 用 qnorm(0.975)=1.959964，名义 95%；
        # SAM 用 2×sd，名义 0.9545。数值接近，含义不同，跨模型比宽度前必须换算。
        # 覆盖率同样没测过（L01），所以 calibrated=False。
        semantics="confidence",
        calibrated=False,
        label="名义 95% 区间（log 尺度 est ± qnorm(0.975)·se，未做校准，不得表述为「95% 置信」）",
        forbidden=(
            "95% 置信",
            "95% confidence",
            "置信区间",
            "confidence interval",
            "覆盖率为 95%",
            "95% coverage",
        ),
        reason="models/wham/model.yaml#L01：只做到 L1，未做模拟-重估，区间覆盖率未知",
    ),
    "rpath": IntervalPolicy(
        # 不是「区间没校准」，是「压根没有区间这个概念」。
        # Ecopath 的 EE 是线性方程组的解：给定输入就只有一个数，没有抽样分布可言。
        # 所以这里连「名义水平」都不存在，措辞约束要比 dbsra/cmsy 更严——
        # 那两个至少还有「先验分位数」可称，这里连分位数都没有。
        semantics="none",
        calibrated=False,
        label="本模型不产出任何区间：EE 是质量平衡方程组的代数解，既无标准误也无似然",
        forbidden=("置信", "confidence", "credible", "可信", "覆盖率", "coverage", "显著"),
        reason="models/rpath/model.yaml#known_limitations（L02）",
    ),
}


# 否定语境：说明「这不是置信区间」时出现「置信」不算违规。
# 没有这一条，守卫会把自己的说明文字判成违规——一个必然发生的假阳性。
_NEGATIONS = ("不是", "非", "不得", "不能", "不应", "禁止", "切勿", "勿", "not ", "never", "≠")
_WINDOW = 20


def _is_negated(text: str, start: int) -> bool:
    head = text[max(0, start - _WINDOW) : start]
    return any(n in head for n in _NEGATIONS)


# --------------------------------------------------------------------------- #
# 限制条目
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Limitation:
    limitation_id: str
    statement: str
    affects: tuple[str, ...]
    evidence: str

    @property
    def field_tokens(self) -> list[str]:
        return [t for t in self.affects if t in FIELD_TOKENS]

    @property
    def output_use_tokens(self) -> list[str]:
        return [t for t in self.affects if t in OUTPUT_USE_TOKENS]

    @property
    def model_claim_tokens(self) -> list[str]:
        return [t for t in self.affects if t in MODEL_CLAIM_TOKENS]


def classify_token(token: str) -> str:
    if token in FIELD_TOKENS:
        return "field"
    if token in OUTPUT_USE_TOKENS:
        return "output_use"
    if token in MODEL_CLAIM_TOKENS:
        return "model_claim"
    raise UnknownAffectsToken(
        f"affects 里的 token {token!r} 不在任何词表内；"
        "新增 token 必须同时决定它属于字段/用途/模型断言三类中的哪一类"
    )


# --------------------------------------------------------------------------- #
# JSON 指针取值
# --------------------------------------------------------------------------- #
def resolve_pointer(payload: Any, pointer: str) -> Any:
    """按 JSON 指针取值，取不到返回 ``None``。

    只认 RFC 6901 的子集：本项目的指针都由代码常量给出，不含 ``~`` 与 ``/`` 转义。
    """
    node = payload
    for part in pointer.strip("/").split("/"):
        if isinstance(node, Mapping):
            if part not in node:
                return None
            node = node[part]
        elif isinstance(node, Sequence) and not isinstance(node, (str, bytes)):
            try:
                node = node[int(part)]
            except (ValueError, IndexError):
                return None
        else:
            return None
    return node


def is_populated(node: Any) -> bool:
    """判断取到的节点是否「真的有内容」。

    两条实测约定：
      * 数量对象 ``{"name":..,"value":None,...}`` 视为空——``value is None``
        在本项目里一律表示「缺失」，不是 0；
      * 只有 ``note`` 的占位符（lbspr 的 reference_points 就是这么写的）也视为空。
    """
    if node is None:
        return False
    if isinstance(node, Mapping):
        if "value" in node:
            return node["value"] is not None
        if set(node) <= {"note"}:
            return False
        return bool(node)
    if isinstance(node, (list, tuple)):
        return bool(node)
    return True


# --------------------------------------------------------------------------- #
# 台账
# --------------------------------------------------------------------------- #
class LimitationLedger:
    SCHEMA_VERSION = "1.0"

    def __init__(
        self,
        model_id: str,
        limitations: Iterable[Limitation],
        policy: IntervalPolicy,
    ) -> None:
        self.model_id = model_id
        self.limitations = tuple(limitations)
        self.policy = policy
        # 构造时就把词表查一遍：拼错的 token 在这里就死，不留到运行时
        for lim in self.limitations:
            for token in lim.affects:
                classify_token(token)

    # ---------------- 装载 ----------------
    @classmethod
    def load(cls, model_id: str, models_root: str | Path | None = None) -> "LimitationLedger":
        root = Path(models_root) if models_root else MODELS_ROOT
        model_yaml = root / model_id / "model.yaml"
        if not model_yaml.exists():
            raise FileNotFoundError(f"找不到 {model_yaml}，无法装载限制台账")
        doc = yaml.safe_load(model_yaml.read_text(encoding="utf-8")) or {}
        if doc.get("model_id") and doc["model_id"] != model_id:
            raise ValueError(f"{model_yaml} 的 model_id={doc['model_id']!r} 与请求的 {model_id!r} 不一致")

        raw = doc.get("known_limitations") or []
        if not raw:
            # 空清单不等于「没有限制」，等于「没写过」。不许静默返回空 block。
            raise ValueError(f"{model_yaml} 没有 known_limitations，无法生成限制台账")
        limitations = [
            Limitation(
                limitation_id=str(item["limitation_id"]),
                statement=str(item["statement"]),
                affects=tuple(item["affects"]),
                evidence=str(item.get("evidence", "")),
            )
            for item in raw
        ]
        if model_id not in INTERVAL_POLICIES:
            raise ValueError(f"{model_id} 没有声明区间政策，无法生成输出契约")
        return cls(model_id, limitations, INTERVAL_POLICIES[model_id])

    # ---------------- 措辞扫描 ----------------
    def scan_wording(self, payload: Mapping[str, Any]) -> list[dict[str, Any]]:
        """扫描产物里所有字符串，找出与区间政策冲突的措辞。

        扫描范围排除 ``limitations`` 块本身：那段文字里本来就要解释「这不是置信区间」。
        """
        body = {k: v for k, v in payload.items() if k != "limitations"}
        found: list[dict[str, Any]] = []

        def walk(node: Any, path: str) -> None:
            if isinstance(node, str):
                for phrase in self.policy.forbidden:
                    for m in re.finditer(re.escape(phrase), node):
                        if _is_negated(node, m.start()):
                            continue
                        found.append(
                            {
                                "path": path,
                                "phrase": phrase,
                                "context": node[max(0, m.start() - 12) : m.end() + 12],
                            }
                        )
            elif isinstance(node, Mapping):
                for k, v in node.items():
                    walk(v, f"{path}/{k}")
            elif isinstance(node, (list, tuple)):
                for i, v in enumerate(node):
                    walk(v, f"{path}/{i}")

        walk(body, "")
        return found

    # ---------------- 挂载 ----------------
    def attach(self, payload: Mapping[str, Any], *, strict: bool = True) -> dict[str, Any]:
        """返回带 ``limitations`` 块的新产物。``payload`` 本身不被修改。"""
        out = copy.deepcopy(dict(payload))

        violations = self.scan_wording(out)
        if violations and strict:
            raise OutputContractError(
                f"{self.model_id} 的产物出现 {len(violations)} 处与区间政策冲突的措辞"
                f"（语义={self.policy.semantics}，calibrated={self.policy.calibrated}）",
                detail={"violations": violations, "policy": self.policy.to_dict()},
            )
        if violations:
            # strict=False 只用于调试与测试；仍然留痕，不静默咽下
            logger.warning("%s 产物有 %d 处措辞越界（strict=False 未抛出）: %s",
                           self.model_id, len(violations), violations)

        run_scope: list[dict[str, Any]] = []
        model_scope: list[dict[str, Any]] = []
        use_case_index: dict[str, list[str]] = {}

        for lim in self.limitations:
            resolved: list[str] = []
            for token in lim.field_tokens:
                for pointer in FIELD_TOKENS[token]:
                    if is_populated(resolve_pointer(out, pointer)):
                        resolved.append(pointer)
            unresolved = [
                token
                for token in lim.field_tokens
                if not any(is_populated(resolve_pointer(out, p)) for p in FIELD_TOKENS[token])
            ]

            for token in lim.affects:
                if token in FIELD_TOKENS:
                    continue
                use_case_index.setdefault(token, []).append(lim.limitation_id)

            if resolved or lim.output_use_tokens:
                run_scope.append(
                    {
                        "limitation_id": lim.limitation_id,
                        "statement": lim.statement,
                        "affected_fields": resolved,
                        "constrains_use": list(lim.output_use_tokens),
                        "unresolved_fields": unresolved,
                        "evidence": lim.evidence,
                    }
                )
            else:
                model_scope.append(
                    {
                        "limitation_id": lim.limitation_id,
                        "statement": lim.statement,
                        "constrains_claims": list(lim.model_claim_tokens),
                        "unresolved_fields": unresolved,
                        "evidence": lim.evidence,
                    }
                )

        out["limitations"] = {
            "schema_version": self.SCHEMA_VERSION,
            "model_id": self.model_id,
            "interval_semantics": self.policy.to_dict(),
            "must_not_say": list(self.policy.forbidden),
            "run_scope": run_scope,
            "model_scope": model_scope,
            "use_case_index": use_case_index,
            "reading_note": (
                "run_scope 是本次数据触发的限制，报告对应字段时必须一并带出；"
                "model_scope 与本次数据无关，是模型的固有边界，不能用来声称已验证。"
                "must_not_say 里的措辞在任何情况下都不该出现在结论里。"
            ),
        }
        return out

    # ---------------- 自检 ----------------
    def coverage_gaps(self, payload: Mapping[str, Any]) -> list[str]:
        """产物里出现了、但没有任何限制覆盖的字段（供测试与审计用）。

        不是错误：不是每个数字都需要附带告诫。但如果一个模型的所有限制都落在
        model_scope，说明 ``affects`` 没写到点子上，产物与限制脱钩了。
        """
        body = {k: v for k, v in payload.items() if k != "limitations"}
        covered: set[str] = set()
        for lim in self.limitations:
            for token in lim.field_tokens:
                covered.update(FIELD_TOKENS[token])
        gaps = []
        for pointer in sorted(covered):
            if not is_populated(resolve_pointer(body, pointer)):
                gaps.append(pointer)
        return gaps


def attach_limitations(payload: Mapping[str, Any], model_id: str, *, strict: bool = True) -> dict[str, Any]:
    """便捷入口：每次调用都重新读 model.yaml（适配器里请缓存 ledger）。"""
    return LimitationLedger.load(model_id).attach(payload, strict=strict)
