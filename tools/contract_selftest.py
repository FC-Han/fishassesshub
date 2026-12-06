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
# 十年级别的小样本（10 年 × 45 站 = 450 行，零值 78%）。给 VAST 判结论用：
# 40 年 × 150 站那份跑不完（单次 45 分钟以上），而「跑不完」不是结论。
GEO_SMALL = str(S / "geo_small.csv")
RPATH = str(ROOT / "tests" / "artifacts" / "rpath_spec_demo.json")

# 模拟时用的物种（L∞=71.12、K=0.14），让先验与真值同源；M 单独覆盖成 0.2，
# 因为真值就是 0.2——这一步不是「调到通过」，是把估计器能力和先验误差分开看。
SP = "Gadus chalcogrammus"
TRUE_M = 0.2
# 模拟数据造的时候用的整套生物学参数（tools/make_selftest_fixture.py）。
# 年龄结构模型要拿它算体重、成熟度、spr0——少给一项，脚本就退回模板鱼。
TRUE_BIO = {
    "linf": 71.12, "k": 0.14, "t0": -0.5,
    "wa": 4.5e-6, "wb": 3, "m": TRUE_M,
    "a50_mat": 4.5, "a50_sel": 4.0, "nages": 12,
}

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
    # 补充-补充关系是**结构假设**，不是数据。这两个包的默认都是「平均补充量」
    # （Rceattle srr_fun=0、SPoRC mean_rec），它不承认「亲鱼少 → 补充少」，
    # 于是长年高渔获的序列被压平。这份模拟数据的真值是 BH h=0.7、末期耗竭
    # 0.127：用 mean 报 0.288（rceattle）/ 0.357（sporc），改用 BH 报
    # 0.175 / 0.278。所以自检里必须显式声明，否则测的是「默认假设下的模型」，
    # 而用户真正会问的是「这份数据能定到多准」。
    # rceattle 现在判「跑通不可用」，不是它退步了，是它终于把话说全：同一份
    # 数据只换初始状态假设，末期耗竭率 0.235–0.362（σR 那档再添 32%），
    # 指数残差全程 0.17、诊断全过 —— 这份数据定不住耗竭率。详见
    # docs/2026-12-06-rceattle-identifiability.md。
    # 生物学参数必须给真值。不给的话这两个脚本会退回内置的「模板鱼」
    #   （L∞=60 cm、wa=1e-5、K=0.25），而真值是 L∞=71.1、wa=4.5e-6、K=0.14。
    #   注意：补齐之后 SSB 的量级**并没有**跟着回到真值（1195 → 1169 kt，
    #   真值 200 kt）。原因是渔获是按**重量**喂进去的，wa 变小会让尾数变大、
    #   两者在 Σ N·W 里约掉；偏 5 倍的根子在别处（见 docs/2026-12-06-sporc-scale.md）。
    #   所以「同一个量级」这句话不能拿来当补齐参数的验收标准。
    {"mid": "rceattle", "catch": CATCH, "index": INDEX, "comp": COMP,
     "params": {"index_scale": "relative", "sr_fun": "2", "steepness": 0.7,
                **TRUE_BIO}},
    {"mid": "sporc",    "catch": CATCH, "index": INDEX, "comp": COMP,
     "params": {"sr_model": "bh_rec", "steepness": 0.7, **TRUE_BIO}},
    # ---- 空间 / 生态 ----
    # VAST 要拟合空间随机场，6000 行（40 年 × 150 站）通常要半小时以上。
    # 这是模型本身的成本，不是卡死——所以给它单独放宽，其余模型仍按 20 分钟判。
    # VAST 用十年级别的小样本。大样本（40 年 × 150 站）单次要 45 分钟以上，
    # 而「跑不完」不是结论。小样本能跑到 check_fit，它自己会说话：
    # 空间（L_omega）与时空（L_epsilon）随机场的方差参数趋零 → 「这份数据
    # 估不出空间结构」。关掉空间场（VAST_NO_SPATIAL=1）也一样——RhoConfig=0
    # 时这些载荷本来就该是 0，check_fit 会对空模型报同一句。
    {"mid": "vast",   "catch": GEO_SMALL, "timeout": 900},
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
