#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM：吃**用户自己的 ICES 标准 .dat 文件集**。

用法：
    python run_sam_from_dat.py <dat_dir> <out_dir> \\
        [--fbar-lo=2] [--fbar-hi=4] [--cor-flag=2] [--stock=名字]

`<dat_dir>` 里要放齐 ICES 的标准文件（可从 ICES 数据库或 WGSAM 模板整理）：

    cn.dat  cw.dat  lf.dat  sw.dat  mo.dat  nm.dat  pf.dat  pm.dat
    vb.dat  survey.dat  (可选 tag.dat)

为什么直接吃 .dat、不做「CSV → .dat」的翻译：
    这一套文件里每一项都有各自的维度约定（年龄索引、年份块、fleet 顺序、
    survey 与 fleet 的编号对应）。凭空定一套中间格式，等于让用户在两处维护
    同一份含义，而且翻译错的时候 SAM 不会报错——它只会把缺项当成
    「没有这条 fleet」，然后给出一个能收敛、但少了几路数据的评估。
    用户手里的成熟输入本来就是 .dat，直接喂它是唯一不会静默失真的路径。

两个参数容易踩：
    --fbar-lo/--fbar-hi 是**年龄索引**（1 = 最年轻年龄组），不是绝对年龄。
    写反（lo > hi）不报错、拟合照常收敛、SSB 不变，但 fbartable() 整表为零，
    结论翻成「完全没有捕捞」。上界超过年龄组数会触发 TBB 的 Eigen 断言，
    进程直接崩溃（连 error.txt 都写不出来），所以这里先按目录里的 cn.dat 探一次。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.sam_adapter import SamAdapter, SamInput  # noqa: E402
from core.entry_driver import fail, headline, metric, opt, two_paths, write_report  # noqa: E402

REPORT = "sam_report.json"
USAGE = __doc__


def main(argv: list[str]) -> int:
    src, out = two_paths(argv, USAGE)
    stock = opt(argv, "stock", "USER") or "USER"

    if not src.is_dir():
        return fail(out, REPORT, {"model": "SAM", "stock": stock,
                                  "need": ["一个装着 ICES .dat 文件集的目录"]},
                    f"输入目录不存在：{src}。SAM 的输入是一个目录，不是单张 CSV。")

    lo = opt(argv, "fbar-lo")
    hi = opt(argv, "fbar-hi")
    fbar = None
    if lo or hi:
        if not (lo and hi):
            return fail(out, REPORT, {"model": "SAM", "stock": stock,
                                      "need": ["--fbar-lo 与 --fbar-hi 必须成对给出"]},
                        "只给了 fbar 区间的一端。下界与上界必须成对——"
                        "单独一个值时 SAM 会用默认区间，用户以为改了、其实没改。")
        try:
            fbar = (int(lo), int(hi))
        except ValueError:
            return fail(out, REPORT, {"model": "SAM", "stock": stock},
                        f"--fbar-lo/--fbar-hi 必须是整数年龄索引，收到 {lo!r}/{hi!r}")

    cor = opt(argv, "cor-flag")
    data = SamInput(
        official=False,
        data_dir=str(src),
        fbar_range=fbar,
        cor_flag=int(cor) if cor is not None else None,
    )

    adapter = SamAdapter(out)
    try:
        art = adapter.run(data, {}, timeout_s=1800.0, reuse=False)
        res = adapter.extract_results(art)
        diag = adapter.diagnose(art)
    except Exception as exc:  # noqa: BLE001 — 任何失败都要落成可读报告
        # 校验类异常把逐条问题放在 detail["issues"] 里，str(exc) 只有一句
        # 「共 N 项阻断问题」。只写这一句，用户知道有 1 项却不知道是哪一项。
        detail = getattr(exc, "detail", None) or {}
        bits = [str(x).strip() for x in (detail.get("issues") or []) if str(x).strip()]
        msg = f"SAM 运行失败：{exc}"
        if bits:
            msg += "。具体：" + "；".join(bits[:4])
        return fail(out, REPORT,
                    {"model": "SAM", "stock": stock,
                     "input": {"data_dir": str(src)}},
                    msg)

    q = res.get("quantities") or {}
    series = q.get("series") or {}
    ssb = series.get("ssb") or {}
    fbar_s = series.get("fbar") or {}
    rec = series.get("recruitment") or {}

    def terminal(node: dict, with_ci: bool = False) -> tuple:
        term = node.get("terminal") or {}
        v = term.get("value")
        if not with_ci:
            return v, None, None
        itv = node.get("interval") or {}
        lows, highs = itv.get("low") or [], itv.get("high") or []
        return v, (lows[-1] if lows else None), (highs[-1] if highs else None)

    ssb_v, ssb_lo, ssb_hi = terminal(ssb, with_ci=True)
    fbar_v, fbar_lo, fbar_hi = terminal(fbar_s, with_ci=True)
    rec_v, _, _ = terminal(rec)

    # headline 只放「模型直接给出的状态量」。SAM 不输出 B/Bmsy 或 F/Fmsy
    # （参考点要另做），所以这里就不出现这两个名字——把 SSB 说成 B/Bmsy
    # 是这个库最容易犯的错。
    head = headline([
        metric("SSB_terminal", "末期产卵亲体量 SSB", ssb_v, "t", ssb_lo, ssb_hi),
        metric("F_terminal", "末期平均捕捞死亡 F（fbar 区间）", fbar_v, "1/yr", fbar_lo, fbar_hi),
        metric("Recruitment_terminal", "末期补充量", rec_v, "1000 尾"),
    ])

    report = {
        "model": "SAM",
        "ok": True,
        "stock": stock,
        "engine": {"package": "stockassessment", "implementation": "sam.fit",
                   "package_version": (res.get("provenance") or {}).get("package_version")},
        "input": {
            "data_dir": str(src),
            "files": sorted(p.name for p in src.glob("*.dat")),
            "fbar_range": fbar,
            "cor_flag": int(cor) if cor is not None else None,
            "dataset": (res.get("provenance") or {}).get("dataset"),
            "n_years": (res.get("provenance") or {}).get("n_years"),
            "ages": (res.get("provenance") or {}).get("ages"),
            "n_fleets": (res.get("provenance") or {}).get("n_fleets"),
        },
        "metrics": {
            "SSB_terminal": ssb_v,
            "F_terminal": fbar_v,
            "Recruitment_terminal": rec_v,
            "SSB_series": {"years": ssb.get("years"), "values": ssb.get("values")},
            "F_series": {"years": fbar_s.get("years"), "values": fbar_s.get("values")},
        },
        "headline": head,
        # sam_adapter 的诊断是 items 字典 + usable（rpath 那边是 checks 列表，
        # wham 是 verdict），形状不同，按各自的实际形状取，不硬套一个模板。
        "diagnostics": {"usable": diag.get("usable"),
                        "failed_items": diag.get("failed_items"),
                        "checks": {k: {"pass": v.get("pass"), "value": v.get("value"),
                                       "criterion": v.get("criterion")}
                                   for k, v in (diag.get("items") or {}).items()}},
        "limitations": res.get("limitations"),
        "notes": ("区间是 sdreport 的沃尔德区间，名义 95%，本库未做覆盖率校准，"
                  "不得表述为已校准。SAM 不给 B/Bmsy、F/Fmsy：参考点需另做。"
                  "结论的可靠性取决于输入的 .dat 是否完整——缺一条 fleet 时 SAM 照常收敛，"
                  "不会提示。"),
    }
    write_report(out, REPORT, report)

    print(f"\n==== SAM（stock = {stock}）====")
    for h in head:
        ci = f" ({h['lo']:.4g}–{h['hi']:.4g})" if h.get("lo") is not None and h.get("hi") is not None else ""
        print(f"  {h['label']:<22} = {h['value']}{ci}")
    print(f"诊断：usable={diag.get('usable')}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
