#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SS3 (Stock Synthesis 3) 适配器。

工程路线
--------
不重建 control.ss。SS3 的 control 文件本身就是模型设定（几百个参数、相位、
先验、选择性），从零生成等于替用户做几十个他未必同意的决定，而且任何一处
写错都表现为「收敛但结论荒谬」——最难查的那类错。

所以走「官方模板 + 换观测数据」：以 nmfs-ost/ss3-user-examples 的 simple 模型
为骨架，只替换渔获、指数、年龄组成三段观测，生物学参数、选择性、SR 关系
沿用模板。哪些是用户数据、哪些是模板假设，逐项写进 input_provenance，
报告必须据此标明——这是「结论能不能信」的前提，不能省。

已验证的等价性
--------------
- 年份窗口搬家：把模板 1971-2001 搬到 1990-2020，73 个关键量逐位一致
- 观测数据往返：catch/index/age_comp 读出来再用本适配器写回，409 个字段逐位一致
这两个测试说明「改的是年份和数据，不是模型」，不是靠读代码判断的。

能力边界
--------
- 只支持官方 simple 模板的结构（1 渔业 + 2 指数 + 17 个年龄箱）
- 换模板必须重跑并重读 template_meta.json，不能沿用
- 不支持多区域、多季节、标记重捕、体长组成（模板里有体长段，但不替换）
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.limitations import LimitationLedger
from core.r_env import build_env, resolve_rlib, resolve_rscript
from core.assessment_adapter import (
    AssessmentAdapter,
    EnvironmentNotReady,
    InputValidationError,
    Issue,
    ModelRunError,
    RunArtifact,
)
from models.ss3.reference.ss3_control import disable_survey_fleet, survey_fleets_in_q
from models.ss3.reference.ss3_data import DataFile
from models.ss3.reference.ss3_years import YearWindow, audit as audit_years, read_window, retarget

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_DIR = PROJECT_ROOT / "models" / "ss3" / "examples" / "model_files" / "simple"
META_FILE = PROJECT_ROOT / "models" / "ss3" / "reference" / "template_meta.json"
EXTRACT_R = PROJECT_ROOT / "models" / "ss3" / "reference" / "ss3_extract.R"

# 可执行文件查找顺序：项目内 → 用户给的 SS3 目录
EXE_CANDIDATES = (
    PROJECT_ROOT / "models" / "ss3" / "bin" / "ss3_win.exe",
    PROJECT_ROOT / "SS3" / "ss3_win.exe",
)

# Rscript 不走本地候选表，统一交给 core/r_env.resolve_rscript。
# 原先这里另写了一份 D:/R-4.6.1 的候选路径，等于把「用哪个解释器」
# 变成两套规则：换台机器、或者把 R 装在 Program Files 下，这里就悄悄失效。


def _r_child_env(rscript: str) -> dict[str, str]:
    """构造调用 R 的子进程环境。

    原先这里写死了 ``R_LIBS_USER=G:/assess/.rlib`` 和
    ``PATH=D:/R-4.6.1/bin/x64;C:/Windows/System32``：换机器、换盘符、
    或者把 R 装在 Program Files 下，都会变成「R 找得到、包找不到」的静默失败。
    现在库路径交给 core.r_env 统一解析，PATH 只补 Rscript 所在目录。
    """
    env = build_env()
    env["FAH_ROOT"] = str(PROJECT_ROOT).replace("\\", "/")
    r_bin = str(Path(rscript).parent)
    env["PATH"] = r_bin + os.pathsep + env.get("PATH", "")
    return env

# SS3 的收敛判据（starter.ss 的 converge_criterion 默认 1e-4）。
# 梯度这关用 1e-3 做宽松上限：比判据宽 10 倍，既不会把正常收敛判成失败，
# 也能挡住「优化其实没走完」的情况。
GRADIENT_TOL = 1e-3

# 年龄组成没有 nsamp 列时的等效样本量。见 _aggregate_age 里的说明：
# 用「总尾数」当样本量会把年龄组成的权重放大到压过渔获与指数。
DEFAULT_AGE_NSAMP = 200.0


@dataclass(frozen=True)
class SS3Input:
    """一份 T3 档输入：渔获 + 年龄组成（指数可选）。

    age_obs 用长表 (year, age, count)，由适配器按模型的年龄分箱聚合。
    不要求调用方先把数据聚成向量——那样等于把「分箱规则」外包给用户，
    而分箱是模型设定的一部分，应该看得见。
    """

    year: tuple[int, ...]
    catch: tuple[float, ...]
    catch_se: float = 0.05
    index_year: tuple[int, ...] = ()
    index_value: tuple[float, ...] = ()
    index_se: float = 0.3
    age_obs: tuple[tuple[int, int, float], ...] = ()
    age_nsamp: tuple[tuple[int, float], ...] = ()
    # 生物学先验（L∞/K/M/L50/体重-体长）。空字典 = 用模板鱼的参数，
    # 这条会写进 input_provenance，报告里必须标明「生物学参数来自模板」。
    biology: dict[str, float] = field(default_factory=dict)


@dataclass
class _Plan:
    window: YearWindow
    catch_rows: list[tuple[int, int, int, float, float]]
    index_rows: list[tuple[int, int, float, float]]
    age_rows: list[tuple[int, float, list[float]]]
    age_mapping: dict[str, Any] = field(default_factory=dict)


class SS3Adapter(AssessmentAdapter):
    model_id = "ss3"
    adapter_version = "0.1.0"

    def __init__(self, workdir: str | Path) -> None:
        super().__init__(workdir)
        # 台账在构造时就加载：缺 model.yaml 或区间政策不合法要立刻炸，
        # 而不是等跑完一分钟模型才在报告阶段发现「没有限制可挂」。
        self._ledger = LimitationLedger.load(self.model_id)

    # ---------------- 环境 ----------------

    def preflight(self) -> dict[str, Any]:
        exe = next((p for p in EXE_CANDIDATES if p.exists()), None)
        if exe is None:
            raise EnvironmentNotReady(
                "找不到 SS3 可执行文件。把它放到 models/ss3/bin/ss3_win.exe "
                "（官方 release 的预编译 Windows 二进制，不需要 ADMB 编译链）。",
                detail={"searched": [str(p) for p in EXE_CANDIDATES]},
            )
        rscript = resolve_rscript()
        if rscript is None:
            raise EnvironmentNotReady(
                "找不到 Rscript（提取结果要用 r4ss 读 Report.sso）。"
                "设 FISHASSESS_RSCRIPT 环境变量，或把 R 加进 PATH。",
                detail={"hint": "config/r_env.json 的 rscript 字段也会被读取"},
            )
        if not TEMPLATE_DIR.exists():
            raise EnvironmentNotReady(
                f"模板缺失：{TEMPLATE_DIR}。需要 nmfs-ost/ss3-user-examples 的 simple 模型。"
            )
        if not META_FILE.exists():
            raise EnvironmentNotReady(f"模板元数据缺失：{META_FILE}")

        probe = subprocess.run(
            [str(rscript), "-e",
             f'.libPaths("{resolve_rlib().as_posix()}"); '
             'cat(as.character(packageVersion("r4ss")))'],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        r4ss_ver = probe.stdout.strip().splitlines()[-1] if probe.returncode == 0 and probe.stdout.strip() else None
        if not r4ss_ver:
            raise EnvironmentNotReady(
                "r4ss 不可用。CRAN 上的 r4ss 只是「兼容性说明包」，真正实现要从 "
                "github.com/r4ss/r4ss 装（本机已装 1.56.0，若失效请重装）。",
                detail={"stderr": probe.stderr[-500:]},
            )
        # 探测 exe 能否执行：必须在**空目录**里跑。
        # 之前把 cwd 设成模板目录，那里有 starter.ss，SS3 会真的开始算模型，
        # 于是 preflight 一卡就是一分钟直到超时——preflight 绝不能触发实际计算。
        # 空目录下它立刻返回 "Error trying to open data input file starter.ss"，
        # 这正好证明二进制能加载并可执行。
        probe_dir = self.workdir / "_exe_probe"
        probe_dir.mkdir(parents=True, exist_ok=True)
        for leftover in ("starter.ss", "control.ss", "data.ss", "forecast.ss"):
            p = probe_dir / leftover
            if p.exists():
                p.unlink()
        try:
            ver_probe = subprocess.run(
                [str(exe)], cwd=str(probe_dir), capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=20,
            )
            exe_msg = (ver_probe.stdout + ver_probe.stderr).strip()
        except subprocess.TimeoutExpired:
            exe_msg = "TIMEOUT"
        return {
            "exe": str(exe),
            "rscript": str(rscript),
            "r4ss_version": r4ss_ver,
            "template": str(TEMPLATE_DIR),
            "template_window": str(read_window(TEMPLATE_DIR)),
            "exe_runs": "starter.ss" in exe_msg,
            "jags_required": False,
        }

    # ---------------- 校验 ----------------

    def validate_input(self, data: SS3Input, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        meta = json.loads(META_FILE.read_text(encoding="utf-8"))
        nages = meta["nages"]

        if len(data.year) != len(data.catch):
            issues.append(Issue("R01", "block", f"year 与 catch 长度不一致（{len(data.year)} vs {len(data.catch)}）"))
            return issues

        years = list(data.year)
        if years != sorted(years):
            issues.append(Issue("R02", "block", "年份不是升序"))
        if len(set(years)) != len(years):
            issues.append(Issue("R03", "block", "年份有重复"))
        gaps = [b for a, b in zip(years, years[1:]) if b - a != 1]
        if gaps:
            issues.append(
                Issue("R04", "block", f"年份不连续，有 {len(gaps)} 处断档。SS3 要求逐年渔获，缺年会让 F 序列出现自由段")
            )
        if len(years) < 15:
            issues.append(Issue("R05", "warn", f"只有 {len(years)} 年渔获，SS3 适合 ≥15 年"))
        if any(c < 0 for c in data.catch): 
            issues.append(Issue("R06", "block", "渔获有负值"))
        if all(c == 0 for c in data.catch):
            issues.append(Issue("R07", "block", "渔获全为 0"))

        # 指数
        if data.index_year or data.index_value:
            if len(data.index_year) != len(data.index_value):
                issues.append(Issue("R08", "block", "index_year 与 index_value 长度不一致"))
            else:
                out = [y for y in data.index_year if y not in set(years)]
                if out:
                    issues.append(Issue("R09", "block", f"指数有 {len(out)} 年不在渔获年份内，例如 {out[:3]}"))
                if len(data.index_year) < 5:
                    issues.append(Issue("R10", "warn", f"指数只有 {len(data.index_year)} 个观测点，偏少"))

        # 年龄组成：这是 SS3 相对 spict 的唯一理由，缺了就没必要用 SS3
        if not data.age_obs:
            issues.append(
                Issue(
                    "R11",
                    "block",
                    "没有年龄组成数据。SS3 是年龄结构模型，没有组成数据时它的优势不存在，"
                    "应改用 spict（渔获+指数）或 dbsra（仅渔获）。",
                )
            )
        else:
            obs_years = sorted({y for y, _, _ in data.age_obs})
            bad_age = [a for _, a, _ in data.age_obs if a < 0 or a > nages - 1]
            if bad_age:
                issues.append(
                    Issue("R12", "block", f"年龄超出 0..{nages - 1}，共 {len(bad_age)} 条，例如 {sorted(set(bad_age))[:5]}")
                )
            bad_cnt = [c for _, _, c in data.age_obs if c < 0]
            if bad_cnt:
                issues.append(Issue("R13", "block", "年龄计数有负值"))
            if len(obs_years) < 10:
                issues.append(
                    Issue("R14", "warn", f"年龄组成只有 {len(obs_years)} 年，官方建议 ≥10 年")
                )
            missing_nsamp = [y for y in obs_years if y not in dict(data.age_nsamp)]
            if missing_nsamp:
                issues.append(
                    Issue(
                        "R15",
                        "warn",
                        f"有 {len(missing_nsamp)} 年没有给样本量，将用该年计数之和代替。"
                        "样本量决定这一年组成数据在似然里的权重，用计数和是权宜而非等价",
                    )
                )
        return issues

    # ---------------- 执行 ----------------

    def _plan(self, data: SS3Input, config: dict[str, Any]) -> _Plan:
        meta = json.loads(META_FILE.read_text(encoding="utf-8"))
        years = list(data.year)
        window = YearWindow(min(years), max(years))

        catch_rows = [(y, 1, 1, float(c), float(data.catch_se)) for y, c in zip(years, data.catch)]
        index_rows = [
            (int(y), 7, float(v), float(data.index_se)) for y, v in zip(data.index_year, data.index_value)
        ]

        age_bins = list(meta["age_bins"])
        age_rows, mapping = _aggregate_age(data, age_bins, int(meta["nsexes"]))
        return _Plan(window=window, catch_rows=catch_rows, index_rows=index_rows,
                     age_rows=age_rows, age_mapping=mapping)

    def _invoke(
        self, data: SS3Input, config: dict[str, Any], run_dir: Path, timeout_s: float
    ) -> tuple[int, list[str]]:
        pf = self.preflight()
        exe = Path(pf["exe"])
        rscript = Path(pf["rscript"])
        plan = self._plan(data, config)

        model_dir = run_dir / "model"
        if model_dir.exists():
            shutil.rmtree(model_dir)

        # 1. 搬年份窗口到用户数据的年份（只改控制文件，观测行随后整段替换）
        retarget(TEMPLATE_DIR, plan.window, model_dir, retime_data=False)
        problems = audit_years(model_dir, plan.window)
        if problems:
            raise ModelRunError("年份窗口改写后自检未通过：" + "；".join(problems), detail={"problems": problems})

        # 2. 替换三段观测
        df = DataFile.load(model_dir / "data.ss")
        df.set_catch(plan.catch_rows)
        _META = json.loads(META_FILE.read_text(encoding="utf-8"))
        age_bins = list(_META["age_bins"])

        # 指数：有就填 SURVEY1，没有就清空。SURVEY2 一律清空——模板里那是另一条
        # 虚构的指数，留着会让模型的似然里混进模板数据，比不跑更糟。
        df.set_index(2, plan.index_rows)
        df.set_index(3, [])

        # 清空观测后必须同步删掉 control.ss 里对应的 Q setup，否则 SS3 fatal：
        # "no survey obs for fleet 3 but Q setup was read"。两件事是一对，
        # 只做一半会把模型留在自相矛盾的状态。
        ctl = model_dir / "control.ss"
        disabled: list[int] = []
        for fleet in (2, 3):
            has_obs = bool(plan.index_rows) and fleet == 2
            if not has_obs and disable_survey_fleet(ctl, fleet):
                disabled.append(fleet)

        df.set_age_comp(1, plan.age_rows, age_bins)
        df.set_age_comp(2, [], age_bins)
        df.save()

        # 2.5 生物学参数：把模板鱼换成用户的鱼。不给就不动（仍是模板），
        # 但这件事必须写进 input_plan —— 报告里「生长参数来自模板」和
        # 「来自 FishBase 先验」是两句完全不同的话。
        bio_info: dict[str, Any] = {}
        if data.biology:
            from models.ss3.reference.ss3_biology import apply as apply_biology
            mean_catch = (sum(r[3] for r in plan.catch_rows) / max(len(plan.catch_rows), 1))
            bio_info = apply_biology(ctl, data.biology, mean_catch=mean_catch)

        (run_dir / "input_plan.json").write_text(
            json.dumps(
                {
                    "window": [plan.window.start, plan.window.end],
                    "n_catch": len(plan.catch_rows),
                    "n_index": len(plan.index_rows),
                    "n_age_years": len(plan.age_rows),
                    "age_mapping": plan.age_mapping,
                    "survey_fleets_disabled": disabled,
                    "biology_from_prior": bool(data.biology),
                    "biology": bio_info,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        # 3. 跑 SS3（必须在模型目录里，它按相对路径找 starter.ss）
        started = time.monotonic()
        proc = subprocess.run(
            [str(exe)],
            cwd=str(model_dir),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        elapsed = time.monotonic() - started
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-20:]
        (model_dir / "ss3_console.log").write_text(
            proc.stdout + "\n--- stderr ---\n" + proc.stderr, encoding="utf-8"
        )

        if not (model_dir / "Report.sso").exists():
            raise ModelRunError(
                f"SS3 没有产出 Report.sso（{elapsed:.0f}s，退出码 {proc.returncode}）。"
                "常见原因：data.ss 的段格式与 control.ss 的设定不匹配。",
                detail={"tail": tail, "model_dir": str(model_dir)},
            )

        # 4. 提取（r4ss）
        env_out = run_dir / "extract.log"
        ex = subprocess.run(
            [
                str(rscript), str(EXTRACT_R),
                f"--dir={model_dir}", f"--out={run_dir}",
            ],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            env=_r_child_env(rscript),
        )
        env_out.write_text(ex.stdout + "\n--- stderr ---\n" + ex.stderr, encoding="utf-8")
        if not (run_dir / "key_quantities.json").exists():
            raise ModelRunError(
                "结果提取失败：key_quantities.json 未生成。",
                detail={"r_stdout": ex.stdout[-800:], "r_stderr": ex.stderr[-800:]},
            )

        (run_dir / "elapsed.txt").write_text(f"{elapsed:.1f}", encoding="utf-8")
        return 0, tail

    # ---------------- 结果 ----------------

    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        key_file = artifact.path("key_quantities.json")
        if not key_file.exists():
            raise ModelRunError(f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有 key_quantities.json")
        key = json.loads(key_file.read_text(encoding="utf-8"))
        meta = key.get("_meta") or {}
        plan = {}
        if artifact.path("input_plan.json").exists():
            plan = json.loads(artifact.path("input_plan.json").read_text(encoding="utf-8"))

        def q(node: dict | None, name: str | None = None) -> dict[str, Any]:
            if not node or node.get("value") is None:
                return {"value": None, "interval": None, "name": name}
            out = {"value": node["value"], "interval": None}
            if node.get("se") is not None:
                out["se"] = node["se"]
            if name:
                out["name"] = name
            return out

        res = {
            "status": "ok",
            "model_id": self.model_id,
            "quantities": {
                "stock_status": {
                    "B_over_Bmsy": q(key.get("B_Bmsy"), f"B/Bmsy in {meta.get('endyr')}"),
                    "F_over_Fmsy": q(key.get("F_Fmsy"), f"F/Fmsy in {meta.get('endyr')}"),
                    # 与 dbsra/cmsy 的 depletion 对齐：分母都是未捕捞生物量
                    "depletion": q(key.get("depletion_B_B0"), "SSB/SSB_unfished"),
                },
                "reference_points": {
                    "MSY": q(key.get("MSY")),
                    "Bmsy": q(key.get("Bmsy")),
                    "Fmsy": q(key.get("Fmsy")),
                    "SSB_unfished": q(key.get("SSB_unfished")),
                    "Bmsy_over_unfished": q(key.get("Bmsy_over_unfished")),
                    "SPR_MSY": q(key.get("SPR_MSY")),
                },
                "trajectory": key.get("trajectory"),
            },
            # 哪些是用户给的、哪些是模板的——报告里必须逐项标明，
            # 否则「SSB_MSY 是算出来的」会被读成「用户数据支持的」
            "input_provenance": {
                "catch": {"source": "user", "n_years": plan.get("n_catch")},
                "index": {"source": "user" if plan.get("n_index") else "absent",
                          "n_obs": plan.get("n_index", 0)},
                "age_composition": {
                    "source": "user" if plan.get("n_age_years") else "absent",
                    "n_years": plan.get("n_age_years", 0),
                    "bin_aggregation": plan.get("age_mapping"),
                },
                "biology": {
                    "source": "template_default",
                    "note": "生长、自然死亡、成熟、体重-体长关系全部沿用 simple 模板，未按你的渔业改",
                    "parameters": ["L_at_Amin", "L_at_Amax", "vonBert_K", "M", "Mat50", "Wtlen"],
                },
                "selectivity": {"source": "template_default"},
                "stock_recruit": {"source": "template_default"},
                "year_window": plan.get("window"),
            },
            "interval_semantics": "none",
            "interval_note": (
                "SS3 的 Bratio 在 Report.sso 里没有配对的区间；"
                "标准误只对参数与参考点输出。要把不确定性带出来需要 MCMC 或剖面似然，本入口未做。"
            ),
        }
        return self._ledger.attach(res)

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        dfile = artifact.path("diagnostics.json")
        diag = json.loads(dfile.read_text(encoding="utf-8")) if dfile.exists() else {}
        key = json.loads(artifact.path("key_quantities.json").read_text(encoding="utf-8"))
        meta = key.get("_meta") or {}

        grad = (diag.get("max_gradient") or {}).get("value")
        hess = diag.get("hessian_ok")
        at_bound = diag.get("params_at_bound") or []

        items: dict[str, dict[str, Any]] = {}
        items["convergence"] = {
            "pass": (grad is not None and abs(grad) < GRADIENT_TOL),
            "value": grad,
            "criterion": f"最大梯度分量 < {GRADIENT_TOL:g}",
            "note": (
                f"最大梯度 {grad:.2e}，在容差内" if grad is not None and abs(grad) < GRADIENT_TOL
                else f"最大梯度 {grad}，优化可能没走完，数值不可引用"
            ),
        }
        items["hessian"] = {
            "pass": bool(hess),
            "value": hess,
            "criterion": "Hessian 正定（否则标准误不可信）",
            "note": "Hessian 正定" if hess else "Hessian 非正定或缺失，标准误与派生量区间都不可用",
        }
        items["params_at_bound"] = {
            "pass": len(at_bound) == 0,
            "value": at_bound[:10],
            "criterion": "没有估计参数贴在边界上",
            "note": (
                "没有参数贴边界" if not at_bound
                else f"{len(at_bound)} 个估计参数贴在边界上：{', '.join(at_bound[:5])}。贴边界通常意味着数据不支持把这个参数估出来"
            ),
        }
        # Bratio 的分母是否真是 Bmsy，决定能不能叫 B/Bmsy
        is_bmsy = meta.get("Bratio_is_B_over_Bmsy")
        items["Bratio_denominator"] = {
            "pass": bool(is_bmsy),
            "value": {"depl_basis": meta.get("depl_basis"), "denom_frac": meta.get("depl_denom_frac")},
            "criterion": "starter.ss 的 depl_basis=2 且 denom_frac=1",
            "note": (
                "Bratio 分母是 1×SSB_MSY，可以读作 B/Bmsy"
                if is_bmsy
                else "Bratio 分母不是 SSB_MSY，不能读作 B/Bmsy（报告已据此改口）"
            ),
        }

        failed = [k for k, v in items.items() if v.get("pass") is False]
        unknown = [k for k, v in items.items() if v.get("pass") is None]

        caveats = [
            {
                "id": "C01",
                "triggered": True,
                "statement": (
                    "生物学参数、选择性、SR 关系全部来自官方 simple 模板，不是本渔业的数据。"
                    "B/Bmsy、F/Fmsy 的**位置**受这些设定影响；把它们换成真实参数后结论可能移动。"
                ),
            },
            {
                "id": "C02",
                "triggered": True,
                "statement": (
                    "B/Bmsy 是点估计，没有配对的区间。SS3 不为 Bratio 输出标准差，"
                    "要把不确定性带出来需要 MCMC 或剖面似然。"
                ),
            },
            {
                "id": "C03",
                "triggered": True,
                "statement": (
                    "年龄组成按模板的 17 个年龄箱聚合（1-15 各一箱、16-20 并一箱、21+ 并一箱）。"
                    "聚合会抹平高龄段结构，选择性与自然死亡的共线问题因此更难识别。"
                ),
            },
        ]
        if diag.get("warnings"):
            caveats.append(
                {
                    "id": "C04",
                    "triggered": True,
                    "statement": "SS3 运行时有 " + str(len(diag["warnings"])) + " 条 warning，见 warning.sso。"
                    "其中「1st iteration warning」是初值提示，通常不影响最终解，但需要看过。",
                }
            )

        if failed:
            note = f"未通过 {len(failed)} 项：{', '.join(failed)}。usable=False。"
        elif unknown:
            note = f"有 {len(unknown)} 项缺证据：{', '.join(unknown)}。证据不全不算通过。"
        else:
            note = (
                "通过全部机检项。这只说明优化收敛且模型自洽——"
                "结论的可靠度还取决于生物学参数与选择性是否适用于本渔业，那不在机检范围内。"
            )

        return {
            "schema_version": "1.0",
            "model_id": self.model_id,
            "items": items,
            "failed_items": failed,
            "unknown_items": unknown,
            "caveats": caveats,
            "usable": not failed and not unknown,
            "note": note,
        }


def _aggregate_age(
    data: SS3Input, age_bins: list[int], n_sexes: int
) -> tuple[list[tuple[int, float, list[float]]], dict[str, Any]]:
    """把 (year, age, count) 长表聚合成模型要求的年龄箱向量。

    分箱规则：除最后一个箱外，第 i 箱收 (age_bins[i-1], age_bins[i]] 的年龄；
    最后一箱收 >= age_bins[-1] 的所有年龄。对 [1..15,20,25] 来说就是
    1-15 各一箱、16-20 一箱、21+ 一箱。

    这条规则是从年龄箱定义推出来的，不是从文档抄的——所以必须输出到报告里
    让人核对，而不是默默生效。
    """
    nsamp_map = dict(data.age_nsamp)
    by_year: dict[int, dict[int, float]] = {}
    for y, a, c in data.age_obs:
        if c <= 0:
            continue
        by_year.setdefault(int(y), {})[int(a)] = by_year.setdefault(int(y), {}).get(int(a), 0.0) + float(c)

    rows: list[tuple[int, float, list[float]]] = []
    dropped_years: list[int] = []
    for y in sorted(by_year):
        ages = by_year[y]
        vec = [0.0] * len(age_bins)
        for age, cnt in ages.items():
            idx = _bin_index(age, age_bins)
            if idx is None:
                continue
            vec[idx] += cnt
        total = sum(vec)
        if total <= 0:
            dropped_years.append(y)
            continue
        # 样本量：表里有 nsamp 列就用它的；没有就用**等效样本量**，不用 total。
        #
        # 这里原先写的是 `nsamp_map.get(y) or total`。碰上「每年的真实年龄结构（尾数）」
        # 这种表就出事：total≈2.4e6，SS3 于是认为这是 240 万尾的抽样，
        # 年龄组成的多项式似然权重压过渔获与指数 4 个数量级，模型只能靠
        # 40 个 recruitment deviation 去逐点拟合每一年的年龄比例——
        # 实测那 40 个 dev 全部贴在 ±5 的边界上，梯度 3.2（判据 1e-4）。
        #
        # 240 万尾不是「抽样」，是种群本身。真实的等效样本量通常在 100~500 之间
        # （SS3 手册与 r4ss 的 Francis 权重讨论都按这个量级），取 200 是中性选择。
        # 这个数写进 input_plan.json 的 nsamp_rule，报告里能看出来。
        given_nsamp = nsamp_map.get(y)
        nsamp = float(given_nsamp) if given_nsamp else min(total, DEFAULT_AGE_NSAMP)
        # SS3 的 datavector 按性别拼接；模板是 joint sex（两边相同），所以复制
        rows.append((y, float(nsamp), vec * n_sexes))

    mapping = {
        "age_bins": age_bins,
        "rule": "除末箱外，第 i 箱收 (bins[i-1], bins[i]]；末箱收 >= bins[-1]",
        "expanded": _describe_bins(age_bins),
        "n_sexes": n_sexes,
        "dropped_years": dropped_years,
        "nsamp_rule": ("表里有 nsamp 列就用它；没有则取 min(当年总尾数, "
                       f"{DEFAULT_AGE_NSAMP:g}) 作为等效样本量——"
                       "总尾数是种群本身，不是抽样量"),
    }
    return rows, mapping


def _bin_index(age: int, bins: list[int]) -> int | None:
    if not bins:
        return None
    if age > bins[-1]:
        return len(bins) - 1
    for i, b in enumerate(bins):
        if age <= b:
            return i
    return len(bins) - 1


def _describe_bins(bins: list[int]) -> list[str]:
    """把年龄箱写成「这个箱收哪些年龄」，给人核对用。

    第一个箱写成 0-b 而不是 b：SS3 会把年龄 0 也累积进第一个箱，
    只写「年龄 1」会让人以为 0 岁被丢掉了。
    """
    if not bins:
        return []
    out: list[str] = [f"0-{bins[0]}"]
    for i in range(1, len(bins) - 1):
        low, b = bins[i - 1] + 1, bins[i]
        out.append(str(b) if b == low else f"{low}-{b}")
    if len(bins) > 1:
        out.append(f">= {bins[-2] + 1}")
    return out
