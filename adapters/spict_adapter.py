#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT 适配器。

只做四件事：校验输入、调用官方 R 脚本、解析产物、归档诊断。
不重写模型数学，不改官方代码，不从源码构建——模型更新时只需换版本号。

时间语义是这个适配器存在的核心理由：
SPiCT 的渔获是区间观测（[timeC, timeC+dtc)），丰度指数是时点观测（timeI）。
把两者压成同一个 year 列，模型照样收敛、照样出参考点，但结论已经偏了。
所以 R01/R02 是阻断级规则，而不是「建议注意」。
"""

from __future__ import annotations

import csv
import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core import r_env
from core.assessment_adapter import (
    AssessmentAdapter,
    EnvironmentNotReady,
    Issue,
    ModelRunError,
    RetryableError,
    RunArtifact,
)
from core.limitations import LimitationLedger

logger = logging.getLogger("fishassesshub.adapter.spict")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
R_SCRIPT = PROJECT_ROOT / "models" / "spict" / "reference" / "spict_fit.R"


# --------------------------------------------------------------------------- #
# 输入结构
# --------------------------------------------------------------------------- #
@dataclass
class SpictInput:
    """与 SPiCT 的 inp 结构对齐，但显式区分两类时间。"""

    catch_time: list[float]      # 区间左端点
    catch: list[float]
    catch_flag: list[int]        # -1 = 缺失
    index_time: list[float]      # 观测时点
    index: list[float]
    index_flag: list[int]
    dtc: float = 1.0             # 渔获区间步长
    dti: float = 1.0             # 指数时间步长

    def as_dict(self) -> dict[str, Any]:
        return {
            "catch_time": self.catch_time,
            "catch": self.catch,
            "catch_flag": self.catch_flag,
            "index_time": self.index_time,
            "index": self.index,
            "index_flag": self.index_flag,
            "dtc": self.dtc,
            "dti": self.dti,
        }


# --------------------------------------------------------------------------- #
# 校验规则（与 model.yaml 的 applicability_rules 一一对应）
# --------------------------------------------------------------------------- #
def check_index_present(data: SpictInput, config: dict | None = None) -> list[Issue]:
    """R04：无指数则不可识别，应改用纯渔获方法。"""
    if not data.index_time or not data.index:
        return [
            Issue(
                "R04",
                "block",
                "未提供丰度指数。SPiCT 在无指数时参数不可识别，应改用 CMSY 等纯渔获方法。",
                "index",
            )
        ]
    return []


def check_catch_non_negative(data: SpictInput, config: dict | None = None) -> list[Issue]:
    """R03：渔获必须非负，缺失要用 flag 而不是 0。"""
    issues: list[Issue] = []
    for i, value in enumerate(data.catch):
        if value is None:
            issues.append(Issue("R03", "block", "渔获含空值，请用 flag=-1 标记缺失", f"catch[{i}]"))
        elif value < 0:
            issues.append(Issue("R03", "block", f"渔获为负值 {value}，物理上不成立", f"catch[{i}]"))
    return issues


def check_catch_interval_alignment(data: SpictInput, config: dict | None = None) -> list[Issue]:
    """R01：渔获为区间观测，时间轴必须连续等步长，且三列等长。"""
    issues: list[Issue] = []
    n = len(data.catch_time)
    if not (n == len(data.catch) == len(data.catch_flag)):
        issues.append(
            Issue(
                "R01",
                "block",
                f"渔获三列长度不一致: time={n}, obs={len(data.catch)}, flag={len(data.catch_flag)}",
                "catch",
            )
        )
    if n < 2:
        issues.append(Issue("R01", "block", f"渔获序列仅 {n} 个时间点，不足以估计过程误差", "catch_time"))
        return issues

    for i in range(1, n):
        step = round(data.catch_time[i] - data.catch_time[i - 1], 6)
        if step <= 0:
            issues.append(
                Issue("R01", "block", f"渔获时间未严格递增: {data.catch_time[i-1]} → {data.catch_time[i]}", f"catch_time[{i}]")
            )
        elif abs(step - data.dtc) > 1e-6:
            issues.append(
                Issue(
                    "R01",
                    "block",
                    f"渔获区间步长不一致: 第 {i} 段为 {step}，但 dtc={data.dtc}。"
                    "SPiCT 把 timeC 当区间左端点，步长漂移会让区间重叠或留空。",
                    f"catch_time[{i}]",
                )
            )
    return issues


def check_index_within_catch_window(data: SpictInput, config: dict | None = None) -> list[Issue]:
    """R02：指数时点必须落在渔获覆盖窗口内。"""
    issues: list[Issue] = []
    if not data.catch_time or not data.index_time:
        return issues

    lower = min(data.catch_time)
    upper = max(data.catch_time) + data.dtc
    for i, t in enumerate(data.index_time):
        if t < lower or t > upper:
            issues.append(
                Issue(
                    "R02",
                    "block",
                    f"指数时点 {t} 落在渔获窗口 [{lower}, {upper}] 之外。"
                    "模型会外推，但外推区间的状态估计没有数据支撑。",
                    f"index_time[{i}]",
                )
            )
    if len(data.index_time) != len(data.index):
        issues.append(
            Issue("R02", "block", f"指数两列长度不一致: time={len(data.index_time)}, obs={len(data.index)}", "index")
        )
    return issues


def check_index_scale_sanity(data: SpictInput, config: dict | None = None) -> list[Issue]:
    """R05：指数与渔获量级过于接近时，提示可能的单位或标准化问题（仅警告）。"""
    catches = [c for c in data.catch if c and c > 0]
    indices = [v for v in data.index if v and v > 0]
    if not catches or not indices:
        return []

    catches_sorted = sorted(catches)
    indices_sorted = sorted(indices)
    c_med = catches_sorted[len(catches_sorted) // 2]
    i_med = indices_sorted[len(indices_sorted) // 2]
    if c_med <= 0:
        return []

    ratio = i_med / c_med
    if 0.5 <= ratio <= 2.0:
        return [
            Issue(
                "R05",
                "warn",
                f"指数中位数与渔获中位数之比为 {ratio:.2f}，量级过于接近。"
                "请确认指数已标准化/无量纲，否则可捕系数 q 会吸收掉单位错误。",
                "index",
            )
        ]
    return []


RULES = (
    check_catch_interval_alignment,
    check_index_within_catch_window,
    check_catch_non_negative,
    check_index_present,
    check_index_scale_sanity,
)


# --------------------------------------------------------------------------- #
# 适配器
# --------------------------------------------------------------------------- #
class SpictAdapter(AssessmentAdapter):
    model_id = "spict"
    adapter_version = "0.1.0"

    def __init__(
        self,
        workdir: str | Path,
        rscript: str | None = None,
        rlib: str | Path | None = None,
        require_private_lib: bool = True,
        autodiscover: bool = True,
    ) -> None:
        super().__init__(workdir)
        # 显式参数 > FISHASSESS_RSCRIPT > config/r_env.json > PATH > 注册表 > 候选路径
        self.rscript = r_env.resolve_rscript(rscript, autodiscover=autodiscover)
        self.rlib = r_env.resolve_rlib(rlib)
        # 默认强制私有库：否则「装在哪」与「用哪个」脱钩，版本审计失去意义
        self.require_private_lib = require_private_lib
        self._env = r_env.build_env(self.rlib)
        # 限制台账：从 model.yaml 装载，构造时就校验 affects 词表。
        # 放在这里而不是 extract_results 里，是为了让「清单缺失/拼错」在实例化时暴露。
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 环境 ----------------
    def preflight(self) -> dict[str, Any]:
        if not R_SCRIPT.exists():
            raise EnvironmentNotReady(
                f"找不到 R 调用脚本: {R_SCRIPT}",
                detail={"expected_path": str(R_SCRIPT)},
            )
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript。SPiCT 是 R 包，没有解释器就无法运行；"
                "本适配器不会返回任何替代数值。",
                detail={
                    "hint": "设置 FISHASSESS_RSCRIPT 指向 Rscript.exe，或写入 config/r_env.json 的 rscript 字段",
                    **r_env.describe(),
                },
            )

        # 显式指定的路径可能不存在。这里报「指定的不可用」，而不是回落到别的 R。
        if not Path(self.rscript).exists():
            raise EnvironmentNotReady(
                f"E_ENV_NO_R：指定的 Rscript 不存在: {self.rscript}",
                detail={
                    "configured_rscript": self.rscript,
                    "hint": "检查 FISHASSESS_RSCRIPT / config/r_env.json；本适配器不会改用其它 R 代替",
                },
            )

        probe = subprocess.run(
            [
                self.rscript,
                "-e",
                'cat(as.character(utils::packageVersion("spict")), "\\n", '
                'dirname(system.file(package="spict")), "\\n", sep="")',
            ],
            capture_output=True,
            text=True,
            timeout=60,
            env=self._env,
        )
        if probe.returncode != 0:
            raise EnvironmentNotReady(
                "E_ENV_NO_PKG：R 已找到但 spict 包不可用。"
                "注意 SPiCT 不在 CRAN，须 remotes::install_github(DTUAqua/spict/spict)；"
                "本项目用 tools/install_r_deps.R 装进私有库。",
                detail={
                    "rscript": self.rscript,
                    "r_libs_user": self._env.get("R_LIBS_USER"),
                    "stderr": probe.stderr.strip()[-800:],
                },
            )

        lines = [ln.strip() for ln in probe.stdout.strip().splitlines() if ln.strip()]
        spict_version = lines[0] if lines else "unknown"
        pkg_dir = lines[1] if len(lines) > 1 else ""

        # 关键校验：包必须真的来自私有库，而不是被系统库/用户库的同名包顶替
        if self.require_private_lib:
            if not r_env.is_in_private_lib(pkg_dir, self.rlib):
                raise EnvironmentNotReady(
                    f"E_ENV_LIB_ESCAPE：spict {spict_version} 解析到了私有库之外的路径，"
                    "违反「不污染、可审计」约束。",
                    detail={
                        "resolved_pkg_dir": pkg_dir,
                        "expected_private_lib": str(self.rlib),
                        "r_libs_user": self._env.get("R_LIBS_USER"),
                        "hint": "确认 .Rprofile 未被覆盖，或删除系统库中的 spict 后重装到私有库",
                    },
                )

        return {
            "rscript": self.rscript,
            "r_version": self._r_version(),
            "spict_version": spict_version,
            "spict_path": pkg_dir,
            "private_lib": str(self.rlib),
            "private_lib_ok": True,
            "r_libs_user": self._env.get("R_LIBS_USER"),
            "r_script": str(R_SCRIPT),
        }

    def _r_version(self) -> str:
        proc = subprocess.run(
            [self.rscript, "-e", "cat(R.version.string)"],
            capture_output=True,
            text=True,
            timeout=60,
            env=self._env,
        )
        return proc.stdout.strip()

    # ---------------- 校验 ----------------
    def validate_input(self, data: SpictInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        for rule in RULES:
            issues.extend(rule(data, config))
        blocking = sum(1 for i in issues if i.severity == "block")
        logger.info("输入校验完成: 共 %d 项，阻断 %d 项", len(issues), blocking)
        return issues

    # ---------------- 执行 ----------------
    def _invoke(
        self, data: SpictInput, config: dict[str, Any], run_dir: Path, timeout_s: float
    ) -> tuple[int, list[str]]:
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript，无法执行 SPiCT。适配器不返回任何替代数值。",
                detail={"hint": "安装 R + Rtools 后重试，或设置 FISHASSESS_RSCRIPT"},
            )

        input_dir = run_dir / "input"
        input_dir.mkdir(parents=True, exist_ok=True)

        with (input_dir / "catch.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["time", "obsC", "flag"])
            for t, v, fl in zip(data.catch_time, data.catch, data.catch_flag):
                writer.writerow([t, v, fl])

        with (input_dir / "index.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["time", "obsI", "flag"])
            for t, v, fl in zip(data.index_time, data.index, data.index_flag):
                writer.writerow([t, v, fl])

        cmd = [self.rscript, str(R_SCRIPT), str(input_dir), str(run_dir)]
        logger.info("执行: %s", " ".join(cmd))

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                cwd=str(run_dir),
                env=self._env,
            )
        except subprocess.TimeoutExpired as exc:
            raise RetryableError(
                f"E_TIMEOUT：拟合超过 {timeout_s:.0f}s 墙钟上限，子进程已终止",
                detail={"timeout_s": timeout_s},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
        (run_dir / "stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

        if proc.returncode == 2:
            error_file = run_dir / "error.txt"
            message = error_file.read_text(encoding="utf-8").strip() if error_file.exists() else "R 端未留下错误信息"
            raise ModelRunError(f"E_FIT_ERROR：{message}", detail={"exit_code": 2, "tail": tail[-10:]})

        return proc.returncode, tail

    # ---------------- 结果 ----------------
    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        if not key_file.exists():
            raise ModelRunError(
                f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有 key_quantities.json，无法提取结果",
                detail=artifact.to_dict(),
            )

        with key_file.open(encoding="utf-8") as fh:
            key = json.load(fh)

        params: list[dict[str, Any]] = []
        params_file = artifact.path("params.csv")
        if params_file.exists():
            with params_file.open(encoding="utf-8", newline="") as fh:
                params = [{"name": r["parameter"], "estimate": float(r["estimate"])} for r in csv.DictReader(fh)]

        sd_raw: list[dict[str, Any]] = []
        sd_file = artifact.path("sd.csv")
        if sd_file.exists():
            with sd_file.open(encoding="utf-8", newline="") as fh:
                sd_raw = [dict(r) for r in csv.DictReader(fh)]

        # 区间：R 端用 get.par(<log 名>, exp = TRUE, CI = 0.95) 取的 delta 法区间。
        # 2026-11-22 之前这里一律写 ci_available=False，理由是「get.par 的 ll/ul 是 ±Inf」。
        # 那是把 CI 当开关用了（CI 是概率水平，传 TRUE 等于传 1，z = qnorm(1) = Inf）。
        # 现在按 0.95 取值，区间可用；但 calibrated 仍为 False——名义 95%，实测覆盖率不是。
        ci_block = key.get("ci") or {}
        ci_level = key.get("ci_level")

        def quantity(value: Any, unit: str, name: str, ci_key: str | None = None) -> dict[str, Any]:
            node = ci_block.get(ci_key) if ci_key else None
            interval = None
            if isinstance(node, dict) and node.get("lower") is not None and node.get("upper") is not None:
                interval = {
                    "level": ci_level,
                    "lower": node["lower"],
                    "upper": node["upper"],
                    "semantics": "confidence",
                    "method": key.get("ci_method") or "delta method on log scale",
                    "calibrated": False,
                }
            return {
                "name": name,
                "value": value,
                "unit": unit,
                "interval": interval,
                "sd": None,
                "sd_source": "未从 R 端解析；原始参数标准差见 sd.csv 与 summary.txt",
            }

        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    "B_over_Bmsy": quantity(key.get("B_Bmsy"), "ratio", "B/Bmsy", "B_Bmsy"),
                    "F_over_Fmsy": quantity(key.get("F_Fmsy"), "ratio", "F/Fmsy", "F_Fmsy"),
                },
                "reference_points": {
                    "MSY": quantity(key.get("MSY"), "biomass/time", "MSY", "MSY"),
                    "Fmsy": quantity(key.get("Fmsy"), "1/time", "Fmsy", "Fmsy"),
                    "Bmsy": quantity(key.get("Bmsy"), "biomass", "Bmsy", "Bmsy"),
                },
            },
            "parameters": params,
            "parameter_sd_raw": sd_raw,
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "spict_version": key.get("spict_version"),
                "r_version": key.get("r_version"),
                "nobs_catch": key.get("nobs_catch"),
                "nobs_index": key.get("nobs_index"),
            },
            "r_warnings": key.get("warnings") or [],
        }
        # 限制随产物一起返回：run_scope 按本次产物里真正出现的字段筛选，
        # 并在挂载前扫描措辞——名义 95% 区间不许被写成「95% 置信」。
        return self._ledger.attach(res)

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        diag_file = artifact.path("diagnostics.json")
        if not diag_file.exists():
            raise ModelRunError(
                f"E_DIAG_MISSING：{artifact.run_dir} 下没有 diagnostics.json",
                detail=artifact.to_dict(),
            )

        with diag_file.open(encoding="utf-8") as fh:
            diag = json.load(fh)

        if "items" not in diag:
            # 旧版产物（schema 1.0）只有 convergence_ok / sd_finite。
            # 证据不全不能算 available：这里显式降级为「不足以判定」。
            return {
                "schema_version": "1.0-legacy",
                "convergence": bool(diag.get("convergence_ok")),
                "sd_finite": bool(diag.get("sd_finite")),
                "osa_residuals": None,
                "retrospective": None,
                "items": {},
                "failed_items": [],
                "unknown_items": [
                    "osa_residuals",
                    "retrospective",
                    "production_curve",
                    "uncertainty",
                    "initial_values",
                ],
                "usable": False,
                "note": (
                    "diagnostics.json 是旧版格式，只有收敛与标准差两项；"
                    "缺 5 条验收证据，usable 强制为 False。重跑即可生成 v2。"
                ),
            }

        items = diag.get("items") or {}

        def item(name: str) -> dict[str, Any]:
            return items.get(name) or {}

        def passed(name: str) -> bool:
            return item(name).get("pass") is True

        osa: dict[str, Any] | None = None
        if diag.get("osa_series"):
            osa = {
                "series": diag["osa_series"],
                "pass": item("osa_residuals").get("pass"),
                "criterion": item("osa_residuals").get("criterion"),
                "min_p": item("osa_residuals").get("value"),
            }

        retro = diag.get("retrospective")
        if isinstance(retro, dict) and retro.get("available") is False:
            retro = None

        failed = list(diag.get("failed_items") or [])
        unknown = list(diag.get("unknown_items") or [])

        if failed:
            note = (
                f"未通过官方验收清单的 {len(failed)} 项：{', '.join(failed)}。"
                "usable=False：清单要求全部通过，不能因为收敛就放行。"
            )
        elif unknown:
            note = f"有 {len(unknown)} 项缺少判定证据：{', '.join(unknown)}。证据不全不算通过。"
        else:
            note = "通过 spict 官方验收清单全部机检项；通过筛子不等于评估科学上正确。"

        return {
            "schema_version": diag.get("schema_version"),
            "checklist_source": diag.get("checklist_source"),
            "convergence": passed("convergence"),
            "sd_finite": passed("sd_finite"),
            "osa_residuals": osa,
            "retrospective": retro,
            "items": items,
            "failed_items": failed,
            "unknown_items": unknown,
            "message": item("convergence").get("reason"),
            "usable": bool(diag.get("usable")),
            "note": note,
        }
