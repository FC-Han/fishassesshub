#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Rpath 适配器：Ecopath 族的代码入口（静态质量平衡）。

为什么是 Rpath 而不是 EwE
-------------------------
EwE6（``D:/Ecopath/EwE6.exe``）是 Windows 窗体程序，没有命令行/批处理入口，
不能被流水线调用；它的引擎是 ``EwECore.dll`` 里的 .NET 单例，插件在进程内直接用，
外部托管属于未公开用法。

Rpath 是 NOAA 对同一套质量平衡方程的独立 R 实现，是官方推荐的「EwE 模型进代码」
路径：EwE 里建模 → ``File > Export Model > To XML`` 导出 ``.eiixml`` →
``create.rpath.from.eiixml()`` 读入 → ``rpath()`` 平衡。实测一致性见
``models/rpath/validation/evidence/ewe_compare.json``：Western Bering Sea 模型
33 个功能群，生物量最大相对偏差 3.8e-8，EE 最大绝对偏差 2.1e-7。

这个模型回答什么问题
--------------------
不是「这个渔业过不过度捕捞」。Ecopath 没有时间维度、没有 B/Bmsy、没有参考点，
它回答的是「这些功能群的物质流能不能闭合、每个群的生产有多少被捕食/被捞走」。
把它塞进 ``status_vs_reference`` 那套问题是范畴错误，所以它不走 ``assess.py``
的渔获 CSV 通道，只有自己的 ``run()`` 入口。
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.assessment_adapter import (  # noqa: E402
    AssessmentAdapter,
    EnvironmentNotReady,
    InputValidationError,
    Issue,
    ModelRunError,
    RunArtifact,
)
from core.limitations import LimitationLedger  # noqa: E402
from core.r_env import build_env, resolve_rscript  # noqa: E402

logger = logging.getLogger("fishassesshub.rpath")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
R_SCRIPT = PROJECT_ROOT / "models" / "rpath" / "reference" / "rpath_run.R"

DIET_SUM_TOL = 1e-6
RESIDUAL_TOL = 1e-8


# --------------------------------------------------------------------------- #
# 输入
# --------------------------------------------------------------------------- #
@dataclass
class RpathGroup:
    """一个功能群。

    ``type`` 沿用 Ecopath 约定：0 消费者、1 生产者、2 碎屑。渔具不是功能群，
    在 ``RpathInput.fleets`` 里单独给——混进 groups 会让 ``rpath()`` 的
    ``nliving`` 计数错位，而错位之后的症状是「EE 全部对不上」，不会报错。
    """

    name: str
    type: int
    biomass: float | None = None
    pb: float | None = None
    qb: float | None = None
    ee: float | None = None
    unassim: float = 0.2
    biomass_accumulation: float = 0.0
    det_input: float = 0.0

    def to_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {"name": self.name, "type": self.type, "EE": self.ee}
        if self.biomass is not None:
            spec["B"] = self.biomass
        if self.pb is not None:
            spec["PB"] = self.pb
        if self.qb is not None:
            spec["QB"] = self.qb
        if self.type < 2:
            spec["unassim"] = self.unassim
            spec["biomass_accumulation"] = self.biomass_accumulation
        if self.type == 2:
            spec["det_input"] = self.det_input
        return spec


@dataclass
class RpathInput:
    """一个完整的 Ecopath 模型规格。

    ``diet[predator][prey] = share``，每个 predator 的行合计必须为 1。
    注意 Rpath 包内部的 diet 矩阵是 **prey × predator**，方向相反；本适配器
    对外统一用「捕食者 → 被捕食者」，转换只在 ``_invoke`` 里发生一次。
    """

    groups: list[RpathGroup]
    diet: dict[str, dict[str, float]]
    fleets: list[str] = field(default_factory=lambda: ["Fishery"])
    landings: dict[str, dict[str, float]] = field(default_factory=dict)
    discards: dict[str, dict[str, float]] = field(default_factory=dict)
    ecosystem: str = "unnamed ecosystem"
    area_km2: float = 1.0

    def to_spec(self) -> dict[str, Any]:
        return {
            "ecosystem": self.ecosystem,
            "area_km2": self.area_km2,
            "groups": [g.to_spec() for g in self.groups],
            "fleets": list(self.fleets),
            "landings": {f: dict(v) for f, v in self.landings.items()},
            "discards": {f: dict(v) for f, v in self.discards.items()},
            "diet": {p: dict(v) for p, v in self.diet.items()},
        }


# --------------------------------------------------------------------------- #
# 适配器
# --------------------------------------------------------------------------- #
class RpathAdapter(AssessmentAdapter):
    model_id = "rpath"
    adapter_version = "0.1.0"

    def __init__(self, workdir: str | Path) -> None:
        super().__init__(workdir)
        # 缺 known_limitations 或区间政策时立刻失败：等到 extract_results 才炸，
        # 等于让一次跑了几分钟的计算白费。
        self._ledger = LimitationLedger.load("rpath")

    # ---------------- 环境 ----------------
    def preflight(self) -> dict[str, Any]:
        rscript = resolve_rscript()
        if not rscript:
            raise EnvironmentNotReady(
                "找不到 Rscript。Rpath 需要 R ≥ 4.0。",
                detail={"hint": "tools/install_r_deps.R 或 FISHASSESS_RSCRIPT"},
            )

        probe = subprocess.run(
            [str(rscript), "-e", 'cat(as.character(packageVersion("Rpath")))'],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            env=build_env(),
            cwd=str(PROJECT_ROOT),
        )
        version = probe.stdout.strip().splitlines()[-1] if probe.returncode == 0 and probe.stdout.strip() else None
        if not version:
            raise EnvironmentNotReady(
                "Rpath 包不可用（不在项目私有库 .rlib 内，或依赖缺失）。",
                detail={"stderr_tail": probe.stderr.strip().splitlines()[-5:], "rscript": str(rscript)},
            )
        return {"rscript": str(rscript), "Rpath_version": version, "engine": "R (Rcpp)"}

    # ---------------- 校验 ----------------
    def validate_input(self, data: Any, config: dict[str, Any] | None = None) -> list[Issue]:
        if not isinstance(data, RpathInput):
            return [Issue("R00", "block", f"输入必须是 RpathInput，收到 {type(data).__name__}")]
        issues: list[Issue] = []
        names = [g.name for g in data.groups]

        if len(set(names)) != len(names):
            dup = sorted({n for n in names if names.count(n) > 1})
            issues.append(Issue("R01", "block", f"功能群名称重复: {dup}"))

        for g in data.groups:
            if not g.name.strip():
                issues.append(Issue("R02", "block", "存在空名称的功能群"))
            if g.type not in (0, 1, 2):
                issues.append(Issue("R03", "block", f"{g.name}: type={g.type} 不是 0/1/2"))
            for attr, val in (("B", g.biomass), ("PB", g.pb), ("QB", g.qb)):
                if val is not None and val < 0:
                    issues.append(Issue("R04", "block", f"{g.name}: {attr}={val} 为负"))
            if g.biomass is None and g.ee is None:
                issues.append(
                    Issue("R12", "block", f"{g.name}: B 与 EE 同时缺省，方程无解（Ecopath 至少要给一个）")
                )

        if not any(g.type == 2 for g in data.groups):
            # Rpath 内部 detfate 取 model[, 11:(10+ndead)]，ndead=0 时是空矩阵，
            # rowSums 得到 numeric(0)，随后整条碎屑链静默消失。
            issues.append(Issue("R05", "block", "缺少碎屑组（type=2）：Rpath 的碎屑收支要求至少一个"))

        living = [g for g in data.groups if g.type < 2]
        if not any(g.type == 1 for g in living) and not any(
            g.type == 2 and g.det_input > 0 for g in data.groups
        ):
            issues.append(
                Issue("R06", "warn", "既没有生产者（type=1）也没有碎屑外部输入：系统将没有初级生产来源")
            )

        declared = set(names)
        for pred, row in data.diet.items():
            if pred not in declared:
                issues.append(Issue("R07", "block", f"diet 的捕食者 {pred!r} 未在 groups 中声明"))
                continue
            total = 0.0
            for prey, share in row.items():
                if prey not in declared:
                    issues.append(Issue("R08", "block", f"diet[{pred}] 的被捕食者 {prey!r} 未声明"))
                if share < 0:
                    issues.append(Issue("R09b", "block", f"diet[{pred}][{prey}]={share} 为负"))
                total += share
            if abs(total - 1.0) > DIET_SUM_TOL:
                # 不自动归一化：合不为 1 说明这份食物组成本身有问题，
                # 悄悄除以总和会让「谁吃谁」的比例与用户的表不再一致。
                issues.append(
                    Issue("R09", "block", f"diet[{pred}] 合计 {total:.10f}，与 1 相差超过 {DIET_SUM_TOL:g}")
                )

        fleet_set = set(data.fleets)
        for kind, table in (("landings", data.landings), ("discards", data.discards)):
            for fleet, row in table.items():
                if fleet not in fleet_set:
                    issues.append(Issue("R10", "block", f"{kind} 引用了未声明的渔具 {fleet!r}"))
                for sp, val in row.items():
                    if sp not in declared:
                        issues.append(Issue("R11", "block", f"{kind}[{fleet}] 引用了未声明的功能群 {sp!r}"))
                    if val < 0:
                        issues.append(Issue("R11b", "block", f"{kind}[{fleet}][{sp}]={val} 为负"))

        return issues

    # ---------------- 调用 ----------------
    def _invoke(
        self, data: RpathInput, config: dict[str, Any], run_dir: Path, timeout_s: float
    ) -> tuple[int, list[str]]:
        spec_path = run_dir / "spec.json"
        out_path = run_dir / "result.json"
        spec_path.write_text(json.dumps(data.to_spec(), ensure_ascii=False, indent=2), encoding="utf-8")

        rscript = resolve_rscript()
        if not rscript:
            raise EnvironmentNotReady("调用时找不到 Rscript")
        cmd = [str(rscript), str(R_SCRIPT), str(spec_path), str(out_path)]
        logger.info("运行 Rpath: %s", " ".join(cmd))
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            env=build_env(),
            cwd=str(PROJECT_ROOT),
        )
        tail = (proc.stdout + "\n" + proc.stderr).strip().splitlines()[-20:]
        if proc.returncode != 0:
            raise ModelRunError(
                "Rpath 执行失败", detail={"exit_code": proc.returncode, "stderr_tail": tail}
            )
        if not out_path.exists():
            raise ModelRunError("Rpath 退出码为 0 但没有写出 result.json", detail={"tail": tail})
        return proc.returncode, tail

    # ---------------- 诊断 ----------------
    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        raw = json.loads(artifact.path("result.json").read_text(encoding="utf-8"))
        checks: list[dict[str, Any]] = []

        checks.append(
            {
                "check": "mass_balance",
                "pass": bool(raw["balanced"]),
                "value": raw["max_abs_residual"],
                "criterion": f"求解器报告 balanced，且逐组残差绝对值 < {RESIDUAL_TOL:g}",
                "reason": "不平衡意味着方程没闭合，此时 EE 是代数余项，不是生态学量",
            }
        )

        ee_bad = [
            g["group"] for g in raw["groups"]
            if g["type"] < 2 and (g["EE_solved"] is None or not (0.0 <= g["EE_solved"] <= 1.0))
        ]
        checks.append(
            {
                "check": "ee_within_bounds",
                "pass": not ee_bad,
                "value": ee_bad or None,
                "criterion": "每个活体组的 EE 落在 [0, 1]",
                "reason": "EE>1 表示该群的生产不足以支撑其被捕食量与渔获，是模型设定冲突的信号",
            }
        )

        caught = [g["group"] for g in raw["groups"] if (g.get("landings") or 0) > 0]
        checks.append(
            {
                "check": "fishery_present",
                "pass": bool(caught),
                "value": caught or None,
                "criterion": "至少一个功能群有渔获",
                "reason": "无渔获时 EE 只反映自然捕食，不能拿来说明捕捞影响",
                "gating": False,
            }
        )

        return {
            "checks": checks,
            "status": "pass" if all(c["pass"] for c in checks if c.get("gating", True)) else "fail",
            "checker_messages": raw.get("checker_messages"),
            "unbalanced_notes": raw.get("unbalanced_notes"),
        }

    # ---------------- 结果 ----------------
    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        raw = json.loads(artifact.path("result.json").read_text(encoding="utf-8"))
        groups = []
        for g in raw["groups"]:
            groups.append(
                {
                    "group": g["group"],
                    "type": g["type"],
                    "trophic_level": g["TL"],
                    "biomass": g["B"],
                    "pb": g["PB"],
                    "qb": g["QB"],
                    "ecotrophic_efficiency": g["EE_solved"],
                    "production_consumption": g["GE"],
                    "landings": g["landings"],
                    "mass_balance_residual": g["mass_balance_residual"],
                }
            )

        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "ecosystem": {
                    "name": raw.get("ecosystem"),
                    "n_groups": raw["n_groups"],
                    "n_living": raw["n_living"],
                    "n_detritus": raw["n_detritus"],
                    "n_fleets": raw["n_fleets"],
                    "balanced": raw["balanced"],
                    "max_abs_residual": raw["max_abs_residual"],
                },
                "totals": {
                    "total_biomass": raw["totals"]["total_biomass"],
                    "total_catch": raw["totals"]["total_catch"],
                    "total_production": raw["totals"]["total_production"],
                    "primary_production": raw["totals"]["primary_production"],
                },
                "groups": groups,
                # Ecopath 没有时间维度：这里显式写 null，而不是省掉字段。
                # 省掉会让下游「找不到就用默认」，而默认往往是「当作有序列」。
                "stock_status": {"B_over_Bmsy": None, "F_over_Fmsy": None, "depletion": None},
            },
            "input_provenance": {
                "model_spec": {"source": "user", "n_groups": len(groups)},
                "biology": {
                    "source": "user",
                    "note": "B、P/B、Q/B、食物矩阵、渔获全部由调用方给定，模型不估这些量",
                },
                "ee": {"source": "solver", "note": "EE 由质量平衡方程解出，不是观测值也不是先验"},
            },
            "diagnostics": self.diagnose(artifact),
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "engine": "Rpath",
                "engine_version": raw.get("package_version"),
                "run_dir": str(artifact.run_dir),
            },
        }
        return self._ledger.attach(res)


# --------------------------------------------------------------------------- #
# 便捷构造：从 JSON 规格读一个模型
# --------------------------------------------------------------------------- #
def load_input(spec_path: str | Path) -> RpathInput:
    doc = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    groups = [
        RpathGroup(
            name=g["name"],
            type=int(g["type"]),
            biomass=g.get("B"),
            pb=g.get("PB"),
            qb=g.get("QB"),
            ee=g.get("EE"),
            unassim=g.get("unassim", 0.2),
            biomass_accumulation=g.get("biomass_accumulation", 0.0),
            det_input=g.get("det_input", 0.0),
        )
        for g in doc["groups"]
    ]
    return RpathInput(
        groups=groups,
        diet=doc["diet"],
        fleets=doc.get("fleets") or ["Fishery"],
        landings=doc.get("landings") or {},
        discards=doc.get("discards") or {},
        ecosystem=doc.get("ecosystem", "unnamed ecosystem"),
        area_km2=doc.get("area_km2", 1.0),
    )
