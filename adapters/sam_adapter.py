#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM（stockassessment）适配器。

这个适配器的主要工作是**在启动 R 之前拦住会崩进程的配置**。
SAM 的坏配置有两种后果，其中一种没有错误信息：

  - 可捕获的错误：sam.fit 抛 R 错误，writeLines 能写下 error.txt → Python 侧读得到
  - **不可捕获**：TMB/Eigen 断言直接终止进程（fbarRange 越界、keyLogFpar 维度不符），
    try() 与 tryCatch() 都接不住，连 error.txt 都写不出来

第二种无法靠「跑一次看看」发现——跑一次就是一次崩溃。所以 fbarRange 与 corFlag 的
校验必须发生在 Python 侧，而年龄组数只能从数据本身读（.dat 的列数）。
这是 R03/R04/R05 的落地方式。

另一处静默错误是 fbarRange 反向（R02）：拟合照常收敛、objective 与正常完全一致、
SSB 逐年不变，但 fbartable() 整表为零，结论从「捕捞压力正常」翻成「完全没有捕捞」。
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

logger = logging.getLogger("fishassesshub.adapter.sam")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
R_SCRIPT = PROJECT_ROOT / "models" / "sam" / "reference" / "sam_fit.R"

# SAM 的标准输入文件集（与上游 sam_script.R 同构）。缺任何一个都不能跑：
# setup.sam.data 会把缺失项当成「没有这条 fleet」，模型照常跑完，结论完全不同。
# survey 单独处理：SAM 支持「一份 survey.dat」和「多份 survey_00001.dat…」两种写法，
# 两种都是标准输入。早先把 survey.dat 写死在这个元组里，于是用户按 SAM 规范
# 给了一套 survey_00001/00002 的文件，却被判「缺 survey.dat」——那是文件名猜错，
# 不是数据缺项。
REQUIRED_DAT = (
    "cn.dat", "cw.dat", "dw.dat", "lf.dat", "lw.dat", "mo.dat",
    "nm.dat", "pf.dat", "pm.dat", "sw.dat",
)

# corFlag 的文档定义（sam.fit.Rd）。3 不在其中：不报错，目标函数反而更低（R05）。
VALID_COR_FLAGS = {0, 1, 2}


def issue(severity: str, code: str, message: str, location: str = "") -> Issue:
    """构造校验结果。Issue 的签名是 (rule_id, severity, message)，两个位置参数都是短字符串，
    写反了不报错、只是 severity 变成假的——所以这里固定用 keyword。"""
    return Issue(rule_id=code, severity=severity, message=message, location=location)


@dataclass
class SamInput:
    """SAM 的输入。

    official=True 时只用包内 nscod 示例；否则必须给 data_dir，
    目录里放标准 .dat 文件集。不做 JSON→矩阵的转换——那等于让用户猜字段含义。
    """

    official: bool = True
    data_dir: str | None = None
    # 年龄索引区间（1 = 最年轻年龄组），不是绝对年龄
    fbar_range: tuple[int, int] | None = None
    # 0 独立 / 1 复合对称 / 2 AR(1)
    cor_flag: int | None = None
    config: dict[str, Any] | None = None




class SamAdapter(AssessmentAdapter):
    model_id = "sam"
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
        # 绝对化：_invoke 会把 cwd 切到 run_dir，相对路径会被解析两次
        self.workdir = self.workdir.resolve()
        self.rscript = r_env.resolve_rscript(rscript, autodiscover=autodiscover)
        self.rlib = r_env.resolve_rlib(rlib)
        self.require_private_lib = require_private_lib
        self._env = r_env.build_env(self.rlib)
        self._ledger = LimitationLedger.load(self.model_id)
        # 年龄组数探测的缓存：同一次运行里 validate_input 可能被调多次，
        # 每调一次起一个 R 进程不值当。键是目录的绝对路径。
        self._age_cache: dict[str, int | None] = {}

    # ---------------- 年龄组数探测 ----------------
    def _probe_age_count(self, data_dir: Path) -> int | None:
        """问 R 要 cn.dat 的列数。

        为什么不自己解析 .dat：ICES 格式不是「每行一年 + 若干年龄」这么简单。
        实测 cn.dat 前几行是标题、`1  2`、`1963 2014`、`1 6`、`1`，然后才是 6 个值一行；
        按「第一行数据行的列数减一」去猜会得到 3（把标题行当数据了）。
        read.ices 能读对，就用它——解析格式这件事轮不到我们重新发明。

        拿不到返回 None（例如测试环境里没有 R）；调用方据此降级为 warn，不误拦合法输入。
        """
        key = str(Path(data_dir).resolve())
        if key in self._age_cache:
            return self._age_cache[key]
        if not self.rscript:
            return None
        cn = (Path(key) / "cn.dat").as_posix()
        code = ('suppressMessages(library(stockassessment)); '
                f'cat(dim(read.ices("{cn}"))[2])')
        try:
            proc = subprocess.run([self.rscript, "-e", code], capture_output=True,
                                  text=True, timeout=90, env=self._env)
        except subprocess.SubprocessError:
            self._age_cache[key] = None
            return None
        out = (proc.stdout or "").strip()
        n = int(out) if out.isdigit() else None
        self._age_cache[key] = n
        return n

    # ---------------- 校验 ----------------
    def validate_input(self, data: SamInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []

        if not data.official and not data.data_dir:
            issues.append(issue("block", "E_INPUT_UNSPECIFIED",
                                "既没指定 official 示例，也没给 data_dir。SAM 不能空跑"))
        if data.official and data.data_dir:
            issues.append(issue("block", "E_INPUT_AMBIGUOUS",
                                "official 与 data_dir 只能二选一——同时给会让「这份产物用的哪份数据」"
                                "无法从参数上判定"))

        n_ages: int | None = None
        if data.data_dir:
            d = Path(data.data_dir)
            if not d.is_dir():
                issues.append(issue("block", "E_DATA_DIR_MISSING", f"data_dir 不存在: {d}"))
            else:
                miss = [f for f in REQUIRED_DAT if not (d / f).is_file()]
                # survey 允许两种命名：单份 survey.dat，或多份 survey_00001.dat…
                # 一份都没有才算缺——「有一份调查指数」是能跑的最低条件。
                has_survey = (d / "survey.dat").is_file() or bool(
                    list(d.glob("survey_*.dat")) or list(d.glob("survey*.dat")))
                if not has_survey:
                    miss.append("survey.dat（或 survey_00001.dat…）")
                if miss:
                    issues.append(issue("block", "E_DAT_FILES_MISSING",
                                        f"输入目录缺标准文件 {miss}。setup.sam.data 会把缺项当成"
                                        "「没有这条 fleet」，模型照常跑完且不提示"))
                else:
                    n_ages = self._probe_age_count(d)
                    if n_ages is None:
                        issues.append(issue("warn", "I_AGE_COUNT_UNKNOWN",
                                            "未能确定年龄组数，fbarRange 的上界未在 Python 侧校验。"
                                            "R 端仍会在 sam.fit 之前拦一次（fail 早于拟合，"
                                            "所以进程不会崩溃），但那要多起一个 R 进程才知道"))
        elif data.official:
            # 官方示例的维度是已知的：nscod 6 个年龄组（1..6）
            n_ages = 6

        # fbarRange（R02 反向 / R03 越界）
        if data.fbar_range is not None:
            fr = data.fbar_range
            if len(fr) != 2:
                issues.append(issue("block", "E_FBAR_SHAPE", f"fbar_range 必须是两个整数，收到 {fr!r}"))
            else:
                lo, hi = fr
                if not all(isinstance(x, int) for x in fr):
                    issues.append(issue("block", "E_FBAR_TYPE", f"fbar_range 必须是整数，收到 {fr!r}"))
                elif lo >= hi:
                    issues.append(issue("block", "E_FBAR_REVERSED",
                                        f"fbar_range=({lo},{hi}) 不是升序。反向区间不报错、拟合照常收敛、"
                                        "SSB 不变，但 fbartable() 整表为零——结论会翻成「完全没有捕捞」（R02）"))
                else:
                    if lo < 1:
                        issues.append(issue("block", "E_FBAR_BELOW_RANGE",
                                            f"fbar_range 下界 {lo} < 1：它是年龄索引（1 = 最年轻年龄组），"
                                            "不是绝对年龄"))
                    if n_ages is not None and hi > n_ages:
                        issues.append(issue("block", "E_FBAR_ABOVE_RANGE",
                                            f"fbar_range 上界 {hi} 超过年龄组数 {n_ages}。"
                                            "越界会触发 TMB 的 Eigen 断言，进程直接崩溃，"
                                            "tryCatch 接不住、连 error.txt 都写不出来（R03）"))

        # corFlag（R05）
        if data.cor_flag is not None:
            if data.cor_flag not in VALID_COR_FLAGS:
                issues.append(issue("block", "E_COR_FLAG_INVALID",
                                    f"cor_flag={data.cor_flag} 不在文档定义的 {{0,1,2}} 内。"
                                    "实测取 3 不报错、不警告，目标函数反而更低（136.93 vs 145.52）——"
                                    "超出定义范围的取值最容易被当成「改进」采纳（R05）"))
        else:
            issues.append(issue("info", "I_COR_FLAG_DEFAULTED",
                                "未给 cor_flag，用 defcon 的默认值"))

        # 官方示例下改这两个参数会让「与上游基准比对」失去意义，必须说清
        if data.official and (data.fbar_range is not None or data.cor_flag is not None):
            issues.append(issue("warn", "W_OFFICIAL_CONFIG_OVERRIDDEN",
                                "在官方示例上覆盖了 fbarRange / corFlag：此时与上游基准 "
                                "fit.expected.Rdata 的比对不再成立（基准用的是 c(2,4) 与 corFlag=2），"
                                "产物里的 upstream_check 会被标记为不可比"))

        blocking = sum(1 for i in issues if i.severity == "block")
        logger.info("输入校验完成: 共 %d 项，阻断 %d 项", len(issues), blocking)
        return issues

    # ---------------- 环境 ----------------
    def preflight(self) -> dict[str, Any]:
        if not R_SCRIPT.exists():
            raise EnvironmentNotReady(f"找不到 R 调用脚本: {R_SCRIPT}",
                                      detail={"expected_path": str(R_SCRIPT)})
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript。SAM 是 R+TMB 实现，没有解释器就无法运行。",
                detail={"hint": "设置 FISHASSESS_RSCRIPT，或写入 config/r_env.json", **r_env.describe()},
            )
        if not Path(self.rscript).exists():
            raise EnvironmentNotReady(f"E_ENV_NO_R：指定的 Rscript 不存在: {self.rscript}",
                                      detail={"configured_rscript": self.rscript})

        # R01：包名必须是 stockassessment。CRAN 上的 `SAM` 是 Sparse Additive Modelling，
        # 与 ICES SAM 毫无关系；装错不会报错，只会拿到一堆同名函数之外的东西。
        probe = subprocess.run(
            [self.rscript, "-e",
             'cat(as.character(utils::packageVersion("stockassessment")), "\\n", '
             'dirname(system.file(package="stockassessment")), "\\n", sep="")'],
            capture_output=True, text=True, timeout=60, env=self._env,
        )
        if probe.returncode != 0:
            raise EnvironmentNotReady(
                "E_ENV_NO_PKG：R 已找到但 stockassessment 不可用。"
                "注意包名不是 SAM（CRAN 上的 SAM 是另一个模型）；"
                "本项目用 tools/install_stockassessment.R 从源码编译进私有库。",
                detail={"rscript": self.rscript, "r_libs_user": self._env.get("R_LIBS_USER"),
                        "stderr": probe.stderr.strip()[-800:]},
            )
        lines = [ln.strip() for ln in probe.stdout.strip().splitlines() if ln.strip()]
        pkg_version = lines[0] if lines else "unknown"
        pkg_dir = lines[1] if len(lines) > 1 else ""

        if self.require_private_lib and not r_env.is_in_private_lib(pkg_dir, self.rlib):
            raise EnvironmentNotReady(
                f"E_ENV_LIB_ESCAPE：stockassessment {pkg_version} 解析到了私有库之外的路径。",
                detail={"resolved_pkg_dir": pkg_dir, "expected_private_lib": str(self.rlib)},
            )

        tmb = subprocess.run([self.rscript, "-e", 'cat(as.character(utils::packageVersion("TMB")))'],
                             capture_output=True, text=True, timeout=60, env=self._env)
        return {
            "rscript": self.rscript,
            "r_version": self._r_version(),
            "package": "stockassessment",
            "package_version": pkg_version,
            "package_path": pkg_dir,
            "tmb_version": tmb.stdout.strip() or None,
            "private_lib": str(self.rlib),
            "private_lib_ok": True,
            "r_script": str(R_SCRIPT),
            "rejected_implementations": ["SAM（CRAN，Sparse Additive Modelling，与本模型无关）"],
        }

    def _r_version(self) -> str:
        proc = subprocess.run([self.rscript, "-e", "cat(R.version.string)"],
                              capture_output=True, text=True, timeout=60, env=self._env)
        return proc.stdout.strip()

    # ---------------- 执行 ----------------
    def _invoke(self, data: SamInput, config: dict[str, Any], run_dir: Path, timeout_s: float) -> tuple[int, list[str]]:
        if not self.rscript:
            raise EnvironmentNotReady("E_ENV_NO_R：找不到 Rscript，无法执行 SAM。")

        run_dir = Path(run_dir).resolve()
        cmd = [self.rscript, str(R_SCRIPT), str(run_dir)]
        if data.official:
            cmd.append("--official")
        else:
            cmd += ["--dir", str(Path(data.data_dir).resolve())]
        if data.fbar_range:
            cmd += ["--fbar", f"{data.fbar_range[0]},{data.fbar_range[1]}"]
        if data.cor_flag is not None:
            cmd += ["--cor", str(data.cor_flag)]

        logger.info("执行: %s", " ".join(cmd))
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout_s, cwd=str(run_dir), env=self._env)
        except subprocess.TimeoutExpired as exc:
            raise RetryableError(
                f"E_TIMEOUT：拟合超过 {timeout_s:.0f}s 墙钟上限，子进程已终止",
                detail={"timeout_s": timeout_s},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
        (run_dir / "stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

        if proc.returncode != 0:
            error_file = run_dir / "error.txt"
            if error_file.exists():
                message = error_file.read_text(encoding="utf-8").strip()
                raise ModelRunError(f"E_FIT_ERROR：{message}",
                                    detail={"exit_code": proc.returncode, "tail": tail[-12:]})
            # 没有 error.txt 的非零退出：R03/R04 的特征。这不是「模型没收敛」，
            # 是配置越界触发了 TMB/Eigen 断言。归错类会导致下一步去调初值或加重试。
            raise ModelRunError(
                f"E_PROCESS_ABORT：R 进程以 {proc.returncode} 退出且没有 error.txt。"
                "这类失败通常是配置越界触发 TMB/Eigen 断言（fbarRange 越界、keyLogFpar 维度不符），"
                "不是数值不稳定。先查配置，不要加重试",
                detail={"exit_code": proc.returncode, "tail": tail[-15:]},
            )

        return proc.returncode, tail

    # ---------------- 结果 ----------------
    @staticmethod
    def _series(node: dict[str, Any], unit: str, name: str) -> dict[str, Any]:
        """把 {year, estimate, low, high} 记录表转成统一形状。

        区间语义写 confidence 而不是「未声明」：SAM 的 Low/High 来自 sdreport 的
        沃尔德区间，名义上就是 95% 置信区间。但它没有在本库做过覆盖率校准，
        所以 calibrated=False——这两个字段必须分开，否则下游会把「名义」当「实测」。
        """
        recs = node.get("records") or []
        return {
            "name": name,
            "unit": unit,
            "years": [r.get("year") for r in recs],
            "values": [r.get("estimate") for r in recs],
            "interval": {
                "type": "confidence",
                "level": 0.95,
                "calibrated": False,
                "low": [r.get("low") for r in recs],
                "high": [r.get("high") for r in recs],
                "note": "sdreport 的沃尔德区间，名义水平 95%；本库未做校准，不得表述为已校准",
            },
            "terminal": {
                "year": recs[-1].get("year") if recs else None,
                "value": recs[-1].get("estimate") if recs else None,
            },
        }

    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        if not key_file.exists():
            raise ModelRunError(f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有 key_quantities.json",
                                detail=artifact.to_dict())
        key = json.loads(key_file.read_text(encoding="utf-8"))
        series = key.get("series") or {}

        input_used: dict[str, Any] = {}
        if artifact.path("input_used.json").exists():
            input_used = json.loads(artifact.path("input_used.json").read_text(encoding="utf-8"))

        res: dict[str, Any] = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    "SSB_terminal": (series.get("ssb") or {}).get("records", [{}])[-1].get("estimate")
                    if (series.get("ssb") or {}).get("records") else None,
                },
                "series": {},
            },
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "implementation": "stockassessment::sam.fit",
                "package_version": key.get("package_version"),
                "objective": key.get("objective"),
                "dataset": input_used.get("dataset"),
                "fbar_range": input_used.get("fbar_range"),
                "cor_flag": input_used.get("cor_flag"),
                "n_years": input_used.get("n_years"),
                "ages": input_used.get("ages"),
                "n_fleets": input_used.get("n_fleets"),
            },
        }

        for k, unit, name in (("ssb", "t", "Spawning stock biomass"),
                              ("fbar", "1/yr", "Mean F over fbarRange"),
                              ("recruitment", "1000s", "Recruitment at minAge"),
                              ("catch", "t", "Catch")):
            if k in series:
                res["quantities"]["series"][k] = self._series(series[k], unit, name)

        return self._ledger.attach(res)

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        diag_file = artifact.path("diagnostics.json")
        if not diag_file.exists():
            raise ModelRunError(f"E_DIAG_MISSING：{artifact.run_dir} 下没有 diagnostics.json",
                                detail=artifact.to_dict())
        diag = json.loads(diag_file.read_text(encoding="utf-8"))

        items: dict[str, dict[str, Any]] = {}
        conv = diag.get("convergence")
        items["convergence"] = {
            "pass": conv == 0,
            "value": conv,
            "criterion": "convergence == 0（relative convergence）",
            "note": diag.get("convergence_message") or "",
        }
        grad = diag.get("gradient_max_abs")
        items["gradient"] = {
            "pass": (grad is not None and grad < 1e-4),
            "value": grad,
            "criterion": "max|gradient| < 1e-4",
            "note": "梯度大说明没到驻点；此时 objective 之间的比较都不可信",
        }
        items["sdrep"] = {
            "pass": bool(diag.get("sdrep_present")),
            "value": diag.get("sdrep_present"),
            "criterion": "sdreport 可用",
            "note": "没有 sdreport 就拿不到任何区间，只能报点估计",
        }

        # fbar 全零是 R02 的产物特征：拟合正常、SSB 正常，但 Fbar 整表为零
        series_csv = artifact.path("series.csv")
        if series_csv.exists():
            import csv as _csv
            with series_csv.open(encoding="utf-8", newline="") as fh:
                rows = list(_csv.DictReader(fh))
            fb = [float(r["fbar"]) for r in rows if r.get("fbar") not in (None, "")]
            items["fbar_not_all_zero"] = {
                "pass": bool(fb) and any(abs(v) > 0 for v in fb),
                "value": {"n_years": len(fb), "n_nonzero": sum(1 for v in fb if abs(v) > 0)},
                "criterion": "Fbar 序列至少有一个非零年",
                "note": "整表为零是 fbarRange 反向的特征（R02）：此时拟合与 SSB 完全正常，"
                        "唯一的异常就是这个",
            }

        upstream = {
            "compared": diag.get("upstream_compared"),
            "objective_abs_diff": diag.get("upstream_objective_abs_diff"),
            "ssb_max_rel_diff": diag.get("upstream_ssb_max_rel_diff"),
            "fbar_max_rel_diff": diag.get("upstream_fbar_max_rel_diff"),
            "rec_max_rel_diff": diag.get("upstream_rec_max_rel_diff"),
        }

        failed = [k for k, v in items.items() if v.get("pass") is False]
        unknown = [k for k, v in items.items() if v.get("pass") is None]
        if failed:
            note = f"未通过 {len(failed)} 项：{', '.join(failed)}。usable=False。"
        elif unknown:
            note = f"有 {len(unknown)} 项缺少判定证据：{', '.join(unknown)}。证据不全不算通过。"
        else:
            note = ("通过全部机检项。注意这只说明拟合在数值上站得住，"
                    "不说明模型设定正确：SAM 的结果对选择性、参数共享结构与方差设定敏感，"
                    "本清单不检验这些设定。")

        return {
            "schema_version": "1.0",
            "model_id": self.model_id,
            "items": items,
            "failed_items": failed,
            "unknown_items": unknown,
            "objective": diag.get("objective"),
            "terminal_year": diag.get("terminal_year"),
            "upstream_check": upstream,
            "elapsed_s": diag.get("elapsed_seconds"),
            "usable": not failed,
            "note": note,
        }
