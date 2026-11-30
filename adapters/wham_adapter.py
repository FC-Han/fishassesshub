#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WHAM（Woods Hole Assessment Model）适配器。

与 SAM / SPiCT 的适配器不同，这里 Python 侧**不试图解析模型输入**。
原因是 ASAP3 的 .dat 是一套位置敏感的固定顺序数字块（每个渔具的 CAA、DAA、
WAA、选择性开关各占若干行），自己写解析器等于重新实现 read_asap3_dat，
而出错的后果是静默错位——数字都在，含义全错。所以结构校验交给 R 侧，
Python 侧只做能确定性判断的事：

  1. 文件存在、非空、不是明显错放的格式（.RData/.rds/.csv）；
  2. 运行环境（R + wham 在私有库内）在启动前查清；
  3. R 侧失败时把 error.txt 的内容映射成具体错误码，而不是笼统报「跑失败」。

适配器拦截的六条静默错误见 models/wham/model.yaml 的 applicability_rules：
asap3 是无名 list、sdrep$sd 无名字、rep$Fbar 是矩阵、参数要用 opt$par、
newton 失败不等于结果无效、Recruitment 没有区间。这些都在 R 侧实现了，
Python 侧负责把它们变成机器可读的结论。
"""

from __future__ import annotations

import json
import logging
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

logger = logging.getLogger("fishassesshub.adapter.wham")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
R_SCRIPT = PROJECT_ROOT / "models" / "wham" / "reference" / "wham_fit.R"

# 明显不是 ASAP3 dat 的扩展名：拦在启动前，省得把 R 的解析错误翻译一遍。
# 注意 .dat 之外一律放行——ASAP3 文件常被写成 .txt 或无数扩展名，
# 拿扩展名当强判据会误拦合法输入。
WRONG_EXTENSIONS = {".rdata", ".rda", ".rds", ".csv", ".xlsx", ".json"}


def issue(severity: str, code: str, message: str, location: str = "") -> Issue:
    return Issue(rule_id=code, severity=severity, message=message, location=location)


@dataclass
class WhamInput:
    """WHAM 的输入。

    official=True 时用包内 ex1_SNEMAYT.dat；否则必须给 dat_path（ASAP3 .dat）。
    不做 JSON→矩阵的转换：WHAM 的原生输入就是 ASAP3 dat，
    发明一套中间格式只会让人在两个地方都要维护同一份含义。
    """

    official: bool = True
    dat_path: str | None = None
    config: dict[str, Any] | None = None


class WhamAdapter(AssessmentAdapter):
    model_id = "wham"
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
        self.workdir = self.workdir.resolve()
        self.rscript = r_env.resolve_rscript(rscript, autodiscover=autodiscover)
        self.rlib = r_env.resolve_rlib(rlib)
        self.require_private_lib = require_private_lib
        self._env = r_env.build_env(self.rlib)
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 输入校验 ----------------
    def validate_input(self, data: WhamInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []

        if data.official and data.dat_path:
            issues.append(issue("block", "E_INPUT_AMBIGUOUS",
                                "official 与 dat_path 只能二选一"))
        if not data.official and not data.dat_path:
            issues.append(issue("block", "E_INPUT_EMPTY",
                                "未给 official=True，也没给 dat_path"))
            return issues

        if data.dat_path:
            p = Path(data.dat_path)
            if not p.exists():
                issues.append(issue("block", "E_FILE_MISSING", f"输入文件不存在: {p}"))
                return issues
            if p.is_dir():
                # 这条容易踩：SAM 的输入是一个目录，WHAM 是一个文件。
                issues.append(issue(
                    "block", "E_INPUT_IS_DIR",
                    f"{p} 是目录。WHAM 的输入是**单个** ASAP3 .dat 文件，不是文件集；"
                    "若手上是从 SAM 转来的 11 个 .dat，需要先转换成 ASAP3 格式。"))
                return issues
            if p.suffix.lower() in WRONG_EXTENSIONS:
                issues.append(issue(
                    "block", "E_WRONG_FORMAT",
                    f"{p.suffix} 不是 ASAP3 dat。WHAM 读的是 ASAP3 的纯文本 .dat，"
                    "不是 R 的 .RData/.rds，也不是表格文件。"))
            try:
                size = p.stat().st_size
            except OSError as exc:
                issues.append(issue("block", "E_FILE_UNREADABLE", f"读不到文件属性: {exc}"))
                return issues
            if size == 0:
                issues.append(issue("block", "E_FILE_EMPTY", f"{p} 是空文件"))

        return issues

    # ---------------- 执行 ----------------
    def _invoke(
        self, data: WhamInput, config: dict[str, Any], run_dir: Path, timeout_s: float
    ) -> tuple[int, list[str]]:
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript，无法执行 WHAM。适配器不返回任何替代数值。",
                detail={"hint": "安装 R + Rtools 后重试，或设置 FISHASSESS_RSCRIPT"},
            )

        cmd = [self.rscript, str(R_SCRIPT), str(run_dir)]
        if data.official:
            cmd.append("--official")
        else:
            cmd += ["--dir", str(data.dat_path)]
        logger.info("执行: %s", " ".join(cmd))

        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True, timeout=timeout_s,
                cwd=str(run_dir), env=self._env,
            )
        except subprocess.TimeoutExpired as exc:
            # 超时是可重试的：WHAM 的 TMB 编译缓存冷启动与磁盘争用会让首次运行慢很多
            raise RetryableError(
                f"WHAM 运行超时（{timeout_s:.0f}s）",
                detail={"stdout_tail": (exc.stdout or "")[-2000:] if exc.stdout else ""},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()

        # R 侧把真正的失败原因写进 error.txt（writeLines，中文可读），
        # 比 stderr 里的最后几行有用——那几行常是 LC_CTYPE 之类的启动噪音。
        err_file = run_dir / "error.txt"
        if proc.returncode != 0 and err_file.exists():
            msg = err_file.read_text(encoding="utf-8", errors="replace").strip()
            raise ModelRunError(f"E_MODEL_RUN：{msg}", detail={"exit_code": proc.returncode})

        return proc.returncode, tail[-20:]

    # ---------------- 结果提取 ----------------
    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        if not key_file.exists():
            raise ModelRunError(
                f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有 key_quantities.json",
                detail=artifact.to_dict(),
            )
        key = json.loads(key_file.read_text(encoding="utf-8"))
        series = key.get("series") or {}

        input_used: dict[str, Any] = {}
        if artifact.path("input_used.json").exists():
            input_used = json.loads(artifact.path("input_used.json").read_text(encoding="utf-8"))

        upstream: dict[str, Any] = {}
        if artifact.path("upstream_check.json").exists():
            upstream = json.loads(artifact.path("upstream_check.json").read_text(encoding="utf-8"))

        def last(name: str) -> dict[str, Any] | None:
            recs = (series.get(name) or {}).get("records") or []
            return recs[-1] if recs else None

        ssb_last, fbar_last, rec_last = last("ssb"), last("fbar"), last("recruitment")

        payload: dict[str, Any] = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                # WHAM 不给绝对参考点（Bmsy/Fmsy）除非另行做；这里只报状态量本身，
                # 不把 B/Bmsy 之类的比值算出来冒充模型输出。
                "stock_status": {
                    "SSB_terminal": (ssb_last or {}).get("estimate"),
                },
                "fishing_mortality": {
                    "F_terminal": (fbar_last or {}).get("estimate"),
                },
                "series": {
                    name: (series.get(name) or {}).get("records")
                    for name in ("ssb", "fbar", "recruitment", "catch")
                    if name in series
                },
                "terminal_year": input_used.get("year_range", [None, None])[-1],
            },
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "r_script": str(R_SCRIPT.relative_to(PROJECT_ROOT)),
                "dataset": input_used.get("dataset"),
                "wham_version": input_used.get("wham_version"),
                "upstream_compared": upstream.get("compared"),
            },
        }
        # 区间语义必须随产物走：本模型没做覆盖率校准，产物里任何「95% 置信」都该被拦。
        return self._ledger.attach(payload)

    # ---------------- 诊断 ----------------
    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        diag_file = artifact.path("diagnostics.json")
        if not diag_file.exists():
            raise ModelRunError(
                f"E_DIAG_MISSING：{artifact.run_dir} 下没有 diagnostics.json",
                detail=artifact.to_dict(),
            )
        diag = json.loads(diag_file.read_text(encoding="utf-8"))

        items: dict[str, dict[str, Any]] = {}
        conv = diag.get("convergence")
        items["convergence"] = {
            "pass": conv == 0,
            "value": conv,
            "criterion": "convergence == 0",
            "note": diag.get("convergence_message") or "",
        }
        grad = diag.get("gradient_max_abs")
        items["gradient"] = {
            "pass": grad is not None and grad < 1e-4,
            "value": grad,
            "criterion": "max|gradient| < 1e-4",
            "note": "梯度大说明没到驻点，此时 objective 之间的比较都不可信",
        }
        items["hessian"] = {
            "pass": bool(diag.get("pd_hess")),
            "value": diag.get("pd_hess"),
            "criterion": "pdHess == TRUE",
            "note": "Hessian 非正定时 TMB 会给伪逆区间——数值存在不等于区间有效（SPiCT 那边实测过 14 例）",
        }
        # 这条单独记：官方 m1 在本机 newton 也是失败的，用它判失败会误杀正确解（R06）
        items["newton"] = {
            "pass": True,
            "value": diag.get("newton_converged"),
            "criterion": "不作为独立判据，仅记录",
            "note": "newton_converged=False 时结果仍可能正确（官方 m1 实测如此）；"
                    "以 convergence + pdHess + gradient + 上游 AIC 四条合判",
        }
        diff = diag.get("objective_abs_diff")
        items["objective_consistency"] = {
            "pass": diff is not None and diff < 1e-6,
            "value": diff,
            "criterion": "|opt$objective − fn(opt$par)| < 1e-6",
            "note": "不一致说明取错了参数向量（last.par.best 会差 3 倍）",
        }
        items["upstream_match"] = {
            "pass": bool(diag.get("upstream_compared")),
            "value": diag.get("upstream_expected_aic"),
            "criterion": "AIC 与上游 vignette 存档相差 ≤ 0.05",
            "note": "仅在 --official 且能找到存档时适用；用户数据的这项应为 False 且不判失败",
        }

        # 只有「适用于本次运行」的项参与总结论：用户数据下 upstream_match 天然 False，
        # 把它算进去会让每次用户运行都被判失败。
        applicable = ["convergence", "gradient", "hessian", "objective_consistency"]
        if diag.get("upstream_compared") is not None and diag.get("aic") is not None:
            if diag.get("upstream_expected_aic") is not None:
                applicable.append("upstream_match")

        all_pass = all(items[k]["pass"] for k in applicable)
        return {
            "model_id": self.model_id,
            "verdict": "pass" if all_pass else "fail",
            "items": items,
            "evaluated": applicable,
            "warnings": [
                f"newton_converged={diag.get('newton_converged')}（不单独判失败，见 items.newton）",
                diag.get("recruitment_note") or "",
            ],
        }

    # ---------------- 环境 ----------------
    def preflight(self) -> dict[str, Any]:
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript", detail={"hint": "设置 FISHASSESS_RSCRIPT"}
            )
        code = (
            '.libPaths(c(Sys.getenv("FAH_ROOT", "G:/assess") |> file.path(".rlib"), .libPaths()));'
            'suppressPackageStartupMessages(library(wham));'
            'cat(as.character(packageVersion("wham")), "\\n");'
            'cat(normalizePath(find.package("wham"), winslash="/"), "\\n")'
        )
        proc = subprocess.run(
            [self.rscript, "-e", code], capture_output=True, text=True,
            timeout=120, env=self._env,
        )
        if proc.returncode != 0:
            raise EnvironmentNotReady(
                "E_ENV_NO_WHAM：wham 包无法加载",
                detail={"stderr": (proc.stderr or "")[-1500:]},
            )
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        version = lines[0] if lines else None
        pkg_path = lines[-1] if len(lines) > 1 else ""

        if self.require_private_lib and pkg_path:
            lib_root = str(Path(self.rlib).resolve()).replace("\\", "/")
            if not pkg_path.replace("\\", "/").startswith(lib_root):
                raise EnvironmentNotReady(
                    "E_ENV_LIB_ESCAPE：wham 解析到私有库之外",
                    detail={"resolved": pkg_path, "expected_root": lib_root},
                )
        return {"rscript": self.rscript, "rlib": str(self.rlib),
                "wham_version": version, "package_path": pkg_path}
