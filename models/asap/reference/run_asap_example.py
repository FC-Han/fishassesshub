#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ASAP 3.0 官方预编译可执行文件的无交互包装器。

为什么是「包装一个 exe」而不是「装个包」：
  ASAP 是 ADMB 编译出来的独立程序，NOAA 的分发形态就是 `setup.exe`（Inno Setup）。
  我们不需要安装 —— 用 innoextract 解出 `ASAP3.exe` 与官方示例 `Simple.dat`
  就能跑（与 SS3 用预编译二进制同一个思路：跑官方发布形态，不改算法）。

两个实测到的坑，都写在这里免得下次重踩：
  1. `ASAP3.exe xxx.dat` 会**忽略命令行参数**，硬找工作目录下的 `asap3.dat`。
     传什么文件名都报 "Error trying to open data input file ...\\asap3.dat"。
     所以唯一正确的调用方式是：把输入命名为 asap3.dat，再直接跑 exe。
     更坑的是：这个「工作目录」不是进程 cwd，而是 **exe 自身所在目录**
     ——把 cwd 设成 run_dir、exe 留在 external/ 下，它照样去 external/ 找 dat。
     因此 exe 必须拷进 run_dir，与 asap3.dat 并列。顺带的好处是每个 run_dir
     自包含，事后能原样重跑。
  2. exe 的所有产物（.rep/.par/.cor/.std）都写在**当前工作目录**。
     调度层已经把 cwd 设成 run_dir，所以这里不能再 setwd 到别处，
     否则报告会落在 run_dir 之外，上层「退出码 0 却找不到产物」。

产物解析：asap3.rep 是纯文本，按章节标题切块。
  · `Biomass Time Series` 段：Year, TotJan1B, SSB, ExploitableB
  · `Average F for ages a to b` 段：year unweighted Nweighted Bweighted
  这两块足够回答「存量多少、捕捞压力多大、这些年怎么变的」。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXE = ROOT / "external" / "asap" / "app" / "app" / "ASAP3.exe"
EXAMPLE = ROOT / "external" / "asap" / "app" / "app" / "Example" / "Simple.dat"


def fail(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(code)


def parse_rep(path: Path) -> dict:
    txt = path.read_text(encoding="utf-8", errors="replace")
    lines = txt.splitlines()
    out: dict = {}

    m = re.search(r"obj_fun\s*=\s*([-\d.eE+]+)", txt)
    if m:
        out["objective_function"] = float(m.group(1))

    def block_after(header: str) -> list[str]:
        for i, ln in enumerate(lines):
            if ln.strip().startswith(header):
                rows = []
                for ln2 in lines[i + 1:]:
                    s = ln2.strip()
                    if not s:
                        if rows:
                            break
                        continue
                    if re.match(r"^-?\d", s) or re.match(r"^Year", s, re.I):
                        rows.append(s)
                    elif rows:
                        break
                return rows
        return []

    # ---- 生物量时序 ----
    rows = block_after("Year, TotJan1B, SSB, ExploitableB")
    bio = []
    for r in rows:
        p = r.replace(",", " ").split()
        if len(p) >= 4:
            try:
                bio.append({"year": int(float(p[0])), "jan1_biomass": float(p[1]),
                            "ssb": float(p[2]), "exploitable_biomass": float(p[3])})
            except ValueError:
                continue
    if bio:
        last = bio[-1]
        out["last_year"] = last["year"]
        out["ssb"] = round(last["ssb"], 3)
        out["jan1_biomass"] = round(last["jan1_biomass"], 3)
        out["exploitable_biomass"] = round(last["exploitable_biomass"], 3)
        peak = max(bio, key=lambda d: d["ssb"])
        out["ssb_peak"] = round(peak["ssb"], 3)
        out["ssb_peak_year"] = peak["year"]
        out["ssb_vs_peak_pct"] = round(100.0 * last["ssb"] / peak["ssb"], 1)
        out["ssb_change_last10y_pct"] = (
            round(100.0 * (last["ssb"] - bio[-11]["ssb"]) / bio[-11]["ssb"], 1)
            if len(bio) >= 11 and bio[-11]["ssb"] else None
        )

    # ---- 平均 F ----
    for i, ln in enumerate(lines):
        mh = re.match(r"Average F for ages (\d+) to (\d+)", ln.strip())
        if mh:
            out["f_ages"] = f"{mh.group(1)}-{mh.group(2)}"
            f = []
            for ln2 in lines[i + 3:]:
                s = ln2.strip()
                if not s:
                    break
                p = s.split()
                if len(p) >= 2 and re.match(r"^\d{4}$", p[0]):
                    try:
                        f.append({"year": int(p[0]), "f": float(p[1])})
                    except ValueError:
                        pass
                elif f:
                    break
            if f:
                out["f_last_year"] = round(f[-1]["f"], 4)
                out["f_max"] = round(max(x["f"] for x in f), 4)
                out["f_max_year"] = max(f, key=lambda d: d["f"])["year"]
                out["f_change_last10y_pct"] = (
                    round(100.0 * (f[-1]["f"] - f[-11]["f"]) / f[-11]["f"], 1)
                    if len(f) >= 11 and f[-11]["f"] else None
                )
            break

    # 明细时序用下划线开头：适配器的结论量摊平会跳过 `_` 前缀的键，
    # 这样「20 年的逐值」留档可查，但不会把第一屏挤满。
    out["_biomass_series"] = bio
    return out


def _arg(name: str) -> str:
    """取 `--name=value`。空串表示没给。"""
    for a in sys.argv[1:]:
        if str(a).startswith(f"--{name}="):
            return str(a).split("=", 1)[1].strip()
    return ""


def pick_user_dat(path: Path) -> Path:
    """用户交的是一份 .dat，或者一个装着 .dat 的目录。

    为什么允许目录：ASAP 的常见用法是把 asap3.dat 和一堆 .rep/.par 放在同一个
    运行目录里，用户多半直接指那个目录。目录里有多份 .dat 时**不挑**——
    挑错文件不会跑挂，只会安静地给出另一份数据的评估。宁可让他说清是哪一份。
    """
    if path.is_file():
        return path
    dats = sorted(p for p in path.glob("*.dat") if p.is_file())
    if len(dats) == 1:
        return dats[0]
    if not dats:
        fail(f"目录里没有 .dat：{path}")
    fail("目录里有 %d 份 .dat，不知道该跑哪一份：%s\n"
         "——直接用文件（--dat=<某一份>.dat）指定。" %
         (len(dats), "、".join(p.name for p in dats)))
    raise AssertionError  # fail() 已退出，仅为类型收敛


def main() -> int:
    outdir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else (ROOT / "out" / "asap_probe")
    outdir.mkdir(parents=True, exist_ok=True)

    if not EXE.exists():
        fail(f"找不到 ASAP3.exe: {EXE}\n"
             "（应来自 https://github.com/nmfs-ost/fit-binaries 的 ASAPV30.zip，"
             "用 tools/innoextract/innoextract.exe -e 解包到 external/asap/app）")

    # 用户入口：给了 --dat= 就跑他的文件，没给才跑包内示例。
    # 两条路后面完全一样——同一套 exe、同一份解析，差别只在数据是谁的。
    user_dat = _arg("dat")
    if user_dat:
        src = Path(user_dat).resolve()
        if not src.exists():
            fail(f"找不到你给的数据：{src}")
        source = pick_user_dat(src)
        origin = f"用户数据：{source}"
    else:
        if not EXAMPLE.exists():
            fail(f"找不到官方示例数据: {EXAMPLE}")
        source, origin = EXAMPLE, "Simple.dat —— ASAP3 官方安装包自带示例（20 年、2 个丰度指数）"

    # 契约 1：输入必须叫 asap3.dat，且必须与 exe 同目录
    dat = outdir / "asap3.dat"
    shutil.copy2(source, dat)
    exe = outdir / "asap3.exe"
    if not exe.exists():
        shutil.copy2(EXE, exe)

    t0 = time.monotonic()
    proc = subprocess.run([str(exe)], cwd=str(outdir), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=1800)
    elapsed = round(time.monotonic() - t0, 2)
    (outdir / "asap_console.log").write_text(
        (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else ""),
        encoding="utf-8", errors="replace")

    rep = outdir / "asap3.rep"
    if proc.returncode != 0 or not rep.exists() or rep.stat().st_size == 0:
        fail(f"ASAP3 失败（exit={proc.returncode}，rep_exists={rep.exists()}）\n"
             f"{(proc.stdout or '')[-1200:]}")

    parsed = parse_rep(rep)

    # 收敛证据：ADMB 的 Hessian 是否走完。走完会写 asap3.cor 与 asap3.eva；
    # 中途失败时这两个文件为空或缺失 —— 这是最直接、不靠猜的判据。
    cor = outdir / "asap3.cor"
    std = outdir / "asap3.std"
    hess_ok = cor.exists() and cor.stat().st_size > 1000
    std_ok = std.exists() and std.stat().st_size > 100
    console = proc.stdout or ""
    rows_done = len(re.findall(r"Estimating row \d+ out of \d+ for hessian", console))
    rows_total = 0
    mrows = re.search(r"Estimating row \d+ out of (\d+) for hessian", console)
    if mrows:
        rows_total = int(mrows.group(1))

    report = {
        "model": "ASAP (Age Structured Assessment Program)",
        "version": "3.0",
        "engine": "ADMB 预编译二进制（ASAP3.exe，NOAA nmfs-ost/fit-binaries）",
        "dataset": origin,
        # 口径标记：这份报告说的是「你的数据」还是「包内示例」。
        # 下游报表据此决定能不能把数字当结论引用——两者的可信度差一个量级。
        "input_from_user": bool(user_dat),
        "elapsed_sec": elapsed,
        "convergence": {
            "hessian_completed": hess_ok,
            "hessian_rows_done": rows_done,
            "hessian_rows_total": rows_total,
            "parameter_std_written": std_ok,
        },
        "diagnostics": {
            "ssb_positive": (parsed.get("ssb") or 0) > 0,
            "f_non_negative": (parsed.get("f_last_year") or 0) >= 0,
        },
    }
    report.update(parsed)
    report["_artifacts"] = sorted(p.name for p in outdir.iterdir() if p.is_file())

    (outdir / "asap_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"ok {elapsed}s  obj_fun={report.get('objective_function')}  "
          f"SSB({report.get('last_year')})={report.get('ssb')}  "
          f"F({report.get('f_ages')})={report.get('f_last_year')}  "
          f"hessian={rows_done}/{rows_total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
