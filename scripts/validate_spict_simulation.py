"""SPiCT 模拟-重估验证的执行入口（Benchmark 2: simulated truth）。

它做三件事，顺序固定：
  1. 定位 R 环境（core.r_env，显式配置优先，不允许静默换 R）；
  2. 调用 models/spict/reference/spict_validate.R；
  3. 校验产物：结构齐全、数值可解释、机器可读文件为纯 ASCII。

第 3 步不是形式主义。这个项目已经踩过两次「中文写进 JSON 后编码损坏」，
所以 ASCII 约束做成硬失败，而不是提醒。

用法：
    python scripts/validate_spict_simulation.py                # 用最近一次运行的 fit.rds
    python scripts/validate_spict_simulation.py --nsim 50 --invec 15,60 --cores 8
    python scripts/validate_spict_simulation.py --fit runs/runs/<id>/fit.rds
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import r_env  # noqa: E402

R_SCRIPT = ROOT / "models" / "spict" / "reference" / "spict_validate.R"
OUT_DIR = ROOT / "models" / "spict" / "validation" / "evidence" / "simulation"

REQUIRED_TOP = {
    "schema_version",
    "generated_at",
    "model_id",
    "benchmark",
    "procedure",
    "spict_version",
    "r_version",
    "seed",
    "seed_mode",
    "nsim_per_level",
    "nobs_levels",
    "truth",
    "params",
    "levels",
    "caveats",
}
REQUIRED_LEVEL = {"n_attempted", "n_fitted", "n_fit_failed", "fit_failure_rate", "params"}
REQUIRED_PARAM = {
    "n",
    "coverage",
    "coverage_wilson95",
    "coverage_consistent_with_nominal",
    "median_cv",
    "median_ci_width",
    "median_rel_err",
}


def latest_fit() -> Path | None:
    """找最近一次官方示例运行留下的 fit.rds。"""
    hits = sorted(
        (ROOT / "runs").glob("**/fit.rds"), key=lambda p: p.stat().st_mtime, reverse=True
    )
    return hits[0] if hits else None


def non_ascii_count(path: Path) -> int:
    text = path.read_text(encoding="utf-8")
    return sum(1 for ch in text if ord(ch) > 127)


def check_outputs(out_dir: Path) -> list[str]:
    errors: list[str] = []
    jpath = out_dir / "validation.json"
    if not jpath.exists():
        return [f"缺少 {jpath.relative_to(ROOT)}"]

    n = non_ascii_count(jpath)
    if n:
        errors.append(
            f"validation.json 含 {n} 个非 ASCII 字符：机器可读产物必须是纯 ASCII"
            f"（Windows 下中文会被编码损坏，已踩过两次）"
        )

    try:
        doc = json.loads(jpath.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return errors + [f"validation.json 不是合法 JSON: {exc}"]

    missing = REQUIRED_TOP - doc.keys()
    if missing:
        errors.append(f"validation.json 缺字段: {sorted(missing)}")

    levels = doc.get("levels") or {}
    if not levels:
        errors.append("validation.json 的 levels 为空：没有产生任何样本量档")
    for nb, lv in levels.items():
        miss = REQUIRED_LEVEL - lv.keys()
        if miss:
            errors.append(f"levels[{nb}] 缺字段: {sorted(miss)}")
        for pn, p in (lv.get("params") or {}).items():
            miss_p = REQUIRED_PARAM - p.keys()
            if miss_p:
                errors.append(f"levels[{nb}].params[{pn}] 缺字段: {sorted(miss_p)}")
            if p.get("n", 0) and p.get("coverage") is not None:
                if not (0.0 <= p["coverage"] <= 1.0):
                    errors.append(f"levels[{nb}].params[{pn}].coverage 越界: {p['coverage']}")

    if not doc.get("truth"):
        errors.append("truth 为空：模拟验证没有真值就没有意义")

    for name in ("validation_raw.csv", "validation_summary.txt", "sessioninfo.txt"):
        if not (out_dir / name).exists():
            errors.append(f"缺少 {name}")

    return errors


def print_summary(doc: dict) -> None:
    t = doc["truth"]
    print(
        f"真值（MLE）: r={t['r']:.6g} K={t['K']:.6g} Fmsy={t['Fmsy']:.6g} "
        f"Bmsy={t['Bmsy']:.6g} MSY={t['MSY']:.6g}"
    )
    print(f"环境: spict {doc['spict_version']} / {doc['r_version']}")
    print(f"规模: nsim={doc['nsim_per_level']}/档  档位={doc['nobs_levels']}  seed={doc['seed']}")

    for nb, lv in doc["levels"].items():
        secs = lv.get("seconds_total")
        secs_txt = f"{secs:.0f}s" if isinstance(secs, (int, float)) else "n/a"
        print(
            f"\nnobs={nb}: 拟合成功 {lv['n_fitted']}/{lv['n_attempted']} "
            f"（失败 {lv['n_fit_failed']}，{secs_txt}）"
        )
        print(f"  {'param':<12}{'n':>4}{'coverage':>10}{'wilson95':>18}{'med_cv':>9}{'med_err':>10}")
        for pn, p in lv["params"].items():
            if not p.get("n"):
                print(f"  {pn:<12}{0:>4}{'NA':>10}{'NA':>18}{'NA':>9}{'NA':>10}")
                continue
            w = p["coverage_wilson95"]
            print(
                f"  {pn:<12}{p['n']:>4}{p['coverage']:>10.3f}"
                f"{f'[{w[0]:.3f},{w[1]:.3f}]':>18}{p['median_cv']:>9.3f}{p['median_rel_err']:>+10.3f}"
            )


def main() -> int:
    ap = argparse.ArgumentParser(description="SPiCT 模拟-重估验证")
    ap.add_argument("--fit", default=None, help="fit.rds 路径；默认取最近一次运行")
    ap.add_argument("--nsim", type=int, default=50, help="每个样本量档的 replicate 数")
    ap.add_argument("--invec", default="15,60", help="逗号分隔的样本量档，默认 15,60")
    ap.add_argument("--seed", type=int, default=20261118)
    ap.add_argument("--cores", type=int, default=8)
    ap.add_argument("--out", default=str(OUT_DIR))
    ap.add_argument("--skip-run", action="store_true", help="不重跑，只校验已有产物")
    args = ap.parse_args()

    out_dir = Path(args.out)
    if not args.skip_run:
        fit = Path(args.fit) if args.fit else latest_fit()
        if fit is None or not fit.exists():
            print(
                "找不到 fit.rds。先跑 python scripts/run_official_example.py 生成拟合对象。",
                file=sys.stderr,
            )
            return 2

        rscript = r_env.resolve_rscript()
        if not rscript:
            print(
                "E_ENV_NO_R：未找到 Rscript，无法执行模拟-重估。"
                "本脚本不会返回任何替代数值。",
                file=sys.stderr,
            )
            return 2

        out_dir.mkdir(parents=True, exist_ok=True)
        cmd = [
            rscript,
            str(R_SCRIPT),
            f"--fit={fit}",
            f"--out={out_dir}",
            f"--nsim={args.nsim}",
            f"--invec={args.invec}",
            f"--seed={args.seed}",
            f"--cores={args.cores}",
            "--seed-mode=per_rep",
        ]
        print("执行:", " ".join(cmd))
        proc = subprocess.run(cmd, cwd=str(ROOT), env=r_env.build_env(), text=True)
        if proc.returncode != 0:
            print(f"R 侧执行失败，退出码 {proc.returncode}", file=sys.stderr)
            return 1

    errors = check_outputs(out_dir)
    doc = json.loads((out_dir / "validation.json").read_text(encoding="utf-8"))
    print_summary(doc)

    if errors:
        print("\n产物校验失败：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        return 1

    print("\n产物校验通过：结构齐全、覆盖率取值合法、JSON 纯 ASCII。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
