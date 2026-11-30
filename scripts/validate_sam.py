#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM（stockassessment）L1 软件复现验证：官方示例跑两次、逐位比对、与上游参考对齐。

三件事必须分开：
  1. 软件能跑 —— 环境就绪、官方示例不出错；
  2. 数值可复现 —— 两次独立运行逐位一致；
  3. 模型实现与上游一致 —— 与上游仓库的参考拟合对象
     `tests/nscod/fit.expected.Rdata` 逐项比对。
第 3 件是 SAM 比 LBSPR 占便宜的地方：上游自带回归基准，所以「我们算对了」
不靠自证。统计可信（模拟-重估）**本脚本不做**，因此 validation_status 只到 L1。

用法：
  python scripts/validate_sam.py [--tolerance 0]

退出码：0 全部通过；2 环境未就绪；3 运行失败；4 可重复性不达标；5 与基线/上游不符。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.r_env as r_env  # noqa: E402

EVIDENCE = ROOT / "models" / "sam" / "validation" / "evidence"
R_SCRIPT = ROOT / "models" / "sam" / "reference" / "sam_fit.R"

# 官方示例（stockassessment::nscodData）的终端量，2026-11-21 本机实跑捕获。
# 同时与上游 fit.expected.Rdata 对齐到 1e-11 相对误差，见 evidence/official/。
# 注意 objective 与上游存档差 1.2e-10：那是 TMB 版本的浮点差，不是实现差，
# 所以「基线」取本机值（默认逐位比对），「上游一致性」另用 1e-6 绝对容差判。
EXPECTED = {
    "objective": 145.516678075642,
    "ssb_terminal": 147242.916735872,
    "fbar_terminal": 0.39518057402932,
    "rec_terminal": 275718.241836256,
    "terminal_year": 2015,
    "n_years": 53,
}

# 判定阈值。objective 容差按上游回归测试的 tol=1e-4 收紧一档取 1e-6：
# 我们与上游实测差 1.2e-10，取 1e-6 仍留四个数量级余量，同时能拦住真正的实现漂移。
TOL_OBJECTIVE = 1e-6
TOL_REL = 1e-8
TOL_GRADIENT = 1e-6


def preflight() -> dict:
    rscript = r_env.resolve_rscript()
    if not rscript:
        raise RuntimeError("找不到 Rscript（config/r_env.json 与注册表均未给出可用路径）")
    rlib = r_env.resolve_rlib()
    code = (
        '.libPaths(c("%s", .libPaths()));'
        "suppressPackageStartupMessages(library(stockassessment));"
        'cat(as.character(packageVersion("stockassessment")), "\\n");'
        'cat(system.file(package="stockassessment"), "\\n")'
    ) % str(rlib).replace("\\", "/")
    proc = subprocess.run([rscript, "-e", code], capture_output=True, text=True,
                          env=r_env.build_env(rlib))
    if proc.returncode != 0:
        raise RuntimeError(f"stockassessment 不可用: {(proc.stderr or '')[-400:]}")
    lines = [ln.strip() for ln in proc.stdout.strip().splitlines() if ln.strip()]
    version, pkg_dir = lines[0], lines[1]
    if not r_env.is_in_private_lib(pkg_dir, rlib):
        raise RuntimeError(f"stockassessment 解析到私有库之外: {pkg_dir}")
    return {"rscript": rscript, "rlib": str(rlib),
            "package": "stockassessment", "package_version": version,
            "package_dir": pkg_dir}


def run_once(rscript: str, rlib: Path, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    # 不要加 --encoding：Rscript 并不支持该选项（会被当成脚本路径）。
    # 中文乱码的真实来源是 jsonlite::write_json 在 C locale 下的编码处理，
    # 所以约束放在「写进 JSON 的字符串必须是 ASCII」，见 sam_fit.R 的说明。
    proc = subprocess.run(
        [rscript, str(R_SCRIPT), str(out_dir), "--official"],
        capture_output=True, text=True, env=r_env.build_env(rlib),
    )
    if proc.returncode != 0:
        err = out_dir / "error.txt"
        detail = err.read_text(encoding="utf-8") if err.exists() else (proc.stderr or "")[-600:]
        raise RuntimeError(f"sam_fit.R 失败: {detail}")
    key = json.loads((out_dir / "key_quantities.json").read_text(encoding="utf-8"))
    diag = json.loads((out_dir / "diagnostics.json").read_text(encoding="utf-8"))
    up = json.loads((out_dir / "upstream_check.json").read_text(encoding="utf-8"))
    used = json.loads((out_dir / "input_used.json").read_text(encoding="utf-8"))
    log = out_dir / "r_run.log"
    return {"dir": out_dir, "key": key, "diag": diag, "upstream": up, "used": used,
            "log_text": log.read_text(encoding="utf-8", errors="replace") if log.exists() else "",
            "series_bytes": (out_dir / "series.csv").read_bytes(),
            "key_bytes": (out_dir / "key_quantities.json").read_bytes()}


def check_series(key: dict) -> tuple[list[float], list[float], list[float]]:
    s = key["series"]
    ssb = [r["estimate"] for r in s["ssb"]["records"]]
    fbar = [r["estimate"] for r in s["fbar"]["records"]]
    rec = [r["estimate"] for r in s["recruitment"]["records"]]
    return ssb, fbar, rec


def compare_baseline(key: dict, tol: float) -> list[str]:
    ssb, fbar, rec = check_series(key)
    problems = []
    checks = [
        ("objective", key["objective"], EXPECTED["objective"]),
        ("ssb_terminal", ssb[-1], EXPECTED["ssb_terminal"]),
        ("fbar_terminal", fbar[-1], EXPECTED["fbar_terminal"]),
        ("rec_terminal", rec[-1], EXPECTED["rec_terminal"]),
    ]
    for name, actual, expected in checks:
        if abs(actual - expected) > tol:
            problems.append(f"{name}: 实际 {actual!r}，基线 {expected!r}，"
                            f"差 {abs(actual - expected):.3e} > {tol}")
    years = [r["year"] for r in key["series"]["ssb"]["records"]]
    if years[-1] != EXPECTED["terminal_year"]:
        problems.append(f"终端年份 {years[-1]} ≠ {EXPECTED['terminal_year']}")
    if len(years) != EXPECTED["n_years"]:
        problems.append(f"年数 {len(years)} ≠ {EXPECTED['n_years']}")
    return problems


ALLOWED_COR_FLAG = {0, 1, 2}
INIT_RESET_MARKER = "Initial values are not consistent"


def check_config(used: dict, key: dict, log_text: str) -> tuple[list[str], dict]:
    """R02/R03/R05/R06 的机检：配置合法性 + fbar 未被静默零化 + 初值是否被重置。

    这几条不是「跑完再看」，而是**必须先过**：R03/R04 那类越界会让 R 进程
    直接崩（Eigen 断言，try() 接不住），崩了就没有 diagnostics.json 可读。
    这里的入参来自 input_used.json（脚本把实际喂入的配置写了下来）。
    """
    problems: list[str] = []
    facts: dict = {}

    fb = used.get("fbar_range") or []
    facts["fbar_range"] = fb
    ages = used.get("ages") or []
    if len(fb) != 2:
        problems.append(f"fbarRange 应为两个元素，实际 {fb!r}")
    else:
        lo, hi = fb[0], fb[1]
        if not lo < hi:
            # 实测：反向时拟合照常收敛、SSB 不变，但 fbartable 整表为零
            problems.append(f"fbarRange 未升序: {fb!r}")
        if len(ages) == 2 and not (ages[0] <= lo and hi <= ages[1]):
            # 实测：越界会让 R 进程以 Eigen 断言崩溃，不能等到跑完再判
            problems.append(f"fbarRange {fb!r} 越出年龄范围 {ages!r}")

    cf = used.get("cor_flag")
    facts["cor_flag"] = cf
    if cf not in ALLOWED_COR_FLAG:
        # 实测：corFlag=3 不报错且目标函数更低（136.9290 vs 145.5167）
        problems.append(f"corFlag={cf!r} 不在文档定义 {{0,1,2}} 之内")

    # 配置矩阵维度：实测不符时进程直接崩（Eigen 断言），接不住，只能事前对
    dims = used.get("key_log_fpar_dim") or []
    facts["key_log_fpar_dim"] = dims
    n_fleets = used.get("n_fleets")
    if len(dims) == 2 and n_fleets and len(ages) == 2:
        expect = [int(n_fleets), int(ages[1] - ages[0] + 1)]
        if dims != expect:
            problems.append(f"keyLogFpar 维度 {dims} ≠ 期望 {expect}"
                            f"（fleets × 年龄组）；维度不符会使 R 进程崩溃")

    # Fbar 整表为零 = 静默伪造「无捕捞」。实测 fbarRange 反向时即如此。
    fbar = [r["estimate"] for r in key["series"]["fbar"]["records"]]
    facts["fbar_all_zero"] = all(abs(x) < 1e-12 for x in fbar)
    if facts["fbar_all_zero"]:
        problems.append("fbartable 全为零：Fbar 未取到，不能据此说「无捕捞」")

    facts["initial_values_reset"] = INIT_RESET_MARKER in log_text
    if facts["initial_values_reset"]:
        problems.append("日志出现「Initial values are not consistent」：初值被静默换成 defpar()，"
                        "本次目标函数不可与其它配置直接比较")
    return problems, facts


def check_upstream(up: dict) -> list[str]:
    problems = []
    if not up.get("available"):
        return ["上游参考拟合不存在，无法做实现一致性比对"]
    if not up.get("compared"):
        return ["上游比对未完成（三张表至少一张维度不符）"]
    if up["objective_abs_diff"] > TOL_OBJECTIVE:
        problems.append(f"objective 与上游差 {up['objective_abs_diff']:.3e} > {TOL_OBJECTIVE}")
    for name in ("ssb", "fbar", "recruitment"):
        sec = up.get(name) or {}
        rel = sec.get("max_rel_diff")
        if rel is None or rel > TOL_REL:
            problems.append(f"{name} 与上游最大相对差 {rel} > {TOL_REL}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tolerance", type=float, default=0.0,
                    help="与基线比较的绝对容差，默认 0（逐位一致）")
    args = ap.parse_args()

    EVIDENCE.mkdir(parents=True, exist_ok=True)
    try:
        env = preflight()
    except Exception as exc:  # noqa: BLE001 - 环境问题统一按 2 退出
        print(f"[环境未就绪] {exc}", file=sys.stderr)
        return 2
    print(f"R 环境 {env['rscript']}｜{env['package']} {env['package_version']} @ {env['package_dir']}")

    rlib = Path(env["rlib"])
    runs = []
    for tag in ("run1", "run2"):
        # 两次必须落在不同目录：同一目录第二次会覆盖第一次，「逐位一致」就成了自己跟自己比。
        try:
            rec = run_once(env["rscript"], rlib, EVIDENCE / f"_work_{tag}")
        except Exception as exc:  # noqa: BLE001 - 运行失败统一按 3 退出
            print(f"[运行失败] {exc}", file=sys.stderr)
            return 3
        runs.append((tag, rec))
        d = rec["diag"]
        print(f"  {tag}: objective={d['objective']:.6f} | max|grad|={d['gradient_max_abs']:.3e}"
              f" | SSB={d['ssb_terminal']:.1f} Fbar={d['fbar_terminal']:.4f}")

    (tag1, r1), (tag2, r2) = runs
    reproducible = (r1["key_bytes"] == r2["key_bytes"]
                    and r1["series_bytes"] == r2["series_bytes"])
    print(f"两次运行逐位一致: {reproducible}")

    d = r1["diag"]
    diag_problems = []
    if d["convergence"] != 0:
        diag_problems.append(f"收敛码 {d['convergence']} ≠ 0")
    if not (d["gradient_max_abs"] <= TOL_GRADIENT):
        diag_problems.append(f"max|gradient| {d['gradient_max_abs']:.3e} > {TOL_GRADIENT}")
    if not d["sdrep_present"]:
        diag_problems.append("缺少 sdrep，区间不可用")

    config_problems, config_facts = check_config(r1["used"], r1["key"], r1["log_text"])
    diag_problems.extend(config_problems)

    baseline_problems = compare_baseline(r1["key"], args.tolerance)
    upstream_problems = check_upstream(r1["upstream"])

    for label, probs in (("诊断", diag_problems), ("基线", baseline_problems),
                         ("上游一致性", upstream_problems)):
        for p in probs:
            print(f"  [{label}] {p}", file=sys.stderr)

    ssb, fbar, rec = check_series(r1["key"])
    summary = {
        "environment": env,
        "objective": r1["key"]["objective"],
        "terminal_year": r1["key"]["series"]["ssb"]["records"][-1]["year"],
        "ssb_terminal": ssb[-1],
        "fbar_terminal": fbar[-1],
        "rec_terminal": rec[-1],
        "n_years": len(ssb),
        "reproducible": reproducible,
        "matches_baseline": not baseline_problems,
        "diagnostics_ok": not diag_problems,
        "upstream_consistent": not upstream_problems,
        "config_facts": config_facts,
        "fleet_structure": {"n_catch_fleets": r1["used"].get("n_catch_fleets"),
                            "n_surveys": r1["used"].get("n_surveys")},
        "upstream_detail": {k: r1["upstream"].get(k) for k in
                            ("objective_abs_diff", "ssb", "fbar", "recruitment")},
        "tolerances": {"objective_abs": TOL_OBJECTIVE, "table_rel": TOL_REL,
                       "gradient_abs": TOL_GRADIENT, "baseline_abs": args.tolerance},
    }
    (EVIDENCE / "validation_run.json").write_text(
        json.dumps(summary, ensure_ascii=True, indent=2), encoding="utf-8")
    print(f"摘要已写入 {EVIDENCE / 'validation_run.json'}")

    # 正式证据目录只保留一份确定性的产物（run1），避免两套数字并存被误引。
    official = EVIDENCE / "official"
    if r1["dir"] != official:
        official.mkdir(parents=True, exist_ok=True)
        for name in ("key_quantities.json", "diagnostics.json", "series.csv",
                     "upstream_check.json", "input_used.json", "r_run.log"):
            src = r1["dir"] / name
            if src.exists():
                (official / name).write_bytes(src.read_bytes())
        print(f"已把 {tag1} 的产物复制到 {official}")

    if not reproducible:
        return 4
    if baseline_problems or upstream_problems:
        return 5
    if diag_problems:
        return 3
    print("L1 软件复现：通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
