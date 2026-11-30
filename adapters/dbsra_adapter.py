#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA 适配器（fishmethods::dbsra）。

这个适配器与 spict / lbspr 的差别不在代码量，而在「什么算正确输入」：
SPiCT 与 LBSPR 至少还有似然可以反驳一个坏输入，DB-SRA 没有——它只做
「先验抽样 + 反解 K + 可行性筛选」。所以任何被静默忽略的参数都直接变成结论偏差，
而产物结构完全正常。R01-R09 里的每一条都来自这种「不报错但结论变了」的实测，
因此这里把能机检的全部前置，宁可拒绝运行也不让用户拿到一个「看起来正常」的错误数字。

拦截与放行的边界：
- 阻断（block）：会让数值错、且事后无法从产物里看出来的（agemat 缺失、refyr 越界、k 上界不足）
- 标记（warn）：能跑、但结论必须带说明的（无耗竭先验、M 给成点估计、序列短于 20 年）
"""

from __future__ import annotations

import csv
import json
import logging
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

logger = logging.getLogger("fishassesshub.adapter.dbsra")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
R_SCRIPT = PROJECT_ROOT / "models" / "dbsra" / "reference" / "dbsra_run.R"

# 少于这个年数，DB-SRA 的反解几乎完全由先验决定，数据只提供一个总和。
MIN_YEARS = 20

# 先验分布的允许字段。写错字段名不会报错（会被 merge_dist 拒），但这里先拦一道，
# 让人在 Python 侧就看到「你写的 prior 字段不被认识」。
PRIOR_FIELDS = {"dist", "low", "up", "mean", "sd"}


def issue(severity: str, code: str, message: str, location: str = "") -> Issue:
    """构造一条校验结果。

    Issue 的签名是 (rule_id, severity, message)，两个位置参数都是短字符串，
    写反了不会报错，只会让 severity 永远是假的——判 block 的逻辑会全部失效。
    所以这里用 keyword 风格包一层，调用处只写 severity 在前。
    """
    return Issue(rule_id=code, severity=severity, message=message, location=location)


@dataclass
class DbsraInput:
    """DB-SRA 的输入。与其它模型的差别：先验是输入的一部分，不是配置。"""

    year: list[int]
    catch: list[float]
    # 成熟年龄：产量函数的滞后项，不是可选项（R05）
    agemat: int | None = None
    # 耗竭率对应的参考年份；None 表示「序列末端」，即 max(year)+1
    refyr: int | None = None
    # 末端耗竭率 B/B0 的分布。None = 用包默认 unif(0,1)，等于没有先验（R02）
    depletion_prior: dict[str, Any] | None = None
    # M 必须以分布给出；给成标量等于把先验宽度压到零
    natural_mortality: dict[str, Any] | None = None
    fmsym: dict[str, Any] | None = None
    bmsyk: dict[str, Any] | None = None
    k_bounds: dict[str, Any] | None = None
    nsims: int = 2000
    seed: int = 20260101
    config: dict[str, Any] = field(default_factory=dict)

    def catch_max(self) -> float:
        vals = [c for c in self.catch if c is not None]
        return max(vals) if vals else 0.0


def _prior_issues(name: str, prior: dict[str, Any] | None, *, required: bool) -> list[Issue]:
    """先验结构的通用校验。"""
    issues: list[Issue] = []
    if prior is None:
        if required:
            issues.append(issue("warn", "E_PRIOR_ABSENT",
                                f"{name} 未给出：将使用包内默认分布，结论需带说明"))
        return issues
    unknown = set(prior) - PRIOR_FIELDS - {"refyr"}
    if unknown:
        issues.append(issue("block", "E_PRIOR_UNKNOWN_FIELD",
                            f"{name} 含未知字段 {sorted(unknown)}；允许的是 {sorted(PRIOR_FIELDS)}。"
                            "写错的字段会被忽略，等于先验没生效"))
    dist = prior.get("dist")
    if dist not in {"unif", "norm", "lnorm", "beta", "gamma"}:
        issues.append(issue("block", "E_PRIOR_BAD_DIST",
                            f"{name}.dist={dist!r} 不在 fishmethods 支持的分布内"
                            "（unif/norm/lnorm/beta/gamma）"))
    for k in ("low", "up", "mean", "sd"):
        v = prior.get(k)
        if v is None:
            continue
        if not isinstance(v, (int, float)):
            issues.append(issue("block", "E_PRIOR_BAD_TYPE", f"{name}.{k} 必须是数值，收到 {type(v).__name__}"))
    lo, hi = prior.get("low"), prior.get("up")
    if isinstance(lo, (int, float)) and isinstance(hi, (int, float)) and lo >= hi:
        issues.append(issue("block", "E_PRIOR_EMPTY_RANGE", f"{name} 的 low={lo} 不小于 up={hi}，分布为空"))
    sd = prior.get("sd")
    if isinstance(sd, (int, float)) and sd <= 0 and dist != "unif":
        issues.append(issue("warn", "E_PRIOR_ZERO_SD",
                            f"{name}.sd={sd}：把先验宽度压成零，等于把分布退化成点估计"))
    return issues


class DbsraAdapter(AssessmentAdapter):
    model_id = "dbsra"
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
        # 必须绝对化：run() 用 self.workdir / "runs" / key 拼目录，
        # 而 _invoke 把 cwd 设成 run_dir 后仍把 input 目录以字符串传出去。
        # 相对路径会在这个环节被解析两次（一次相对调用者、一次相对 cwd），
        # 实测后果是 R 端报「缺 catch.csv」——文件其实在，只是找错了地方。
        self.workdir = self.workdir.resolve()
        self.rscript = r_env.resolve_rscript(rscript, autodiscover=autodiscover)
        self.rlib = r_env.resolve_rlib(rlib)
        self.require_private_lib = require_private_lib
        self._env = r_env.build_env(self.rlib)
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 校验 ----------------
    def validate_input(self, data: DbsraInput, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        year, catch = list(data.year or []), list(data.catch or [])

        if len(year) != len(catch):
            issues.append(issue("block", "E_LENGTH_MISMATCH",
                                f"year 与 catch 长度不同（{len(year)} vs {len(catch)}）"))
            return issues
        if not year:
            issues.append(issue("block", "E_EMPTY_INPUT", "year / catch 为空"))
            return issues

        # 年份：连续、无重复、升序可整理。断档不能自动补——DB-SRA 逐年递推，
        # 补 0 会让模型以为那年没捕捞，跳过会让它以为相邻（R03 的同类问题）。
        if any(not isinstance(y, int) for y in year):
            issues.append(issue("block", "E_YEAR_NOT_INT", "year 必须全部是整数年份"))
        else:
            if len(set(year)) != len(year):
                issues.append(issue("block", "E_YEAR_DUP", "year 有重复值"))
            ys = sorted(set(year))
            gaps = [(a, b) for a, b in zip(ys, ys[1:]) if b - a != 1]
            if gaps:
                head = "; ".join(f"{a}→{b}" for a, b in gaps[:3])
                issues.append(issue("block", "E_YEAR_GAP",
                                    f"年份不连续（{head}）。DB-SRA 按逐年递推，断档会被当成相邻年，"
                                    "结论错但不报错。先决定补齐还是换方法"))

        # 渔获
        if any(c is None for c in catch):
            issues.append(issue("block", "E_CATCH_MISSING",
                                "catch 有缺失值。缺一年不等于 0 渔获，DB-SRA 不会替你区分"))
        bad = [i for i, c in enumerate(catch) if c is not None and (not isinstance(c, (int, float)) or c < 0)]
        if bad:
            issues.append(issue("block", "E_CATCH_INVALID",
                                f"catch 有 {len(bad)} 个非数值或负值（首个在第 {bad[0]} 条）"))
        if all((c == 0) for c in catch if c is not None):
            issues.append(issue("block", "E_CATCH_ALL_ZERO",
                                "全序列渔获为 0：没有移除量就没有可反解的 K，模型无定义"))

        # 年数
        if len(year) < MIN_YEARS:
            issues.append(issue("warn", "E_SERIES_SHORT",
                                f"序列 {len(year)} 年，短于 {MIN_YEARS} 年。DB-SRA 此时几乎完全由先验决定，"
                                "数据只贡献一个渔获总和"))

        # 成熟年龄（R05）
        if data.agemat is None:
            issues.append(issue("block", "E_AGEMAT_MISSING",
                                "agemat 未给出。它在实现里是产量函数的滞后项 P[t]∝B[t-agemat]，"
                                "传 NULL 不报错但会静默去掉滞后项（实测 OFL +8%）。"
                                "必须给成熟年龄，不能沿用示例的 11"))
        elif not isinstance(data.agemat, int) or data.agemat < 0:
            issues.append(issue("block", "E_AGEMAT_INVALID", f"agemat={data.agemat!r} 必须是非负整数"))
        elif data.agemat >= len(year):
            issues.append(issue("block", "E_AGEMAT_TOO_LARGE",
                                f"agemat={data.agemat} ≥ 序列长度 {len(year)}：滞后项会退到序列开始之前"))

        # 参考年份（R03）
        y_min, y_max = min(year), max(year)
        refyr = data.refyr if data.refyr is not None else y_max + 1
        if data.refyr is None:
            issues.append(issue("info", "I_REFYR_DEFAULTED",
                                f"未给 refyr，按「序列末端」处理为 {refyr}（= max(year)+1）。"
                                "这个下标映射到 B[末]，不是「末年这一年」"))
        elif not (y_min <= refyr <= y_max + 1):
            issues.append(issue("block", "E_REFYR_OUT_OF_RANGE",
                                f"refyr={refyr} 超出 [{y_min}, {y_max + 1}]。"
                                "dbsra 只会报 'invalid function value in optimize'，"
                                "错误信息完全指不到 refyr"))

        # K 的界（R04）
        kb = data.k_bounds or {}
        up = kb.get("up")
        if up is None:
            issues.append(issue("warn", "I_K_UPPER_DEFAULTED",
                                "未给 k.up，按 max(100, 100×最大年渔获) 处理。"
                                "倍数 100 取自 cowcod 实测（K_max/max(catch)=46.0）；"
                                "若 K 顶在该上界，diagnose 的 k_not_at_upper_bound 会报出来"))
        else:
            if not isinstance(up, (int, float)) or up <= 0:
                issues.append(issue("block", "E_K_UPPER_INVALID", f"k.up={up!r} 必须为正数"))
            elif up < data.catch_max():
                issues.append(issue("block", "E_K_UPPER_BELOW_MAX_CATCH",
                                    f"k.up={up} 小于最大年渔获 {data.catch_max()}："
                                    "连单年渔获都承载不了的 K 必然是错的"))
        lo = kb.get("low")
        if lo is not None and (not isinstance(lo, (int, float)) or lo <= 0):
            issues.append(issue("block", "E_K_LOWER_INVALID", f"k.low={lo!r} 必须为正数"))
        if isinstance(lo, (int, float)) and isinstance(up, (int, float)) and lo >= up:
            issues.append(issue("block", "E_K_BOUNDS_INVERTED", f"k.low={lo} 不小于 k.up={up}"))
        unknown_k = set(kb) - {"low", "up", "tol", "permax"}
        if unknown_k:
            issues.append(issue("block", "E_K_UNKNOWN_FIELD", f"k_bounds 含未知字段 {sorted(unknown_k)}"))

        # 耗竭先验（R02）：缺了不阻断，但结论必须标注——这是本模型最容易被误用的一处
        if data.depletion_prior is None:
            issues.append(issue("warn", "E_DEPLETION_PRIOR_ABSENT",
                                "未给耗竭先验，将使用包默认 unif(0,1)＝「耗竭率在 [0,1] 上均匀」＝没有先验。"
                                "实测 OFL 中位数因此比文档先验大 3.25 倍（137.4 vs 42.3），且不报错。"))
        else:
            issues.extend(_prior_issues("depletion_prior", data.depletion_prior, required=False))
            d = data.depletion_prior
            for k in ("low", "up"):
                v = d.get(k)
                if isinstance(v, (int, float)) and not (0 <= v <= 1):
                    issues.append(issue("block", "E_DEPLETION_RANGE",
                                        f"depletion_prior.{k}={v} 不在 [0,1]：耗竭率是比例"))

        issues.extend(_prior_issues("natural_mortality", data.natural_mortality, required=False))
        if data.natural_mortality is None:
            issues.append(issue("info", "I_M_DEFAULTED",
                                "未给 M，用 lnorm(mean=-2.90, sd=0.4)（中位 0.055/yr）的文档示例值"))
        issues.extend(_prior_issues("fmsym", data.fmsym, required=False))
        issues.extend(_prior_issues("bmsyk", data.bmsyk, required=False))

        # 模拟设置（R06）
        if not isinstance(data.nsims, int) or data.nsims < 100:
            issues.append(issue("warn", "E_NSIMS_SMALL",
                                f"nsims={data.nsims} 偏小：接受率实测约 25%，200 次模拟只有约 50 个可行解"))
        if not isinstance(data.seed, int):
            issues.append(issue("block", "E_SEED_MISSING",
                                "seed 必须是整数。dbsra 自己不设种子，不设就没有任何可复现性（R06）"))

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
                "E_ENV_NO_R：找不到 Rscript。DB-SRA 是 R 实现，没有解释器就无法运行；"
                "本适配器不会返回任何替代数值。",
                detail={"hint": "设置 FISHASSESS_RSCRIPT，或写入 config/r_env.json 的 rscript 字段",
                        **r_env.describe()},
            )
        if not Path(self.rscript).exists():
            raise EnvironmentNotReady(f"E_ENV_NO_R：指定的 Rscript 不存在: {self.rscript}",
                                      detail={"configured_rscript": self.rscript})

        probe = subprocess.run(
            [self.rscript, "-e",
             'cat(as.character(utils::packageVersion("fishmethods")), "\\n", '
             'dirname(system.file(package="fishmethods")), "\\n", sep="")'],
            capture_output=True, text=True, timeout=60, env=self._env,
        )
        if probe.returncode != 0:
            raise EnvironmentNotReady(
                "E_ENV_NO_PKG：R 已找到但 fishmethods 不可用。"
                "本项目用 tools/install_r_deps.R 装进私有库（CRAN 二进制，不需要 JAGS）。",
                detail={"rscript": self.rscript,
                        "r_libs_user": self._env.get("R_LIBS_USER"),
                        "stderr": probe.stderr.strip()[-800:]},
            )
        lines = [ln.strip() for ln in probe.stdout.strip().splitlines() if ln.strip()]
        pkg_version = lines[0] if lines else "unknown"
        pkg_dir = lines[1] if len(lines) > 1 else ""

        # R01：必须确认装的是 fishmethods，不是 DLMtool 的同名 DBSRA。
        # 包名本身就排除了那个风险，但「私有库里的同名包被系统库顶替」仍需拦住。
        if self.require_private_lib and not r_env.is_in_private_lib(pkg_dir, self.rlib):
            raise EnvironmentNotReady(
                f"E_ENV_LIB_ESCAPE：fishmethods {pkg_version} 解析到了私有库之外的路径，"
                "违反「不污染、可审计」约束。",
                detail={"resolved_pkg_dir": pkg_dir, "expected_private_lib": str(self.rlib),
                        "hint": "确认 .Rprofile 未被覆盖，或删除系统库中的 fishmethods 后重装"},
            )

        return {
            "rscript": self.rscript,
            "r_version": self._r_version(),
            "package": "fishmethods",
            "package_version": pkg_version,
            "package_path": pkg_dir,
            "private_lib": str(self.rlib),
            "private_lib_ok": True,
            "r_script": str(R_SCRIPT),
            # R01 的落地形式：显式记录「不是哪个实现」，而不只是「是哪个」
            "rejected_implementations": ["DLMtool::DBSRA（管理程序包装，数值不同）"],
        }

    def _r_version(self) -> str:
        proc = subprocess.run([self.rscript, "-e", "cat(R.version.string)"],
                              capture_output=True, text=True, timeout=60, env=self._env)
        return proc.stdout.strip()

    # ---------------- 执行 ----------------
    def _build_config(self, data: DbsraInput) -> dict[str, Any]:
        """把先验摊平成 dbsra_run.R 认的 config.json。只写给出了的项，空的不写。"""
        cfg: dict[str, Any] = {"agemat": data.agemat, "refyr": data.refyr}
        if data.depletion_prior:
            cfg["btk"] = {k: v for k, v in data.depletion_prior.items() if v is not None}
        if data.natural_mortality:
            cfg["M"] = {k: v for k, v in data.natural_mortality.items() if v is not None}
        if data.fmsym:
            cfg["fmsym"] = {k: v for k, v in data.fmsym.items() if v is not None}
        if data.bmsyk:
            cfg["bmsyk"] = {k: v for k, v in data.bmsyk.items() if v is not None}
        if data.k_bounds:
            cfg["k"] = {k: v for k, v in data.k_bounds.items() if v is not None}
        return {k: v for k, v in cfg.items() if v is not None}

    def _invoke(self, data: DbsraInput, config: dict[str, Any], run_dir: Path, timeout_s: float) -> tuple[int, list[str]]:
        if not self.rscript:
            raise EnvironmentNotReady("E_ENV_NO_R：找不到 Rscript，无法执行 DB-SRA。")

        # 再 resolve 一次：run_dir 由基类拼出，不保证是绝对路径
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
               "--out", str(run_dir),
               "--input", str(input_dir),
               "--config", str(cfg_path),
               "--seed", str(data.seed),
               "--nsims", str(data.nsims)]
        logger.info("执行: %s", " ".join(cmd))

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout_s, cwd=str(run_dir), env=self._env)
        except subprocess.TimeoutExpired as exc:
            raise RetryableError(
                f"E_TIMEOUT：拟合超过 {timeout_s:.0f}s 墙钟上限，子进程已终止",
                detail={"timeout_s": timeout_s, "nsims": data.nsims},
            ) from exc

        tail = (proc.stdout or "").splitlines() + (proc.stderr or "").splitlines()
        (run_dir / "stdout.log").write_text(proc.stdout or "", encoding="utf-8")
        (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

        if proc.returncode != 0:
            error_file = run_dir / "error.txt"
            message = (error_file.read_text(encoding="utf-8").strip()
                       if error_file.exists() else (tail[-1] if tail else "R 端未留下错误信息"))
            # dbsra 的报错信息常指向 optimize 而真实原因是 refyr / k 的界；
            # 把已校验过的输入摘要附上，让人不必重跑一遍才知道传了什么。
            raise ModelRunError(
                f"E_FIT_ERROR：{message}",
                detail={"exit_code": proc.returncode,
                        "tail": tail[-12:],
                        "note": "若信息指向 optimize 失败，先查 refyr 与 k 的界（R03/R04）"},
            )

        return proc.returncode, tail

    # ---------------- 结果 ----------------
    @staticmethod
    def _q(node: dict[str, Any], unit: str, name: str) -> dict[str, Any]:
        """把 dbsra 的六个数（mean/median/p025/p975/min/max）转成一个量的描述。

        不把 median 叫「估计值」：DB-SRA 没有点估计，它给的是一组可行解的分布。
        字段名用 median 是为了让下游无法把它当 MLE 用。
        """
        return {
            "name": name,
            "value": node.get("median"),
            "unit": unit,
            "interval": {"p025": node.get("p025"), "p975": node.get("p975")},
            "interval_semantics": "prior_quantile",
            "mean": node.get("mean"),
            "min": node.get("min"),
            "max": node.get("max"),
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

        input_used: dict[str, Any] = {}
        iu_file = artifact.path("input_used.json")
        if iu_file.exists():
            input_used = json.loads(iu_file.read_text(encoding="utf-8"))

        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    # Brefyr/K 是「实现出来的耗竭率」，与先验里的 BtK 不是同一个量（R08）
                    "depletion": {
                        "name": "B/B0 at refyr",
                        "value": (key["Brefyr"]["median"] / key["K"]["median"]
                                  if key.get("K", {}).get("median") else None),
                        "unit": "ratio",
                        "interval_semantics": "prior_quantile",
                        "input_prior": input_used.get("priors", {}).get("btk"),
                        "note": "接受样本里 Brefyr/K 的中位数；它系统性地高于先验里抽到的 BtK（R08）",
                    },
                },
                "reference_points": {
                    "MSY": self._q(key["MSY"], "biomass/time", "MSY"),
                    "Bmsy": self._q(key["Bmsy"], "biomass", "Bmsy"),
                    "Fmsy": self._q(key["Fmsy"], "1/time", "Fmsy"),
                    "K": self._q(key["K"], "biomass", "Carrying capacity K"),
                },
                "management": {
                    "OFL": self._q(key["OFL"], "biomass/time", "OFL at refyr"),
                },
            },
            # 接受率与样本数是结论的一部分，不是诊断附件（R08）
            "acceptance": {
                "n_sims": meta.get("n_sims"),
                "n_accepted": meta.get("n_accepted"),
                "accept_rate": meta.get("accept_rate"),
                "note": "接受准则（min(B)>0、max(B)≤K、K 可反解）不是中性筛子；"
                        "报告 OFL 时必须同时给出这两个数",
            },
            "provenance": {
                "trace_id": artifact.trace_id,
                "model_id": self.model_id,
                "adapter_version": self.adapter_version,
                "implementation": "fishmethods::dbsra",
                "package_version": (input_used.get("environment") or {}).get("package_version"),
                "r_version": (input_used.get("environment") or {}).get("r_version"),
                "seed": input_used.get("seed"),
                "refyr": input_used.get("refyr"),
                "agemat": input_used.get("agemat"),
                "data_source": (input_used.get("data") or {}).get("source"),
                "priors": input_used.get("priors"),
            },
            "r_warnings": (json.loads(artifact.path("diagnostics.json").read_text(encoding="utf-8"))
                           .get("warnings") if artifact.path("diagnostics.json").exists() else []),
        }
        return self._ledger.attach(res)

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        diag_file = artifact.path("diagnostics.json")
        if not diag_file.exists():
            raise ModelRunError(f"E_DIAG_MISSING：{artifact.run_dir} 下没有 diagnostics.json",
                                detail=artifact.to_dict())
        diag = json.loads(diag_file.read_text(encoding="utf-8"))
        key_file = artifact.path("key_quantities.json")
        key = json.loads(key_file.read_text(encoding="utf-8")) if key_file.exists() else {}
        meta = key.get("_meta") or {}

        accept_rate = meta.get("accept_rate")
        n_accepted = meta.get("n_accepted")
        items: dict[str, dict[str, Any]] = {}

        # 1. 接受样本量：太少时「分布」只是少数可行解的画像
        if n_accepted is None:
            items["acceptance"] = {"pass": None, "note": "产物里没有接受样本数"}
        else:
            items["acceptance"] = {
                "pass": n_accepted >= 100,
                "value": n_accepted,
                "criterion": "n_accepted >= 100",
                "note": "低于 100 时分布形状由极少数可行解决定，不宜作为结论",
            }

        # 2. 副作用文件行数：R09，行数不符说明循环提前中断且不会报错
        rows, expected = diag.get("biotraj_rows"), diag.get("biotraj_rows_expected")
        items["side_effect_rows"] = {
            "pass": (rows == expected) if (rows is not None and expected is not None) else None,
            "value": rows,
            "criterion": "Biotraj 行数 == nsims",
            "note": "行数不符表示模拟循环提前中断；dbsra 不会为此报错",
        }

        # 3. K 的边界行为：判「贴界样本比例」而不是「最大值是否等于上界」。
        # 第一版判的是 max(K) >= 0.999*k.up，结果 k.up=15000 与 32554 两种设置都判失败——
        # 因为 K 是反解出来的，可行域的上界就是 k.up，极少样本会落在边界上，
        # max(K) 必然等于 k.up。按最大值判等于把这个诊断变成「永远失败」。
        # 实测两种设置的贴界比例都是 0.196%/0.201%（各约 1 个样本），属正常。
        k_up = None
        if artifact.path("input_used.json").exists():
            iu = json.loads(artifact.path("input_used.json").read_text(encoding="utf-8"))
            k_up = ((iu.get("priors") or {}).get("k") or {}).get("up")
        acc_file = artifact.path("values_accepted.csv")
        if k_up and acc_file.exists():
            with acc_file.open(encoding="utf-8", newline="") as fh:
                ks = [float(r["K"]) for r in csv.DictReader(fh)]
            if ks:
                share = sum(1 for v in ks if v >= 0.999 * k_up) / len(ks)
                items["k_boundary_share"] = {
                    "pass": share <= 0.01,
                    "value": {"share_at_bound": share, "n_accepted": len(ks), "k_up": k_up},
                    "criterion": "贴界样本比例 <= 1%",
                    "note": "少数样本反解落在上界是 optimize 的边界解，属正常；"
                            "超过 1% 说明 k.up 给低了，K 的分布被截断",
                }

        failed = [k for k, v in items.items() if v.get("pass") is False]
        unknown = [k for k, v in items.items() if v.get("pass") is None]

        if failed:
            note = (f"未通过 {len(failed)} 项：{', '.join(failed)}。usable=False。"
                    "DB-SRA 没有收敛这个概念——能跑完不等于结论可用。")
        elif unknown:
            note = f"有 {len(unknown)} 项缺少判定证据：{', '.join(unknown)}。证据不全不算通过。"
        else:
            note = ("通过全部机检项。但 DB-SRA 的「通过」只意味着产物自洽，"
                    "不意味着结论接近真值：结论由先验决定，本清单无法检验先验是否正确。")

        return {
            "schema_version": "1.0",
            "model_id": self.model_id,
            "items": items,
            "failed_items": failed,
            "unknown_items": unknown,
            "accept_rate": accept_rate,
            "elapsed_s": diag.get("elapsed_seconds"),
            "usable": not failed and not unknown,
            "note": note,
        }
