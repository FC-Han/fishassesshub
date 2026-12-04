#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""LBSPR：吃**用户自己的体长频率数据**。

用法：
    python run_lbsp_from_csv.py <length.csv> <out_dir> \\
        --unit=cm --linf=44 --mk=1.8 --l50=20 --l95=30 [选项]

CSV 至少要能认出三列（列名容错见 pick()）：
    year    年份
    length  体长（单位由 --unit 决定，默认 cm）
    count   尾数（可不给：不给就每行算 1 尾，即「一条个体一行」的长表）

选项：
    --unit=cm|mm        用户数据里的体长单位（默认 cm）
    --linf=<表单位>     渐近体长 Linf（必填）。**与表的体长同单位**：
                        表是 mm 就填 mm，表是 cm 就填 cm。脚本内部统一折到 mm。
    --mk=<比值>         M/K，自然死亡系数与生长系数之比（必填）
    --l50=<表单位>      50% 性成熟体长（必填，同 Linf 的单位）
    --l95=<表单位>      95% 性成熟体长（必填，同 Linf 的单位）
    --cv-linf=<值>      Linf 的个体变异系数，默认 0.1
    --bin-width=<cm>    强制分箱宽度（默认取数据里最小的体长间隔）
    --mll=<cm> --f-disc=<0-1> --sd-legal=<cm>   三者必须同时给（R06）
    --stock=<名字>      写进报告的种群标识（默认 USER）

为什么这四个参数必须由用户给，不能由本脚本估：
    GTG-LBSPR 的结构就是「Linf + M/K + 成熟曲线」为**已知**、只估 SL50/SL95
    与 F/M。体长频率一条曲线里同时反解生长、死亡、成熟三个过程是不适定的，
    包本身也不提供这条路径。所以缺参数时这里直接拒绝并列出缺哪个，
    绝不拿一个默认值顶上——默认值会让报告里的 SPR 看起来正常，却与用户
    的种群无关，这种错没人能从数字上看出来。

为什么单独一个入口而不复用 run_lbsp_example.R：
    官方示例把 Stock 写死、参数写在脚本里。要回答「用户这片渔业状态如何」，
    必须把用户数据装配成 LbspInput（bins × years 的计数矩阵），算法一行不改，
    交给 adapters/lbsp_adapter.py 跑同一个 R 入口。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.lbsp_adapter import LbspAdapter, LbspInput  # noqa: E402

# 列名容错：渔业报表里同一件事有太多写法。匹配时按「前缀 + 非字母」认，
# 免得 height/weight 之类被误当成 length。
COL_YEAR = ("year", "yr", "年份", "年")
COL_LEN = ("length", "len", "length_cm", "length_mm", "size", "体长", "长度", "叉长")
COL_N = ("count", "n", "number", "freq", "frequency", "catchno", "尾数", "数量", "频数")


def opt(argv: list[str], name: str, default: str | None = None) -> str | None:
    """取 --name=value。

    只认等号形式：传成 `--name value` 会被这里静默忽略，而调用方以为给了。
    上层的 _argv 一律用 --key=value，这条约定两边必须一致。
    """
    for a in argv:
        if a.startswith(f"--{name}="):
            return a.split("=", 1)[1]
    return default


def fnum(argv: list[str], name: str) -> float | None:
    v = opt(argv, name)
    if v is None or v == "":
        return None
    try:
        return float(v)
    except ValueError:
        sys.exit(f"--{name} 需要一个数，收到 {v!r}")


def pick(header: list[str], cands: tuple[str, ...]) -> str | None:
    """在一堆列名里认出目标列。完全相等优先，其次前缀匹配。"""
    low = {h.strip().lower(): h for h in header}
    for c in cands:
        if c in low:
            return low[c]
    for c in cands:
        for k, h in low.items():
            if k.startswith(c) and not k[len(c):len(c) + 1].isalpha():
                return h
    return None


def read_lengths(path: Path) -> tuple[list[str], list[dict]]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rd = csv.DictReader(fh)
        header = rd.fieldnames or []
        cy, cl, cn = pick(header, COL_YEAR), pick(header, COL_LEN), pick(header, COL_N)
        if cy is None or cl is None:
            sys.exit(
                f"{path.name} 里认不出{'年份列' if cy is None else '体长列'}。"
                f"当前表头：{header}。需要 year/length/count 三列（count 可省）。"
            )
        rows = []
        for rec in rd:
            try:
                y = int(float(rec[cy]))
                L = float(rec[cl])
            except (TypeError, ValueError):
                continue
            if not (L > 0) or y <= 0:
                continue
            try:
                n = int(float(rec[cn])) if cn else 1
            except (TypeError, ValueError):
                n = 1
            if n <= 0:
                continue
            rows.append({"year": y, "length": L, "count": n})
    if not rows:
        sys.exit(f"{path.name} 里没有可用的记录（体长必须 > 0、年份必须为正整数）")
    return header, rows


def build_bins(lengths: list[float], width: float | None, linf_mm: float,
               cv_linf: float = 0.1) -> tuple[list[float], float, bool, str]:
    """建立等间距体长网格，范围 [0, max(观测最大, Linf·(1+3·CVLinf))]。

    为什么不能只用「观测到的体长档」建网格（本轮实测踩过）：
    LBSPR 的似然是在整条网格上比较观测比例与模型比例的，空档不是「没有信息」，
    而是「该规格采到 0 尾」这条信息。只用有观测的档，等于把最小可捕体长以下
    和最大规格以上的空档整段删掉：官方示例同一份数据、同一组参数，
    完整网格 SPR≈0.44，截断网格 SPR≈0.68 —— 差 0.24，而两次都「跑成功了」，
    报告上也看不出任何异常。

    为什么上界取 Linf·(1+3·CVLinf) 而不是 Linf：
    GTG 模型允许个体超过 Linf（Linf 是期望渐近值，不是硬上限），官方示例的
    网格就铺到 127.5（Linf=100、CVLinf=0.1）。截到 Linf 会把 102.5/107.5 这两档
    的实测记录直接丢掉 6 条，SPR 从 0.54 抬到 0.62 —— 又一次「跑成功但算错」。
    3 倍标准差覆盖 GTG 的绝大部分质量，同时不把网格铺到无意义的远端。

    返回 (bins, width, rebinned, grid_note)。
    """
    uniq = sorted(set(lengths))
    diffs = [round(b - a, 6) for a, b in zip(uniq, uniq[1:])]
    observed = min((d for d in diffs if d > 0), default=None)
    w = float(width) if width else (observed or 1.0)
    if w <= 0:
        sys.exit(f"--bin-width 必须为正，收到 {w}")

    # 原始档距不齐（用户数据常见 12/13/15/17 这种缺档），或用户强制换了档宽，
    # 都要重分箱——不重分箱模型会按给定中点算，等于默认每档等宽，是错的。
    rebinned = bool(observed is None or abs(w - observed) > 1e-9 or len(set(diffs)) > 1)

    hi = max(uniq[-1] if uniq else 0.0, linf_mm * (1.0 + 3.0 * max(cv_linf, 0.0)))
    bins: list[float] = []
    edge = 0.0
    while edge + w <= hi + 1e-9:
        bins.append(round(edge + w / 2.0, 6))
        edge += w
    if not bins:
        sys.exit(f"体长组宽度 {w} 比 Linf（{linf_mm}）还大，无法建立网格")
    note = (f"网格 {bins[0]:g}–{bins[-1]:g}（{len(bins)} 档，档宽 {w:g}），"
            f"上界按 max(最大观测 {uniq[-1] if uniq else 0:g}, Linf·(1+3·CVLinf)={hi:g})")
    return bins, w, rebinned, note


def matrix(rows: list[dict], bins: list[float], width: float, unit: str) -> tuple[list[int], list[list[float]], int]:
    years = sorted({r["year"] for r in rows})
    idx = {y: j for j, y in enumerate(years)}
    counts = [[0.0] * len(years) for _ in bins]
    lo = 0.0
    hi = bins[-1] + width / 2.0
    out_of_range = 0
    for r in rows:
        L = r["length"] * (10.0 if unit == "cm" else 1.0)
        if not (lo - 1e-9 <= L < hi + 1e-9):
            out_of_range += 1
            continue
        k = int(math.floor((L - lo) / width))
        k = max(0, min(k, len(bins) - 1))
        counts[k][idx[r["year"]]] += float(r["count"])
    return years, counts, out_of_range


def main(argv: list[str]) -> int:
    pos = [a for a in argv[1:] if not a.startswith("--")]
    if len(pos) < 2:
        print(__doc__)
        return 2
    src, out_dir = Path(pos[0]).resolve(), Path(pos[1]).resolve()
    if not src.exists():
        sys.exit(f"输入文件不存在：{src}")
    out_dir.mkdir(parents=True, exist_ok=True)

    unit = (opt(argv, "unit", "cm") or "cm").lower()
    if unit not in ("cm", "mm"):
        sys.exit(f"--unit 只能是 cm 或 mm，收到 {unit!r}")
    stock = opt(argv, "stock", "USER") or "USER"

    linf, mk = fnum(argv, "linf"), fnum(argv, "mk")
    l50, l95 = fnum(argv, "l50"), fnum(argv, "l95")
    missing = [n for n, v in (("--linf", linf), ("--mk", mk), ("--l50", l50), ("--l95", l95)) if v is None]
    if missing:
        msg = (
            "缺必需参数：" + " ".join(missing) + "。\n"
            "      这四个是 GTG-LBSPR 的输入而不是输出：模型只估 SL50/SL95 与 F/M。\n"
            "      本脚本不会用默认值顶替——那样跑出来的 SPR 与你的种群无关，且看不出来。\n"
            "      怎么拿：Linf 取生长方程（或最大观测体长/0.95 量级）、M/K 常用 1.5–2.5、\n"
            "      L50/L95 取成熟逻辑斯蒂拟合，或查同种已发表参数。"
        )
        print(msg, flush=True)
        (out_dir / "lbsp_report.json").write_text(
            json.dumps({"model": "LBSPR", "ok": False, "stock": stock,
                        "error": "缺必需参数：" + " ".join(missing),
                        "need": ["linf", "mk", "l50", "l95"]},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return 1

    header, rows = read_lengths(src)
    scale = 10.0 if unit == "cm" else 1.0
    cv_linf = fnum(argv, "cv-linf")
    bins, width, rebinned, grid_note = build_bins(
        [r["length"] for r in rows], fnum(argv, "bin-width"), linf * scale,
        0.1 if cv_linf is None else cv_linf,
    )
    years, counts, out_of_range = matrix(rows, bins, width, unit)
    if out_of_range:
        print(f"[warn] {out_of_range} 条记录超出网格（体长 >= Linf），已忽略："
              "若数量可观，多半是 Linf 给小了", flush=True)

    data = LbspInput(
        linf=linf * scale, mk=mk,
        l50=l50 * scale, l95=l95 * scale,
        years=years,
        bins=[b * scale for b in bins],
        counts=counts,
        species=stock,
        l_units="mm",
        cv_linf=fnum(argv, "cv-linf"),
        bin_width=width * scale,
        mll=(fnum(argv, "mll") or 0) * scale if opt(argv, "mll") else None,
        f_disc=fnum(argv, "f-disc"),
        sd_legal=(fnum(argv, "sd-legal") or 0) * scale if opt(argv, "sd-legal") else None,
    )

    adapter = LbspAdapter(out_dir)
    try:
        art = adapter.run(data, {"stock": stock}, timeout_s=600.0, reuse=False)
        res = adapter.extract_results(art)
        diag = adapter.diagnose(art)
    except Exception as exc:  # noqa: BLE001 — 任何失败都要落成可读报告
        print(f"LBSPR 运行失败：{exc}", flush=True)
        (out_dir / "lbsp_report.json").write_text(
            json.dumps({"model": "LBSPR", "ok": False, "stock": stock,
                        "error": str(exc),
                        "input": {"file": src.name, "unit_in": unit,
                                  "n_records": len(rows), "n_years": len(years)}},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return 1

    q = res["quantities"]
    spr_latest = (q["stock_status"]["SPR_latest"] or {}).get("value")
    spr_mean = (q["stock_status"]["SPR_mean"] or {}).get("value")
    fm_series = (q["series"]["F_over_M"] or {}).get("value") or []
    fm_latest = fm_series[-1] if fm_series else None

    # headline 由本脚本自己声明：只有 SPR 与 F/M 是结论量。
    # LBSPR 不产出区间，lo/hi 一律 None——填一个数就成了编造。
    headline = []
    if spr_latest is not None:
        headline.append({
            "label": "SPR_latest", "label_zh": "最新年 SPR（产卵潜力比）",
            "value": round(float(spr_latest), 3), "lo": None, "hi": None, "unit": "ratio",
        })
    if spr_mean is not None:
        headline.append({
            "label": "SPR_mean", "label_zh": "各年均值 SPR",
            "value": round(float(spr_mean), 3), "lo": None, "hi": None, "unit": "ratio",
        })
    if fm_latest is not None:
        headline.append({
            "label": "F_over_M_latest", "label_zh": "最新年 F/M（捕捞/自然死亡）",
            "value": round(float(fm_latest), 3), "lo": None, "hi": None, "unit": "ratio",
        })

    report = {
        "model": "LBSPR",
        "ok": True,
        "stock": stock,
        "engine": {
            "package": "LBSPR", "package_version": res["provenance"].get("package_version"),
            "r_version": res["provenance"].get("r_version"),
        },
        "input": {
            "file": src.name,
            "header_used": {"year": pick(header, COL_YEAR), "length": pick(header, COL_LEN),
                            "count": pick(header, COL_N)},
            "unit_in": unit,
            "converted_to_mm": unit == "cm",
            "n_records": len(rows),
            "n_years": len(years),
            "years": years,
            "n_bins": len(bins),
            "bin_width_mm": round(width * scale, 3),
            "grid": grid_note,
            "out_of_range_records": out_of_range,
            # 重分箱是**动过数据**，必须写出来：缺档数据不重分箱，模型会
            # 默认各档等宽，估计随之偏掉，而报告上没有任何痕迹。
            "rebinned": rebinned,
            "params_given": {"linf": linf, "mk": mk, "l50": l50, "l95": l95, "unit": unit},
            "sample_size_total": res["provenance"].get("sample_size_total"),
        },
        "metrics": {
            "SPR_latest": spr_latest,
            "SPR_mean": spr_mean,
            "F_over_M_latest": fm_latest,
            "SPR_by_year": (q["series"]["SPR"] or {}).get("value"),
            "F_over_M_by_year": fm_series,
            "SL50_by_year": (q["fishing_mortality"]["SL50"] or {}).get("value"),
            "SL95_by_year": (q["fishing_mortality"]["SL95"] or {}).get("value"),
        },
        "headline": headline,
        "diagnostics": {
            "usable": diag.get("usable"),
            "checks": {k: {"pass": v.get("pass"), "value": v.get("value")}
                       for k, v in (diag.get("checks") or {}).items()},
        },
        "limitations": res.get("limitations"),
        "notes": (
            "SPR 是产卵潜力比，不是 B/Bmsy；两者阈值体系不可互换，"
            "阈值（如 40%）必须由管理目标给定，不能从本模型输出反推。"
            "LBSPR 不给区间，这里也没有区间，任何「置信区间」措辞都不成立。"
            "前提：生长、自然死亡、成熟曲线在研究期内稳定，且体长分布不受抽样选择性扭曲。"
        ),
    }
    if rebinned:
        report["notes"] += f" 本次把原始体长按 {width * scale:g} mm 等宽重新分箱（原始档距不齐）。"

    (out_dir / "lbsp_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    print(f"\n==== LBSPR（stock = {stock}）====")
    print(f"数据：{len(rows)} 条记录，{len(years)} 年（{years[0]}–{years[-1]}），{len(bins)} 个体长组")
    for h in headline:
        print(f"  {h['label']:<16} = {h['value']}")
    print(f"诊断：usable={diag.get('usable')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
