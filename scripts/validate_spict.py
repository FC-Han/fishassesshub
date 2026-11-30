#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SPiCT L1 软件复现验证：跑两次、比对、留证。

为什么不用「跑一次看到数就算过」：
  「软件能跑」「数值可复现」「统计上可信」是三件事。本脚本只负责前两件，
  并把每次的实际输出写成文件，供 validation.yaml 逐条引用。
  第三件（模拟真值校准）由 validate.spict 单独承担，不在本脚本里冒充。

用法：
  python scripts/validate_spict.py [--tolerance 1e-6]

退出码：0 全部通过；2 环境未就绪；3 运行失败；4 可重复性不达标。
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.spict_adapter import SpictAdapter, SpictInput  # noqa: E402
from core import r_env  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

# 见 core/official_inputs.py：示例数据运行时导出，不入库
EXAMPLE_DIR = ROOT / "runs" / "inputs" / "spict_official"
EVIDENCE_DIR = ROOT / "models" / "spict" / "validation" / "evidence"
LOCKFILE = ROOT / "models" / "spict" / "validation" / "environment.lock.json"

# 参与比对的量：全部来自 key_quantities.json，且都是数值型
METRICS = (
    "objective_tmb",
    "state_time",
    "B_last",
    "F_last",
    "B_Bmsy",
    "F_Fmsy",
    "Bmsy",
    "Fmsy",
    "MSY",
    "r",
    "K",
    "q",
)


def read_csv_series(path: Path, value_col: str) -> tuple[list[float], list[float], list[int]]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return (
        [float(r["time"]) for r in rows],
        [float(r[value_col]) for r in rows],
        [int(float(r["flag"])) for r in rows],
    )


def load_input() -> SpictInput:
    ct, cv, cf = read_csv_series(EXAMPLE_DIR / "catch.csv", "obsC")
    it, iv, iflag = read_csv_series(EXAMPLE_DIR / "index.csv", "obsI")
    return SpictInput(
        catch_time=ct, catch=cv, catch_flag=cf,
        index_time=it, index=iv, index_flag=iflag,
        dtc=1.0, dti=1.0,
    )


def compare(run1: dict[str, Any], run2: dict[str, Any], tol: float) -> tuple[dict, bool]:
    rows = []
    ok = True
    for m in METRICS:
        a, b = run1.get(m), run2.get(m)
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
            rows.append({"metric": m, "run1": a, "run2": b, "rel_diff": None, "ok": False,
                         "note": "该量缺失或非数值"})
            ok = False
            continue
        denom = max(abs(a), abs(b), 1e-12)
        rel = abs(a - b) / denom
        within = rel <= tol
        ok = ok and within
        rows.append({"metric": m, "run1": a, "run2": b, "rel_diff": rel, "ok": within})
    return {"tolerance_rel": tol, "metrics": rows}, ok


def capture_environment(adapter: SpictAdapter) -> dict[str, Any]:
    """记录到能重建的口径：R 版本、包版本、spict 提交号、Rtools、私有库。"""
    info = adapter.preflight()
    pkgs = {}
    rscript = adapter.rscript
    expr = (
        'for (p in c("spict","TMB","RcppEigen","Rcpp","jsonlite","remotes")) '
        '{cat(p, "=", tryCatch(as.character(packageVersion(p)), error=function(e) "NA"), "\\n")}'
    )
    proc = subprocess.run([rscript, "-e", expr], capture_output=True, text=True,
                          timeout=120, env=adapter._env)
    for line in proc.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            pkgs[k.strip()] = v.strip()

    return {
        "os": sys.platform,
        "r_version": info.get("r_version"),
        "rscript": info.get("rscript"),
        "package_version": info.get("spict_version"),
        "commit": None,  # 由调用方从 key_quantities.json 的 spict_commit 填
        "private_lib": info.get("private_lib"),
        "r_libs_user": info.get("r_libs_user"),
        "packages": pkgs,
        "toolchain": {
            "rtools_home": "D:/rtools45",
            "note": "R 4.6.1 的 Makeconf 已把 LOCAL_SOFT 指向该目录，编译直接复用",
        },
    }


def capture_sessioninfo(adapter: SpictAdapter, out: Path) -> None:
    proc = subprocess.run(
        [adapter.rscript, "-e", "sessionInfo()"],
        capture_output=True, text=True, timeout=120, env=adapter._env,
    )
    out.write_text(proc.stdout + proc.stderr, encoding="utf-8", errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tolerance", type=float, default=1e-6)
    args = ap.parse_args()

    if not (EXAMPLE_DIR / "catch.csv").exists():
        try:
            from core.official_inputs import ensure

            ensure("spict", EXAMPLE_DIR)
        except Exception as exc:
            print(f"官方示例数据导出失败：{exc}")
            return 2

    data = load_input()
    adapter = SpictAdapter(ROOT / "runs")

    try:
        env_info = capture_environment(adapter)
    except AdapterError as exc:
        print(f"环境未就绪 [{exc.code}]: {exc.message}")
        return 2

    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

    try:
        run1 = adapter.run(data, reuse=False, timeout_s=900)
        kq1 = json.loads((run1.run_dir / "key_quantities.json").read_text(encoding="utf-8"))
        # run2 会清理同 key 目录，所以先把 run1 的产物拷走
        shutil.copy2(run1.run_dir / "key_quantities.json", EVIDENCE_DIR / "run1_key_quantities.json")
        shutil.copy2(run1.run_dir / "summary.txt", EVIDENCE_DIR / "run1_summary.txt")

        run2 = adapter.run(data, reuse=False, timeout_s=900)
        kq2 = json.loads((run2.run_dir / "key_quantities.json").read_text(encoding="utf-8"))

        results = adapter.extract_results(run2)
        diag = adapter.diagnose(run2)
    except AdapterError as exc:
        print(f"运行失败 [{exc.code}]: {exc.message}")
        if exc.detail:
            print(json.dumps(exc.detail, ensure_ascii=False, indent=2))
        return 3

    # 证据落盘
    shutil.copy2(run2.run_dir / "key_quantities.json", EVIDENCE_DIR / "key_quantities.json")
    shutil.copy2(run2.run_dir / "summary.txt", EVIDENCE_DIR / "summary.txt")
    shutil.copy2(run2.run_dir / "diagnostics.json", EVIDENCE_DIR / "diagnostics.json")
    shutil.copy2(run2.run_dir / "params.csv", EVIDENCE_DIR / "params.csv")
    # 诊断原始数据也留证：结论要能被别人用同一份数据重算
    for extra in ("osa_residuals.csv", "retrospective.csv"):
        src = run2.run_dir / extra
        if src.exists():
            shutil.copy2(src, EVIDENCE_DIR / extra)

    env_info["commit"] = kq2.get("spict_commit")
    (EVIDENCE_DIR / "environment.json").write_text(
        json.dumps(env_info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    capture_sessioninfo(adapter, EVIDENCE_DIR / "sessioninfo.txt")

    # 适配器层的统一输出（extract_results 的产物），证明「结果转换」这一步没丢字段
    (EVIDENCE_DIR / "results.json").write_text(
        json.dumps(
            {"artifact": run2.to_dict(), "results": results, "diagnostics": diag},
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )

    comparison, repro_ok = compare(kq1, kq2, args.tolerance)
    (EVIDENCE_DIR / "reproducibility.json").write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 环境锁文件：只记「能重建」所需的最小事实
    LOCKFILE.write_text(
        json.dumps(
            {
                "generated_at": subprocess.run(
                    ["date", "-Iseconds"], capture_output=True, text=True
                ).stdout.strip(),
                "model_id": "spict",
                "r_version": env_info["r_version"],
                "spict_version": env_info["package_version"],
                "spict_commit": env_info["commit"],
                "packages": env_info["packages"],
                "private_lib": env_info["private_lib"],
                "install_script": "tools/install_r_deps.R",
                "note": "包只装在项目私有库内；重建方式见 install_script。",
            },
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )

    print(f"环境: R {env_info['r_version']} / spict {env_info['package_version']} @ {str(env_info['commit'])[:7]}")
    print(f"拟合: 收敛={diag['convergence']} sd有限={diag['sd_finite']} 可用={diag['usable']}")
    print(f"B/Bmsy={kq2['B_Bmsy']}  F/Fmsy={kq2['F_Fmsy']}  Bmsy={kq2['Bmsy']}")
    print("验收清单（spict 官方 7 条）:")
    for name, item in (diag.get("items") or {}).items():
        state = "pass" if item.get("pass") is True else ("FAIL" if item.get("pass") is False else "NA")
        print(f"  [{state:^4}] {name:<16} value={item.get('value')}")
    if diag.get("failed_items"):
        print(f"  未通过: {', '.join(diag['failed_items'])}")
    if diag.get("retrospective"):
        rho = diag["retrospective"].get("mohn_rho") or {}
        print(f"  Mohn's rho: B/Bmsy={rho.get('BBmsy')}  F/Fmsy={rho.get('FFmsy')}")
    print(f"可重复性: {'通过' if repro_ok else '不达标'} (容差 {args.tolerance:g})")
    for row in comparison["metrics"]:
        flag = "ok" if row["ok"] else "FAIL"
        print(f"  [{flag}] {row['metric']:<26} {row['run1']} vs {row['run2']}  rel={row['rel_diff']}")
    print(f"证据目录: {EVIDENCE_DIR}")

    if not repro_ok:
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
