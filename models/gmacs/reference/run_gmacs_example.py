#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""GMACS（General Model for Assessing Crustacean Stocks）包装器。

跑的是 ADFG/NOAA 官方仓库 `testing/wtsGMACS/input_files/TannerCrab24_02`
—— 2024 年白令海 Tanner 蟹真实评估输入（224 KB 渔获/体长组成）。
本机用 ADMB 13.2 编译 `gmacs.exe`（tpl 需先与 personal.TPL 拼接，
再链 7 个 .cpp），编译方式见 models/gmacs/model.yaml。

三个实测要点：
  1. tpl 必须拼接：`gmacsbase.TPL + personal.TPL → gmacs.tpl`，
     否则 personal.TPL 里的 write_eval / 参考点函数缺失，链接期报未定义符号。
  2. `#include "include\\libgmacs.h"` 用的是**反斜杠相对路径**，
     所以编译目录下必须有 `include/` 子目录，只拷 .cpp 不够。
  3. **普通模式不输出 SSB/F 时序**。源码里那段输出挂在
     `if ( mceval_phase() ) write_eval();` 上（gmacsbase.TPL:4966），
     只有 MCMC 阶段才执行。`-nohess` 跑完能得到完整的似然分解与 .par，
     但 `mcoutSSB.rep` / `mcoutREF.rep` 会是 0 字节。本库据此只报
     「工程跑通 + 似然结构」，**不报资源状态** —— 报了就是编。

所以这份报告的口径是 software_repro：证明 GMACS 在本机能吃真实评估输入、
能收敛到官方给定的阶段上限，而不是「这个蟹资源怎么样」。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
EXE = ROOT / "external" / "gmacs" / "GMACS_tpl-cpp_code-main" / "build" / "gmacs.exe"
SRC_DIR = ROOT / "external" / "gmacs" / "GMACS_tpl-cpp_code-main" / "testing" / "wtsGMACS" / "input_files" / "TannerCrab24_02"


def fail(msg: str) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def _blocks(txt: str) -> dict[str, list[str]]:
    """按「整行只含标识符」的标签切段。GMACS 的 rep 没有 $ 前缀。"""
    lines = txt.splitlines()
    out: dict[str, list[str]] = {}
    cur = None
    for ln in lines:
        s = ln.strip()
        if s and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", s):
            cur = s
            out.setdefault(cur, [])
            continue
        if cur is not None:
            out[cur].append(s)
    return out


def _arg(name: str) -> str:
    for a in sys.argv[1:]:
        if str(a).startswith(f"--{name}="):
            return str(a).split("=", 1)[1].strip()
    return ""


def main() -> int:
    outdir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else (ROOT / "out" / "gmacs_probe")
    outdir.mkdir(parents=True, exist_ok=True)

    if not EXE.exists():
        fail(f"缺少 gmacs.exe: {EXE}（用 ADMB 13.2 编译，见 models/gmacs/model.yaml）")

    # 用户入口：--dir=<你的 GMACS 输入目录>。GMACS 的输入是 .dat/.ctl 一族按
    # 文件名互相引用的纯文本，只能整目录进去。没有 .ctl 的目录直接拒——那样
    # 它会退回内置默认值跑出一份看着正常的分析。
    user_dir = _arg("dir")
    if user_dir:
        src_dir = Path(user_dir).resolve()
        if not src_dir.is_dir():
            fail(f"--dir 要给目录（GMACS 的输入是一族文件）：{src_dir}")
        if not list(src_dir.glob("*.dat")):
            fail(f"目录里没有 .dat：{src_dir}。GMACS 的 gmacs.dat 是主控制文件，"
                 "缺了它会用内置默认配置跑，结果与你的数据无关。")
        source, origin = src_dir, f"用户数据：{src_dir}"
    else:
        if not SRC_DIR.exists():
            fail(f"缺少官方测试输入: {SRC_DIR}")
        source = SRC_DIR
        origin = "testing/wtsGMACS/input_files/TannerCrab24_02 —— 2024 年白令海 Tanner 蟹评估输入"

    # 官方输入按文件名互相引用，必须整目录拷进 run_dir
    for f in source.iterdir():
        if f.is_file():
            dst = outdir / f.name
            if not dst.exists():
                shutil.copy2(f, dst)
    if not (outdir / "gmacs.exe").exists():
        shutil.copy2(EXE, outdir / "gmacs.exe")

    # 打开发出的 SSB/招募/F 开关。这是官方提供的数据输出选项（gmacs.dat 第 11-14 行），
    # 不改模型结构；开了才有 mcout*.rep 表头（虽然普通模式下仍写不出数据，
    # 因为数据写入挂在 mceval_phase 上 —— 这点在报告里如实标注）。
    gd = outdir / "gmacs.dat"
    txt = gd.read_text(encoding="utf-8", errors="replace")
    patches = []
    for key in ("SSB", "Recruits", "Fbar"):
        new, n = re.subn(rf"^0\s*#\s*{key}\s*$", f"1 # {key}", txt, flags=re.M)
        if n:
            patches.append({"line": key, "before": f"0 # {key}", "after": f"1 # {key}",
                            "reason": "打开官方数据输出开关，用于确认输出链路（不改算法）"})
            txt = new
    gd.write_text(txt, encoding="utf-8")

    t0 = time.monotonic()
    proc = subprocess.run([str(outdir / "gmacs.exe"), "-rs", "-nox", "-nohess"],
                          cwd=str(outdir), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    elapsed = round(time.monotonic() - t0, 2)
    console = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    (outdir / "gmacs_console.log").write_text(console, encoding="utf-8", errors="replace")

    rep = outdir / "gmacs.rep"
    if not rep.exists() or rep.stat().st_size == 0:
        fail(f"GMACS 未产出 gmacs.rep（exit={proc.returncode}）\n{console[-1500:]}")

    rt = re.search(r"--Runtime:\s*(\d+) hours, (\d+) minutes, (\d+) seconds", console)
    nfe = re.search(r"--Number of function evaluations:\s*(\d+)", console)
    blocks = _blocks(rep.read_text(encoding="utf-8", errors="replace"))

    def first_num(tag: str) -> float | None:
        for s in blocks.get(tag, [])[:3]:
            for tok in s.split():
                try:
                    return float(tok)
                except ValueError:
                    continue
        return None

    def vec(tag: str) -> list[float]:
        vals: list[float] = []
        for s in blocks.get(tag, [])[:2]:
            for tok in s.split():
                try:
                    vals.append(float(tok))
                except ValueError:
                    pass
        return vals

    like = {}
    for tag in ("Catches_like", "Index_like", "Size_comp_like", "Recruit_pen",
                "Growth_like", "MeanF_pen", "Rec_dev", "Sex_ratio"):
        v = vec(tag)
        if v:
            like[tag] = round(sum(v), 2)

    report = {
        "model": "GMACS (General Model for Assessing Crustacean Stocks)",
        "version": "v2.10.01 源码编译（gmacsbase.TPL + personal.TPL + 7 个 .cpp）",
        "engine": "ADMB 13.2 + Rtools45 g++14（静态链接 libadmb-contrib）",
        "dataset": origin,
        "input_from_user": bool(user_dir),
        "elapsed_sec": elapsed,
        "runtime_text": (
            f"{rt.group(1)}h{rt.group(2)}m{rt.group(3)}s" if rt else None),
        "convergence": {
            "function_evaluations": int(nfe.group(1)) if nfe else None,
            "stopped_by": "gmacs.dat 的 Maximum phase = 10（官方示例设定）",
            "hessian": "未跑（-nohess，官方 zz_run_win.bat 的默认方式）",
        },
        "reference_points": {
            "spr_rbar": first_num("spr_rbar"),
            "proj_rbar": first_num("proj_rbar"),
            "spr_cofl_ret": first_num("spr_cofl_ret"),
            "spr_fofl": first_num("spr_fofl"),
            "data_years": vec("spr_syr") + vec("spr_nyr"),
        },
        "neg_log_likelihood": like,
        "nll_total": round(sum(like.values()), 2),
        "not_available": {
            "ssb_timeseries": "GMACS 把 SSB/F 时序输出挂在 mceval_phase() 上（gmacsbase.TPL:4966），"
                              "普通模式不写；mcoutSSB.rep 为 0 字节。要拿到需跑 MCMC，本轮未跑。",
            "depletion": "同上，依赖 SSB 时序。",
        },
        "patches": patches,
        "_artifacts": sorted(p.name for p in outdir.iterdir()
                             if p.is_file() and p.suffix in (".rep", ".par")),
    }
    (outdir / "gmacs_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"ok {elapsed}s  nfe={report['convergence']['function_evaluations']}  "
          f"nll={report['nll_total']}  years={report['reference_points']['data_years']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
