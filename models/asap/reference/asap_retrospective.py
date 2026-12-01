#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ASAP 回溯一致性（Mohn's rho）——调用官方自带的 `ASAPRETRO.exe`。

为什么不用自己截断 dat：
  ASAP 的输入是固定格式的多段矩阵，截掉终端年要同步改「年数」以及
  catch / index / 年龄组成 / 选择性 / 权重等每一段的列数。手写截断器
  等于重新实现一遍 ASAP 的输入解析，错一处就静默错位。
  官方安装包里本来就有 `ASAPRETRO.exe`，它做的就是这件事。

参数语义（实测，不是从文档抄的）：
  `ASAPRETRO.exe <dat> <lastyear>`
  - 第二个参数是**回溯到的最后一年**，不是「剥几层」。
    传 2005 → 只跑 1 次（基准本身）；传 2001 → 跑 5 次（2005…2001）。
  - 输出 `asap3_000.rep`（基准）、`asap3_001.rep` … 每次剥掉一个终端年。
  - `asap3.rts` 头部会写 `N - Number of Retrospective Iterations` 与
    `Y - Last Year in Retrospective`，可以用来核对参数有没有传对。
  - exe 仍然只认工作目录下的 `asap3.dat`（与 ASAP3.exe 同一个毛病），
    所以这里也把输入复制成 `asap3.dat`，并让 cwd = 运行目录。

Mohn's rho：
  rho = mean_k [ (X_peel_k(T-k) - X_base(T-k)) / X_base(T-k) ]
  即每次剥掉终端年后，对「同一历史年份」的估计相对基准的偏差，取平均。
  这里对 SSB 与 7–10 龄平均 F 各算一个。|rho| < 0.2 视为可接受
  （与 validation.yaml 的 pass_criteria 一致；不同机构阈值略有差异，
  0.2 是常见的一个宽松界限，不是普适标准）。
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "external" / "asap" / "app" / "app"
ASAP = APP / "ASAP3.exe"
RETRO = APP / "ASAPRETRO.exe"
DEFAULT_DAT = APP / "Example" / "Simple.dat"

THRESHOLD = 0.2


def fail(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(code)


def dat_years(path: Path) -> tuple[int, int]:
    """从 dat 里读 (first_year, n_years)。只认紧跟在标题后的第一个整数。"""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    got: dict[str, int] = {}
    for i, line in enumerate(lines):
        key = line.strip().lstrip("#").strip().lower()
        if key in ("number of years", "first year"):
            for nxt in lines[i + 1:]:
                s = nxt.strip()
                if not s or s.startswith("#"):
                    continue
                try:
                    got["n_years" if "years" in key else "first_year"] = int(float(s.split()[0]))
                except ValueError:
                    pass
                break
    if set(got) != {"n_years", "first_year"}:
        fail(f"无法从 {path.name} 解析年份范围：{got}")
    return got["first_year"], got["n_years"]


def _table(path: Path, header_prefix: str, needle: str | None = None) -> dict[int, list[float]]:
    """读「表头 + 年份行 + 空行结束」的定长表。

    needle 用来区分同以 "year" 开头的两张表：生物量表头是
    `Year, TotJan1B, SSB, ExploitableB`，F 表头是
    `year    unweighted   Nweighted    Bweighted`。只按 "year" 前缀会先命中前者。
    """
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines):
        low = line.strip().lower()
        if low.startswith(header_prefix.lower()) and (needle is None or needle in low):
            out: dict[int, list[float]] = {}
            for row in lines[i + 1:]:
                s = row.strip()
                if not s:
                    break
                parts = s.split()
                if len(parts) >= 2 and re.fullmatch(r"\d{4}", parts[0]):
                    try:
                        out[int(parts[0])] = [float(x) for x in parts[1:]]
                    except ValueError:
                        continue
                elif out:
                    break
            return out
    return {}


def parse_rep(path: Path) -> tuple[dict[int, float], dict[int, float]]:
    ssb_raw = _table(path, "Year, TotJan1B, SSB, ExploitableB")
    f_raw = _table(path, "year", needle="unweighted")
    return (
        {y: v[1] for y, v in ssb_raw.items() if len(v) >= 2},
        {y: v[0] for y, v in f_raw.items() if v},
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ASAP 回溯一致性（Mohn's rho）")
    ap.add_argument("outdir", nargs="?", default=str(ROOT / "out" / "asap_retro"))
    ap.add_argument("--dat", default=str(DEFAULT_DAT), help="输入 dat，默认官方 Example/Simple.dat")
    ap.add_argument("--peels", type=int, default=5, help="剥掉的终端年数，默认 5")
    ap.add_argument("--timeout", type=int, default=900)
    args = ap.parse_args(argv)

    if not ASAP.exists() or not RETRO.exists():
        fail(f"缺少 ASAP 可执行文件：{ASAP} / {RETRO}")
    dat = Path(args.dat)
    if not dat.exists():
        fail(f"找不到输入 dat：{dat}")

    outdir = Path(args.outdir).resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    first_year, n_years = dat_years(dat)
    last_year = first_year + n_years - 1

    peels = max(1, min(args.peels, n_years - 2))
    retro_to = last_year - peels
    if retro_to < first_year + 1:
        fail(f"回溯 {peels} 年会把序列截到 {retro_to}，早于可用范围 {first_year}–{last_year}")

    # 每次重跑前清掉上次的产物，避免把上一轮的 asap3_00x.rep 混进来
    for p in outdir.glob("asap3_*.rep"):
        p.unlink()
    for name in ("asap3.rts", "retro.log"):
        p = outdir / name
        if p.exists():
            p.unlink()

    for exe in (ASAP, RETRO):
        shutil.copy2(exe, outdir / exe.name)
    work_dat = outdir / "asap3.dat"
    shutil.copy2(dat, work_dat)

    started = time.time()
    proc = subprocess.run(
        [str(outdir / RETRO.name), "asap3.dat", str(retro_to)],
        cwd=str(outdir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=args.timeout,
    )
    elapsed = round(time.time() - started, 2)
    (outdir / "retro.log").write_text(
        (proc.stdout or "") + ("\n[stderr]\n" + proc.stderr if proc.stderr else ""),
        encoding="utf-8",
    )

    base_ssb, base_f = parse_rep(outdir / "asap3_000.rep")
    if not base_ssb:
        fail(f"基准运行没有可解析的 asap3_000.rep（退出码 {proc.returncode}），见 {outdir/'retro.log'}")

    rows: list[dict] = []
    missing: list[int] = []
    for k in range(1, peels + 1):
        rep = outdir / f"asap3_{k:03d}.rep"
        year = last_year - k
        if not rep.exists():
            missing.append(k)
            continue
        ssb, f = parse_rep(rep)
        if year not in ssb or year not in base_ssb:
            missing.append(k)
            continue
        ssb_rel = (ssb[year] - base_ssb[year]) / base_ssb[year]
        row = {
            "peel": k,
            "last_year": year,
            "ssb": round(ssb[year], 4),
            "ssb_base": round(base_ssb[year], 4),
            "ssb_rel": round(ssb_rel, 6),
        }
        if year in f and year in base_f and base_f[year] != 0:
            f_rel = (f[year] - base_f[year]) / base_f[year]
            row.update({
                "f": round(f[year], 6),
                "f_base": round(base_f[year], 6),
                "f_rel": round(f_rel, 6),
            })
        rows.append(row)

    if len(rows) < 2:
        fail(f"可用的回溯层数不足（{len(rows)} 层），无法计算 Mohn's rho；缺失层 {missing}")

    rho_ssb = sum(r["ssb_rel"] for r in rows) / len(rows)
    f_rows = [r for r in rows if "f_rel" in r]
    rho_f = sum(r["f_rel"] for r in f_rows) / len(f_rows) if f_rows else None

    result = {
        "model": "asap",
        "software": "ASAPRETRO.exe（ASAP 3.0 官方包自带）",
        "input": str(dat),
        "first_year": first_year,
        "last_year_in_model": last_year,
        "last_year_in_retrospective": retro_to,
        "peels_requested": peels,
        "peels_completed": len(rows),
        "missing_peels": missing,
        "runtime_seconds": elapsed,
        "returncode": proc.returncode,
        "peels": rows,
        "mohn_rho": {
            "ssb": round(rho_ssb, 6),
            "f": round(rho_f, 6) if rho_f is not None else None,
        },
        "acceptance": {
            "threshold_abs": THRESHOLD,
            "ssb": "pass" if abs(rho_ssb) < THRESHOLD else "fail",
            "f": "pass" if rho_f is not None and abs(rho_f) < THRESHOLD else (
                "not_available" if rho_f is None else "fail"
            ),
        },
        "notes": [
            "第二个参数是回溯到的最后一年，不是层数：传 last_year - N 会跑 N+1 次（含基准）。",
            "rho 只用每次回溯的终端年与基准同一年比较，不是比较各自的终端年。",
            "|rho| < 0.2 是常见的宽松界限，不是普适标准；跨模型比较前先看阈值来源。",
        ],
    }

    out_json = outdir / "asap_retrospective.json"
    out_json.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"ASAP 回溯：{len(rows)} 层，{elapsed:.1f} s")
    for r in rows:
        print(
            f"  剥到 {r['last_year']}：SSB {r['ssb']:.2f}（基准 {r['ssb_base']:.2f}，"
            f"{r['ssb_rel']:+.1%}）"
            + (f"；F {r['f']:.4f}（{r['f_rel']:+.1%}）" if "f_rel" in r else "")
        )
    print(f"  Mohn's rho：SSB {rho_ssb:+.4f}，F " + (f"{rho_f:+.4f}" if rho_f is not None else "n/a"))
    print(f"  判定（|rho| < {THRESHOLD}）：SSB {result['acceptance']['ssb']}，F {result['acceptance']['f']}")
    print(f"  明细：{out_json}")
    if missing:
        print(f"  注意：缺失 {missing} 层，rho 只用完成的层计算。", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
