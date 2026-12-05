#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""用「合适的模拟数据」逐个验模型本身：换成合规数据之后，它还过不过？

与 tools/probe_models.py 的分工：
  probe_models  → 拿**用户最可能给的那种数据**跑一遍，回答「这个模型在这批
                  真实数据上能不能用」。它测的是「库 + 数据」的组合。
  本脚本        → 拿**已知真值、信息量给足、且严格满足输入契约**的模拟数据跑
                  一遍，回答「这个模型自己有没有毛病」。它把「数据不行」这个
                  解释从等式里拿掉了。

  两件事必须分开报。上一轮我把 rceattle 的失败归给「数据定不住参数」，就是因为
  只有前者、没有后者——没有对照组，任何失败都能被解释成数据的问题。

数据由 tools/make_selftest_fixture.py 生成（同一套动力学派生出渔获/指数/年龄组成/
体长频率/平均体长/逐年逐龄渔获/空间记录），真值写在 out/selftest/true_values.json。
这份数据不参与任何报告或论文，只用来区分「模型不行」和「数据不行」。

用法：
    python tools/contract_selftest.py [model_id ...]
结果写到 out/contract_selftest.json。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

S = ROOT / "out" / "selftest"
CATCH = str(S / "catch.csv")
INDEX = str(S / "index.csv")
COMP = str(S / "comp.csv")
LEN = str(S / "length.csv")
MEANLEN = str(S / "mean_length.csv")
CAA = str(S / "catch_at_age.csv")
GEO = str(S / "geo.csv")
RPATH = str(ROOT / "tests" / "artifacts" / "rpath_spec_demo.json")

# 模拟时用的物种（L∞=71.12、K=0.14），让先验与真值同源；M 单独覆盖成 0.2，
# 因为真值就是 0.2——这一步不是「调到通过」，是把估计器能力和先验误差分开看。
SP = "Gadus chalcogrammus"
TRUE_M = 0.2

CASES: list[dict] = [
    # ---- 只有渔获 ----
    {"mid": "cmsy",   "catch": CATCH},
    # dbsra 的表之外还要三组先验。这是设计如此（产量函数要 agemat），不是数据缺陷，
    # 所以自检里按用户的正常做法给上；不给的话它连启动都过不了，测不到模型本身。
    {"mid": "dbsra",  "catch": CATCH,
     "params": {"m_prior": "0.15,0.25", "depletion": "0.3,0.5", "agemat": 4}},
    {"mid": "cmsypp", "catch": CATCH},
    # ---- 渔获 + 指数 ----
    {"mid": "jabba",  "catch": CATCH, "index": INDEX},
    {"mid": "aspic",  "catch": CATCH, "index": INDEX},
    {"mid": "spict",  "catch": CATCH, "index": INDEX},
    # ---- 体长类 ----
    {"mid": "lbb",       "catch": LEN, "params": {"unit": "cm"}},
    {"mid": "lbspr",     "catch": LEN, "params": {"unit": "cm"}},
    {"mid": "tropfishr", "catch": LEN, "params": {"unit": "cm"}},
    {"mid": "mlz",       "catch": MEANLEN, "params": {"unit": "cm", "lc": 30}},
    # ---- 年龄结构 ----
    {"mid": "xsa",      "catch": CAA, "index": INDEX, "params": {"m": TRUE_M}},
    {"mid": "ss3",      "catch": CATCH, "index": INDEX, "comp": COMP, "params": {"age_csv": COMP}},
    # rceattle 的 index_data 被当作**绝对丰度**，q 由 --index-scale 决定。
    # 这份自检数据的指数是 Q·Σ(SURV·N)（相对 CPUE，几千量级），所以必须声明
    # relative；照默认的 absolute 传进去，模型的绝对尺度会被指数锁死——
    # 实测 F 22030 顶界、末期耗竭算成 0.000。声明之后同一份数据 F 0.346、诊断全过。
    {"mid": "rceattle", "catch": CATCH, "index": INDEX, "comp": COMP,
     "params": {"m": TRUE_M, "index_scale": "relative"}},
    {"mid": "sporc",    "catch": CATCH, "index": INDEX, "comp": COMP, "params": {"m": TRUE_M}},
    # ---- 空间 / 生态 ----
    # VAST 要拟合空间随机场，6000 行（40 年 × 150 站）通常要半小时以上。
    # 这是模型本身的成本，不是卡死——所以给它单独放宽，其余模型仍按 20 分钟判。
    {"mid": "vast",   "catch": GEO, "timeout": 2700},
    {"mid": "sdmtmb", "catch": GEO},
    {"mid": "rpath",  "catch": RPATH},
]

TIMEOUT = 1200.0


def one(case: dict) -> dict:
    from agent import defaults, input_contract as contract, tools

    mid = case["mid"]
    params = dict(case.get("params") or {})
    given = [p for p in (case.get("catch"), case.get("index"), case.get("comp")) if p]
    ex = tools.load_exec().get(mid) or {}
    params = defaults.fill(mid, ex, params, given, species=SP).params

    files = contract.files_from_run(mid, catch=case.get("catch"), index=case.get("index"),
                                    comp=case.get("comp"))
    issues = contract.check(mid, files, params)

    kw = dict(catch=case.get("catch"), index=case.get("index"), comp=case.get("comp"),
              params=params, timeout_s=float(case.get("timeout") or TIMEOUT),
              outdir=str(ROOT / "out" / "contract_selftest" / f"{mid}-{int(time.time())}"))
    t0 = time.monotonic()
    try:
        o = tools.run(mid, **kw)
    except Exception as exc:                      # 脚本层抛异常也不能中断整组
        return {"mid": mid, "ok": False, "usable": False, "seconds": round(time.monotonic() - t0, 1),
                "error": f"{type(exc).__name__}: {exc}", "contract": issues}
    return {
        "mid": mid,
        "ok": bool(o.ok),
        "usable": bool(getattr(o, "usable", None)),
        "seconds": round(time.monotonic() - t0, 1),
        "error": o.error,
        "headline": (getattr(o, "headline", None) or [])[:4],
        "failed": [str(c)[:180] for c in (getattr(o, "failed_checks", None) or [])][:3],
        "contract": issues,
        "params": params,
    }


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", help="只跑这几个（默认全部）")
    ns = ap.parse_args(argv)

    out = ROOT / "out" / "contract_selftest.json"
    prev = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
    cases = [c for c in CASES if not ns.models or c["mid"] in ns.models]

    for c in cases:
        r = one(c)
        prev[r["mid"]] = r
        flag = "可用" if r["usable"] else ("跑通不可用" if r["ok"] else "没跑起来")
        print(f"{r['mid']:10} {flag:8} {r['seconds']:>6.1f}s")
        for i in r["contract"]:
            print(f"    契约[{i['severity']}] {i['message'][:100]}")
        if r["error"]:
            print(f"    error: {r['error'][:160]}")
        for w in r["failed"]:
            print(f"    x {w[:150]}")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(prev, ensure_ascii=False, indent=1), encoding="utf-8")

    usable = [m for m, r in prev.items() if r.get("usable")]
    ok = [m for m, r in prev.items() if r.get("ok")]
    print(f"\n累计：可用 {len(usable)} / 跑通 {len(ok)} / 共 {len(prev)}")
    bad = [m for m in prev if not prev[m].get("usable")]
    if bad:
        print("不通过：" + "、".join(bad))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
