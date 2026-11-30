#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CMSY 适配器（官方 CMSY_2019_9f.R 的 Schaefer 随机搜索）。

与 spict / dbsra 的关键差别：CMSY 没有似然，也没有目标函数。它在 r-k 平面上
撒点，把每个点用 Schaefer 递推推过整条渔获序列，保留「不撞地板、且穿得过生物量窗口」
的轨迹，再对留下的可行解取分位数。所以它的输出天然是分布，而「跑到收敛」这个概念
在这里不成立——能跑完只说明有可行解，不说明结论可用。

因此本适配器的拦截点不在数值，而在「哪些东西会静默改变可行解集合」：

- 阻断（block）：会让可行解集合变、且事后看不出来的——缺 r 先验、年份断档、
  渔获缺失、生物量窗口写成绝对量
- 标记（warn）：能跑、但结论必须带说明的——序列短于 20 年、窗口是默认猜的

一个反直觉的事实：CMSY 不需要 JAGS。官方脚本顶层写了 library(R2jags)，
那只因为同一文件里还装着 BSM（带观察误差的贝叶斯版）；CMSY 的 Schaefer 搜索
是纯 R 的。知识库档案早期把「脚本结构导致的强依赖」记成了「算法依赖」，已在这轮修正。
"""

from __future__ import annotations

import csv
import json
import logging
import math
import subprocess
from dataclasses import dataclass, field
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

logger = logging.getLogger("fishassesshub.adapter.cmsy")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
R_SCRIPT = PROJECT_ROOT / "models" / "cmsy" / "reference" / "cmsy_run.R"

# 少于这个年数，CMSY 看不到「未开发起点」，起点完全由窗口假设决定
MIN_YEARS = 20

# 官方四档恢复力的 r 区间（对应 CMSY_2019_9f.R 第 420-425 行）
RESILIENCE_RANGES: dict[str, tuple[float, float]] = {
    "High": (0.6, 1.5),
    "Medium": (0.2, 0.8),
    "Low": (0.05, 0.5),
    "Very low": (0.015, 0.1),
}


def issue(severity: str, code: str, message: str, location: str = "") -> Issue:
    return Issue(rule_id=code, severity=severity, message=message, location=location)


@dataclass
class CmsyInput:
    """CMSY 的输入。

    r 先验是这个模型的命门：只给渔获时 (r, k) 在 log 平面上是一条等值线，
    不是一点。没有先验就没有解，不是「解更宽」。
    """

    year: list[int]
    catch: list[float]
    # 二选一：resilience 档位，或专家给的 r 区间
    resilience: str | None = None
    r_range: list[float] | None = None
    # 三处生物量窗口，比例（B/K）。None = 交给内置规则推断，此时结论对窗口高度敏感
    startbio: list[float] | None = None
    intbio: list[float] | None = None
    endbio: list[float] | None = None
    int_yr: int | None = None
    # 采样与噪声
    n_points: int = 5000
    seed: int = 20260101
    sigR: float = 0.1
    data_uncert: float = 0.3
    smooth_bw: float = 3.0
    ni: int = 3
    config: dict[str, Any] = field(default_factory=dict)

    def catch_max(self) -> float:
        vals = [c for c in self.catch if c is not None]
        return max(vals) if vals else 0.0

    def window_defaulted(self) -> dict[str, bool]:
        """哪些窗口是「程序猜的」。报告必须显示，否则会把假设写成输入。"""
        return {
            "startbio": self.startbio is None,
            "intbio": self.intbio is None or self.int_yr is None,
            "endbio": self.endbio is None,
        }


def _check_window(name: str, win: list[float] | None) -> list[Issue]:
    if win is None:
        return []
    if len(win) != 2:
        return [issue("block", "E_WINDOW_SHAPE", f"{name} 必须是 [low, high] 两个值，收到 {win!r}")]
    lo, hi = win
    if not all(isinstance(v, (int, float)) for v in win):
        return [issue("block", "E_WINDOW_TYPE", f"{name} 含非数值：{win!r}")]
    out: list[Issue] = []
    if not (0.0 <= lo <= 1.0 and 0.0 <= hi <= 1.0):
        out.append(issue(
            "block", "E_WINDOW_OUT_OF_RANGE",
            f"{name}={win} 不在 [0,1]。窗口是 B/K 比例，不是生物量绝对值；"
            "写成绝对量会让搜索返回 0 个可行解，看起来像「数据不支持」。"))
    if lo >= hi:
        out.append(issue("block", "E_WINDOW_EMPTY", f"{name} 的 low={lo} 不小于 high={hi}，区间为空"))
    return out


class CmsyAdapter(AssessmentAdapter):
    model_id = "cmsy"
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
        # 必须绝对化，理由同 dbsra：run_dir 既当 cwd 又当参数传下去，
        # 相对路径会被解析两次，表现是 R 端「cannot open the connection」。
        self.workdir = self.workdir.resolve()
        self.rscript = r_env.resolve_rscript(rscript, autodiscover=autodiscover)
        self.rlib = r_env.resolve_rlib(rlib)
        self.require_private_lib = require_private_lib
        self._env = r_env.build_env(self.rlib)
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 校验 ----------------
    def validate_input(self, data: CmsyInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        year, catch = list(data.year or []), list(data.catch or [])

        if len(year) != len(catch):
            issues.append(issue("block", "E_LENGTH_MISMATCH",
                                f"year 与 catch 长度不同（{len(year)} vs {len(catch)}）"))
            return issues
        if not year:
            issues.append(issue("block", "E_EMPTY_INPUT", "year / catch 为空"))
            return issues

        # B02：年份连续。断档不会被识别成年份跳跃，只会被当成相邻两年
        if any(not isinstance(y, int) for y in year):
            issues.append(issue("block", "E_YEAR_NOT_INT", "year 必须全部是整数年份"))
        else:
            if len(set(year)) != len(year):
                issues.append(issue("block", "E_YEAR_DUP", "year 有重复值"))
            ys = sorted(set(year))
            gaps = [(a, b) for a, b in zip(ys, ys[1:]) if b - a != 1]
            if gaps:
                head = "; ".join(f"{a}→{b}" for a, b in gaps[:3])
                issues.append(issue(
                    "block", "E_YEAR_GAP",
                    f"年份不连续（{head}）。CMSY 逐年递推，断档会被当成相邻年："
                    "轨迹仍然跑得出来，但它描述的不是真实的时间跨度。"))

        # B03：缺失与负值。缺一年不是 0 渔获
        if any(c is None for c in catch):
            n_missing = sum(1 for c in catch if c is None)
            issues.append(issue("block", "E_CATCH_MISSING",
                                f"catch 有 {n_missing} 个缺失值。缺一年不等于 0 渔获；"
                                "补 0 等于告诉模型那一年没有捕捞，而 CMSY 正是用低渔获年推断生物量回升"))
        bad = [i for i, c in enumerate(catch) if c is not None and (not isinstance(c, (int, float)) or c < 0)]
        if bad:
            issues.append(issue("block", "E_CATCH_INVALID",
                                f"catch 有 {len(bad)} 个非数值或负值（首个在第 {bad[0]} 条）"))
        if all((c == 0) for c in catch if c is not None) and any(c is not None for c in catch):
            issues.append(issue("block", "E_CATCH_ALL_ZERO",
                                "全序列渔获为 0：没有移除量，K 无法被反解"))

        # B01：r 先验。这是本模型最容易被绕过、后果最大的一处
        if data.r_range is None and not data.resilience:
            issues.append(issue(
                "block", "E_R_PRIOR_MISSING",
                "缺 r 先验：既没有 resilience 档位，也没有 r_range。"
                "只凭渔获，(r,k) 在 log 平面上是一条等值线而不是一点，"
                "缺先验不是「结果更宽」，是「没有结果」。"))
        elif data.r_range is not None:
            rr = data.r_range
            if len(rr) != 2 or not all(isinstance(v, (int, float)) for v in rr):
                issues.append(issue("block", "E_R_RANGE_SHAPE", f"r_range 必须是两个数值，收到 {rr!r}"))
            elif rr[0] <= 0 or rr[0] >= rr[1]:
                issues.append(issue("block", "E_R_RANGE_INVALID",
                                    f"r_range={rr} 必须满足 0 < low < high"))
            elif data.resilience:
                issues.append(issue("info", "I_R_RANGE_OVERRIDES",
                                    f"同时给了 resilience 与 r_range，按 r_range={rr} 执行"))
        elif data.resilience not in RESILIENCE_RANGES:
            issues.append(issue(
                "block", "E_RESILIENCE_UNKNOWN",
                f"resilience={data.resilience!r} 不在官方四档内（{' / '.join(RESILIENCE_RANGES)}）"))

        # B05 / B06：生物量窗口
        issues.extend(_check_window("startbio", data.startbio))
        issues.extend(_check_window("intbio", data.intbio))
        issues.extend(_check_window("endbio", data.endbio))
        if (data.int_yr is None) != (data.intbio is None):
            issues.append(issue(
                "block", "E_INT_WINDOW_PARTIAL",
                "int_yr 与 intbio 必须同时给或同时省。只给一个时中间检查会被静默跳过，"
                "而检查本身是对轨迹的一道约束。"))
        if data.int_yr is not None and year:
            if not (min(year) <= data.int_yr <= max(year)):
                issues.append(issue("block", "E_INT_YEAR_OUT_OF_RANGE",
                                    f"int_yr={data.int_yr} 不在 [{min(year)}, {max(year)}] 内"))

        # B07：序列长度
        if len(year) < MIN_YEARS:
            issues.append(issue(
                "warn", "W_SERIES_SHORT",
                f"序列 {len(year)} 年，短于 {MIN_YEARS} 年。CMSY 靠早期低渔获年识别"
                "「未开发起点」，序列越短，起点越依赖窗口假设而不是数据。"))

        # 起点是否真的像「未开发」——官方规则就是拿这个比值分档的
        cmax = data.catch_max()
        if cmax > 0 and catch and catch[0] is not None:
            if catch[0] > 0.66 * cmax:
                issues.append(issue(
                    "warn", "W_NO_DEPLETED_START",
                    f"首年渔获是最大渔获的 {catch[0] / cmax:.0%}。官方规则据此把起点生物量"
                    "放在 [0.2,0.6]（低到中等），意味着序列开头就已经在开发中。"
                    "若这份数据实际从更早年份开始，应当补全而不是接受这个假设。"))
            # 末端：渔获跌到很小的比例，可能是资源崩了，也可能只是统计中断
            if catch[-1] is not None and catch[-1] < 0.1 * cmax:
                issues.append(issue(
                    "warn", "W_LOW_END_CATCH",
                    f"末年渔获只有最大值的 {catch[-1] / cmax:.0%}。这既可能是资源衰退，"
                    "也可能是近年统计缺失——两者在 CMSY 里都表现为「渔获低」，模型无法区分。"))

        # 窗口全默认时，结论对窗口的敏感度必须提前说出来（L01/L02 的实测：-20%）
        defaulted = data.window_defaulted()
        if all(defaulted.values()):
            issues.append(issue(
                "warn", "W_WINDOW_ALL_DEFAULTED",
                "三处生物量窗口全部由内置规则推断。实测同一份数据、同一 r 先验下，"
                "只把窗口从专家值换成默认推断，B/Bmsy 从 0.878 降到 0.706（-20%）。"
                "结论要带上这一点，不能当成纯数据结果。"))

        # 采样规模
        if not isinstance(data.n_points, int) or data.n_points < 500:
            issues.append(issue("warn", "E_POINTS_SMALL",
                                f"n_points={data.n_points} 偏小：初始撒点少于 500 时，"
                                "可行解集合可能只剩几十条，分位数由极少数轨迹决定"))
        if not isinstance(data.seed, int):
            issues.append(issue("block", "E_SEED_MISSING",
                                "seed 必须是整数。CMSY 全程抽样，不设种子就没有任何可复现性"))

        blocking = sum(1 for i in issues if i.severity == "block")
        logger.info("输入校验完成: 共 %d 项，阻断 %d 项", len(issues), blocking)
        return issues

    # ---------------- 环境 ----------------
    def preflight(self) -> dict[str, Any]:
        if not R_SCRIPT.exists():
            raise EnvironmentNotReady(f"找不到 R 调用脚本: {R_SCRIPT}",
                                      detail={"expected_path": str(R_SCRIPT)})
        kernel = R_SCRIPT.parent / "cmsy_functions.R"
        if not kernel.exists():
            raise EnvironmentNotReady(f"找不到官方算法内核: {kernel}",
                                      detail={"expected_path": str(kernel)})
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript。CMSY 是 R 实现，没有解释器就无法运行；"
                "本适配器不会返回任何替代数值。",
                detail={"hint": "设置 FISHASSESS_RSCRIPT，或写入 config/r_env.json 的 rscript 字段",
                        **r_env.describe()},
            )
        if not Path(self.rscript).exists():
            raise EnvironmentNotReady(f"E_ENV_NO_R：指定的 Rscript 不存在: {self.rscript}",
                                      detail={"configured_rscript": self.rscript})

        # 只查真正会用到的包。JAGS 不在其中——CMSY 的 Schaefer 搜索是纯 R，
        # 官方脚本的 library(R2jags) 服务于同文件的 BSM 分支（本适配器不接）。
        probe = subprocess.run(
            [self.rscript, "-e",
             'for (p in c("jsonlite","foreach","mvtnorm")) '
             'cat(p, as.character(utils::packageVersion(p)), '
             'dirname(system.file(package=p)), "\\n", sep="|")'],
            capture_output=True, text=True, timeout=90, env=self._env,
        )
        if probe.returncode != 0:
            raise EnvironmentNotReady(
                "E_ENV_NO_PKG：R 已找到但 jsonlite / foreach / mvtnorm 不可用。",
                detail={"rscript": self.rscript,
                        "r_libs_user": self._env.get("R_LIBS_USER"),
                        "stderr": probe.stderr.strip()[-800:]},
            )

        pkgs: dict[str, str] = {}
        paths: dict[str, str] = {}
        for line in probe.stdout.strip().splitlines():
            parts = line.split("|")
            if len(parts) >= 3:
                pkgs[parts[0]] = parts[1]
                paths[parts[0]] = parts[2]

        # 私有库约束：同名包不能被系统库顶替，否则「跑的是哪个版本」无法回答
        if self.require_private_lib:
            escaped = {k: v for k, v in paths.items() if not r_env.is_in_private_lib(v, self.rlib)}
            if escaped:
                raise EnvironmentNotReady(
                    f"E_ENV_LIB_ESCAPE：{sorted(escaped)} 解析到了私有库之外的路径，"
                    "违反「不污染、可审计」约束。",
                    detail={"escaped": escaped, "expected_private_lib": str(self.rlib)},
                )

        return {
            "rscript": self.rscript,
            "r_version": self._r_version(),
            "packages": pkgs,
            "private_lib": str(self.rlib),
            "private_lib_ok": True,
            "r_script": str(R_SCRIPT),
            "kernel": str(kernel),
            "jags_required": False,
            "jags_note": "CMSY 的 Schaefer 搜索是纯 R；官方脚本的 R2jags 只服务同文件的 BSM 分支",
        }

    def _r_version(self) -> str:
        proc = subprocess.run([self.rscript, "-e", "cat(R.version.string)"],
                              capture_output=True, text=True, timeout=60, env=self._env)
        return proc.stdout.strip()

    # ---------------- 执行 ----------------
    def _build_config(self, data: CmsyInput) -> dict[str, Any]:
        cfg: dict[str, Any] = {"ni": data.ni, "bw": data.smooth_bw,
                               "sigR": data.sigR, "dataUncert": data.data_uncert}
        if data.resilience:
            cfg["resilience"] = data.resilience
        if data.r_range:
            cfg["r_range"] = list(data.r_range)
        if data.startbio:
            cfg["startbio"] = list(data.startbio)
        if data.endbio:
            cfg["endbio"] = list(data.endbio)
        if data.intbio and data.int_yr is not None:
            cfg["intbio"] = list(data.intbio)
            cfg["int_yr"] = int(data.int_yr)
        return cfg

    def _invoke(self, data: CmsyInput, config: dict[str, Any], run_dir: Path, timeout_s: float) -> tuple[int, list[str]]:
        if not self.rscript:
            raise EnvironmentNotReady("E_ENV_NO_R：找不到 Rscript，无法执行 CMSY。")

        run_dir = Path(run_dir).resolve()
        input_dir = (run_dir / "input").resolve()
        input_dir.mkdir(parents=True, exist_ok=True)

        order = sorted(range(len(data.year)), key=lambda i: data.year[i])
        with (input_dir / "catch.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["year", "catch"])
            for i in order:
                writer.writerow([data.year[i], data.catch[i]])

        cfg_path = input_dir / "config.json"
        cfg_path.write_text(json.dumps(self._build_config(data), ensure_ascii=True, indent=2),
                            encoding="utf-8")

        cmd = [self.rscript, str(R_SCRIPT),
               f"--out={run_dir}",
               f"--input={input_dir}",
               f"--config={cfg_path}",
               f"--seed={data.seed}",
               f"--n={data.n_points}"]
        logger.info("执行: %s", " ".join(cmd))

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout_s, cwd=str(run_dir), env=self._env)
        except subprocess.TimeoutExpired as exc:
            raise RetryableError(
                f"E_TIMEOUT：搜索超过 {timeout_s:.0f}s 墙钟上限，子进程已终止",
                detail={"timeout_s": timeout_s, "n_points": data.n_points,
                        "note": "CMSY 是串行搜索（为了可复现），耗时随 n×ni×年数线性增长"},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
        (run_dir / "stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

        if proc.returncode != 0:
            err = run_dir / "error.txt"
            message = (err.read_text(encoding="utf-8").strip()
                       if err.exists() else (tail[-1] if tail else "R 端未留下错误信息"))
            if "viable trajectories" in (proc.stdout or "") and "fewer than 5" in message:
                message += ("；这通常意味着生物量窗口与渔获走势矛盾，"
                            "而不是「数据没有信息」——先查窗口，再考虑换模型")
            raise ModelRunError(
                f"E_FIT_ERROR：{message}",
                detail={"exit_code": proc.returncode, "tail": tail[-12:]},
            )

        return proc.returncode, tail

    # ---------------- 结果 ----------------
    @staticmethod
    def _q(node: dict[str, Any]) -> dict[str, Any]:
        """把一个量的中位数与分位区间转成统一描述。

        字段名用 median 而不是 estimate：CMSY 给的是可行解的分位数，
        叫 estimate 会让下游把它当点估计。
        """
        return {
            "value": node.get("median"),
            "interval": {"p025": node.get("p025"), "p975": node.get("p975")},
            "interval_semantics": "prior_quantile",
            "unit": node.get("unit"),
            "rule": node.get("note"),
        }

    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        if not key_file.exists():
            raise ModelRunError(
                f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有 key_quantities.json",
                detail=artifact.to_dict(),
            )
        key = json.loads(key_file.read_text(encoding="utf-8"))
        meta = key.get("_meta") or {}
        diag = {}
        if artifact.path("diagnostics.json").exists():
            diag = json.loads(artifact.path("diagnostics.json").read_text(encoding="utf-8"))

        priors = diag.get("priors_used") or {}
        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    "B_over_Bmsy": {**self._q(key["B_Bmsy"]), "name": "B/Bmsy at last year"},
                    "F_over_Fmsy": {**self._q(key["F_Fmsy"]), "name": "F/Fmsy at last year"},
                    # 键名用 depletion 是为了与 dbsra 对齐：两者分母都是未捕捞量
                    # （dbsra 的 K、CMSY 的 K），都是真正的 B/B0。
                    # 与 spict 的 depletion 不是同一个量——那边分母是 Bmsy，差两倍。
                    "depletion": {**self._q(key["depletion_B_B0"]),
                                  "name": "B/K at last year"},
                },
                "reference_points": {
                    "MSY": self._q(key["MSY"]),
                    "Bmsy": self._q(key["Bmsy"]),
                    "Fmsy": self._q(key["Fmsy"]),
                    "K": self._q(key["K"]),
                    "r": self._q(key["r"]),
                },
                "trajectory": key.get("trajectory"),
            },
            # 哪些输入是观测、哪些是推断、哪些是规则猜的——这是报告能不能被信任的前提
            "input_provenance": {
                "r_prior": priors.get("r"),
                "r_prior_source": priors.get("r_source"),
                "biomass_windows": {
                    "startbio": priors.get("startbio"),
                    "intbio": priors.get("intbio"),
                    "endbio": priors.get("endbio"),
                    "int_yr": priors.get("int_yr"),
                    "defaulted": {
                        "startbio": priors.get("startbio_defaulted"),
                        "intbio": priors.get("intbio_defaulted"),
                        "endbio": priors.get("endbio_defaulted"),
                    },
                },
                "noise": {"sigR": priors.get("sigR"), "dataUncert": priors.get("dataUncert"),
                          "bw": priors.get("bw"), "ni": priors.get("ni")},
            },
            "search": {
                "n_viable_trajectories": meta.get("n_viable_trajectories"),
                "n_viable_rk_pairs": meta.get("n_viable_rk_pairs"),
                "n_points_total": meta.get("n_points_total"),
                "n_resample_steps": meta.get("n_resample_steps"),
                "note": "可行解数量是结论的一部分：几十条轨迹的中位数与几千条的不是同一个东西",
            },
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "implementation": "SISTA16/cmsy CMSY_2019_9f.R（Schaefer 搜索，串行化）",
                "commit": "897ba714a47d0a2ed7f1126c87047e0affe63422",
                "r_version": (json.loads(artifact.path("input_used.json").read_text(encoding="utf-8"))
                              .get("environment", {}).get("r_version")
                              if artifact.path("input_used.json").exists() else None),
                "seed": meta.get("seed"),
                "elapsed_seconds": meta.get("elapsed_seconds"),
                "catch_unit": meta.get("catch_unit"),
                "unit_note": meta.get("unit_note"),
            },
        }
        return self._ledger.attach(res)

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        diag_file = artifact.path("diagnostics.json")
        if not key_file.exists() or not diag_file.exists():
            raise ModelRunError(f"E_DIAG_MISSING：{artifact.run_dir} 下缺 key_quantities 或 diagnostics",
                               detail=artifact.to_dict())
        key = json.loads(key_file.read_text(encoding="utf-8"))
        diag = json.loads(diag_file.read_text(encoding="utf-8"))
        meta = key.get("_meta") or {}
        priors = diag.get("priors_used") or {}

        items: dict[str, dict[str, Any]] = {}

        # 1. 可行解数量：几十条轨迹算出来的分位数，与几千条的不可同日而语
        n_viable = meta.get("n_viable_trajectories")
        items["viable_sample"] = {
            "pass": (n_viable >= 100) if n_viable is not None else None,
            "value": n_viable,
            "criterion": "viable trajectories >= 100",
            "note": "低于 100 条时分布形状由极少数轨迹决定，不宜作为结论",
        }

        # 2. 是否触发重采样：触发次数越多，说明这组渔获越难被窗口约束住
        n_resample = meta.get("n_resample_steps")
        items["resampling"] = {
            "pass": (n_resample == 0) if n_resample is not None else None,
            "value": n_resample,
            "criterion": "resample steps == 0",
            "note": "官方规则在可行解 <=400 时会加点重找；触发说明初始 r-k 采样没能约束住",
        }

        # 3. r 的估计是否顶在先验上界：q75 贴着上界说明先验范围不够宽，
        #    结论其实由先验的截断位置决定，而不是由数据决定
        r_prior = priors.get("r") or [None, None]
        r_est = (key.get("r") or {}).get("median")
        if r_est is not None and r_prior[1]:
            ratio = r_est / float(r_prior[1])
            items["r_prior_pressure"] = {
                "pass": ratio <= 0.95,
                "value": {"r_est": r_est, "prior_upper": r_prior[1], "ratio": round(ratio, 4)},
                "criterion": "r_est / prior_upper <= 0.95",
                "note": "贴近上界说明先验给窄了：可行解被压在边界上，q75 主要由截断位置决定",
            }

        # 4. 状态区间的方向：跨过 1.0 时不能说「高于/低于 Bmsy」。
        #    这一条**不参与 usable 判定**：区间跨 1 是数据给出的结论本身
        #    （「不能排除过度捕捞，也不能确认」），不是模型坏了。把它算成失败，
        #    等于拒绝给出一个成立的回答。所以它进 caveats，不进 items。
        bb = key.get("B_Bmsy") or {}
        lo, hi = bb.get("p025"), bb.get("p975")
        caveats: list[dict[str, Any]] = []
        if lo is not None and hi is not None:
            crosses = lo < 1.0 < hi
            caveats.append({
                "id": "status_direction",
                "triggered": crosses,
                "value": {"p025": lo, "p975": hi, "crosses_one": crosses},
                "statement": ("区间跨过 1.0：只能说「不能排除已过度捕捞，也不能确认」，"
                              "不得给方向性判断——尽管点估计在中位数上看着有方向"
                              if crosses else "区间落在 1.0 同一侧，方向可以陈述"),
            })

        # 5. 窗口来源：默认推断的窗口不是观测。同样属于「结论的性质」，不阻断
        defaulted = [k for k in ("startbio", "intbio", "endbio") if priors.get(f"{k}_defaulted")]
        caveats.append({
            "id": "window_provenance",
            "triggered": bool(defaulted),
            "value": {"defaulted": defaulted or "none"},
            "statement": (f"生物量窗口 {defaulted} 由内置规则按渔获形状推断，不是用户给的观测。"
                          "实测同数据、同 r 先验，只把窗口从专家值换成默认推断，"
                          "B/Bmsy 从 0.878 降到 0.706（-20%）"
                          if defaulted else "三处生物量窗口均由用户给出"),
        })

        failed = [k for k, v in items.items() if v.get("pass") is False]
        unknown = [k for k, v in items.items() if v.get("pass") is None]

        if failed:
            note = (f"未通过 {len(failed)} 项：{', '.join(failed)}。usable=False。"
                    "CMSY 没有收敛这个判据——有可行解不等于结论可用。")
        elif unknown:
            note = f"有 {len(unknown)} 项缺少判定证据：{', '.join(unknown)}。证据不全不算通过。"
        else:
            note = ("通过全部机检项。但这只说明产物自洽：CMSY 的结论由 r 先验与生物量窗口"
                    "共同决定，本清单检验不了这两者是否站得住。")

        return {
            "schema_version": "1.0",
            "model_id": self.model_id,
            "items": items,
            "failed_items": failed,
            "unknown_items": unknown,
            # caveats 是「结论的性质」，不是「模型健康度」：它们不改变 usable，
            # 但报告必须逐条显示——它们描述的是这个答案该怎么读，不是能不能读
            "caveats": caveats,
            "elapsed_s": diag.get("elapsed_seconds"),
            "usable": not failed and not unknown,
            "note": note,
        }
