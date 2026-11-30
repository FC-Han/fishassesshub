#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LBSPR 适配器：体长组成 → 产卵潜力比（SPR）。

为什么校验全在 Python 侧
------------------------
LBSPR 自带的 S4 合法性函数（``validObject``）覆盖不全，且失败信息不可用。
2026-11-18 在 LBSPR 0.1.6 上逐条实测：

  能拦：L50>=L95、L50>=Linf、SL50>=SL95、SPR 越界、负值（MK/CVLinf）
  漏掉：MK==0、L95>=Linf、BinWidth<=0
  崩掉：SL50/SL95 为空时抛 "argument is of length zero"（因为它写的是
        ``if (object@SL50 >= object@SL95)``，两个 numeric(0) 比较得 logical(0)）

而 MK==0 的后果不是报错，是 ``optim`` 失败后被 ``$ operator is invalid for
atomic vectors`` 覆盖 —— 用户看到的是一个毫无意义的程序错误。因此这里选择
「调用 R 之前把能查的全查完」，而不是把判断权交给模型。

三个实测确认的输出事实（见 models/lbspr/model.yaml known_limitations）
--------------------------------------------------------------------
1. ``@SPR``/``@FM``/``@SL50``/``@SL95`` 是**逐年向量**，``@Ests`` 是平滑矩阵，
   两者数值不同。本适配器分别以 ``series``（逐年原始）与 ``smoothed``（平滑）
   两组键输出，不在同一层混放。
2. FM / SL50 / SL95 与平滑序列在包内被量化到两位小数（FM 落在 0.01 网格上），
   只有 SPR 是全精度。因此不对 FM 报告超过 0.01 的精度。
3. LBSPR **不提供收敛码**（fitLog 是全 0 向量）。diagnose 不伪造收敛判定，
   改以边界检查、标准误有限性、缺失年份三项替代。
"""

from __future__ import annotations

import csv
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
    RetryableError,
    RunArtifact,
)
from core.limitations import LimitationLedger  # noqa: E402
from core.r_env import build_env, is_in_private_lib, resolve_rscript  # noqa: E402

logger = logging.getLogger("fishassesshub.lbsp")

R_SCRIPT = Path(__file__).resolve().parents[1] / "models" / "lbspr" / "reference" / "lbsp_fit.R"


# --------------------------------------------------------------------------- #
# 输入
# --------------------------------------------------------------------------- #
@dataclass
class LbspInput:
    """一个种群的体长组成与生物学参数。

    counts 为 ``bins × years``：行是体长组，列是年份。这个方向与 LBSPR 的
    ``LB_lengths@LData`` 一致，转置会在不报错的情况下把年份与体长组对调。
    """

    linf: float
    mk: float
    l50: float
    l95: float
    years: list[int]
    bins: list[float]
    counts: list[list[float]]
    species: str = "unidentified"
    l_units: str = "mm"
    cv_linf: float | None = None
    bin_width: float | None = None
    mll: float | None = None
    f_disc: float | None = None
    sd_legal: float | None = None
    use_cpp: bool = True

    def to_params(self) -> dict[str, Any]:
        return {
            "species": self.species,
            "linf": self.linf,
            "mk": self.mk,
            "l50": self.l50,
            "l95": self.l95,
            "l_units": self.l_units,
            "cv_linf": self.cv_linf,
            "bin_width": self.bin_width,
            "mll": self.mll,
            "f_disc": self.f_disc,
            "sd_legal": self.sd_legal,
            "use_cpp": self.use_cpp,
        }

    @classmethod
    def from_raw_lengths(
        cls,
        *,
        lengths: dict[str, list[float]],
        bins: list[float],
        **kwargs: Any,
    ) -> "LbspInput":
        """由「年份 → 个体体长列表」构造。分箱用左闭右开，最后一个箱闭区间。"""
        years = sorted(int(y) for y in lengths)
        rows: list[list[float]] = []
        for i, edge in enumerate(bins):
            upper = bins[i + 1] if i + 1 < len(bins) else float("inf")
            row = [
                sum(1 for v in lengths[str(y)] if edge <= v < upper)
                if i + 1 < len(bins)
                else sum(1 for v in lengths[str(y)] if v >= edge)
                for y in years
            ]
            rows.append([float(x) for x in row])
        return cls(years=years, bins=list(bins), counts=rows, **kwargs)


# --------------------------------------------------------------------------- #
# 校验规则（每条对应 model.yaml 的 applicability_rules）
# --------------------------------------------------------------------------- #
def _shape_issues(data: LbspInput, config: dict | None = None) -> list[Issue]:
    issues: list[Issue] = []
    if len(data.counts) != len(data.bins):
        issues.append(
            Issue(
                "E_SHAPE",
                "block",
                f"counts 有 {len(data.counts)} 行，但体长组有 {len(data.bins)} 个；"
                "应为「每行一个体长组」",
            )
        )
    widths = {len(r) for r in data.counts}
    if widths and widths != {len(data.years)}:
        issues.append(
            Issue(
                "E_SHAPE",
                "block",
                f"每行应有 {len(data.years)} 个年份计数，实际出现 {sorted(widths)}",
            )
        )
    return issues


def check_years_nonempty(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """每年样本总量必须 > 0（规则 R01）。

    实测：某年全零时 LBSPR 先抛 ``no non-missing arguments to min; returning Inf``
    警告，再以 ``missing values and NaN's not allowed`` 失败，两句话都不提「该年没样本」。
    """
    issues: list[Issue] = []
    for j, year in enumerate(data.years):
        total = sum(row[j] for row in data.counts)
        if total <= 0:
            issues.append(
                Issue(
                    "R01",
                    "block",
                    f"年份 {year} 的样本总量为 0，该年无法估计；"
                    "模型对此只会报 'missing values' 一类无关错误",
                    location=f"year={year}",
                )
            )
    return issues


def check_mk_positive(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """MK 必须严格大于 0（规则 R02）。validObject 只查 <0，不拦 0。"""
    if data.mk <= 0:
        return [
            Issue(
                "R02",
                "block",
                f"M/K 必须 > 0，当前为 {data.mk}。MK=0 时 optim 在初值处无法求值，"
                "真实错误会被 '$ operator is invalid for atomic vectors' 覆盖",
                location="mk",
            )
        ]
    return []


def check_maturity_ordering(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """0 < L50 < L95 < Linf（规则 R03）。validObject 不拦 L95>=Linf。"""
    issues: list[Issue] = []
    for name, val in (("linf", data.linf), ("l50", data.l50), ("l95", data.l95)):
        if val is None or val != val or val <= 0:
            issues.append(Issue("R03", "block", f"{name} 必须为正数，当前为 {val}", location=name))
    if issues:
        return issues
    if not data.l50 < data.l95:
        issues.append(
            Issue("R03", "block", f"要求 L50 < L95，当前 L50={data.l50}、L95={data.l95}", location="l50/l95")
        )
    if not data.l50 < data.linf:
        issues.append(
            Issue("R03", "block", f"要求 L50 < Linf，当前 L50={data.l50}、Linf={data.linf}", location="l50/linf")
        )
    if not data.l95 < data.linf:
        issues.append(
            Issue(
                "R03",
                "block",
                f"要求 L95 < Linf，当前 L95={data.l95}、Linf={data.linf}。"
                "validObject 不检查这一条（实测 L95=120、Linf=100 可通过校验），"
                "但此时成熟曲线在体长上限处仍未达 95%，SPR 无生物学意义",
                location="l95/linf",
            )
        )
    return issues


def check_bin_grid(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """体长组必须严格递增且等间距（规则 R04）。

    freq 路径下模型直接用文件里的中点，BinWidth 槽位不参与计算
    （实测取 1/5/10/20 结果完全相同），所以间距错了没人纠正。
    """
    bins = data.bins
    if len(bins) < 2:
        return [Issue("R04", "block", "至少需要 2 个体长组才能定义网格", location="bins")]
    if any(b2 <= b1 for b1, b2 in zip(bins, bins[1:])):
        return [Issue("R04", "block", "体长组中点必须严格递增", location="bins")]
    diffs = [round(b2 - b1, 9) for b1, b2 in zip(bins, bins[1:])]
    if len(set(diffs)) > 1:
        return [
            Issue(
                "R04",
                "block",
                f"体长组间距不一致（出现 {sorted(set(diffs))[:4]}），"
                "LBSPR 按文件给定的中点计算，不会自动重分箱",
                location="bins",
            )
        ]
    if data.bin_width is not None and abs(data.bin_width - diffs[0]) > 1e-9:
        return [
            Issue(
                "R04",
                "warn",
                f"bin_width={data.bin_width} 与数据实际间距 {diffs[0]} 不符。"
                "freq 路径下该槽位不参与计算，但会让仿真/绘图与实际数据脱节",
                location="bin_width",
            )
        ]
    return []


def check_counts_integer(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """计数必须是非负整数（规则 R05）。传比例不会报错，但离散似然含义失效。"""
    issues: list[Issue] = []
    for i, row in enumerate(data.counts):
        for j, val in enumerate(row):
            if val < 0:
                issues.append(
                    Issue("R05", "block", f"计数为负：{val}", location=f"bin[{i}]/year[{data.years[j]}]")
                )
            elif abs(val - round(val)) > 1e-9:
                issues.append(
                    Issue(
                        "R05",
                        "block",
                        f"计数非整数：{val}。传入比例或小数值不会报错，"
                        "但 NLL 的离散似然含义随之失效，且 NLL 与样本量成正比",
                        location=f"bin[{i}]/year[{data.years[j]}]",
                    )
                )
            if len(issues) >= 10:
                return issues
    return issues


def check_mll_consistency(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """MLL / fDisc / sdLegal 必须同进同退（规则 R06）。"""
    given = {"mll": data.mll, "f_disc": data.f_disc, "sd_legal": data.sd_legal}
    set_keys = [k for k, v in given.items() if v is not None]
    if set_keys and len(set_keys) < 3:
        missing = [k for k in given if k not in set_keys]
        return [
            Issue(
                "R06",
                "block",
                f"只给了 {set_keys}，缺 {missing}。三者必须同时给："
                "实测只给 MLL 与 fDisc 而 sdLegal 为空时，拟合以 "
                "'argument is of length zero' 失败，错误信息与真实原因无关",
                location="mll/f_disc/sd_legal",
            )
        ]
    return []


def check_year_order(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """年份唯一且升序（规则 R07）。多年平滑按时间顺序推进，乱序会被静默处理。"""
    issues: list[Issue] = []
    if len(set(data.years)) != len(data.years):
        issues.append(Issue("R07", "warn", "年份有重复", location="years"))
    if list(data.years) != sorted(data.years):
        issues.append(
            Issue("R07", "warn", "年份未按升序排列；平滑器按时间顺序推进，结果会与年份错位", location="years")
        )
    return issues


def check_coverage_above_maturity(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """体长组需覆盖到 L50 以上（规则 R08）。"""
    above = [b for b in data.bins if b > data.l50]
    if len(above) < 5:
        return [
            Issue(
                "R08",
                "warn",
                f"L50 以上只有 {len(above)} 个体长组，选择性曲线主要靠外推，SL50/SL95 不可信",
                location="bins",
            )
        ]
    return []


def check_units_vs_linf(data: LbspInput, config: dict | None = None) -> list[Issue]:
    """L_units 只是标签，不参与换算（known_limitations L04）。做一次量级提醒。"""
    max_bin = max(data.bins) if data.bins else 0.0
    if data.l_units == "mm" and data.linf < 30:
        return [
            Issue(
                "R04",
                "warn",
                f"单位标为 mm 但 Linf={data.linf}，量级更像 cm。"
                "L_units 不做任何换算，标错不会报错也不会改变结果",
                location="l_units",
            )
        ]
    if data.l_units == "cm" and data.linf > 200:
        return [
            Issue(
                "R04",
                "warn",
                f"单位标为 cm 但 Linf={data.linf}，量级更像 mm。L_units 不做换算",
                location="l_units",
            )
        ]
    if max_bin > 0 and data.linf > 0 and max_bin > 2 * data.linf:
        return [
            Issue(
                "R08",
                "warn",
                f"最大体长组 {max_bin} 超过 2×Linf={data.linf}，体长数据与生长参数可能不同源",
                location="bins",
            )
        ]
    return []


CHECKS = (
    _shape_issues,
    check_years_nonempty,
    check_mk_positive,
    check_maturity_ordering,
    check_bin_grid,
    check_counts_integer,
    check_mll_consistency,
    check_year_order,
    check_coverage_above_maturity,
    check_units_vs_linf,
)


# --------------------------------------------------------------------------- #
# 适配器
# --------------------------------------------------------------------------- #
class LbspAdapter(AssessmentAdapter):
    model_id = "lbspr"
    adapter_version = "0.1.0"

    def __init__(
        self,
        workdir: str | Path,
        *,
        rscript: str | None = None,
        rlib: str | Path | None = None,
    ) -> None:
        super().__init__(workdir)
        self.rscript = resolve_rscript(rscript)
        self.rlib = rlib
        self._env = build_env(rlib)
        self.package_name = "LBSPR"
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 环境 ----------------
    def _r_version(self) -> str:
        assert self.rscript
        out = subprocess.run(
            [self.rscript, "-e", 'cat(as.character(getRversion()))'],
            capture_output=True,
            text=True,
            env=self._env,
            timeout=120,
        )
        return (out.stdout or "").strip()

    def preflight(self) -> dict[str, Any]:
        if not self.rscript:
            raise EnvironmentNotReady(
                "E_ENV_NO_R：找不到 Rscript，无法执行 LBSPR。适配器不返回任何替代数值。",
                detail={"hint": "确认 R 已安装，或设置 FISHASSESS_RSCRIPT"},
            )
        # 显式指定但不存在时，resolve_rscript 故意不回落（否则无法回答"审计的是哪个 R"）。
        # 这里必须在 subprocess 之前拦住，否则会是 FileNotFoundError 而不是可分类的环境错误。
        if not Path(self.rscript).exists():
            raise EnvironmentNotReady(
                f"E_ENV_BAD_RSCRIPT：指定的 Rscript 不存在：{self.rscript}。"
                "按约定不自动回落到其它 R，请修正路径或设置 FISHASSESS_RSCRIPT",
                detail={"configured_rscript": self.rscript},
            )
        code = (
            'if (!requireNamespace("%s", quietly=TRUE)) { cat("MISSING\\n"); quit(status=3) }; '
            'cat(as.character(packageVersion("%s")), "\\n"); '
            'cat(dirname(system.file(package="%s")), "\\n")'
        ) % (self.package_name, self.package_name, self.package_name)
        proc = subprocess.run(
            [self.rscript, "-e", code], capture_output=True, text=True, env=self._env, timeout=180
        )
        if proc.returncode == 3 or "MISSING" in (proc.stdout or ""):
            raise EnvironmentNotReady(
                f"E_ENV_NO_PKG：R 可用，但 LBSPR 未安装。"
                f"请运行 Rscript tools/install_r_deps.R 装进项目私有库。",
                detail={"rscript": self.rscript, "stderr": (proc.stderr or "")[-500:]},
            )
        lines = [ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()]
        version, pkg_dir = (lines + [None, None])[:2]
        in_private = is_in_private_lib(pkg_dir, self.rlib) if pkg_dir else None
        if in_private is False:
            raise EnvironmentNotReady(
                f"E_ENV_POLLUTED：LBSPR 解析到了项目私有库之外（{pkg_dir}），"
                "无法确认版本与审计对象一致",
                detail={"package_dir": pkg_dir},
            )
        return {
            "rscript": self.rscript,
            "r_version": self._r_version(),
            "package": self.package_name,
            "package_version": version,
            "package_dir": pkg_dir,
            "in_private_lib": in_private,
        }

    # ---------------- 校验 ----------------
    def validate_input(self, data: LbspInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        for check in CHECKS:
            issues.extend(check(data, config or {}))
        return issues

    # ---------------- 执行 ----------------
    def _invoke(
        self, data: LbspInput, config: dict[str, Any], run_dir: Path, timeout_s: float
    ) -> tuple[int, list[str]]:
        if not self.rscript:
            raise EnvironmentNotReady("E_ENV_NO_R：找不到 Rscript", detail={})
        # 脚本路径写错时，R 只会往 stderr 报 "cannot open file"，
        # 不会留下 error.txt，最终_message 会退化成「R 端未留下错误信息」。
        # 那种错误曾真实发生过（目录重命名后路径没跟上），所以提前拦住。
        if not R_SCRIPT.exists():
            raise EnvironmentNotReady(
                f"E_ENV_NO_SCRIPT：找不到 R 端入口脚本 {R_SCRIPT}",
                detail={"expected": str(R_SCRIPT)},
            )

        input_dir = run_dir / "input"
        input_dir.mkdir(parents=True, exist_ok=True)

        (input_dir / "params.json").write_text(
            json.dumps(data.to_params(), ensure_ascii=True, indent=2), encoding="utf-8"
        )

        with (input_dir / "lengths.csv").open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(["bin"] + [str(y) for y in data.years])
            for i, mid in enumerate(data.bins):
                writer.writerow([mid] + [data.counts[i][j] for j in range(len(data.years))])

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
                f"E_TIMEOUT：拟合超过 {timeout_s:.0f}s 墙墙上限，子进程已终止",
                detail={"timeout_s": timeout_s},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
        (run_dir / "stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

        if proc.returncode != 0:
            error_file = run_dir / "error.txt"
            message = (
                error_file.read_text(encoding="utf-8").strip()
                if error_file.exists()
                else "R 端未留下错误信息"
            )
            # 已知的"被覆盖的真实错误"：optim 失败后被 atomic vector 错误盖住。
            # 不能原样透传，否则用户会以为是我们代码的缺陷。
            if "operator is invalid for atomic vectors" in message:
                raise InputValidationError(
                    "E_MASKED_OPTIM：R 端真实错误被 '$ operator is invalid for atomic vectors' 覆盖。"
                    "该症状在 M/K=0 或似然在初值处不可求值时出现——请检查 M/K 与成熟/选择性参数是否自洽。",
                    detail={"r_error": message, "tail": tail[-10:]},
                )
            raise ModelRunError(f"E_FIT_ERROR：{message}", detail={"exit_code": proc.returncode})

        return proc.returncode, tail

    # ---------------- 结果 ----------------
    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        if not key_file.exists():
            raise ModelRunError(
                f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有 key_quantities.json，无法提取结果",
                detail=artifact.to_dict(),
            )
        key = json.loads(key_file.read_text(encoding="utf-8"))
        diag = self._read_diag(artifact)

        def series(values: list[float] | None, unit: str, name: str, precision_note: str | None = None) -> dict:
            return {
                "name": name,
                "value": values,
                "unit": unit,
                "years": key.get("years"),
                "note": precision_note,
            }

        spr = key.get("spr") or []
        fm = key.get("fm") or []
        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    "SPR_mean": {
                        "name": "SPR (mean over years)",
                        "value": key.get("spr_mean"),
                        "unit": "ratio",
                        "note": "产卵潜力比，非 B/Bmsy；两者阈值体系不可互换",
                    },
                    "SPR_latest": {
                        "name": "SPR (last year)",
                        "value": spr[-1] if spr else None,
                        "unit": "ratio",
                        "note": "单年估计噪声大，报告状态宜同时给出均值与近年序列",
                    },
                },
                "fishing_mortality": {
                    "F_over_M": series(
                        fm,
                        "ratio (apical F / adult M)",
                        "F/M",
                        "包内 FM 落在 0.01 网格上，不要报告超过 0.01 的精度",
                    ),
                    "SL50": series(key.get("sl50"), key.get("l_units") or "length", "SL50", "包内量化到两位小数"),
                    "SL95": series(key.get("sl95"), key.get("l_units") or "length", "SL95", "包内量化到两位小数"),
                },
                "series": {
                    "SPR": series(spr, "ratio", "SPR by year"),
                    "F_over_M": series(fm, "ratio", "F/M by year"),
                },
                "smoothed": {
                    "SPR": series(key.get("spr_smoothed"), "ratio", "SPR (Kalman/RTS smoothed)",
                                  "平滑值在包内已量化到两位小数，1e-9 容差只检验舍入"),
                    "F_over_M": series(key.get("fm_smoothed"), "ratio", "F/M (smoothed)"),
                },
                "reference_points": {
                    "note": "LBSPR 不估计参考点。SPR 阈值（如 40%）必须由外部给定，"
                            "不能从本模型输出反推",
                },
            },
            "parameters": {
                "linf": key.get("linf"),
                "mk": key.get("mk"),
                "l50": key.get("l50"),
                "l95": key.get("l95"),
                "l_units": key.get("l_units"),
                "bin_width_used": key.get("bin_width_used"),
            },
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "package_version": key.get("package_version"),
                "r_version": key.get("r_version"),
                "use_cpp": key.get("use_cpp"),
                "n_years": key.get("n_years"),
                "n_bins": key.get("n_bins"),
                "sample_size_total": key.get("sample_size_total"),
                "convergence_available": False,
                "convergence_note": key.get("convergence_note"),
            },
            "diagnostics_usable": (diag or {}).get("usable"),
        }
        # 限制随产物返回。LBSPR 不产出区间，政策 semantics=none，
        # 因此任何「置信区间」措辞都会在这里被拦下（policy.forbidden）。
        return self._ledger.attach(res)

    def _read_diag(self, artifact: RunArtifact) -> dict[str, Any] | None:
        f = artifact.path("diagnostics.json")
        if not f.exists():
            return None
        return json.loads(f.read_text(encoding="utf-8"))

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        diag = self._read_diag(artifact)
        if diag is None:
            raise ModelRunError(
                f"E_DIAG_MISSING：{artifact.run_dir} 下没有 diagnostics.json",
                detail=artifact.to_dict(),
            )
        items = diag.get("items") or {}
        return {
            "model_id": self.model_id,
            "usable": diag.get("usable"),
            "checks": {
                name: {
                    "pass": item.get("pass"),
                    "value": item.get("value"),
                    "criterion": item.get("criterion"),
                    "reason": item.get("reason"),
                }
                for name, item in items.items()
            },
            "failed": diag.get("failed_items") or [],
            "unknown": diag.get("unknown_items") or [],
            # 不参与判定的描述性指标，原样带出
            "descriptive": diag.get("descriptive") or {},
            "spr_cv": diag.get("spr_cv"),
            "convergence_available": False,
            "convergence_note": diag.get("convergence_note"),
            "caveat": diag.get("note"),
        }
