"""CASAL2 官方示例的可复现运行脚本。

为什么只跑官方示例、不写通用适配器：
CASAL2 的输入不是一个 CSV，而是四个互相引用的 DSL 文件（population / observation /
reports / estimation）。「用 CSV 生成这四份配置」等于替调用方决定年龄结构、选择性形式、
渔具划分与观测误差模型——那是建模，不是适配。所以本脚本的定位是**复现官方示例**，
证明「本机二进制能读配置、能估参数、能出 SSB 与 Hessian」，把接入具体资源的工作
留给建模者。

一个必须记录的坑：官方 zip 里的 Examples/Simple/config/estimation.csl2 第 137-138 行
把 profile 的上下界写反了（upper_bound 10000、lower_bound 100000）。v26.06 会在解析期
直接报错「lower_bound value (100000) is invalid. Must be less than upper_bound (10000)」。
这是发布包的笔误，不是本机环境问题——脚本里按「B0 落在 1e4~1e5 之间」的意图交换两行，
并把这次改动写进产物的 `patches` 字段，避免以后有人以为是 CASAL2 的行为。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ZIP = Path(r"G:\assess\casal\Casal2_Win64.zip")
# 输出目录：argv[1] 优先（调度层会传本次专用的 run_dir），缺省退回原来的固定目录，
# 这样手工跑旧命令和调度跑共用同一份代码。
OUT = (Path(sys.argv[1]).resolve() if len(sys.argv) > 1
       else Path(r"G:\assess\out\casal2"))
WORK = OUT / "work"


def prepare() -> Path:
    """解压只做一次；示例目录复制成可写副本，原件不动。"""
    if not WORK.exists():
        WORK.mkdir(parents=True)
        with zipfile.ZipFile(ZIP) as zf:
            zf.extractall(WORK)
    exe = WORK / "Casal2" / "casal2.exe"
    if not exe.exists():
        raise SystemExit(f"解压后找不到 {exe}")
    return exe


def patch_bounds(cfg_dir: Path) -> list[dict]:
    """修 profile 的上下界笔误。返回改动记录，写进产物。"""
    est = cfg_dir / "estimation.csl2"
    text = est.read_text(encoding="utf-8")
    bad = "upper_bound 10000\nlower_bound 100000"
    if bad not in text:
        return []
    fixed = "upper_bound 100000\nlower_bound 10000"
    est.write_text(text.replace(bad, fixed), encoding="utf-8")
    return [{
        "file": "config/estimation.csl2",
        "before": "upper_bound 10000 / lower_bound 100000（下界大于上界，v26.06 直接拒绝）",
        "after": "upper_bound 100000 / lower_bound 10000",
        "reason": "官方发布包的笔误；按「B0 在 1e4~1e5 之间」的意图交换，不改变 profile 的范围",
    }]


def parse_estimate(text: str) -> list[dict]:
    """解析 *estimate_value[summary] 的两行：表头 + 数值。"""
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("*estimate_value[summary]"):
            names = lines[i + 2].split()
            values = lines[i + 3].split()
            out = []
            for n, v in zip(names, values):
                try:
                    out.append({"name": n, "estimate": float(v)})
                except ValueError:
                    out.append({"name": n, "estimate": None, "raw": v})
            return out
    return []


def parse_ssb(text: str) -> dict:
    """解析 *derived_quantity[__SSB__] 的 values 向量。"""
    m = re.search(r"\*derived_quantity\[__SSB__\].*?values \{vector\}\n(.*?)\*end", text, re.S)
    if not m:
        return {"series": [], "initial": None}
    block = m.group(1).strip().splitlines()
    series = []
    for line in block:
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            series.append({"year": int(parts[0]), "ssb": float(parts[1])})
    init = re.search(r"initialisation_phase\[1\]:\s*([\d.]+)", text)
    return {"series": series, "initial": float(init.group(1)) if init else None}


def parse_percent(text: str) -> list[dict]:
    """recruit_event_SSB_percent 是「当年 SSB 相对 SSB0 的百分比」。"""
    m = re.search(r"recruit_event_SSB_percent:\s*(.*)", text)
    if not m:
        return []
    vals = [float(v) for v in m.group(1).split()]
    return [{"index": i, "percent_of_ssb0": v} for i, v in enumerate(vals)]


def parse_objective(text: str) -> float | None:
    m = re.search(r"\*objective_function\[objective\]\nvalues \{vector\}\n(.*?)\*end", text, re.S)
    if not m:
        return None
    total = 0.0
    for line in m.group(1).strip().splitlines():
        parts = line.split()
        if len(parts) >= 2:
            try:
                total += float(parts[-1])
            except ValueError:
                continue
    return total


def parse_bound_warnings(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if "within" in ln and "bound" in ln]


def _arg(name: str) -> str:
    for a in sys.argv[1:]:
        if str(a).startswith(f"--{name}="):
            return str(a).split("=", 1)[1].strip()
    return ""


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    exe = prepare()

    # 用户入口：--model-dir=<你的 CASAL2 运行目录>，目录里要有 MPD_run.dat
    # 和它引用的 config/*.csl2。CASAL2 的输入是四份互相引用的 DSL，
    # 从 CSV 生成它们等于替用户决定年龄结构、选择性形式、渔具划分——那是建模，
    # 不是装配。所以这里收「你已经组好的模型」，只负责跑和读结果。
    user_dir = _arg("model-dir")
    if user_dir:
        src = Path(user_dir).resolve()
        if not src.is_dir():
            raise SystemExit(f"--model-dir 要给目录：{src}")
        if not (src / "config.csl2").exists() and not list(src.glob("*.csl2")):
            raise SystemExit(
                f"{src} 里没有 config.csl2。CASAL2 的 -E 模式读当前目录的 config.csl2"
                "（它按关键字把 config/*.csl2 串起来），这份文件才是估计入口。"
                "注意 MPD_run.dat 是它**写出来**的结果，不是你该交给它的输入。")
        origin = f"用户数据：{src}"
    else:
        src = WORK / "Casal2" / "Examples" / "Simple"
        origin = "Examples/Simple（Chatham Rise hake HAK4，单性单区，30 年龄组）"

    run_dir = OUT / "model"
    if run_dir.exists():
        shutil.rmtree(run_dir)
    shutil.copytree(src, run_dir)

    # 旧日志留着会让人误以为「这次跑的就是它」。
    # 必须去重：glob("*.log") 与 rglob("*.log") 都会列出顶层日志，同一个文件
    # 出现两次，第二次 unlink 就 FileNotFoundError —— 实测用户目录带着上轮
    # 日志时必崩，而崩溃信息是个 Python 路径，看不出真实原因。
    stales = {p for p in run_dir.glob("*.log")}
    stales |= {p for p in run_dir.rglob("*.log")}
    stales |= {p for p in run_dir.glob("*.err")}
    stales |= {p for p in run_dir.rglob("*.err")}
    for stale in stales:
        stale.unlink(missing_ok=True)

    # 上下界写反（lower_bound > upper_bound）是必然报错的笔误，不是建模选择：
    # 无论谁的配置，v26.06 都在解析期直接退出。官方发布包的 Examples/* 都带着
    # 这处错——用户拿官方示例当自己的起点时（最常见的情形）同样会撞上。
    # 所以两边都修，但把改动逐条记进 patches，报告里看得见改了哪一行。
    # 除这一处之外，用户的配置一个字节都不动。
    patches = patch_bounds(run_dir / "config")

    # 结果文件必须先删：`-E MPD_run.dat` 只是**指定写到哪儿**，不是「跑成功了吗」。
    # 用户目录里往往带着上一次的 MPD_run.dat，跑失败时留着它，下面那句
    # `if not mpd.exists()` 就会放行，产出一份「上次的」结果当这次的。
    (run_dir / "MPD_run.dat").unlink(missing_ok=True)

    mpd = run_dir / "MPD_run.dat"
    proc = subprocess.run(
        [str(exe), "-E", str(mpd)],
        cwd=str(run_dir),
        capture_output=True,
        text=True,
        timeout=600,
    )
    (run_dir / "run.log").write_text(proc.stdout or "", encoding="utf-8")
    (run_dir / "run.err").write_text(proc.stderr or "", encoding="utf-8")

    if not mpd.exists():
        msg = (proc.stderr or proc.stdout or "")
        print("估计未产出 MPD：", msg[-800:], file=sys.stderr)
        # 官方发布包 Examples/*/config/estimation.csl2 里有一处把 profile 的
        # 上下界写反了（upper_bound 10000 / lower_bound 100000）。用户拿着
        # 官方示例改出来的模型会原样继承这个笔误，报错却只说「下界不合法」，
        # 看不出是发布包的问题。这里点明并给出改法，绝不代改用户的配置。
        if "lower_bound value" in msg and "is invalid. Must be less than upper_bound" in msg:
            print("\n这条多半不是你写错了：官方 Casal2_Win64.zip 的 "
                  "Examples/*/config/estimation.csl2 把 profile 的上下界写反了。\n"
                  "改法（在该文件里）：upper_bound 100000 / lower_bound 10000，"
                  "即让下界小于上界、区间仍覆盖 1e4~1e5。", file=sys.stderr)
        return 1

    text = proc.stdout or ""
    ssb = parse_ssb(text)
    pct = parse_percent(text)
    params = parse_estimate(text)
    b0 = next((p["estimate"] for p in params if p["name"].endswith(".b0")), None)

    result = {
        "model_id": "casal2",
        "casal2_version": _version(text),
        "example": origin,
        "input_from_user": bool(user_dir),
        "patches": patches,
        "b0": b0,
        "ssb_initial": ssb["initial"],
        "ssb_first": ssb["series"][0] if ssb["series"] else None,
        "ssb_last": ssb["series"][-1] if ssb["series"] else None,
        "ssb_series_len": len(ssb["series"]),
        "ssb_percent_last": pct[-1]["percent_of_ssb0"] if pct else None,
        "objective": parse_objective(text),
        "bound_warnings": parse_bound_warnings(text),
        "n_parameters": len(params),
        # 参数明细用下划线开头：调度层的结论量摊平会跳过 `_` 前缀的键，
        # 避免几十个参数把报表第一屏挤满（要看时仍可从原始报告取）。
        "_parameters": params,
        "mpd_file": str(mpd),
    }
    # 报告名固定为 casal_report.json，与 registry/executables.yaml 的 report 字段对齐；
    # 早先叫 simple_result.json，导致调度层「退出码 0 却找不到产物」。
    (OUT / "casal_report.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print(f"CASAL2 {result['casal2_version']}  {result['example']}")
    print(f"  B0 估计        {b0}")
    print(f"  SSB 轨迹       {result['ssb_series_len']} 年，"
          f"{result['ssb_first']} → {result['ssb_last']}")
    print(f"  末期 SSB/SSB0  {result['ssb_percent_last']}%")
    print(f"  目标函数       {result['objective']}")
    print(f"  边界警告       {len(result['bound_warnings'])} 条")
    print(f"  改动           {len(patches)} 处（官方示例的上下界笔误）")
    return 0


def _version(text: str) -> str:
    m = re.search(r"Version:\s*(\S+)", text)
    return m.group(1) if m else "unknown"


if __name__ == "__main__":
    raise SystemExit(main())
