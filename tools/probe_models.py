#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把能吃用户数据的模型挨个真跑一遍，记录成败。

为什么要有这个：仓库里「有入口」是按清单声明的，不是按实测。声明对不代表
脚本能在本机跑起来——R 包缺一个、exe 挪了位置、样例列名对不上，都会在
用户真用的时候才暴露。这个脚本就是提前把那些撞一遍。

输入一律用「用户最可能拿来的东西」：
  · 能吃 CSV 的给 CSV（体长频率、年龄组成、渔获序列、经纬度记录）
  · 吃原生配置的给官方示例目录（AMAK 的 ctl/dat、GMACS 的 input_files、CASAL 的 csl2）
  · 吃外部查询的给物种名

不是为了让模型跑通而给特制输入——那样测出来的「能跑」不算数。

用法：
    python tools/probe_models.py [组名 ...]      # 不给组就跑全部
结果写到 out/probe_result.json（out/ 不进仓库），同时打一份可读摘要。
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

A = ROOT / "tests" / "artifacts"
CATCH = str(A / "rceattle_catch_pollock.csv")
INDEX = str(A / "rceattle_index_pollock.csv")
COMP = str(A / "rceattle_comp_pollock.csv")
LEN = str(A / "lbb_official_length.csv")
MEANLEN = str(A / "mlz_mean_length_demo.csv")
GEO = str(A / "geo_jacopever.csv")
CAA = str(A / "catch_at_age_demo.csv")
RPATH = str(A / "rpath_spec_demo.json")

# 原生输入目录（第三方数据，不入库；本机由 external/ 与 .scratch/ 提供）
AMAK_DIR = str(ROOT / "external" / "amak" / "examples" / "atka" / "2022")
ASAP_DAT = str(ROOT / "external" / "asap" / "app" / "app" / "Example" / "Simple.dat")
GMACS_DIR = str(ROOT / "external" / "gmacs" / "GMACS_tpl-cpp_code-main"
                / "testing" / "wtsGMACS" / "input_files" / "TannerCrab24_02")
CASAL_DIR = str(ROOT / ".scratch" / "casal_user")
SAM_DIR = str(ROOT / ".scratch" / "sam_rt" / "export")
WHAM_DAT = str(ROOT / ".rlib" / "wham" / "extdata" / "ex1_SNEMAYT.dat")

CASES: dict[str, list[dict]] = {
    "series": [
        {"mid": "cmsy", "catch": CATCH, "params": {"resilience": "Low"}},
        {"mid": "dbsra", "catch": CATCH,
         "params": {"depletion": "0.3,0.5", "m_prior": "0.4,0.6", "agemat": 5}},
        {"mid": "cmsypp", "catch": CATCH, "params": {"resilience": "Low"}},
        {"mid": "aspic", "catch": CATCH, "index": INDEX, "params": {}},
        {"mid": "spict", "catch": CATCH, "index": INDEX, "params": {}},
        {"mid": "jabba", "catch": CATCH, "index": INDEX, "params": {}},
    ],
    "length": [
        {"mid": "lbb", "catch": LEN, "params": {"unit": "mm"}},
        {"mid": "lbspr", "catch": LEN,
         "params": {"unit": "mm", "linf": 440, "mk": 1.8, "l50": 200, "l95": 300}},
        {"mid": "tropfishr", "catch": LEN, "params": {"unit": "mm"}},
        {"mid": "mlz", "catch": MEANLEN,
         "params": {"unit": "mm", "linf": 440, "k": 0.5, "t0": 0, "lc": 150, "m": 0.4}},
    ],
    "age": [
        {"mid": "amak", "data_dir": AMAK_DIR, "params": {}},
        {"mid": "asap", "catch": ASAP_DAT, "params": {}},
        {"mid": "casal", "catch": CASAL_DIR, "params": {}},
        {"mid": "gmacs", "data_dir": GMACS_DIR, "params": {}},
        {"mid": "r4ss", "catch": CAA, "comp": COMP, "params": {}},
        {"mid": "ss3", "catch": CATCH, "params": {"age_csv": COMP}},
        {"mid": "ss3diags", "catch": CAA, "comp": COMP, "params": {}},
        {"mid": "sam", "data_dir": SAM_DIR, "params": {}},
        {"mid": "wham", "catch": WHAM_DAT, "params": {}},
        {"mid": "xsa", "catch": CAA, "index": INDEX, "params": {"m": 0.2}},
        {"mid": "rceattle", "catch": CATCH, "index": INDEX, "comp": COMP, "params": {}},
        {"mid": "sporc", "catch": CATCH, "index": INDEX, "comp": COMP, "params": {}},
    ],
    "geo": [
        {"mid": "sdmtmb", "catch": GEO, "params": {}},
        {"mid": "vast", "catch": GEO, "params": {}},
    ],
    "diet": [
        {"mid": "rpath", "catch": RPATH, "params": {}},
    ],
}

TIMEOUT = 900.0


def one(case: dict) -> dict:
    from agent import tools

    mid = case["mid"]
    # 每次给一个独立的输出根目录：脚本类入口按「输入内容 hash」决定 run_dir，
    # 同一份输入第二次跑就会撞上上次的目录，进而 rmtree —— 在带安全策略的
    # 环境里会直接被打断（实测 casal 就这样中断了整轮探针）。
    outdir = ROOT / "out" / "probe_runs" / f"{mid}-{int(time.time())}"
    kw = {"catch": case.get("catch"), "index": case.get("index"),
          "comp": case.get("comp"), "data_dir": case.get("data_dir"),
          "params": case.get("params") or {}, "timeout_s": TIMEOUT,
          "outdir": str(outdir)}
    t0 = time.monotonic()
    names = {k: Path(v).name for k, v in
             (("catch", case.get("catch")), ("index", case.get("index")),
              ("comp", case.get("comp")), ("data_dir", case.get("data_dir"))) if v}
    rec = {"mid": mid, "inputs": names, "params": case.get("params") or {}}
    try:
        o = tools.run(mid, **kw)
        rec.update({
            "ok": bool(o.ok), "usable": bool(getattr(o, "usable", False)),
            "seconds": round(time.monotonic() - t0, 1),
            "error": (o.error or "")[:400] if not o.ok else "",
            "headline": str(getattr(o, "headline", "") or "")[:300],
            "result_kind": getattr(o, "result_kind", ""),
            "failed_checks": [c.get("check") for c in (getattr(o, "failed_checks", None) or [])][:4],
        })
    except Exception as exc:  # noqa: BLE001 - 探针要把异常本身记下来
        rec.update({"ok": False, "usable": False,
                    "seconds": round(time.monotonic() - t0, 1),
                    "error": f"EXC {type(exc).__name__}: {exc}"[:400],
                    "trace": traceback.format_exc()[-600:]})
    print(f"[{'OK ' if rec.get('ok') else 'FAIL'}] {mid:10s} u={int(bool(rec.get('usable')))} "
          f"{rec.get('seconds'):>6}s  {rec.get('error') or rec.get('headline', '')[:100]}",
          flush=True)
    return rec


def main(argv: list[str]) -> int:
    groups = [g for g in argv if g in CASES] or list(CASES)
    out = ROOT / "out" / "probe_result.json"
    prev = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    for g in groups:
        print(f"\n===== {g} =====", flush=True)
        for case in CASES[g]:
            prev[case["mid"]] = one(case)
            out.write_text(json.dumps(prev, ensure_ascii=False, indent=1), encoding="utf-8")

    print("\n=== 汇总 ===")
    ok = [m for m, r in sorted(prev.items()) if r.get("ok")]
    print(f"跑通 {len(ok)} / {len(prev)}")
    for mid, r in sorted(prev.items()):
        flag = "跑通" if r.get("ok") else "失败"
        print(f"{flag}  {mid:10s} usable={int(bool(r.get('usable')))}  {r.get('seconds')}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
