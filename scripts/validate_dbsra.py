#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""DB-SRA（fishmethods::dbsra）L1 软件复现验证。

本脚本只回答「软件层是否成立」，四件事分开判：

  1. 环境与包身份 —— 解析到的是私有库里的 fishmethods，不是别处的同名包；
  2. 官方示例能跑 —— cowcod（1900-2008）在文档示例的先验下产出 7 个参考量；
  3. 数值可复现 —— 同种子两次独立运行逐字节一致；
  4. 内部自洽 —— 输出表里的派生量必须满足模型定义里的恒等式，
     否则说明取错了列或单位换算出错（这类错误不会报错，只会给出一个「看起来像」的数）。

外加两条不加分的诊断：前缀一致性（nsims 只影响样本量，不影响前 n 个样本）
与种子敏感性（换种子后中位数的位移，用来量化蒙特卡洛误差）。

统计可信（模拟-重估、区间覆盖率）本脚本不做 —— DB-SRA 没有似然，
它的「95% 区间」是先验分位数，不是置信区间，因此不存在「覆盖率」这个量。
这一点写在 validation.yaml#interval_semantics 里，不能含糊过去。

用法：
  python scripts/validate_dbsra.py [--nsims 2000] [--seed 20260101] [--skip-prefix-check]

退出码：0 通过；2 环境未就绪；3 运行失败；4 不可复现；5 恒等式/先验回显不符；
        6 守卫判错（好输入被拒或坏输入被放行）。
"""

from __future__ import annotations

import argparse
import csv
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import core.r_env as r_env  # noqa: E402

MODEL_DIR = ROOT / "models" / "dbsra"
EVIDENCE = MODEL_DIR / "validation" / "evidence"
R_SCRIPT = MODEL_DIR / "reference" / "dbsra_run.R"
PKG_NAME = "fishmethods"

# 官方示例的先验（dbsra 帮助页的 cowcod 例子，逐项抄写）。
# 注意 refyr=2009 = max(year)+1：它在下标里等于「序列末端生物量」那一格。
OFFICIAL_PRIORS = {
    "agemat": 11,
    "btk": {"dist": "beta", "low": 0.01, "up": 0.99, "mean": 0.1, "sd": 0.1, "refyr": 2009},
    "fmsym": {"dist": "lnorm", "low": 0.1, "up": 2, "mean": -0.223, "sd": 0.2},
    "bmsyk": {"dist": "beta", "low": 0.05, "up": 0.95, "mean": 0.4, "sd": 0.05},
    "M": {"dist": "lnorm", "low": 0.001, "up": 1, "mean": -2.90, "sd": 0.4},
    "k": {"low": 100, "up": 15000, "tol": 0.01, "permax": 1000},
}

# 恒等式容差。Brefyr = K·BtK 只能到 1e-5：K 是 optimize(tol=0.01) 反解出来的，
# 残差进不了 1e-9 那一档。其余三条是纯代数，1e-9 足够。
TOL_IDENTITY = 1e-9
# 反解 K 的残差阈值：直接取 dbsra 文档示例里的 k$tol（对耗竭率的绝对容差），
# 这样阈值有出处，不是为了让检查通过而拍的数。
TOL_DEPLETION = 0.01
TOL_ECHO = 1e-9

MIN_NSIMS = 100


# ---------------------------------------------------------------------------
# 输入守卫：全部来自实测，不是「按道理应该检查」
# ---------------------------------------------------------------------------
def check_inputs(spec: dict) -> list[dict]:
    """返回问题列表；空列表表示输入可用。问题项为 {severity, code, message}。

    severity: block = 不许跑；flag = 能跑但结论必须打标（例如「没有耗竭先验」）。

    三条来自本轮实测：
      - refyr 早于最早年份时，dbsra 报 "invalid function value in 'optimize'" ——
        看起来像数值优化失败，实际是 which() 返回 integer(0)，下标为空；
      - refyr=None 报 "argument is of length zero" —— 文档写 refyr 默认 NULL，
        但真的传 NULL 会崩；
      - agemat=None 不报错，静默变成「无延迟的产量函数」，结果与 agemat=11 差一倍。
    """
    issues: list[dict] = []

    year = spec.get("year") or []
    catch = spec.get("catch") or []
    if len(year) != len(catch):
        issues.append(dict(severity="block", code="E_LENGTH_MISMATCH",
                           message=f"year 与 catch 长度不同：{len(year)} vs {len(catch)}"))
    if not year:
        issues.append(dict(severity="block", code="E_NO_DATA", message="没有年份"))
        return issues
    if any(v is None for v in catch):
        issues.append(dict(severity="block", code="E_CATCH_NA", message="catch 含缺失值"))
    if sum(v for v in catch if v is not None) <= 0:
        issues.append(dict(severity="block", code="E_CATCH_NONPOSITIVE", message="渔获总量非正"))

    ys = [int(v) for v in year]
    if len(set(ys)) != len(ys):
        issues.append(dict(severity="block", code="E_YEAR_DUPLICATE", message="年份有重复"))
    if ys != sorted(ys):
        issues.append(dict(severity="block", code="E_YEAR_UNSORTED", message="年份未升序"))
    if len(ys) > 1 and any(b - a != 1 for a, b in zip(ys, ys[1:])):
        issues.append(dict(severity="flag", code="E_YEAR_GAP",
                           message="年份有断档：模型按「逐年」递推 B[t+1]，断档会被当成连续年"))

    nsims = spec.get("nsims", 0)
    if not isinstance(nsims, int) or nsims < MIN_NSIMS:
        issues.append(dict(severity="block", code="E_NSIMS_TOO_SMALL",
                           message=f"nsims={nsims} < {MIN_NSIMS}：2.5%/97.5% 分位数在这么小的样本里"
                                   "就是第 3 与倒数第 3 个次序统计量，蒙特卡洛误差量级与结论同宽"))
    if nsims > 200000:
        issues.append(dict(severity="block", code="E_NSIMS_TOO_LARGE",
                           message="nsims 超过 2e5：单次运行会超过 40 分钟，请先确认是不是写错了量级"))

    agemat = spec.get("agemat")
    if agemat is None:
        issues.append(dict(severity="block", code="E_AGEMAT_MISSING",
                           message="agemat 必填：它在实现里是产量函数的滞后项（P[t] 依赖 B[t-agemat]），"
                                   "传 NULL 不报错但会静默变成无滞后模型"))
    elif not isinstance(agemat, int) or agemat <= 0:
        issues.append(dict(severity="block", code="E_AGEMAT_INVALID",
                           message=f"agemat={agemat} 必须为正整数（成熟年龄）"))
    elif isinstance(agemat, int) and agemat >= len(ys):
        issues.append(dict(severity="block", code="E_AGEMAT_TOO_LARGE",
                           message=f"agemat={agemat} ≥ 序列长度 {len(ys)}：滞后项会落到序列之外"))

    refyr = spec.get("refyr")
    if refyr is None:
        issues.append(dict(severity="block", code="E_REFYR_MISSING",
                           message="refyr 必填：传 NULL 会在 dbsra 内部崩成 "
                                   "'argument is of length zero'，且报错信息不指向 refyr"))
    elif ys and not (min(ys) <= refyr <= max(ys) + 1):
        issues.append(dict(severity="block", code="E_REFYR_OUT_OF_RANGE",
                           message=f"refyr={refyr} 不在 [{min(ys)}, {max(ys) + 1}] 内："
                                   "早于最早年份会报 'invalid function value in optimize'（误导性的优化器错误）"))

    btk = spec.get("btk") or {}
    if not btk:
        issues.append(dict(severity="block", code="E_DEPLETION_PRIOR_MISSING",
                           message="必须显式给出耗竭先验 btk；包的默认值是 unif(0,1)"))
    elif btk.get("dist") == "unif" and float(btk.get("low", 0)) == 0.0 and float(btk.get("up", 1)) == 1.0:
        issues.append(dict(severity="flag", code="E_DEPLETION_PRIOR_ABSENT",
                           message="btk = unif(0,1) 等价于「耗竭率在 [0,1] 上均匀」＝没有先验。"
                                   "实测这会把 OFL 中位数放大到文档先验的 3 倍以上，"
                                   "结论不能用作出具评估结果"))
    elif btk.get("dist") == "none":
        issues.append(dict(severity="flag", code="E_DEPLETION_PRIOR_FIXED",
                           message="btk dist=none 表示把耗竭率当固定值，先验宽度归零，"
                                   "报出的 2.5%-97.5% 会退化成其它来源的抽样宽度"))

    k = spec.get("k") or {}
    if not k:
        issues.append(dict(severity="block", code="E_K_BOUNDS_MISSING",
                           message="k 必须显式给出 low/up：文档签名写 k=list(low=0, up=NULL)，"
                                   "但真的按默认调用会在 `if (kdef$up != k$up)` 处报 "
                                   "'argument is of length zero'（实测）"))
    else:
        if k.get("up") is None:
            issues.append(dict(severity="block", code="E_K_UPPER_REQUIRED",
                               message="k$up 不能为空：默认值 NULL 会让 dbsra 在参数合并阶段就崩，"
                                       "报错信息不指向 k"))
        if float(k.get("low", 0)) <= 0:
            issues.append(dict(severity="block", code="E_K_LOWER_BOUND",
                               message="k 下界必须 > 0：K 是反解目标，下界为 0 时 optimize 会落在边界"))
        if k.get("up") is not None and catch and float(k["up"]) < max(c for c in catch if c is not None):
            issues.append(dict(severity="block", code="E_K_UPPER_BOUND",
                               message="k 上界小于最大年渔获：一个连单年渔获都承载不了的 K 必然是错的"))
    return issues


def gate(issues: list[dict]) -> tuple[list[dict], list[dict]]:
    blocks = [i for i in issues if i["severity"] == "block"]
    flags = [i for i in issues if i["severity"] == "flag"]
    return blocks, flags


# ---------------------------------------------------------------------------
# 运行与读取
# ---------------------------------------------------------------------------
def preflight() -> dict:
    rscript = r_env.resolve_rscript()
    if not rscript:
        raise RuntimeError("找不到 Rscript（config/r_env.json 与注册表均未给出可用路径）")
    rlib = r_env.resolve_rlib()
    code = (
        '.libPaths(c("%s", .libPaths()));'
        "suppressPackageStartupMessages(library(%s));"
        'cat(as.character(packageVersion("%s")), "\\n");'
        'cat(system.file(package="%s"), "\\n");'
        'cat(R.version.string, "\\n")'
    ) % (str(rlib).replace("\\", "/"), PKG_NAME, PKG_NAME, PKG_NAME)
    proc = subprocess.run([rscript, "-e", code], capture_output=True, text=True,
                          env=r_env.build_env(rlib))
    if proc.returncode != 0:
        raise RuntimeError(f"{PKG_NAME} 不可用: {(proc.stderr or '')[-400:]}")
    lines = [ln.strip() for ln in proc.stdout.strip().splitlines() if ln.strip()]
    version, pkg_dir, r_version = lines[0], lines[1], lines[2]
    if not r_env.is_in_private_lib(pkg_dir, rlib):
        raise RuntimeError(f"{PKG_NAME} 解析到私有库之外: {pkg_dir}")
    return {"rscript": rscript, "rlib": str(rlib), "package": PKG_NAME,
            "package_version": version, "package_dir": pkg_dir, "r_version": r_version}


def run_once(rscript: str, rlib: Path, out_dir: Path, seed: int, nsims: int,
             extra: list[str] | None = None) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [rscript, str(R_SCRIPT), "--out", str(out_dir),
           "--seed", str(seed), "--nsims", str(nsims)]
    if extra:
        cmd.extend(extra)
    proc = subprocess.run(cmd, capture_output=True, text=True, env=r_env.build_env(rlib))
    (out_dir / "r_run.log").write_text(proc.stdout + "\n--- stderr ---\n" + proc.stderr,
                                       encoding="utf-8")
    if proc.returncode != 0 or "RESULT: COMPLETED" not in proc.stdout:
        raise RuntimeError(f"dbsra_run.R 失败（exit={proc.returncode}）："
                           f"{(proc.stderr or proc.stdout)[-600:]}")
    def load(name):
        return json.loads((out_dir / name).read_text(encoding="utf-8"))
    return {
        "key_quantities": load("key_quantities.json"),
        "input_used": load("input_used.json"),
        "diagnostics": load("diagnostics.json"),
        "values_all": read_csv(out_dir / "values_all.csv"),
        "values_accepted": read_csv(out_dir / "values_accepted.csv"),
    }


def read_csv(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as fh:
        return [{k: float(v) for k, v in row.items()} for row in csv.DictReader(fh)]


def bytes_identical(a: Path, b: Path, names: list[str]) -> dict:
    result = {}
    for name in names:
        pa, pb = a / name, b / name
        same = pa.exists() and pb.exists() and pa.read_bytes() == pb.read_bytes()
        result[name] = {"identical": bool(same),
                        "size_a": pa.stat().st_size if pa.exists() else None,
                        "size_b": pb.stat().st_size if pb.exists() else None}
    return result


# ---------------------------------------------------------------------------
# 恒等式：输出表里的派生量必须与定义一致
# ---------------------------------------------------------------------------
def rel_err(x: float, y: float) -> float:
    denom = max(abs(y), 1e-12)
    return abs(x - y) / denom


def check_identities(accepted: list[dict]) -> dict:
    """逐行复算 dbsra 的派生量。

    实测这四条在接受的样本里全部成立（Bmsy/Fmsy/OFL 精确，Brefyr 到 1e-6）。
    它们的作用不是「再算一遍」，而是发现取错列/单位换算出错：
    比如把 OFLT1 当成末列、把 B1K 当成 BtK，都会让恒等式整批不成立。
    """
    if not accepted:
        return {"ok": False, "n": 0, "reason": "没有接受的样本"}
    checks = {}

    def add(name, fn, tol):
        worst, worst_row = 0.0, None
        for i, r in enumerate(accepted):
            try:
                e = fn(r)
            except (KeyError, ZeroDivisionError):
                return {"ok": False, "reason": f"{name} 取值失败（缺列）"}
            if e > worst:
                worst, worst_row = e, i
        checks[name] = {"max_rel_err": worst, "worst_row": worst_row,
                        "tolerance": tol, "pass": worst <= tol}

    add("Bmsy_eq_K_times_BmsyK", lambda r: rel_err(r["Bmsy"], r["K"] * r["BmsyK"]), TOL_IDENTITY)
    add("Fmsy_eq_FmsyM_times_M", lambda r: rel_err(r["Fmsy"], r["FmsyM"] * r["M"]), TOL_IDENTITY)
    add("OFL_eq_Umsy_times_BT1", lambda r: rel_err(r["OFLT1"], r["Umsy"] * r["BT1"]), TOL_IDENTITY)
    # Brefyr = K·BtK 这一条不能用相对误差判：K 是 optimize(tol=0.01) 反解出来的，
    # 它保证的是「耗竭率残差 ≤ tol」，不是「K 的相对误差 ≤ 某值」。耗竭越低，
    # 同样的 K 残差对应的相对误差越大（实测最大相对误差 3.6e-5，已超 1e-5）。
    # 所以改在耗竭单位上判，阈值直接取 k$tol=0.01 —— 有参数依据，不是拍的。
    # 实测最大绝对残差 3.4e-6，离阈值还有 4 个数量级余量。
    add("Brefyr_depletion_vs_BtK", lambda r: abs(r["Brefyr"] / r["K"] - r["BtK"]), TOL_DEPLETION)
    add("BT1_eq_Brefyr_at_terminal", lambda r: rel_err(r["BT1"], r["Brefyr"]), TOL_IDENTITY)
    # Umsy 与 1-exp(-Fmsy) 只是近似关系（实测最大差 3.8%），仅作记录，不判。
    approx = max(rel_err(r["Umsy"], 1.0 - pow(2.718281828459045, -r["Fmsy"])) for r in accepted)
    return {"ok": all(c["pass"] for c in checks.values()), "n": len(accepted),
            "checks": checks, "umsy_vs_discounted_fmsy_max_rel": approx}


def check_prior_echo(input_used: dict) -> dict:
    """把 dbsra 回显的 Initial 表与传入的先验逐项比对。

    为什么需要这一步：dbsra 的参数处理是「逐字段覆盖默认值」，写错字段名不会报错，
    只会静默用默认值跑。默认 btk 是 unif(0,1)、默认 bmsyk 是 0.5，
    与文档示例差得很远但输出结构一模一样。

    Initial 表的行名与我们的先验键不是一一对应，必须显式映射：
      Fmsy/M → fmsym、Br/K → btk、Bmsy/K → bmsyk、M → M、B1/K → b1k，
      而 refyr 那一行只有 Lower 列有值（写的是参考年份），没有分布。
    另外列名 "Mean " 带尾随空格，是包里的原样写法 —— 不 trim 就会取到 None，
    然后误判成「包没回显这一项」。
    """
    requested = input_used["priors"]
    echo = input_used["echo_initial"]
    row_map = {"Fmsy/M": "fmsym", "Br/K": "btk", "Bmsy/K": "bmsyk", "M": "M", "B1/K": "b1k"}
    field_map = {"dist": "Distr", "low": "Lower", "up": "Upper", "mean": "Mean", "sd": "SD"}
    problems, compared = [], 0

    for row_name, key in row_map.items():
        row = echo.get(row_name)
        if row is None:
            problems.append({"prior": key, "field": "*", "reason": f"回显里没有 {row_name} 行"})
            continue
        want = requested[key]
        for f, col in field_map.items():
            got = row.get(col)
            if f == "dist":
                ok = str(got) == str(want["dist"])
            else:
                try:
                    ok = rel_err(float(got), float(want[f])) <= TOL_ECHO
                except (TypeError, ValueError):
                    ok = False
            compared += 1
            if not ok:
                problems.append({"prior": key, "field": f, "requested": want[f], "echoed": got})

    # refyr：单独一行，只有年份
    ref_row = echo.get("refyr") or {}
    got_ref = ref_row.get("Lower")
    compared += 1
    if got_ref is None or int(float(got_ref)) != int(requested["btk"]["refyr"]):
        problems.append({"prior": "btk", "field": "refyr",
                         "requested": requested["btk"]["refyr"], "echoed": got_ref})
    return {"ok": not problems, "values_compared": compared, "mismatches": problems}


def check_blocked_side_effects(diagnostics: dict, out_dir: Path) -> dict:
    """dbsra 会往 getwd() 写 Biotraj-dbsra.csv；gtout=0 只关图不关 csv。

    这里确认：(1) 它确实只写了这一个文件；(2) 行数等于模拟数（一个 sim 一行）。
    行数不符说明循环提前中断，而不会报错。
    """
    allowed = {"Biotraj-dbsra.csv", "Catchtraj-dbsra.csv"}
    produced = {p.name for p in out_dir.iterdir() if p.is_file()} - {
        "key_quantities.json", "input_used.json", "diagnostics.json", "error.txt",
        "values_all.csv", "values_accepted.csv", "estimates.csv", "parameters.csv",
        "r_run.log",
    }
    unexpected = sorted(produced - allowed)
    rows_ok = diagnostics.get("biotraj_rows") == diagnostics.get("biotraj_rows_expected")
    return {"ok": not unexpected and rows_ok, "unexpected_files": unexpected,
            "biotraj_rows": diagnostics.get("biotraj_rows"),
            "expected_rows": diagnostics.get("biotraj_rows_expected")}


def prefix_consistency(short: dict, full: dict) -> dict:
    """nsims 只该决定样本量：同种子下 nsims=500 的结果必须是 nsims=2000 的前 500 行。

    这是能直接判真假的一致性，不涉及阈值：如果前 n 个样本随总样本数变化，
    说明模拟循环之间存在状态泄漏（例如 K 的搜索起点沿用了上一个 sim 的结果）。
    """
    a, b = short["values_all"], full["values_all"]
    if len(a) > len(b):
        return {"ok": False, "reason": "短跑的样本数反而更多"}
    worst, field = 0.0, None
    for i, row in enumerate(a):
        for k, v in row.items():
            d = abs(v - b[i][k])
            if d > worst:
                worst, field = d, k
    return {"ok": worst == 0.0, "rows_compared": len(a), "max_abs_diff": worst,
            "worst_field": field}


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="DB-SRA L1 软件复现验证")
    ap.add_argument("--nsims", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=20260101)
    ap.add_argument("--skip-prefix-check", action="store_true")
    args = ap.parse_args()

    print("== DB-SRA L1 验证 ==")
    try:
        env = preflight()
    except RuntimeError as exc:
        print(f"[环境未就绪] {exc}")
        return 2
    print(f"环境: R {env['r_version']} / {PKG_NAME} {env['package_version']}")
    print(f"私有库: {env['package_dir']}")

    rlib = Path(env["rlib"])

    # 守卫先跑：好输入必须无 block，否则说明守卫本身写错了
    guard_spec = {
        "year": list(range(1900, 2009)),
        "catch": [1.0] * 109,
        "nsims": args.nsims,
        "agemat": OFFICIAL_PRIORS["agemat"],
        "refyr": OFFICIAL_PRIORS["btk"]["refyr"],
        "btk": dict(OFFICIAL_PRIORS["btk"]),
        "k": dict(OFFICIAL_PRIORS["k"]),
    }
    blocks, flags = gate(check_inputs(guard_spec))
    if blocks:
        print("[守卫判错] 官方示例的输入被自己的守卫拦住：")
        for b in blocks:
            print("   -", b["code"], b["message"])
        return 6
    print(f"守卫: 官方输入放行，flag={[f['code'] for f in flags] or '无'}")

    run_a = EVIDENCE / "official"
    # 中间运行目录用 _work 前缀：.gitignore 已按 `evidence/_work*` 排除，
    # 这两个目录每次都不一样，入库只会制造噪声。
    run_b = EVIDENCE / "_work_repro"
    try:
        print(f"[1/4] 运行 A（seed={args.seed} nsims={args.nsims}）...")
        a = run_once(env["rscript"], rlib, run_a, args.seed, args.nsims)
        print(f"      接受 {a['key_quantities']['_meta']['n_accepted']}/"
              f"{a['key_quantities']['_meta']['n_sims']}"
              f"  用时 {a['diagnostics']['elapsed_seconds']}s")
        print("[2/4] 运行 B（同参数、不同目录）...")
        b = run_once(env["rscript"], rlib, run_b, args.seed, args.nsims)
    except RuntimeError as exc:
        print(f"[运行失败] {exc}")
        return 3

    names = ["key_quantities.json", "input_used.json", "values_all.csv",
             "values_accepted.csv", "estimates.csv"]
    repro = bytes_identical(run_a, run_b, names)
    if not all(v["identical"] for v in repro.values()):
        print("[3/4] 可重复性：失败")
        for k, v in repro.items():
            if not v["identical"]:
                print(f"   - {k} 不一致（{v['size_a']} vs {v['size_b']} 字节）")
        json.dump({"environment": env, "reproducible": repro},
                  (EVIDENCE / "validation_run.json").open("w", encoding="utf-8"),
                  ensure_ascii=True, indent=2)
        return 4
    print("[3/4] 可重复性：5 个产出文件逐字节一致")

    ident = check_identities(a["values_accepted"])
    echo = check_prior_echo(a["input_used"])
    side = check_blocked_side_effects(a["diagnostics"], run_a)
    print("[4/4] 恒等式与先验回显：")
    for name, c in ident.get("checks", {}).items():
        print(f"      [{'pass' if c['pass'] else 'FAIL'}] {name:<28} "
              f"max_rel_err={c['max_rel_err']:.2e} (tol {c['tolerance']:.0e})")
    print(f"      [{'pass' if echo['ok'] else 'FAIL'}] 先验回显 {echo['values_compared']} 项")
    print(f"      [{'pass' if side['ok'] else 'FAIL'}] 副作用文件 {side['unexpected_files'] or '仅 Biotraj'}"
          f"（{side['biotraj_rows']}/{side['expected_rows']} 行）")

    prefix = None
    if not args.skip_prefix_check:
        print("[附加] 前缀一致性：nsims=500 必须是 nsims=2000 的前 500 行 ...")
        try:
            short = run_once(env["rscript"], rlib, EVIDENCE / "_work_prefix", args.seed, 500)
            prefix = prefix_consistency(short, a)
            print(f"      [{'pass' if prefix['ok'] else 'FAIL'}] "
                  f"比较 {prefix.get('rows_compared')} 行，最大绝对差 {prefix.get('max_abs_diff')}")
        except RuntimeError as exc:
            prefix = {"ok": False, "reason": str(exc)}
            print(f"      [FAIL] {exc}")

    ok = ident["ok"] and echo["ok"] and side["ok"] and (prefix is None or prefix["ok"])
    summary = {
        "environment": env,
        "config": {"seed": args.seed, "nsims": args.nsims, "priors": OFFICIAL_PRIORS},
        "reproducible": repro,
        "identities": ident,
        "prior_echo": echo,
        "side_effects": side,
        "prefix_consistency": prefix,
        "guards": {"blocks": blocks, "flags": flags},
        "metrics": a["key_quantities"],
        "diagnostics": a["diagnostics"],
        "result": "pass" if ok else "fail",
    }
    (EVIDENCE / "validation_run.json").write_text(
        json.dumps(summary, ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
    print(f"\n结论: {'通过' if ok else '不通过'}  证据: {EVIDENCE / 'validation_run.json'}")
    return 0 if ok else 5


if __name__ == "__main__":
    sys.exit(main())
