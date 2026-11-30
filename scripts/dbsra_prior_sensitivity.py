#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA 的结论由谁决定：耗竭先验、成熟年龄，还是蒙特卡洛噪声？

这个问题对 DB-SRA 比对 SPiCT 更要紧。SPiCT 至少有似然，区间可以由数据收窄；
DB-SRA 没有任何拟合优度 —— 它用先验抽样 + 反解 K 让轨迹「穿过」给定的耗竭率，
被接受的样本就是一次可行解。于是「95% 区间」本质是**先验的后验化**，
它的宽度由先验宽度决定，不由数据决定。

本脚本把这句话变成数字，三组对照：

  A. 耗竭先验（btk 的 beta 均值 0.10 / 0.20 / 0.30 / 0.40，sd 固定 0.10）
     + 包默认 unif(0,1)（= 没有先验）
  B. 成熟年龄 agemat（5 / 11）：结构参数，不是先验，用来区分「先验敏感」与「结构敏感」
  C. 随机种子（3 个）× 文档先验：量化蒙特卡洛误差，避免把 MC 抖动当成先验效应

判读纪律：A 组只报位移，不判「哪个先验对」。选型时要说的是
「你必须自己给出耗竭先验，且结论随它等比移动」，而不是「模型给了你一个答案」。

用法：
  python scripts/dbsra_prior_sensitivity.py [--nsims 2000] [--skip-agemat]

产物：models/dbsra/validation/evidence/prior_sensitivity/
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import core.r_env as r_env  # noqa: E402
from validate_dbsra import preflight, run_once  # noqa: E402

EVIDENCE = ROOT / "models" / "dbsra" / "validation" / "evidence" / "prior_sensitivity"
METRICS = ["MSY", "Bmsy", "Fmsy", "OFL", "Brefyr", "K"]

DEPLETION_LEVELS = [0.10, 0.20, 0.30, 0.40]
SEED_ARMS = [20260101, 20260102, 20260103]
BASE_SEED = 20260101


def summarize(q: dict, cfg: dict) -> dict:
    meta = q["_meta"]
    acc = q  # key_quantities 里除 _meta 外就是各量的六个数
    row = {
        "config": cfg["label"],
        "axis": cfg["axis"],
        "n_sims": meta["n_sims"],
        "n_accepted": meta["n_accepted"],
        "accept_rate": meta["accept_rate"],
    }
    for m in METRICS:
        row[m] = {k: acc[m][k] for k in ("mean", "median", "p025", "p975")}
    # 实现得到的耗竭率：接受的样本里 Brefyr/K 的中位数。
    # 它与先验均值不是同一个东西 —— 差异本身就是「可行域筛选」的强度。
    return row


def realized_depletion(values_all: list[dict], values_accepted: list[dict]) -> dict:
    """先验里抽到的耗竭率 vs 被接受样本里的耗竭率。

    这两者的差是 DB-SRA 最容易被忽略的一层偏差：接受准则
    （min(B)>0、max(B)≤K、K 能反解出来）不是中性的筛子。实测在文档先验下，
    抽到的 BtK 中位数 0.081，接受样本里却变成 0.185 —— 你把耗竭率设成 0.1，
    模型交回 0.185，放大 2.3 倍，且完全不报错。而在 btk 均值 0.4 时这个筛子几乎中性（1.00）。
    """
    def q(vals: list[float], p: float) -> float:
        vals = sorted(vals)
        n = len(vals)
        return vals[min(n - 1, max(0, int(round(p * (n - 1)))))] if n else float("nan")

    dep_all = [r["BtK"] for r in values_all]
    dep_acc = [r["Brefyr"] / r["K"] for r in values_accepted]
    return {
        "prior_sampled_median": q(dep_all, 0.5),
        "accepted_median": q(dep_acc, 0.5),
        "selection_shift": (q(dep_acc, 0.5) / q(dep_all, 0.5)) if q(dep_all, 0.5) else float("nan"),
        "accepted_p025": q(dep_acc, 0.025),
        "accepted_p975": q(dep_acc, 0.975),
        "n_all": len(dep_all),
        "n_accepted": len(dep_acc),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="DB-SRA 敏感性分解")
    ap.add_argument("--nsims", type=int, default=2000)
    ap.add_argument("--skip-agemat", action="store_true")
    args = ap.parse_args()

    try:
        env = preflight()
    except RuntimeError as exc:
        print(f"[环境未就绪] {exc}")
        return 2
    rlib = Path(env["rlib"])
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    print(f"环境: R {env['r_version']} / {env['package']} {env['package_version']}")
    print(f"nsims={args.nsims}  证据目录: {EVIDENCE}")

    arms: list[dict] = []
    for lvl in DEPLETION_LEVELS:
        arms.append({"label": f"btk_beta_mean_{lvl:.2f}", "axis": "depletion_prior",
                     "extra": ["--btk-mean", f"{lvl:.2f}", "--btk-sd", "0.1"]})
    arms.append({"label": "btk_unif_0_1", "axis": "depletion_prior",
                 "extra": ["--btk-unif"]})
    for s in SEED_ARMS[1:]:
        arms.append({"label": f"seed_{s}", "axis": "monte_carlo_seed",
                     "extra": [], "seed": s})
    if not args.skip_agemat:
        arms.append({"label": "agemat_5", "axis": "maturity_age",
                     "extra": ["--agemat", "5"]})

    rows, realized = [], {}
    for i, arm in enumerate(arms, 1):
        seed = arm.get("seed", BASE_SEED)
        out = EVIDENCE / arm["label"]
        print(f"[{i}/{len(arms)}] {arm['label']} (seed={seed}) ...", end=" ", flush=True)
        try:
            res = run_once(env["rscript"], rlib, out, seed, args.nsims, arm["extra"])
        except RuntimeError as exc:
            print(f"失败: {exc}")
            return 3
        rows.append(summarize(res["key_quantities"], arm))
        realized[arm["label"]] = realized_depletion(res["values_all"], res["values_accepted"])
        # 逐臂回读配置：确认「我传的」和「包里跑的」是同一件事。
        # 2026-11-21 实测踩过：--btk-unif 因参数前缀写错被静默忽略，
        # unif 臂跑成了 beta 臂，而 config 标签也跟着写错 —— 产物自身无法自证。
        got = res["input_used"]["priors"]["btk"]
        want = "unif" if arm["label"] == "btk_unif_0_1" else "beta"
        if got["dist"] != want:
            print(f"配置未生效: {arm['label']} 期望 dist={want}，实际 {got['dist']}")
            return 6
        print(f"接受 {rows[-1]['n_accepted']}/{rows[-1]['n_sims']}  "
              f"OFL_med={rows[-1]['OFL']['median']:.1f}  "
              f"耗竭_med={realized[arm['label']]['accepted_median']:.3f}")

    # --- 位移表 ------------------------------------------------------------
    base = next(r for r in rows if r["config"] == "btk_beta_mean_0.10")
    def ratio(row, metric):
        return row[metric]["median"] / base[metric]["median"] if base[metric]["median"] else float("nan")

    table = []
    for r in rows:
        table.append({
            "config": r["config"], "axis": r["axis"],
            "accept_rate": r["accept_rate"],
            "depletion_prior_mean": None if r["config"] == "btk_unif_0_1" else _dep_mean(r["config"]),
            "prior_sampled_depletion_median": realized[r["config"]]["prior_sampled_median"],
            "realized_depletion_median": realized[r["config"]]["accepted_median"],
            "selection_shift": realized[r["config"]]["selection_shift"],
            "OFL_median": r["OFL"]["median"], "OFL_p025": r["OFL"]["p025"], "OFL_p975": r["OFL"]["p975"],
            "OFL_ratio_vs_doc": ratio(r, "OFL"),
            "Brefyr_median": r["Brefyr"]["median"],
            "MSY_median": r["MSY"]["median"], "MSY_ratio_vs_doc": ratio(r, "MSY"),
            "K_median": r["K"]["median"],
            "OFL_interval_span_ratio": (r["OFL"]["p975"] / r["OFL"]["p025"]
                                        if r["OFL"]["p025"] else float("nan")),
        })

    # 蒙特卡洛误差：同配置不同种子的中位数极差
    seed_rows = [r for r in rows if r["axis"] == "monte_carlo_seed"] + [base]
    mc = {m: {"median_min": min(r[m]["median"] for r in seed_rows),
              "median_max": max(r[m]["median"] for r in seed_rows),
              "median_range_pct": 100.0 * (max(r[m]["median"] for r in seed_rows)
                                           / min(r[m]["median"] for r in seed_rows) - 1.0)}
          for m in METRICS}

    summary = {
        "environment": env,
        "nsims": args.nsims,
        "base_config": "btk_beta_mean_0.10 (documented example)",
        "table": table,
        "monte_carlo": {"seeds": [r["config"] for r in seed_rows], "by_metric": mc},
        "reading_notes": [
            "OFL_ratio_vs_doc = 该配置 OFL 中位数 / 文档先验的 OFL 中位数。",
            "realized_depletion_median 是接受样本里 Brefyr/K 的中位数，"
            "代表实现真正达成的耗竭率，而非输入的先验均值。",
            "OFL_interval_span_ratio = p975/p025，是先验传播出的区间倍数，不是置信区间。",
            "DB-SRA 无似然，因此这里没有覆盖率可报；把 p025-p975 读成「95% 置信」是错的。",
            "selection_shift = 接受样本的耗竭率中位数 / 先验抽样里的耗竭率中位数。"
            "1.00 表示接受准则中性；>1 表示筛子把耗竭率往上抬（低耗竭先验下最严重）。",
        ],
    }
    (EVIDENCE / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")

    print("\n%-20s %-8s %-9s %-9s %-8s %-9s %-8s" %
          ("config", "accept", "先验耗竭", "实现耗竭", "筛选倍数", "OFL_med", "OFL/doc"))
    for t in table:
        print("%-20s %-8.3f %-9.3f %-9.3f %-8.2f %-9.1f %-8.2f" %
              (t["config"], t["accept_rate"], t["prior_sampled_depletion_median"],
               t["realized_depletion_median"], t["selection_shift"],
               t["OFL_median"], t["OFL_ratio_vs_doc"]))
    print("\n蒙特卡洛（同配置 3 种子）中位数极差：")
    for m in METRICS:
        print("  %-7s %6.2f%%" % (m, mc[m]["median_range_pct"]))
    print(f"\n证据: {EVIDENCE / 'summary.json'}")
    return 0


def _dep_mean(config: str) -> float | None:
    try:
        return float(config.rsplit("_", 1)[1])
    except (IndexError, ValueError):
        return None


if __name__ == "__main__":
    sys.exit(main())
