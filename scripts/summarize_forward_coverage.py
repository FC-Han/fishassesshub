"""把独立正演的两臂覆盖率汇总成一张表，并按预注册门槛给出判定。

为什么判定必须由脚本给
----------------------
PLAN.md §4 的门槛（终端年 B/Bmsy、F/Fmsy 覆盖率 ≥ 0.85）是**跑之前写死**的。
写死的原因是防止「看到 0.84 再回去改门槛」。所以判定逻辑也只能写死在代码里，
而不是跑完之后由人对着 CSV 说「差不多算通过」。

两臂为什么不能合并报告
----------------------
臂 A（q 钉真值）与臂 B（q 自由）回答的是两个不同问题：
  · 臂 A：尺度已知时，区间本身的宽度是否诚实；
  · 臂 B：尺度未知时会发生什么。
实测臂 B 的 `cov.fixed` 条件数 1690–4627（臂 A 只有 24–43），B/Bmsy 区间宽达 1.7
（例如 [0.45, 2.12]）——区间被尺度退化撑开后，覆盖率必然接近 1，这个 1 不代表校准，
只代表「区间宽到装得下一切」。因此 PLAN §9.3 已定：臂 B 只作对照展示，不报覆盖率，
不参与判定。本脚本对臂 B 只输出宽度与条件数，输出覆盖率只作描述且标记 `descriptive`。

用法:
    python scripts/summarize_forward_coverage.py runs/spict_forward
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

# 预注册门槛（PLAN.md §4），写死在这里，不从参数传
GATE_COVERAGE = 0.85
GATE_BIAS = 0.20
ARMS = ("fixed", "free")

# 每个情景「正当」的 sdf 设定。
#   F 恒定 → 真值 sdf = 0，钉 log(1e-6) 是诚实的零差近似；
#   F 剧变 → 钉 1e-6 等于禁止 F 移动，真值不在可行域内，结果不可用于判定（实测 RAMP 覆盖率 0.000）。
# 这条映射是 2026-11-23 实测后写的，依据见 PLAN §9.7。
PREFERRED_SDF = {
    "FLAT": "tiny",
    "F_HI": "tiny",
    "F_CRASH": "tiny",
    "RAMP": "free",
    "PULSE": "free",
}
SCENARIOS = ("FLAT", "RAMP", "PULSE", "F_HI")
RUNS = (("fixed", "tiny"), ("fixed", "free"), ("free", "tiny"), ("free", "free"))


def arm_file(root: Path, sc: str, arm: str, sdf: str) -> Path:
    suffix = arm if sdf == "tiny" else f"{arm}_sdf{sdf}"
    return root / sc / f"coverage_{suffix}.csv"


def wilson(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return centre - half, centre + half


def read_arm(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def resolve_arm(path: Path) -> tuple[list[dict], str]:
    """读一批覆盖率结果，优先用分片文件。

    为什么需要这个：`sdf` 自由时单例拟合约 3–5 分钟（钉住时 18 秒），100 例串行要 8 小时，
    所以改成 4 片并行（`coverage_run.R` 的第 4 个参数 "k/n"），各片写
    `coverage_<臂>_partKofN.csv`。这里把它们合并后按 rep 排序，顺序与串行版一致，
    下游无需关心是分片跑的还是一口气跑的。

    返回 (行, 来源说明)；来源会写进 JSON，避免以后分不清这批数字是哪种跑法。
    """
    parts = sorted(path.parent.glob(f"{path.stem}_part*of*.csv"))
    if parts:
        rows: list[dict] = []
        for p in parts:
            rows.extend(read_arm(p))
        rows.sort(key=lambda r: r.get("rep", ""))
        return rows, "merged:" + "+".join(p.name for p in parts)
    return read_arm(path), path.name


def num(x, default=float("nan")):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


HESS_OK = ("TRUE", "1")


def safe_median(xs) -> float:
    """空序列（比如全部拟合都非正定）返回 nan，而不是抛 StatisticsError。

    汇总脚本的职责是「报告算不出来」，不是「在算不出来时崩掉」——崩掉会让
    上游看到的是一个异常堆栈，而不是「这一批拟合全部无效」这句结论。
    """
    vals = [x for x in xs if x == x]
    return statistics.median(vals) if vals else float("nan")


def hess_ok(row: dict) -> bool:
    return str(row.get("pdHess")).strip().upper() in HESS_OK


def summarize(rows: list[dict]) -> dict:
    """只用 pdHess = TRUE 的拟合作为分母。

    为什么不能按「区间字段是否 NA」筛：PULSE 实测 17 例 pdHess = FALSE，其中
    **14 例仍吐出了数值区间**，且 cov_cond 为负（协方差矩阵非正定）。数值存在不等于
    区间有效——从一个非正定的协方差矩阵算出来的 [lo, hi] 是伪逆的产物，把它计入覆盖率
    等于让「算错了」冒充「算对了」。第一版正是按 NA 筛，PULSE 的分母因此是 97 而非 83，
    F/Fmsy 覆盖率被压成 0.969；按 pdHess 剔除后是 1.000（83/83）。
    """
    n = len(rows)
    good = [r for r in rows if hess_ok(r)]
    bad = [r for r in rows if not hess_ok(r)]

    # 交叉校验：正定的行不应有非正的条件数（条件数为负 = 协方差非正定，与 pdHess 矛盾）。
    # 若出现，说明两个判据不是同一件事，此时不能拿任何一个当分母。
    contradiction = sum(
        1 for r in good
        if num(r.get("cov_cond")) == num(r.get("cov_cond")) and num(r["cov_cond"]) <= 0)

    b_flags = [num(r["B_in"]) for r in good]
    f_flags = [num(r["F_in"]) for r in good]
    b_valid = [x for x in b_flags if x == x]
    f_valid = [x for x in f_flags if x == x]
    n_b, n_f = len(b_valid), len(f_valid)
    b_in = int(sum(1 for x in b_valid if x == 1))
    f_in = int(sum(1 for x in f_valid if x == 1))
    b_lo, b_hi = wilson(b_in, n_b)
    f_lo, f_hi = wilson(f_in, n_f)
    bias_b = safe_median(num(r["B_est"]) / num(r["B_true"]) - 1 for r in good)
    bias_f = safe_median(num(r["F_est"]) / num(r["F_true"]) - 1 for r in good)
    width_b = safe_median(num(r["B_hi"]) - num(r["B_lo"]) for r in good)
    width_f = safe_median(num(r["F_hi"]) - num(r["F_lo"]) for r in good)
    conv_nonzero = sum(1 for r in good if int(float(r["conv"])) != 0)
    cond = [num(r["cov_cond"]) for r in good if num(r["cov_cond"]) == num(r["cov_cond"])]
    return {
        "n": n,
        "n_hess_ok": len(good),
        "n_excluded_nonpdhess": len(bad),
        "n_interval_B": n_b,
        "n_interval_F": n_f,
        "n_no_interval": len(bad),
        "hess_cond_contradiction": contradiction,
        "B_coverage": b_in / n_b if n_b else float("nan"),
        "B_wilson": [b_lo, b_hi],
        "F_coverage": f_in / n_f if n_f else float("nan"),
        "F_wilson": [f_lo, f_hi],
        "B_bias_median": bias_b,
        "F_bias_median": bias_f,
        "B_width_median": width_b,
        "F_width_median": width_f,
        "conv_nonzero": conv_nonzero,
        "pdHess_true": len(good),
        "cov_cond_max": max(cond) if cond else float("nan"),
        "cov_cond_median": safe_median(cond),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("root", help="正演运行根目录，例如 runs/spict_forward")
    ap.add_argument("--out", default=None, help="汇总 JSON 输出路径")
    args = ap.parse_args()
    root = Path(args.root)
    out = Path(args.out) if args.out else root / "coverage_summary.json"

    doc: dict = {
        "gate": {"coverage": GATE_COVERAGE, "abs_bias": GATE_BIAS},
        "preferred_sdf": PREFERRED_SDF,
        "note": (
            "判定只用「sdf 设定与 F 的历史相符」的那一批：F 恒定情景钉 sdf（真值 0），"
            "F 剧变情景放开 sdf。错配的那批只作对照，标 misconfigured——"
            "它不是模型的成绩，是估计设定的错误。"
            "q 自由臂（free）只作对照：尺度退化会把区间撑宽，覆盖率接近 1 不构成校准证据（PLAN §9.3）。"
        ),
        "scenarios": {},
    }

    print(f"{'情景':<6} {'臂':<6} {'sdf':<5} {'n':>4} {'B覆盖':>7} {'B Wilson':>16} "
          f"{'F覆盖':>7} {'F Wilson':>16} {'B偏差':>8} {'F偏差':>8} {'cond中位':>9}  标记")
    for sc in SCENARIOS:
        doc["scenarios"][sc] = {}
        preferred = PREFERRED_SDF[sc]
        for arm, sdf in RUNS:
            p = arm_file(root, sc, arm, sdf)
            # 分片跑时只有 coverage_*_partKofN.csv，没有主文件名。
            # 只判 p.exists() 会把这些结果整体跳过——第一版就漏掉了 FLAT 的 sdf 自由臂。
            has_parts = bool(list(p.parent.glob(f"{p.stem}_part*of*.csv")))
            if not p.exists() and not has_parts:
                continue
            rows, source = resolve_arm(p)
            if not rows:
                continue
            s = summarize(rows)
            s["source"] = source
            matches = sdf == preferred
            s["sdf"] = sdf
            s["role"] = "gating" if (arm == "fixed" and matches) else "descriptive"
            if arm == "fixed" and matches:
                s["pass_coverage"] = bool(s["B_coverage"] >= GATE_COVERAGE and s["F_coverage"] >= GATE_COVERAGE)
                s["pass_bias"] = bool(abs(s["B_bias_median"]) <= GATE_BIAS)
                s["pass"] = bool(s["pass_coverage"] and s["pass_bias"])
            doc["scenarios"][sc][f"{arm}_sdf{sdf}"] = s
            tag = []
            if arm == "free":
                tag.append("对照臂(不判)")
            if arm == "fixed" and not matches:
                # 两种「非正当设定」性质不同，不能都叫 misconfigured：
                #   preferred=tiny 而用了 free  → 敏感性臂：真值 sdf=0，放开只是让模型多一个
                #     没有真值的自由度，得到的区间更宽但没有判别力（FLAT 实测 cond 24.6→3950）；
                #   preferred=free 而用了 tiny  → 真错误：F 剧变而模型被禁止移动，
                #     真值根本不在可行域内（RAMP 实测覆盖率 0.000、偏差 +82%）。
                if preferred == "free":
                    tag.append("misconfigured(钉 sdf，真值不在可行域)")
                else:
                    tag.append("sensitivity(放开 sdf，非判定臂)")
            if arm == "fixed" and matches:
                tag.append("PASS" if s["pass"] else "FAIL")
            if s["n_no_interval"]:
                tag.append(f"剔除非正定 {s['n_no_interval']} 例")
            if s["hess_cond_contradiction"]:
                tag.append(f"**判据矛盾 {s['hess_cond_contradiction']} 例**")
            print(f"{sc:<6} {arm:<6} {sdf:<5} {s['n']:>4} {s['B_coverage']:>7.3f} "
                  f"[{s['B_wilson'][0]:.3f},{s['B_wilson'][1]:.3f}] "
                  f"{s['F_coverage']:>7.3f} [{s['F_wilson'][0]:.3f},{s['F_wilson'][1]:.3f}] "
                  f"{s['B_bias_median']:>+8.3f} {s['F_bias_median']:>+8.3f} "
                  f"{s['cov_cond_median']:>9.1f}  {'; '.join(tag)}")

    # 判定分两组，理由写在输出里，避免「总体 PASS」被当成「所有情形都可靠」：
    #   plan4：PLAN §4 预注册的三情景（按各自的正当 sdf 设定）
    #   in_class：模型类内（F 平滑）的情景——这才是「区间本身诚不诚实」的检验
    plan4 = ["FLAT", "RAMP", "PULSE"]
    in_class = ["FLAT", "F_HI"]
    doc["plan4_verdicts"] = {
        sc: doc["scenarios"].get(sc, {}).get(f"fixed_sdf{PREFERRED_SDF[sc]}", {}).get("pass")
        for sc in plan4
    }
    doc["in_class_verdicts"] = {
        sc: doc["scenarios"].get(sc, {}).get(f"fixed_sdf{PREFERRED_SDF[sc]}", {}).get("pass")
        for sc in in_class
    }
    doc["plan4_pass"] = bool(all(v is True for v in doc["plan4_verdicts"].values()))
    doc["in_class_pass"] = bool(all(v is True for v in doc["in_class_verdicts"].values()))
    doc["strength_note"] = (
        "RAMP/PULSE 的通过来自 F 区间被放宽，判断依据是**报告量的区间宽度**而不是条件数："
        "F/Fmsy 宽度中位 RAMP 0.873、PULSE 1.709，是 F_HI（0.204）的 4.3 / 8.4 倍；"
        "B/Bmsy 宽度 0.289 / 0.430 对 F_HI 的 0.136。把这几个数与 FLAT 的 0.870 并列会误导，"
        "所以 in_class 组（FLAT + F_HI）才是「区间宽度本身是否诚实」的证据，"
        "RAMP/PULSE 只说明「放开平滑度后模型能跟上趋势」。"
        "**条件数不能当宽度证据**：FLAT 放开 sdf 后 cov_cond 中位从 24.6 涨到 3950、最大 2e5，"
        "而 B/F 宽度几乎不变（0.366→0.362、0.410→0.405）——条件数反映的是非报告方向上的退化"
        "（FLAT 还因此有 28/100 例 Hessian 非正定），不是边缘区间变宽。"
    )
    primary = plan4
    verdicts = doc["plan4_verdicts"]
    doc["F_HI_note"] = (
        "F_HI 与 F_CRASH 是 2026-11-23 追加的高 F 情景（试跑发现 FLAT 的 B 几乎不动，"
        "覆盖率检验没有区分度），不属于预注册的三情景，单独报告不并入主判定。"
    )
    print()
    print("PLAN §4 预注册三情景（各自正当 sdf）：" + "，".join(
        f"{sc}={'PASS' if v else ('缺失' if v is None else 'FAIL')}"
        for sc, v in doc["plan4_verdicts"].items())
        + (" → 全部达标" if doc["plan4_pass"] else " → 未全部达标"))
    print("模型类内情景（F 平滑，区间才有区分度）：" + "，".join(
        f"{sc}={'PASS' if v else ('缺失' if v is None else 'FAIL')}"
        for sc, v in doc["in_class_verdicts"].items())
        + (" → 全部达标" if doc["in_class_pass"] else " → 未全部达标"))
    print("注意：RAMP/PULSE 的覆盖率靠 F 区间被放宽达成（F 宽度 0.873 / 1.709 vs F_HI 0.204），"
          "不能与 FLAT 的 0.870 并列解读；PULSE 的 F 覆盖 1.000 是区间过宽的表现。"
          "条件数不是宽度证据：FLAT 放开 sdf 后 cond 24.6→3950 而宽度不变。")
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"写出: {out}")
    return 0 if doc["plan4_pass"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
