#!/usr/bin/env python
"""把 ss3sim 造的真值数据喂给四个「只有观测」的模型，算回收误差。

为什么需要这个脚本
------------------
SPiCT / JABBA / CMSY / DB-SRA 平时只能吃渔获（和指数），它们的结论没有对照物。
ss3sim 给了唯一的解：OM 报真值，EM 格式的数据按真值的期望值抽样生成。
这个脚本负责把两边接起来，并且**只做接线，不改任何模型**——
四个模型全部走它们自己的入口脚本（spict_fit.R / cmsy_run.R / dbsra_run.R /
run_jabba_from_csv.R），参数用各自的默认值或与本库既有示例一致的取值。

对照量为什么是这四个
--------------------
绝对量（K、MSY）的单位来自 OM 的生物量，模型端的单位取决于它怎么定 q，
两者不能直接比。所以只比**无量纲**的量：

    MSY/B0      单位是 1/时间，与生物量单位无关
    Bmsy/B0     纯比值
    末年 B/B0   纯比值（耗竭率）
    末年 B/Bmsy 纯比值

四个模型都能给出这四个量，OM 也能（SSB_MSY/SSB_Virgin、annF_MSY、Dead_Catch_MSY、
B_MSY/SSB_unfished 都是 SS3 自己报的）。

用法：
    python models/ss3sim/reference/run_sp_recovery.py [--iters 1] [--work out/ss3sim_truth]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT))

from core.r_env import resolve_rscript  # noqa: E402

R_LIBS = str(PROJECT_ROOT / ".rlib")

R_SCRIPTS = {
    "spict": PROJECT_ROOT / "models" / "spict" / "reference" / "spict_fit.R",
    "cmsy": PROJECT_ROOT / "models" / "cmsy" / "reference" / "cmsy_run.R",
    "dbsra": PROJECT_ROOT / "models" / "dbsra" / "reference" / "dbsra_run.R",
    "jabba": PROJECT_ROOT / "models" / "jabba" / "reference" / "run_jabba_from_csv.R",
}


def run(cmd: list[str], cwd: Path, name: str) -> tuple[int, str]:
    # 必须显式传 R_LIBS：四个入口脚本里有三个（cmsy/dbsra/spict）**没有**自己调
    # .libPaths()，它们依赖适配器设置的环境变量。少了这一条，R 会去系统库找，
    # 报「there is no package called 'spict'/'jsonlite'/'fishmethods'」——
    # 而包明明装在 G:/assess/.rlib 里。这是接线错误，不是环境缺包。
    env = dict(os.environ)
    env["R_LIBS"] = R_LIBS
    env["R_LIBS_USER"] = R_LIBS
    env.setdefault("R_LANG", "en")  # 让 R 的报错信息是英文，便于定位
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                              timeout=900, env=env)
    except subprocess.TimeoutExpired:
        # 超时就是「这个模型的搜索在这份数据上没有终止」，必须单独报，
        # 不能与「报错退出」混成同一个 FAIL——前者说明算法在这个输入上病态，
        # 后者说明接线或环境有问题。
        return -9, "TIMEOUT after 900s"
    tail = ((proc.stdout or "") + (proc.stderr or "")).strip().splitlines()[-3:]
    return proc.returncode, " | ".join(tail)


def load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def num(x):
    """把 None / 非数值统一成 None，避免下游把 'None' 当 0。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and abs(v) != float("inf") else None


def rel(est, truth):
    if est is None or truth in (None, 0):
        return None
    return (est - truth) / truth


def extract(model: str, out: Path, truth_series: list[dict], n_yr: int) -> dict:
    """从各模型的产物里取出四个无量纲量。字段名按各自实测结构写，不按文档猜。"""
    if model == "spict":
        q = load_json(out / "key_quantities.json")
        K, Bmsy, MSY, B = num(q.get("K")), num(q.get("Bmsy")), num(q.get("MSY")), num(q.get("B_last"))
        if K and Bmsy:
            return {
                "msy_over_b0": num(q.get("MSY")) / K if MSY else None,
                "bmsy_over_b0": Bmsy / K,
                "final_b_b0": (num(q.get("B_Bmsy")) * Bmsy / K) if num(q.get("B_Bmsy")) else None,
                "final_b_bmsy": num(q.get("B_Bmsy")),
                "f_fmsy_last": num(q.get("F_Fmsy")),
                "raw": {"K": K, "Bmsy": Bmsy, "MSY": MSY, "B_last": B},
                "diag": {"convergence": q.get("convergence"), "pdHess": q.get("pdHess")},
            }
        return {"error": "SPiCT 产物缺 K 或 Bmsy", "raw": q}

    if model == "jabba":
        q = load_json(out / "key_quantities.json")
        return {
            "msy_over_b0": num(q.get("MSY_over_K")),
            "bmsy_over_b0": num(q.get("Bmsy_over_K")),
            "final_b_b0": num(q.get("B_B0_last")),
            "final_b_bmsy": num(q.get("B_Bmsy_last")),
            "f_fmsy_last": num(q.get("F_Fmsy_last")),
            "raw": {k: num(q.get(k)) for k in ("K", "Bmsy", "MSY", "B_last", "r")},
            "diag": {"model_type": q.get("model_type"), "n_year": q.get("n_year")},
        }

    if model == "cmsy":
        q = load_json(out / "key_quantities.json")
        K, Bmsy, MSY = num(q.get("K", {}).get("median")), num(q.get("Bmsy", {}).get("median")), \
            num(q.get("MSY", {}).get("median"))
        traj = out / "trajectory.csv"
        b_b0 = b_bmsy = None
        if traj.exists():
            lines = traj.read_text(encoding="utf-8").strip().splitlines()
            if len(lines) > 1:
                cols = [c.strip('"') for c in lines[0].split(",")]
                last = lines[-1].split(",")
                row = dict(zip(cols, last))
                b_b0, b_bmsy = num(row.get("B_over_K")), num(row.get("B_Bmsy"))
        meta = q.get("_meta", {}) or {}
        return {
            "msy_over_b0": (MSY / K) if (MSY and K) else None,
            "bmsy_over_b0": (Bmsy / K) if (Bmsy and K) else None,
            "final_b_b0": b_b0,
            "final_b_bmsy": b_bmsy,
            "f_fmsy_last": None,
            "raw": {"K": K, "Bmsy": Bmsy, "MSY": MSY},
            "diag": {"n_viable": meta.get("n_viable_trajectories"),
                     "resilience": meta.get("resilience")},
        }

    if model == "dbsra":
        q = load_json(out / "key_quantities.json")
        # 结构实测：每个量是 {median, mean, min, max, p025, p975}，不是 {value: ...}。
        # 按 {value:} 去取会全拿到 None，JSON 里变成 「—」，看起来像「DB-SRA 没输出」。
        f = lambda k: num((q.get(k) or {}).get("median") if isinstance(q.get(k), dict) else q.get(k))
        K, Bmsy, MSY, Bref = f("K"), f("Bmsy"), f("MSY"), f("Brefyr")
        meta = q.get("_meta") or {}
        return {
            "msy_over_b0": (MSY / K) if (MSY and K) else None,
            "bmsy_over_b0": (Bmsy / K) if (Bmsy and K) else None,
            "final_b_b0": (Bref / K) if (Bref and K) else None,
            "final_b_bmsy": (Bref / Bmsy) if (Bref and Bmsy) else None,
            "f_fmsy_last": None,
            "raw": {"K": K, "Bmsy": Bmsy, "MSY": MSY, "Brefyr": Bref},
            "diag": {"accept_rate": meta.get("accept_rate"),
                     "n_accepted": meta.get("n_accepted"), "n_sims": meta.get("n_sims")},
        }
    raise ValueError(model)


def truth_quants(truth: dict, series: list[dict]) -> dict:
    last = series[-1]
    return {
        # 绝对量能直接比，是因为喂进去的渔获就是 OM 的生物量单位（没有像官方脚本那样
        # 除以 1000 换成千吨）。所以 K 可比 SSB_Virgin、MSY 可比 Dead_Catch_MSY。
        # 唯一的错位：生产的 B 是总生物量，真值报的是产卵生物量；本 OM 在未开发时
        # SSB ≈ 0.9926 × 总生物量，误差 0.7%，不影响结论但要写明。
        "msy_abs": truth["msy"],
        "b0_abs": truth["ssb_virgin"],
        "msy_over_b0": truth["msy"] / truth["ssb_virgin"],
        "bmsy_over_b0": truth["bmsy_over_b0"],
        "final_b_b0": last["depletion"],
        "final_b_bmsy": last["b_bmsy"],
        "f_fmsy_last": last["f_fmsy"],
    }


LABELS = {
    "msy_abs": "MSY(绝对)",
    "b0_abs": "K(绝对)",
    "msy_over_b0": "MSY/B0",
    "bmsy_over_b0": "Bmsy/B0",
    "final_b_b0": "末年B/B0",
    "final_b_bmsy": "末年B/Bmsy",
}


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 3:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / (sxx * syy) ** 0.5


# P4 需要逐年 B/B0。各变体的列名不同，且不是所有变体都写轨迹：
#   JABBA → timeseries.csv 的 BB0 列
#   CMSY  → trajectory.csv 的 B_over_K 列
#   SPiCT / DB-SRA 不写逐年轨迹（只有 key_quantities 的点估计），所以 P4 对它们不可算，
#   记成「不可算」而不是「不合格」——这两件事不能混。
P4_SOURCES = {
    "jabba": ("timeseries.csv", "BB0"),
    "jabba_pella": ("timeseries.csv", "BB0"),
    "jabba_pella_m": ("timeseries.csv", "BB0"),
    "cmsy_low": ("trajectory.csv", "B_over_K"),
    "cmsy_med": ("trajectory.csv", "B_over_K"),
    "cmsy_high": ("trajectory.csv", "B_over_K"),
    "spict": (None, None),
    "dbsra": (None, None),
}


def score_p4(work: Path, iters: int, models: list[str]) -> dict:
    """P4：估计的 B/B0 轨迹与真值耗竭率轨迹的 Pearson r（逐年，取年份交集）。"""
    out: dict[str, list[dict]] = {m: [] for m in models}
    for it in range(1, iters + 1):
        idir = work / "inputs" / f"iter{it:02d}"
        if not idir.exists():
            continue
        with (idir / "truth_series.csv").open(encoding="utf-8") as fh:
            truth = {int(float(r["year"])): float(r["depletion"]) for r in __import__("csv").DictReader(fh)}
        for m in models:
            fname, col = P4_SOURCES.get(m, (None, None))
            if not fname:
                out[m].append({"iteration": it, "r": None, "note": "该变体不写逐年轨迹"})
                continue
            p = idir / "fits" / m / fname
            if not p.exists():
                out[m].append({"iteration": it, "r": None, "note": "无轨迹产物"})
                continue
            with p.open(encoding="utf-8") as fh:
                rows = list(__import__("csv").DictReader(fh))
            pairs = [(truth[int(float(r["year"]))], float(r[col]))
                     for r in rows if int(float(r["year"])) in truth]
            out[m].append({"iteration": it, "n_year": len(pairs),
                           "r": pearson([a for a, _ in pairs], [b for _, b in pairs])})
    return {"method": "Pearson r(B/B0_est, depletion_truth)，逐年，取年份交集",
            "threshold": 0.80, "detail": out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iters", type=int, default=1)
    ap.add_argument("--work", default=str(PROJECT_ROOT / "out" / "ss3sim_truth"))
    ap.add_argument("--models", default="spict,jabba,jabba_pella,cmsy_low,cmsy_med,cmsy_high,dbsra")
    # --report-only：不重跑模型，直接从已有产物重新汇总。
    # 用途是「改了对照量定义之后不用等 14 分钟重拟合」——拟合结果没变，只是读数变了。
    ap.add_argument("--report-only", action="store_true")
    # --p4：只算轨迹形状（Pearson r），不重拟合。缺轨迹的变体记「不可算」。
    ap.add_argument("--p4", action="store_true")
    args = ap.parse_args()

    work = Path(args.work).resolve()
    if args.p4:
        models = [m.strip() for m in args.models.split(",") if m.strip()]
        res = score_p4(work, args.iters, models)
        (work / "recovery_p4.json").write_text(json.dumps(res, ensure_ascii=True, indent=2),
                                               encoding="utf-8")
        print("P4：逐年 B/B0 轨迹与真值耗竭率的 Pearson r（阈值 0.80）")
        for m in models:
            rs = [d["r"] for d in res["detail"][m] if d.get("r") is not None]
            if not rs:
                note = res["detail"][m][0].get("note", "—") if res["detail"][m] else "—"
                print(f"  {m:14s} 不可算（{note}）")
                continue
            mean = sum(rs) / len(rs)
            floor = min(rs)
            flag = "pass" if floor >= 0.80 else "fail"
            print(f"  {m:14s} mean r = {mean:.4f}  min = {floor:.4f}  n = {len(rs)}  → {flag}")
        return 0

    rscript = resolve_rscript()
    if not rscript:
        print("找不到 Rscript（config/r_env.json 的 rscript 字段）", file=sys.stderr)
        return 2

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    results: dict[str, list[dict]] = {m: [] for m in models}
    tq_seen: list[dict] = []

    for it in range(1, args.iters + 1):
        idir = work / "inputs" / f"iter{it:02d}"
        if not idir.exists():
            print(f"跳过 {idir}（不存在）")
            continue
        truth = load_json(idir / "truth.json")
        series = __import__("csv").DictReader((idir / "truth_series.csv").open(encoding="utf-8"))
        series = [{k: float(v) for k, v in r.items()} for r in series]
        tq = truth_quants(truth, series)
        tq_seen.append(tq)

        for m in models:
            out = idir / "fits" / m
            if args.report_only:
                if not (out / "key_quantities.json").exists():
                    results[m].append({"iteration": it, "model": m, "exit": -1,
                                       "error": "无产物（report-only）"})
                    print(f"iter{it:02d} {m:12s} SKIP  无已存产物")
                    continue
                code, tail = 0, "from existing artefacts"
            else:
                out.mkdir(parents=True, exist_ok=True)

            if args.report_only:
                pass
            elif m == "spict":
                cmd = [rscript, str(R_SCRIPTS[m]), str(idir / "spict"), str(out)]
            elif m in ("jabba", "jabba_pella", "jabba_pella_m"):
                # 为什么要跑三个 JABBA（2026-11-29 第二轮实测后改写）：
                #   Schaefer 把 Bmsy/K 硬定 0.5；
                #   **Pella 也不估形状**——它是用 build_jabba 的 BmsyK 参数（默认 0.4）
                #   反解出形状 m，所以 Bmsy/K 恒等于用户给的那个数（5 次一位不差）；
                #   只有 Pella_m 才会给 m 一个对数正态先验并估它（shape.CV=0.3），
                #   但注意那个先验的均值仍由 BmsyK=0.4 决定，即先验本身就说「Bmsy/K≈0.4」。
                #   三者相减，才能把「形状假设的代价」和「估计误差」分开。
                mtype = {"jabba": "Schaefer", "jabba_pella": "Pella",
                         "jabba_pella_m": "Pella_m"}[m]
                cmd = [rscript, str(R_SCRIPTS["jabba"]), str(idir / "jabba_input.csv"),
                       str(out), "--seed=1", f"--model={mtype}"]
            elif m.startswith("cmsy"):
                # CMSY 的答案高度依赖「恢复力档位」。我原先只跑 Medium，理由写的是
                # 「F_MSY=0.114 → r≈0.23」——那是拿真值反推档位，违反协议。
                # 改成把三档全跑：这样报出来的不是「CMSY 偏多少」，
                # 而是「换一个档位，答案移动多少」，后者才是选型时该知道的。
                cls = {"cmsy_low": "Low", "cmsy_med": "Medium", "cmsy_high": "High"}[m]
                cfg = out / "config.json"
                cfg.write_text(json.dumps({"ni": 3, "bw": 4.0, "sigR": 0.1,
                                           "dataUncert": 0.1, "resilience": cls}),
                               encoding="utf-8")
                cmd = [rscript, str(R_SCRIPTS["cmsy"]), f"--out={out}",
                       f"--input={idir / 'catchonly'}", f"--config={cfg}",
                       "--seed=20260101", "--n=5000"]
            else:  # dbsra
                # 必须显式给先验，否则 dbsra_run.R 会套它「官方示例数据集」的默认值：
                # btk ~ beta(mean 0.1, sd 0.1)、M ~ lnorm(log 均值 -2.9 即 M≈0.055)。
                # 那个 0.1 的末年耗竭率先验在一份真值 0.478 的数据上等于直接把答案定死，
                # 量出来的就不是回收误差而是先验的距离。实测：不覆盖时 DB-SRA 的
                # 末年 B/B0 偏 -64.8%，覆盖后见结果。
                cfg = out / "config.json"
                cfg.write_text(json.dumps({
                    "agemat": 11,
                    "refyr": int(series[-1]["year"]) + 1,
                    # M 的先验只按生活史给：Then et al. (2015) 两条常用规则
                    # （1.65/agemat=0.15、4.22/agemat^0.98=0.40）之间偏保守，
                    # 取中位 0.2、log sd 0.6（95% 约 0.06–0.65），宽度足以让渔获说话。
                    "M": {"dist": "lnorm", "low": 0.001, "up": 1.0,
                          "mean": -1.6094379, "sd": 0.6},
                }), encoding="utf-8")
                cmd = [rscript, str(R_SCRIPTS["dbsra"]), "--out", str(out),
                       "--input", str(idir / "catchonly"), "--config", str(cfg),
                       "--seed", "20260101", "--nsims", "2000",
                       "--btk-unif"]  # 耗竭率不设先验 = 包默认 unif(0,1)

            if args.report_only:
                code, tail = 0, "from existing artefacts"
            else:
                code, tail = run(cmd, out, m)
            rec = {"iteration": it, "model": m, "exit": code, "tail": tail}
            if code != 0:
                rec["error"] = "模型入口非零退出"
            else:
                got = extract("cmsy" if m.startswith("cmsy") else
                              ("jabba" if m.startswith("jabba") else m),
                              out, series, len(series))
                # 绝对量从 raw 里取，统一处理——四个 extract 分支的 raw 都带 K 与 MSY。
                raw = got.get("raw") or {}
                got["msy_abs"] = raw.get("MSY")
                got["b0_abs"] = raw.get("K")
                got.update({"truth": tq, "rel": {k: rel(got.get(k), tq[k]) for k in LABELS}})
                rec.update(got)
            results[m].append(rec)
            flag = "ok" if code == 0 else f"FAIL({code})"
            print(f"iter{it:02d} {m:12s} {flag}  {tail[:100]}")

    # ---- 汇总 ----
    summary = {"work": str(work), "iters": args.iters, "models": {}}
    for m in models:
        rows = [r for r in results[m] if r.get("exit") == 0]
        entry = {"n_ok": len(rows), "n_fail": len(results[m]) - len(rows), "metrics": {}}
        for k in LABELS:
            vals = [r["rel"][k] for r in rows if r.get("rel", {}).get(k) is not None]
            if vals:
                mean_rel = sum(vals) / len(vals)
                # 同号率：与 mean_rel 同号的次数。RECOVERY_PROTOCOL.md 追加节规定
                # 判定要用 mean|rel| 而不是 |mean_rel|（正负会抵消），并用同号率
                # 决定这个 mean_rel 的方向是否可信。sign_agree <= 3 时记 noise。
                sgn = 1 if mean_rel >= 0 else -1
                agree = sum(1 for v in vals if v * sgn > 0)
                entry["metrics"][k] = {
                    "n": len(vals),
                    "mean_rel": mean_rel,
                    "mean_abs_rel": sum(abs(v) for v in vals) / len(vals),
                    "min_rel": min(vals), "max_rel": max(vals),
                    "sign_agree": agree,
                    "sd_rel": (sum((v - mean_rel) ** 2 for v in vals) / max(len(vals) - 1, 1)) ** 0.5,
                }
        summary["models"][m] = entry

    (work / "recovery_summary.json").write_text(
        json.dumps({"summary": summary, "detail": results}, ensure_ascii=True,
                   indent=2, default=str),
        encoding="utf-8")

    # ---- 控制台表 ----
    print("\n相对误差：mean（mean|rel|, 同号 n/N）；正 = 高估真值")
    print(f"{'模型':13s}" + "".join(f"{LABELS[k]:>24s}" for k in LABELS))
    for m in models:
        row = f"{m:13s}"
        for k in LABELS:
            st = summary["models"][m]["metrics"].get(k)
            if st:
                cell = (f"{st['mean_rel']:+.1%} ({st['mean_abs_rel']:.1%}, "
                        f"{st['sign_agree']}/{st['n']})")
            else:
                cell = "—"
            row += f"{cell:>24s}"
        print(row)
    if tq_seen:
        # 逐量标「是否随迭代变」。原先只拿三个参考点判「各迭代一致」，然后整行都打这个标签——
        # 结果把「末年 B/B0」也标成「一致」，而它恰恰是随迭代变的（5 次 0.383–0.482）。
        # 参考点（B0/Bmsy/MSY/F_MSY）是 OM 的确定性解，逐位相同；轨迹量不是。
        print("\n真值：")
        for k in LABELS:
            vals = [t[k] for t in tq_seen if t.get(k) is not None]
            if not vals:
                continue
            if max(vals) - min(vals) < 1e-9 * max(1.0, abs(max(vals))):
                print(f"  {LABELS[k]:10s} {vals[0]:.4f}   （各迭代逐位一致）")
            else:
                print(f"  {LABELS[k]:10s} mean={sum(vals)/len(vals):.4f} "
                      f"range={min(vals):.4f}–{max(vals):.4f}   （随迭代变）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
