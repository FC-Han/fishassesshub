#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""AMAK（Assessment Model for Alaska）包装器：跑 AFSC 官方 2022 年 Atka 鲭鱼评估配置。

为什么用预编译 + 官方 ctl，而不是「装个包」：
  AMAK 是 ADMB 的 TPL，官方分发形态就是 `amak.tpl` + 一组 `.ctl`/`.dat`。
  本机已用 ADMB 13.2 编出 `amak.exe`（见 tools/build_admb_models.md），
  这里只负责「把官方评估跑起来 + 把结论从 .rep 里取出来」，不改任何算法。

四个实测坑，都是「不看就踩」的那种：
  1. `amak.exe` 不经参数指定控制文件时默认读 `amak.dat`；官方的批处理是
     `amak -ind <mod>.ctl`。两条路都通，但 `.ctl` 内容必须与 tpl 版本配对。
  2. **仓库里的 tpl 与 ctl 不同步**：`src/amak.tpl`(218787 B) 实际配套
     `examples/atka/2022/mod22/amak1.dat`；而 `examples/atka/mod1.1.ctl` 是 2014 年的，
     配它会从 SrType 之后就开始错位，最后哨兵 `test != 123456789` 报
     "Control file not read in correctly..."。选错组合时症状离原因很远。
  3. ctl 第一行是**相对上一级目录**的数据文件名（`../am2022.dat`），
     所以 run_dir 内部必须保留 `mod22/` + 上一级数据文件这层结构。
  4. `src/amak.dat` 不是可跑配置，是 TPL 的自检输入（指向 examples/atka/am2013mod1.dat）。

报告取值：
  · `$B100` / `$repl_SSB` / `$repl_yld` —— 平衡态参考点（B0 类、SSB0 类、MSY）
  · `$TotBiom` —— `year totbiom sd lb ub`（tpl 第 5076 行原样定义）
  · `$TotF` —— 年 × 年龄的瞬时捕捞率矩阵
  刻意**不**报 depletion：B100 与 totbiom 的口径不同（前者是可捕平衡生物量），
  相除会得到一个看起来精确、实际无意义的比值。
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
EXE = ROOT / "external" / "amak" / "src" / "amak.exe"
CTL = ROOT / "external" / "amak" / "examples" / "atka" / "2022" / "mod22" / "amak1.dat"
DATA = ROOT / "external" / "amak" / "examples" / "atka" / "2022" / "am2022.dat"


def fail(msg: str) -> None:
    print(msg, file=sys.stderr)
    raise SystemExit(1)


def _num(s: str) -> float | None:
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def parse_rep(path: Path) -> dict:
    txt = path.read_text(encoding="utf-8", errors="replace")
    lines = txt.splitlines()
    out: dict = {}

    # 单值段
    for key, name in (("$B100", "b100"), ("$repl_SSB", "ssb0_ref"),
                      ("$repl_yld", "msy"), ("$phizero", "phizero")):
        for i, ln in enumerate(lines):
            if ln.strip() == key:
                v = _num(lines[i + 1].split()[0]) if i + 1 < len(lines) else None
                if v is not None:
                    out[name] = v
                break

    def block(tag: str) -> list[list[str]]:
        for i, ln in enumerate(lines):
            if ln.strip() == tag:
                rows = []
                for ln2 in lines[i + 1:]:
                    s = ln2.strip()
                    if not s:
                        continue
                    if s.startswith("$"):
                        break
                    rows.append(s.split())
                return rows
        return []

    # 总生物量时序：year totbiom sd lb ub
    rows = block("$TotBiom")
    bio = []
    for r in rows:
        if len(r) >= 2:
            y, v = _num(r[0]), _num(r[1])
            if y and v is not None:
                bio.append({"year": int(y), "total_biomass": v,
                            "sd": _num(r[2]) if len(r) > 2 else None,
                            "lb": _num(r[3]) if len(r) > 3 else None,
                            "ub": _num(r[4]) if len(r) > 4 else None})
    if bio:
        last = bio[-1]
        out["last_year"] = last["year"]
        out["total_biomass"] = round(last["total_biomass"], 1)
        if last.get("lb") is not None:
            out["total_biomass_ci"] = [round(last["lb"], 1), round(last["ub"], 1)]
        peak = max(bio, key=lambda d: d["total_biomass"])
        out["biomass_peak"] = round(peak["total_biomass"], 1)
        out["biomass_peak_year"] = peak["year"]
        if len(bio) >= 11 and bio[-11]["total_biomass"]:
            out["biomass_change_last10y_pct"] = round(
                100.0 * (last["total_biomass"] - bio[-11]["total_biomass"])
                / bio[-11]["total_biomass"], 1)

    # 瞬时捕捞率矩阵：每年一行，按年龄
    frows = []
    for r in block("$TotF"):
        vals = [_num(x) for x in r]
        vals = [v for v in vals if v is not None]
        if vals:
            frows.append(vals)
    if frows and bio:
        # $TotF 与 $TotBiom 同起点（styr），所以行号对齐
        last_f = frows[len(bio) - 1] if len(frows) >= len(bio) else frows[-1]
        out["f_by_age_last_year"] = [round(v, 4) for v in last_f]
        out["f_max_at_age_last_year"] = round(max(last_f), 4)
        out["f_sum_last_year"] = round(sum(last_f), 4)
        yrs = [d["year"] for d in bio][-len(frows):]
        fsel = []
        if len(frows) >= 11:
            fsel = [{"year": yrs[i] if i < len(yrs) else None,
                     "f_max": round(max(frows[i]), 4)} for i in range(len(frows) - 11, len(frows))]
            out["_f_max_recent"] = fsel

    out["_biomass_series"] = bio
    return out


def _arg(name: str) -> str:
    for a in sys.argv[1:]:
        if str(a).startswith(f"--{name}="):
            return str(a).split("=", 1)[1].strip()
    return ""


def _ctl_data_name(ctl: Path) -> str:
    """控制文件第一行 = 数据文件名（官方写法是 `../am2022.dat`）。

    这一行是 AMAK 的硬契约：它按 cwd（= ctl 所在目录）解析，所以数据文件
    必须落在它指的位置。用户自己交上来的目录里，数据往往就在 ctl 旁边，
    得按这一行把它摆对，否则 exe 报的是「找不到文件」，看起来像数据坏了。
    """
    for ln in ctl.read_text(encoding="utf-8", errors="replace").splitlines():
        s = ln.strip()
        if s and not s.startswith("#"):
            return s
    return ""


def stage_user_dir(src_dir: Path, work: Path) -> Path:
    """把你的 AMAK 输入摆成 exe 认的布局，返回 ctl 的来源文件。

    认 ctl 的办法不看文件名（官方的叫 amak1.dat，不叫 amak.dat）：看它第一行
    是不是指向一份真实存在的数据文件。名字不可靠，内容可靠。
    """
    files = [p for p in src_dir.rglob("*") if p.is_file()
             and p.suffix.lower() in (".dat", ".ctl")]
    ctls: list[tuple[Path, str, Path]] = []
    for p in files:
        ref = _ctl_data_name(p)
        if not ref:
            continue
        name = Path(ref).name
        # 数据文件与 ctl 同目录，或按 ref 的相对写法在上一级
        cand = [p.parent / ref, p.parent / name, p.parent.parent / name]
        hit = next((c for c in cand if c.exists() and c.resolve() != p.resolve()), None)
        if hit is not None:
            ctls.append((p, ref, hit))
    if not ctls:
        fail(f"在 {src_dir} 里没找到 AMAK 的控制文件。判据是「第一行写着数据文件名」，"
             f"看了 {len(files)} 份 .dat/.ctl 都不像。")
    if len(ctls) > 1:
        # 多份时只接受文件名就叫 amak.dat 的那一份
        named = [c for c in ctls if c[0].name.lower() == "amak.dat"]
        if len(named) != 1:
            fail("目录里有 %d 份像控制文件：%s。请只指向其中一套（--dir=<那一套>）。"
                 % (len(ctls), "、".join(str(c[0].relative_to(src_dir)) for c in ctls)))
        ctls = named
    ctl, ref, data = ctls[0]
    dst = (work / ref).resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(data, dst)
    shutil.copy2(ctl, work / "amak.dat")
    return ctl


def main() -> int:
    outdir = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else (ROOT / "out" / "amak_probe")
    work = outdir / "mod22"
    work.mkdir(parents=True, exist_ok=True)

    user_dir = _arg("dir")
    if not EXE.exists():
        fail(f"缺少 amak.exe: {EXE}")
    if not (work / "amak.exe").exists():
        shutil.copy2(EXE, work / "amak.exe")
    if user_dir:
        src_dir = Path(user_dir).resolve()
        if not src_dir.is_dir():
            fail(f"--dir 要给目录（AMAK 的输入是 ctl + dat 两份文件）：{src_dir}")
        origin = f"用户数据：{stage_user_dir(src_dir, work)}"
    else:
        for src, dst in ((CTL, work / "amak.dat"), (DATA, outdir / "am2022.dat")):
            if not src.exists():
                fail(f"缺少官方文件: {src}")
            shutil.copy2(src, dst)
        origin = "examples/atka/2022 —— am2022.dat + mod22/amak1.dat（AFSC 官方评估输入）"

    t0 = time.monotonic()
    proc = subprocess.run([str(work / "amak.exe"), "-nox", "-iprint", "100"],
                          cwd=str(work), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    elapsed = round(time.monotonic() - t0, 2)
    console = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    (outdir / "amak_console.log").write_text(console, encoding="utf-8", errors="replace")

    rep = work / "amak.rep"
    cor = work / "amak.cor"
    if "Control file not read in correctly" in console:
        fail("AMAK 控制文件与 TPL 版本不匹配（哨兵 test != 123456789）。"
             "本库锁定的组合是 src/amak.tpl + 2022/mod22/amak1.dat，换组合需重新对齐。")
    if not rep.exists() or rep.stat().st_size == 0:
        fail(f"AMAK 未产出 amak.rep（exit={proc.returncode}）\n{console[-1200:]}")

    m = re.search(r"Inverting Hessian \((\d+) variables\).*?done", console, re.S)
    n_par = int(m.group(1)) if m else None
    hess_ok = ("Inverting Hessian" in console and "done" in console.split("Inverting Hessian")[-1][:200]
               and cor.exists() and cor.stat().st_size > 1000)

    parsed = parse_rep(rep)
    report = {
        "model": "AMAK (Assessment Model for Alaska)",
        "version": "Model_16.0b（AFSC 2022 年 Atka 鲭鱼评估配置）",
        "engine": f"ADMB 13.2 编译的 amak.exe（{n_par or '?'} 个参数）",
        "dataset": origin,
        "input_from_user": bool(user_dir),
        "elapsed_sec": elapsed,
        "convergence": {
            "hessian_inverted": bool(hess_ok),
            "n_parameters": n_par,
            "parameter_std_written": (work / "amak.std").exists(),
        },
        "reference_points": {
            "B100": parsed.get("b100"),
            "SSB0_like": parsed.get("ssb0_ref"),
            "MSY": parsed.get("msy"),
        },
    }
    # 参考点已在 reference_points 里归位，顶层不要再摊一遍同名键，
    # 否则报表会出现「B100」与「reference_points.B100」两条一样的量。
    _skip = {"b100", "ssb0_ref", "msy", "phizero"}
    report.update({k: v for k, v in parsed.items() if k not in report and k not in _skip})
    report["_artifacts"] = sorted(p.name for p in work.iterdir()
                                  if p.is_file() and p.suffix in (".rep", ".par", ".std", ".cor"))
    (outdir / "amak_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"ok {elapsed}s  B100={report['reference_points'].get('B100')}  "
          f"MSY={report['reference_points'].get('MSY')}  "
          f"biomass({report.get('last_year')})={report.get('total_biomass')}  "
          f"pars={n_par}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
