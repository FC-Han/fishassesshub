#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ASPIC 7 适配器。

只做四件事：校验输入、生成 .a7inp、调用 aspic7.exe、解析 .fit。
不重写模型数学，不从源码构建——ASPIC 只发行 Windows 自助安装包，
所以「版本」这一栏记的是安装目录里 exe 的版本横幅，不是 git commit。

两个必须写死的事实（都是实测踩出来的，不是文档抄的）：

1. **CC 与 CE 的第二个列含义不同。**
   CE 的第二列是 effort rate（捕捞努力率），CPUE 由 yield/effort 反推；
   CC 的第二列才是相对丰度。把 CPUE 填进 CE 的第二列，模型照样收敛，
   但会把「丰度」当「努力」用——初版探针就是这样跑出 K 偏大 67 倍的。

2. **aspic7.exe 在输出文件已存在时会交互提问「Overwrite?」。**
   stdin 被 pipe 时没有回车，进程就永久挂住；实测表现为 Python 子进程被
   外层超时杀掉而没有任何输出。适配器每次都先删旧 .fit 并显式喂一个空行。
"""

from __future__ import annotations

import csv
import math
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.assessment_adapter import (
    AssessmentAdapter,
    EnvironmentNotReady,
    Issue,
    ModelRunError,
    RetryableError,
    RunArtifact,
)
from core.limitations import LimitationLedger

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# ASPIC 只发 Windows 安装包。默认路径来自本次安装，可用 ASPIC_EXE 覆盖。
DEFAULT_CANDIDATES = (
    Path(r"D:\ASPIC7 Suite\aspic7.exe"),
    Path(r"C:\Program Files\ASPIC7\aspic7.exe"),
    Path(r"C:\Program Files (x86)\ASPIC7\aspic7.exe"),
)

# 文档规定的物理行位置：B1K 必须在第 10 行。少写一行就会以
# "B1/K parameters, input file, line 10" 报错，而报错信息不会告诉你
# 是「行数错了」还是「字段错了」。
ASPIC_VERSION_LINE = "ASPIC-V7"


# --------------------------------------------------------------------------- #
# 输入结构
# --------------------------------------------------------------------------- #
@dataclass
class IndexSeries:
    """一条相对丰度序列。第一列缺失用 -1 表示，这是 ASPIC 的约定。"""

    name: str
    values: list[float]          # 与 years 等长；缺失值用 -1.0


@dataclass
class AspicInput:
    years: list[int]
    catch: list[float]
    indices: list[IndexSeries]
    model_shape: str = "LOGISTIC"     # LOGISTIC | FOX
    objective: str = "SSE"            # SSE | LAV | MLE（MSE/MAP 需 CV，v1 不支持）
    b1k_guess: float = 0.9
    estimate_b1k: bool = True
    b1k_bounds: tuple[float, float] = (0.05, 1.0)
    b1k_penalty: float = 0.0          # SSE/LAV/MLE 下 B1K 行的第 7 个值
    msy_bounds: tuple[float, float] | None = None
    fmsy_bounds: tuple[float, float] = (1e-3, 1.5)
    q_bounds: tuple[float, float] = (1e-9, 1e-2)
    seed: int = 12345
    max_f: float = 8.0

    def as_dict(self) -> dict[str, Any]:
        """给幂等键用。dataclass 的 asdict 会把 IndexSeries 摊平，这里手工组织。"""
        return {
            "years": list(self.years),
            "catch": list(self.catch),
            "indices": [{"name": s.name, "values": list(s.values)} for s in self.indices],
            "model_shape": self.model_shape,
            "objective": self.objective,
            "b1k_guess": self.b1k_guess,
            "estimate_b1k": self.estimate_b1k,
            "b1k_bounds": list(self.b1k_bounds),
            "b1k_penalty": self.b1k_penalty,
            "msy_bounds": list(self.msy_bounds) if self.msy_bounds else None,
            "fmsy_bounds": list(self.fmsy_bounds),
            "q_bounds": list(self.q_bounds),
            "seed": self.seed,
            "max_f": self.max_f,
        }


# --------------------------------------------------------------------------- #
# 校验
# --------------------------------------------------------------------------- #
def check_lengths(data: AspicInput, config: dict | None = None) -> list[Issue]:
    """A01：年份、渔获、每条指数的长度必须一致。"""
    issues: list[Issue] = []
    n = len(data.years)
    if n != len(data.catch):
        issues.append(Issue("A01", "block", f"年份 {n} 个而渔获 {len(data.catch)} 个，长度不一致"))
    for s in data.indices:
        if len(s.values) != n:
            issues.append(Issue("A01", "block", f"指数序列「{s.name}」长度 {len(s.values)} 与年份 {n} 不一致"))
    return issues


def check_years_consecutive(data: AspicInput, config: dict | None = None) -> list[Issue]:
    """A02：ASPIC 要求年份连续且四个位。跨年缺口会让它把缺口算成 0 渔获。"""
    if not data.years:
        return [Issue("A02", "block", "年份为空")]
    gaps = [(a, b) for a, b in zip(data.years, data.years[1:]) if b != a + 1]
    if gaps:
        preview = "、".join(f"{a}->{b}" for a, b in gaps[:3])
        return [Issue("A02", "block", f"年份不连续（{preview}）；ASPIC 会把缺口当成年内 0 渔获处理，结论会偏")]
    if data.years[0] >= 9999:
        return [Issue("A02", "block", "起始年份 ≥ 9999，超出 ASPIC 的四位年份上限")]
    return []


def check_catch_nonnegative(data: AspicInput, config: dict | None = None) -> list[Issue]:
    """A03：负渔获在 ASPIC 里等于「投放」，会解出比 K 还大的生物量。"""
    bad = [(y, c) for y, c in zip(data.years, data.catch) if c < 0]
    if bad:
        return [Issue("A03", "block", f"存在负渔获，首个 {bad[0][0]} 年 {bad[0][1]:.4g}")]
    return []


def check_index_present(data: AspicInput, config: dict | None = None) -> list[Issue]:
    """A04：没有任何可用指数时，丰度尺度不可识别，应改走纯渔获方法。"""
    if not data.indices:
        return [
            Issue(
                "A04",
                "block",
                "没有相对丰度序列。ASPIC 需要至少一条丰度指数才能定位尺度；"
                "只有渔获请改用 dbsra / cmsy。",
            )
        ]
    usable = [s for s in data.indices if sum(1 for v in s.values if v >= 0) >= 3]
    if not usable:
        return [Issue("A04", "block", "所有指数序列的有效观测都少于 3 个，无法识别尺度")]
    return issues_ok()


def issues_ok() -> list[Issue]:
    return []


def check_objective(data: AspicInput, config: dict | None = None) -> list[Issue]:
    """A05：MSE / MAP 需要每个数据点的 CV，本适配器不生成 CV 列，故拒绝。"""
    if data.objective.upper() in {"MSE", "MAP"}:
        return [
            Issue(
                "A05",
                "block",
                f"目标函数 {data.objective} 要求逐点 CV（数据行第 4 列），本适配器不生成该列；"
                "请用 SSE / LAV / MLE。",
            )
        ]
    return []


def check_shape(data: AspicInput, config: dict | None = None) -> list[Issue]:
    """A06：形状只支持 LOGISTIC 与 FOX；GENFIT/GENGRID 需要额外参数块。"""
    if data.model_shape.upper() not in {"LOGISTIC", "FOX"}:
        return [
            Issue(
                "A06",
                "block",
                f"形状 {data.model_shape} 未支持。GENFIT / GENGRID 需要额外的 pos 参数行与 ξ 约束，"
                "v1 只做 LOGISTIC 与 FOX。",
            )
        ]
    return []


RULES = (
    check_lengths,
    check_years_consecutive,
    check_catch_nonnegative,
    check_index_present,
    check_objective,
    check_shape,
)


# --------------------------------------------------------------------------- #
# 解析 .fit
# --------------------------------------------------------------------------- #
_SCI = r"[-+]?\d+\.\d+E[-+]\d{2,3}"

# 参数表与管理量表的行首标签。用固定标签抓，而不是按列位置切：
# .fit 的列宽随数值位数变化，按位置切会在 B1/K 这类 5 位小数的行上错位。
_PARAM_PATTERNS = {
    "B1_over_K": re.compile(rf"^B1/K\s+.*?({_SCI})"),
    "MSY_param": re.compile(rf"^MSY\s+Maximum.*?({_SCI})"),
    "Fmsy_param": re.compile(rf"^Fmsy\s+Fishing.*?({_SCI})"),
    "phi": re.compile(rf"^phi\s+Shape.*?({_SCI})"),
}

_MGMT_PATTERNS = {
    "MSY": re.compile(rf"^MSY\s+Maximum sustainable yield\s+({_SCI})"),
    "Bmsy": re.compile(rf"^Bmsy\s+Stock biomass giving MSY\s+({_SCI})"),
    "K": re.compile(rf"^K\s+Carrying capacity\s+({_SCI})"),
    "B_over_Bmsy": re.compile(rf"^B\./Bmsy\s+Ratio.*?({_SCI})"),
    "F_over_Fmsy": re.compile(rf"^F\./Fmsy\s+Ratio.*?({_SCI})"),
}


def _parse_fit_text(text: str) -> dict[str, Any]:
    """从 .fit 文本里掏参数、管理量与轨迹。

    返回的任何缺失项都是 None，不填 0——0 是有意义的数值（例如 B/Bmsy=0 表示崩溃），
    拿它冒充「没解析到」会让下游判据静默通过。
    """
    params: dict[str, float | None] = {k: None for k in _PARAM_PATTERNS}
    mgmt: dict[str, float | None] = {k: None for k in _MGMT_PATTERNS}
    q_values: list[dict[str, Any]] = []

    error_code: int | None = None
    error_text: list[str] = []
    status_lines: list[str] = []

    trajectory: list[dict[str, Any]] = []
    in_traj = False

    for raw in text.splitlines():
        line = raw.rstrip()

        m = re.search(r"error code\s+(-?\d+)", line)
        if m:
            error_code = int(m.group(1))

        if line.startswith("ERROR:") or line.startswith("WARNING:"):
            status_lines.append(line.strip())
            if line.startswith("ERROR:"):
                error_text.append(line.strip()[6:].strip())

        for key, pat in _PARAM_PATTERNS.items():
            if params[key] is None:
                mm = pat.match(line)
                if mm:
                    params[key] = float(mm.group(1))

        for key, pat in _MGMT_PATTERNS.items():
            if mgmt[key] is None:
                mm = pat.match(line)
                if mm:
                    mgmt[key] = float(mm.group(1))

        mm = re.match(rf"^q\((\d+)\)\s+(.*?)\s+({_SCI})\s+({_SCI})", line)
        if mm:
            q_values.append(
                {
                    "series": int(mm.group(1)),
                    "label": mm.group(2).strip(),
                    "estimate": float(mm.group(3)),
                }
            )

        if "ESTIMATED POPULATION TRAJECTORY" in line:
            in_traj = True
            continue
        if in_traj:
            # 轨迹行：序号 年份 F mort 起始生物量 平均生物量 观测渔获 模型渔获 产量 F/Fmsy B/Bmsy
            tm = re.match(
                rf"^\s*(\d+)\s+(\d{{4}})\s+({_SCI}|{r'[\d.]+'})\s+({_SCI})\s+({_SCI})\s+"
                rf"({_SCI})\s+({_SCI})\s+({_SCI})\s+({_SCI})\s+({_SCI})\s*$",
                line,
            )
            if tm:
                trajectory.append(
                    {
                        "year": int(tm.group(2)),
                        "F": float(tm.group(3)),
                        "biomass_start": float(tm.group(4)),
                        "biomass_mean": float(tm.group(5)),
                        "catch_observed": float(tm.group(6)),
                        "catch_model": float(tm.group(7)),
                        "production": float(tm.group(8)),
                        "F_over_Fmsy": float(tm.group(9)),
                        "B_over_Bmsy": float(tm.group(10)),
                    }
                )
            elif trajectory and line.strip().startswith("-"):
                in_traj = False

    return {
        "params": params,
        "management": mgmt,
        "q_values": q_values,
        "trajectory": trajectory,
        "error_code": error_code,
        "error_text": error_text,
        "status_lines": status_lines,
    }


def _parse_goodness(text: str) -> dict[str, Any]:
    """objective、R²、contrast / nearness 指数。诊断要用，但缺了不影响结论量。"""
    out: dict[str, Any] = {"total_objective": None, "rmse": None, "r_squared": {}, "contrast_index": None,
                           "nearness_index": None}
    for line in text.splitlines():
        m = re.match(rf"^TOTAL OBJECTIVE FUNCTION, MSE, RMSE:\s+({_SCI}|{r'[\d.]+'})\s+({_SCI}|{r'[\d.]+'})", line)
        if m:
            out["total_objective"] = float(m.group(1))
            out["rmse"] = float(m.group(2))
        m = re.match(rf"^Loss\((\d+)\)\s+(.*?)\s+({_SCI})\s+(\d+)\s+({_SCI}|{r'[\d.-]+'})\s+({_SCI})\s+({_SCI})\s+(-?{_SCI}|-?{r'[\d.]+'})",
                     line)
        if m:
            out["r_squared"][m.group(2).strip()] = float(m.group(8))
        m = re.match(rf"^Estimated contrast index.*?:\s+(-?{_SCI}|-?{r'[\d.]+'})", line)
        if m:
            out["contrast_index"] = float(m.group(1))
        m = re.match(rf"^Estimated nearness index.*?:\s+(-?{_SCI}|-?{r'[\d.]+'})", line)
        if m:
            out["nearness_index"] = float(m.group(1))
    return out


# --------------------------------------------------------------------------- #
# 适配器
# --------------------------------------------------------------------------- #
class AspicAdapter(AssessmentAdapter):
    model_id = "aspic"
    adapter_version = "0.1.0"

    def __init__(self, workdir: str | Path, exe: str | Path | None = None) -> None:
        super().__init__(workdir)
        self.exe = self._resolve_exe(exe)
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 环境 ----------------
    @staticmethod
    def _resolve_exe(exe: str | Path | None) -> Path | None:
        if exe:
            p = Path(exe)
            return p if p.exists() else None
        env = os.environ.get("ASPIC_EXE")
        if env and Path(env).exists():
            return Path(env)
        for cand in DEFAULT_CANDIDATES:
            if cand.exists():
                return cand
        return None

    def preflight(self) -> dict[str, Any]:
        if self.exe is None:
            raise EnvironmentNotReady(
                "E_ENV_NO_ASPIC：找不到 aspic7.exe。ASPIC 只发 Windows 自安装包，没有 CRAN 包、"
                "没有源码发布，也没有可用的 pip/conda 渠道——本适配器不会用其它方法替代计算。",
                detail={
                    "searched": [str(p) for p in DEFAULT_CANDIDATES],
                    "hint": "安装后设置环境变量 ASPIC_EXE 指向 aspic7.exe",
                },
            )

        # aspic7.exe 在参数不足时打印用法并以 0 退出，所以用「有没有打印版本横幅」判活，
        # 而不是用 returncode —— 这类程序的返回码不可信。
        proc = subprocess.run(
            [str(self.exe), "-help"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=str(self.exe.parent),
        )
        banner = (proc.stdout or "") + (proc.stderr or "")
        if "ASPIC Version" not in banner:
            raise EnvironmentNotReady(
                f"E_ENV_ASPIC_BROKEN：{self.exe} 未打印 ASPIC 版本横幅",
                detail={"stdout": (proc.stdout or "")[:500], "stderr": (proc.stderr or "")[:500]},
            )
        version = self._parse_version(banner)

        return {
            "exe": str(self.exe),
            "aspic_version": version,
            "install_dir": str(self.exe.parent),
            "gui_available": (self.exe.parent / "aspic7g.exe").exists(),
        }

    @staticmethod
    def _parse_version(banner: str) -> str:
        m = re.search(r"ASPIC Version\s+([\d.]+)", banner)
        return m.group(1) if m else "unknown"

    # ---------------- 校验 ----------------
    def validate_input(self, data: AspicInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        for rule in RULES:
            issues.extend(rule(data, config))
        return issues

    # ---------------- 生成输入 ----------------
    def _build_input(self, data: AspicInput, path: Path, msy_bounds: tuple[float, float]) -> None:
        years = data.years
        n_years = len(years)
        n_series = len(data.indices)

        # MSY 的初值取「平均渔获」，边界由调用方给（见 _invoke：按历史最高渔获
        # 的 3 倍封顶）。这不是先验，只是优化器的起点；真正的边界决定解能跑到
        # 多远，越界会在 .fit 的 error code 里报「MSY at bound」，诊断层会拦下来。
        mean_catch = sum(data.catch) / max(len(data.catch), 1)
        msy_guess = max(mean_catch, 1e-9)
        lo, hi = msy_bounds

        lines: list[str] = []
        lines.append(ASPIC_VERSION_LINE)
        lines.append('"generated by fishassesshub aspic adapter"')
        lines.append("FIT  1")
        lines.append(f"{data.model_shape.upper()}  YLD  {data.objective.upper()}")
        lines.append(f"{n_years}  {n_series}")
        lines.append("0  0")
        lines.append("1.00E-08  3.00E-08  3.00E-05")
        # 第 8 行：Maximum F, N restarts, N steps/yr。
        # 手册写 N steps 只在广义模型需要，但实测 FOX 少给第三个值就直接
        # FATAL（"real number and two integers required"），而 LOGISTIC 多给一个
        # 反而无害。所以统一给三个值——用一个对两种形状都成立的写法，
        # 比按形状分支更不容易在换形状时踩空。
        lines.append(f"{data.max_f:.1f}   8   12")
        lines.append(str(data.seed))
        # 第 10 行：B1K。SSE/LAV/MLE 下若估计，必须给 bounds + "penalty <weight>"。
        if data.estimate_b1k:
            lines.append(
                f"B1K    {data.b1k_guess:.6E}  1  {data.b1k_bounds[0]:.6f}  {data.b1k_bounds[1]:.6f}"
                f"  penalty  {data.b1k_penalty:.4f}"
            )
        else:
            lines.append(f"B1K    {data.b1k_guess:.6E}  0")
        lines.append(f"MSY    {msy_guess:.6E}  1  {lo:.6E}  {hi:.6E}")
        lines.append(f"Fmsy   2.00E-01  1  {data.fmsy_bounds[0]:.6E}  {data.fmsy_bounds[1]:.6E}")
        for i, s in enumerate(data.indices, start=1):
            # 序列名会被写进 q(i) 行，超过 40 字符 ASPIC 会截断；这里先截。
            name = s.name[:40]
            lines.append(
                f"q      {1.0E-06:.6E}  1  1.00E+00  {data.q_bounds[0]:.6E}  {data.q_bounds[1]:.6E}  # {name}"
            )
        lines.append("DATA")
        for i, s in enumerate(data.indices):
            lines.append(f'"{s.name[:40]}"')
            # CC = 第二列相对丰度、第三列 yield。第一条序列承担全部渔获，
            # 其余序列的 yield 填 0，否则同一年渔获会被重复计入。
            lines.append("CC")
            for j, y in enumerate(years):
                abundance = s.values[j]
                yield_ = data.catch[j] if i == 0 else 0.0
                lines.append(f"  {y}  {abundance:.6E}  {yield_:.6E}")

        path.write_text("\n".join(lines) + "\n", encoding="ascii")

    # ---------------- 执行 ----------------
    def _invoke(
        self, data: AspicInput, config: dict[str, Any], run_dir: Path, timeout_s: float
    ) -> tuple[int, list[str]]:
        if self.exe is None:
            raise EnvironmentNotReady("E_ENV_NO_ASPIC：找不到 aspic7.exe")

        input_dir = run_dir / "input"
        input_dir.mkdir(parents=True, exist_ok=True)

        msy_bounds = config.get("msy_bounds") or data.msy_bounds
        if msy_bounds is None:
            # 上界不再放「均渔获的 1000 倍」。实测：放这么宽时，模型会解出一组
            # MSY = 11.65 亿、K = 15.5 亿的「解」，而历史最高渔获才 149 万——
            # 差 900 倍。更糟的是这组荒谬解的拟合优度还更好（obj 3.21 对 3.29），
            # 于是优化器有充分理由往那儿跑，只能靠贴界检查兜住。
            # 物理约束：MSY 是「能长期稳定拿到的最大产量」，不可能比历史最高
            # 渔获还高一个量级以上——船捞上来的就这么多。取 3 倍历史最高渔获
            # 当上界，是给「渔获记录不完整」留的余量，不是先验。
            mean_catch = sum(data.catch) / max(len(data.catch), 1)
            peak = max(data.catch) if data.catch else mean_catch
            msy_bounds = (max(mean_catch * 1e-3, 1e-6), max(peak * 3.0, mean_catch))

        inp = input_dir / "model.a7inp"
        inp.write_text("", encoding="ascii")  # 先建空文件，避免路径权限问题在写内容时才暴露
        self._build_input(data, inp, tuple(msy_bounds))

        fit_path = input_dir / "model.fit"
        # 旧输出必须删：aspic7 会就 "Overwrite?" 提问，stdin 是 pipe 时永久挂起。
        if fit_path.exists():
            fit_path.unlink()

        # 必须传绝对路径：aspic7 把命令行参数当成「相对它自己的工作目录」，
        # 而子进程的 cwd 已经切到 input_dir，相对路径会变成 input_dir/相对路径，
        # 报错却是「Input file ... not found in this directory」，看起来像文件没生成。
        cmd = [str(self.exe), str(inp.resolve())]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                cwd=str(input_dir),
                input="\n",           # 万一仍有交互提问，这一行让它走默认值
            )
        except subprocess.TimeoutExpired as exc:
            raise RetryableError(
                f"E_TIMEOUT：ASPIC 超过 {timeout_s:.0f}s 墙钟上限。"
                "若输出文件已存在，aspic7 会停在 Overwrite 提问上——本适配器已先删除旧输出，"
                "出现此错通常意味着网格搜索发散。",
                detail={"timeout_s": timeout_s},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
        (run_dir / "stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

        if not fit_path.exists():
            raise ModelRunError(
                "E_RUN_NO_OUTPUT：aspic7 没有生成 .fit。常见原因见 stdout 的 FATAL input error。",
                detail={"exit_code": proc.returncode, "tail": tail[-15:]},
            )
        return proc.returncode, tail

    # ---------------- 结果 ----------------
    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        fit_path = artifact.path("input") / "model.fit"
        if not fit_path.exists():
            raise ModelRunError(
                f"E_OUTPUT_MISSING：{fit_path} 不存在", detail=artifact.to_dict()
            )
        text = fit_path.read_text(encoding="utf-8", errors="replace")
        parsed = _parse_fit_text(text)

        mgmt = parsed["management"]
        params = parsed["params"]

        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    "B_over_Bmsy": _q(mgmt.get("B_over_Bmsy"), "ratio", "B/Bmsy（末年）"),
                    "F_over_Fmsy": _q(mgmt.get("F_over_Fmsy"), "ratio", "F/Fmsy（末年）"),
                    "depletion": None,  # ASPIC 的 B1/K 是初年值，不是当前耗竭率，不能拿来充数
                },
                "reference_points": {
                    "MSY": _q(mgmt.get("MSY"), "biomass/time", "MSY"),
                    "Fmsy": _q(params.get("Fmsy_param"), "1/time", "Fmsy"),
                    "Bmsy": _q(mgmt.get("Bmsy"), "biomass", "Bmsy"),
                    "K": _q(mgmt.get("K"), "biomass", "K"),
                },
            },
            "parameters": [
                {"name": "B1/K", "estimate": params.get("B1_over_K")},
                {"name": "MSY", "estimate": params.get("MSY_param")},
                {"name": "Fmsy", "estimate": params.get("Fmsy_param")},
                {"name": "phi", "estimate": params.get("phi")},
            ]
            + [{"name": f"q({q['series']})", "estimate": q["estimate"]} for q in parsed["q_values"]],
            "series": parsed["trajectory"],
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "aspic_version": self.preflight().get("aspic_version") if self.exe else None,
                "n_years": len(self._years_from_fit(text)),
                "n_series": len(parsed["q_values"]),
                "objective": _read_objective(text),
                "error_code": parsed["error_code"],
            },
        }
        return self._ledger.attach(res)

    # ---------------- 诊断 ----------------
    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        fit_path = artifact.path("input") / "model.fit"
        if not fit_path.exists():
            raise ModelRunError(f"E_DIAG_MISSING：{fit_path} 不存在", detail=artifact.to_dict())

        text = fit_path.read_text(encoding="utf-8", errors="replace")
        parsed = _parse_fit_text(text)
        fit = _parse_goodness(text)

        items: dict[str, Any] = {}

        # 1) 边界：参数停在上下界上，说明解在可行域外，估计值不能当结论读。
        at_bound = self._at_bound(text)
        items["parameters_at_bound"] = {
            "pass": not at_bound,
            "criterion": "无参数估计贴在上下界（ASPIC 自身以 error code 10-19 报此类）",
            "value": at_bound,
        }

        # 2) 收敛：error code 0 才是干净收敛。ASPIC 的 error code 沿用内部枚举，
        #    这里只做「0 / 非 0」二分，不臆断细分码的语义——想查具体码去翻
        #    ASPIC 手册，我不替它编一张码表。实测常见 21（MSY 贴界）。
        code = parsed["error_code"]
        items["converged"] = {
            "pass": code == 0,
            "criterion": "ASPIC 内部 error code = 0（非 0 即优化器自报有问题，码表见 ASPIC 手册）",
            "value": code,
        }

        # 3) 拟合优度：任一序列 R² < 0 说明模型连均值都不如，指数与假设冲突。
        rsq = fit["r_squared"]
        worst = min(rsq.values()) if rsq else None
        items["fit_quality"] = {
            "pass": (worst is None) or (worst > 0),
            "criterion": "所有序列 R² > 0（模型至少优于用均值预测）",
            "value": {"per_series": rsq, "worst": worst},
        }

        # 4) 尺度可识别：contrast index 过小意味着 B 的轨迹几乎没跨越 Bmsy，
        #    这时 B/Bmsy 的数值对先验极敏感。
        contrast = fit["contrast_index"]
        items["contrast"] = {
            "pass": (contrast is None) or (contrast >= 0.2),
            "criterion": "contrast index ≥ 0.2（低于 0.2 表示生物量轨迹几乎不跨越 Bmsy，尺度不可识别）",
            "value": contrast,
        }

        # 5) 渔获匹配：观测渔获与模型渔获的差必须为 0（YLD conditioning 下这是硬约束）。
        traj = parsed["trajectory"]
        unmatched = 0.0
        if traj:
            unmatched = max(abs(t["catch_observed"] - t["catch_model"]) for t in traj)
        items["yield_matched"] = {
            "pass": unmatched <= 1e-6 * max(1.0, max((t["catch_observed"] for t in traj), default=1.0)),
            "criterion": "观测渔获与模型渔获逐年一致（YLD conditioning 的硬约束）",
            "value": unmatched,
        }

        failed = [k for k, v in items.items() if v.get("pass") is False]
        unknown = [k for k, v in items.items() if v.get("value") is None]

        return {
            "schema_version": "2.0",
            "usable": not failed,
            "items": items,
            "failed_items": failed,
            "unknown_items": unknown,
            "error_code": code,
            "error_text": parsed["error_text"],
            "warnings": parsed["status_lines"],
            "objective": fit["total_objective"],
            "rmse": fit["rmse"],
            "contrast_index": fit["contrast_index"],
            "nearness_index": fit["nearness_index"],
        }

    @staticmethod
    def _at_bound(text: str) -> list[str]:
        """从参数表最后一列 Estim? 与 min/max 比较，找出贴界的参数。

        容差必须用「相对到界的距离」，不能用「占区间宽度的比例」：
        q 的区间是 [1e-9, 1e-2]，宽 7 个数量级，估值 8.8e-7 距下界
        只占宽度的 8.8e-5，按宽度比判会被当成贴界——实测误报过一次。
        """
        hits: list[str] = []
        for line in text.splitlines():
            m = re.match(rf"^(\S+)\s+.*?\s+({_SCI})\s+({_SCI})\s+({_SCI}|{r'-----'})\s+({_SCI}|{r'-----'})\s+({_SCI}|{r'-----'})\s+1\s*$", line)
            if not m:
                continue
            name, est, lo, hi = m.group(1), float(m.group(2)), m.group(5), m.group(6)
            if lo == "-----" or hi == "-----":
                continue
            lo_f, hi_f = float(lo), float(hi)
            for bound in (lo_f, hi_f):
                tol = 1e-4 * max(abs(bound), 1e-12)
                if abs(est - bound) <= tol:
                    hits.append(name)
                    break
        return hits

    @staticmethod
    def _years_from_fit(text: str) -> list[int]:
        return [int(m.group(1)) for m in re.finditer(r"^\s*\d+\s+(\d{4})\s+", text, re.M)]


def _read_objective(text: str) -> str | None:
    m = re.search(r"Objective function:\s+(.+)", text)
    return m.group(1).strip() if m else None


def _q(value: Any, unit: str, name: str) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        "name": name,
        "value": value,
        "unit": unit,
        # ASPIC 的 SSE 模式不做区间；bootstrap 是单独的一次运行（BOT 模式），
        # v1 没有接，所以这里明确写 None，而不是编一个区间出来。
        "interval": None,
        "sd": None,
        "sd_source": "SSE 模式不产出参数标准误；区间需另跑 BOT 模式（v1 未接）",
    }


# --------------------------------------------------------------------------- #
# 从 CSV 读输入（与 assess.py 的 --index-csv 约定一致）
# --------------------------------------------------------------------------- #
def load_csv_input(
    catch_csv: str | Path,
    index_csv: str | Path,
    *,
    catch_col_catch: str = "catch",
    index_col_value: str = "index",
) -> AspicInput:
    """读长表：year,catch 与 year,index，按年份内连接。

    内连接而不是外连接：ASPIC 要求年份连续且两列等长，
    缺年份会在校验阶段被 A02 拦下——这比悄悄补 0 安全。
    """
    catch_map: dict[int, float] = {}
    with Path(catch_csv).open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            catch_map[int(float(row["year"]))] = float(row[catch_col_catch])

    index_map: dict[int, float] = {}
    with Path(index_csv).open(encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            index_map[int(float(row["year"]))] = float(row[index_col_value])

    years = sorted(set(catch_map) & set(index_map))
    if not years:
        raise ModelRunError("E_INPUT_EMPTY：渔获表与指数表没有共同年份")
    return AspicInput(
        years=years,
        catch=[catch_map[y] for y in years],
        indices=[IndexSeries(name="index", values=[index_map[y] for y in years])],
    )
