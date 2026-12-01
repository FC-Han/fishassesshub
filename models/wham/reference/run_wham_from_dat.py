#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WHAM：吃**用户自己的 ASAP3 数据文件**（.dat）。

用法：
    python run_wham_from_dat.py <输入> <out_dir> [--stock=名字]

`<输入>` 两种形态都接：
    一个 .dat 文件      —— ASAP3 格式的数据文件（WHAM 的原生输入就是它）
    一个目录            —— 目录里找唯一那个 .dat；有多个就报错，不替你挑

为什么直接吃 ASAP3 .dat：
    WHAM 的 prepare_wham_input() 读的就是 ASAP3 dat。发明一套中间格式，
    等于让人在两处维护同一份含义；而且转换错的时候 WHAM 不会报错，它会
    按读到的（错）维度照常拟合，产出一条平滑、可信、但不对的 SSB 曲线。

为什么目录里多个 .dat 就报错而不挑一个：
    挑错文件的后果与「跑挂了」完全不同——它会跑完、会收敛、会给出数字。
    这种情况必须让人自己指定，不能靠文件名排序或修改时间去猜。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.wham_adapter import WhamAdapter, WhamInput  # noqa: E402
from core.entry_driver import fail, headline, metric, opt, two_paths, write_report  # noqa: E402

REPORT = "wham_report.json"
USAGE = __doc__


def resolve_dat(src: Path) -> tuple[Path | None, str]:
    if src.is_file():
        return src, ""
    if not src.is_dir():
        return None, f"输入不存在：{src}。WHAM 需要 ASAP3 .dat 文件或装着它的目录。"
    hits = sorted(src.glob("*.dat"))
    if not hits:
        return None, f"目录 {src.name} 里没有 .dat 文件"
    if len(hits) > 1:
        names = "、".join(h.name for h in hits[:5])
        return None, (f"目录里有多份 .dat（{names}）。请直接指定要跑的那一份——"
                      "挑错文件不会报错，只会给出另一份数据的结论。")
    return hits[0], ""


def main(argv: list[str]) -> int:
    src, out = two_paths(argv, USAGE)
    stock = opt(argv, "stock", "USER") or "USER"

    dat, why = resolve_dat(src)
    if dat is None:
        return fail(out, REPORT, {"model": "WHAM", "stock": stock,
                                  "need": ["ASAP3 .dat 文件或其所在目录"]}, why)

    adapter = WhamAdapter(out)
    try:
        art = adapter.run(WhamInput(official=False, dat_path=str(dat)), {},
                          timeout_s=1800.0, reuse=False)
        res = adapter.extract_results(art)
        diag = adapter.diagnose(art)
    except Exception as exc:  # noqa: BLE001
        return fail(out, REPORT, {"model": "WHAM", "stock": stock, "input": {"dat": str(dat)}},
                    f"WHAM 运行失败：{exc}")

    q = res.get("quantities") or {}
    series = q.get("series") or {}
    status = q.get("stock_status") or {}
    fishing = q.get("fishing_mortality") or {}

    def last_recs(name: str) -> tuple:
        recs = series.get(name) or []
        if not recs:
            return None, None, None
        r = recs[-1]
        return r.get("estimate"), r.get("low"), r.get("high")

    ssb_v, ssb_lo, ssb_hi = last_recs("ssb")
    f_v, f_lo, f_hi = last_recs("fbar")
    rec_v, _, _ = last_recs("recruitment")
    # 适配器若已直接给了 terminus，以它为准（wham_adapter 里两处口径可能不同）
    ssb_v = status.get("SSB_terminal", ssb_v)
    f_v = fishing.get("F_terminal", f_v)

    # wham_adapter 的诊断用 verdict + items（与 sam/lbspr 的 usable + checks 不同形），
    # 直接取 usable 会永远拿到 None——那在报告里看起来像「诊断没做」。
    items = diag.get("items") or {}
    verdict = diag.get("verdict")
    head = headline([
        metric("SSB_terminal", "末期产卵亲体量 SSB", ssb_v, "t", ssb_lo, ssb_hi),
        metric("F_terminal", "末期平均捕捞死亡 F", f_v, "1/yr", f_lo, f_hi),
        metric("Recruitment_terminal", "末期补充量", rec_v, "1000 尾"),
    ])

    report = {
        "model": "WHAM",
        "ok": True,
        "stock": stock,
        "engine": {"package": "wham", "version": (res.get("provenance") or {}).get("wham_version")},
        "input": {
            "dat": str(dat),
            "dataset": (res.get("provenance") or {}).get("dataset"),
            "upstream_compared": (res.get("provenance") or {}).get("upstream_compared"),
            "terminal_year": q.get("terminal_year"),
        },
        "metrics": {
            "SSB_terminal": ssb_v,
            "F_terminal": f_v,
            "Recruitment_terminal": rec_v,
            "SSB_series": series.get("ssb"),
            "F_series": series.get("fbar"),
        },
        "headline": head,
        "diagnostics": {
            "usable": None if verdict is None else (verdict == "pass"),
            "verdict": verdict,
            "evaluated": diag.get("evaluated"),
            "checks": {k: {"pass": v.get("pass"), "value": v.get("value"),
                           "criterion": v.get("criterion")}
                       for k, v in items.items()},
        },
        "limitations": res.get("limitations"),
        "notes": ("WHAM 只在输入要求时才估参考点；本次没有给先验就不报 B/Bmsy、F/Fmsy，"
                  "不能用 SSB 绝对值代替。区间语义随产物走，本库未做覆盖率校准。"
                  "结论取决于输入的 ASAP3 dat 是否完整（捕捞、指数、成熟、体重、选择性）。"),
    }
    write_report(out, REPORT, report)

    print(f"\n==== WHAM（stock = {stock}）====")
    for h in head:
        ci = f" ({h['lo']:.4g}–{h['hi']:.4g})" if h.get("lo") is not None and h.get("hi") is not None else ""
        print(f"  {h['label']:<22} = {h['value']}{ci}")
    print(f"诊断：verdict={verdict}（参与判定的项：{'、'.join(diag.get('evaluated') or [])}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
