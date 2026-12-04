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

# 这批序列/组成数据是阿拉斯加鳕（walleye pollock）。物种名不是「给探针开小灶」，
# 而是资源评估的基本前提——不知道评的是什么鱼，任何模型都只能借模板鱼的参数。
# ss3 与 sporc 的生物学参数（L∞/K/M/L50/体长-体重）就靠它从本地 FishBase 表取。
POLLOCK = "Gadus chalcogrammus"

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
        # 参数一个都不给：让 defaults.fill 自己去推。原先这里手填了
        # linf=440 / l50=200 / l95=300，而这张表最大体长只有 216.75 mm——
        # Linf 不可能 440。手填的错值让 F 顶到上界、SPR 归零，
        # 探针于是把一个「跑得通」的模型记成了「不可用」。
        # 用户拿到这张表时并不会知道 Linf 该填多少，所以探针也不该知道。
        {"mid": "lbspr", "catch": LEN, "params": {}},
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
        # ss3 三样都能吃：渔获、指数、年龄组成。少给指数（初版就是这样），
        # 模型只有渔获和年龄结构、没有相对丰度信号，F 与可选择参数一起贴界，
        # 判 convergence 不过——那不是模型的问题，是探针没把这份数据喂完。
        {"mid": "ss3", "catch": CATCH, "index": INDEX, "species": POLLOCK,
         "params": {"age_csv": COMP}},
        {"mid": "ss3diags", "catch": CAA, "comp": COMP, "params": {}},
        {"mid": "sam", "data_dir": SAM_DIR, "params": {}},
        {"mid": "wham", "catch": WHAM_DAT, "params": {}},
        {"mid": "xsa", "catch": CAA, "index": INDEX, "params": {"m": 0.2}},
        # 和 ss3 同一个坑：不给物种名，脚本就沿用模板鱼的 L∞=60 / K=0.25 / M=0.2
        # （a=1e-5·L³ 也一并照抄），报告里这些数只标 default。给物种名后
        # defaults.fill 会用 FishBase 的先验替掉，报告里 source 变成 user。
        {"mid": "rceattle", "catch": CATCH, "index": INDEX, "comp": COMP,
         "species": POLLOCK, "params": {}},
        {"mid": "sporc", "catch": CATCH, "index": INDEX, "species": POLLOCK,
         "comp": COMP, "params": {}},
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
    from agent import defaults, tools

    mid = case["mid"]
    params = dict(case.get("params") or {})
    # 和用户实际走的路保持一致：缺的必填参数先由 defaults 从表里推出来。
    # 探针不走这一步，测出的「不可用」里就会混进「探针自己填错参数」——
    # lbspr 就是这么被误判的（手填 Linf 440，而表最大体长 216.75 mm）。
    # 记录里存最终生效的参数，这样每条结果都能重放。
    try:
        ex = tools.load_exec().get(mid)
        if ex is not None:
            params = defaults.fill(
                mid, ex, params,
                [case.get("catch"), case.get("index"), case.get("comp")],
                species=case.get("species"),
            ).params
    except Exception:  # noqa: BLE001 - 推断失败不该阻断探针
        pass
    # 每次给一个独立的输出根目录：脚本类入口按「输入内容 hash」决定 run_dir，
    # 同一份输入第二次跑就会撞上上次的目录，进而 rmtree —— 在带安全策略的
    # 环境里会直接被打断（实测 casal 就这样中断了整轮探针）。
    outdir = ROOT / "out" / "probe_runs" / f"{mid}-{int(time.time())}"
    kw = {"catch": case.get("catch"), "index": case.get("index"),
          "comp": case.get("comp"), "data_dir": case.get("data_dir"),
          "params": params, "timeout_s": TIMEOUT,
          "outdir": str(outdir)}
    t0 = time.monotonic()
    names = {k: Path(v).name for k, v in
             (("catch", case.get("catch")), ("index", case.get("index")),
              ("comp", case.get("comp")), ("data_dir", case.get("data_dir"))) if v}
    rec = {"mid": mid, "inputs": names, "params": params}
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
