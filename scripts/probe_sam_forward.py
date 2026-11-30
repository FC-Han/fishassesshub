#!/usr/bin/env python
"""SAM 正演可行性探针的驱动：把 R 侧三组探针的结果合并成一份证据 JSON。

【已作废】2026-11-25 起由 `models/sam/validation/forward/om_harness.R` 取代。
本脚本仅用于**重新生成反面记录**（错配下的 7 例崩解），不要用它评价 SAM。
作废理由与修正后的结果见 `models/sam/validation/forward/PLAN.md` §5.5 / §6。

为什么需要这个驱动而不是让 R 一把跑完：
  两个构造缺陷（p1/p2）会让 R 进程**直接终止**（p2 是 TMB/Eigen 断言，
  不是可捕获的 R 错误），同一个进程里跑完三个 case 不可能。
  所以每个 case 各起一个子进程，用返回码和输出尾部作为证据。

用法：
    python scripts/probe_sam_forward.py            # 跑全部三个 case
    python scripts/probe_sam_forward.py --only p2  # 只跑一个

产物：models/sam/validation/evidence/forward_feasibility/probe.json
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RSCRIPT = Path(os.environ.get("FAH_RSCRIPT", r"D:/R-4.6.1/bin/x64/Rscript.exe"))
PROBE = ROOT / "models" / "sam" / "validation" / "forward" / "probe_harness.R"
EVIDENCE = ROOT / "models" / "sam" / "validation" / "evidence" / "forward_feasibility" / "probe.json"

# 崩溃探针的判定：进程非零退出（或输出里出现断言/错误），且不是「其实成功了」
CRASH_MARKERS = {
    "p1": ["object 'minWeek' not found"],
    "p2": ["TMB has received an error from Eigen", "( (dim*0 <= tup) && (tup < dim) ).all()"],
}


def run(case: str, target: Path, timeout: int = 3600) -> dict:
    env = dict(os.environ)
    env.setdefault("FAH_ROOT", str(ROOT))
    cmd = [str(RSCRIPT), str(PROBE), case, str(target)]
    proc = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True,
                          text=True, errors="replace", timeout=timeout)
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = [ln for ln in out.splitlines() if ln.strip()][-8:]
    return {"case": case, "exit_code": proc.returncode,
            "output_tail": tail, "output_text": out}


def classify(raw: dict) -> dict:
    """判定崩溃探针是否按预期复现。不看单条报错，只看「该炸的炸了没有」。"""
    case = raw["case"]
    markers = CRASH_MARKERS.get(case, [])
    hit = [m for m in markers if m in raw["output_text"]]
    reproduced = bool(hit) and raw["exit_code"] != 0
    return {"case": case,
            "expected_failure": True,
            "reproduced": reproduced,
            "exit_code": raw["exit_code"],
            "matched_markers": hit,
            "output_tail": raw["output_tail"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["ident", "p1", "p2"], default=None)
    args = ap.parse_args()

    if not RSCRIPT.exists():
        print(f"[fatal] 找不到 Rscript: {RSCRIPT}（可用 FAH_RSCRIPT 覆盖）")
        return 2

    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    cases = [args.only] if args.only else ["ident", "p1", "p2"]

    tmp = Path(tempfile.mkdtemp(prefix="sam_probe_"))
    payload: dict = {}
    if EVIDENCE.exists():
        payload = json.loads(EVIDENCE.read_text(encoding="utf-8"))

    try:
        for case in cases:
            print(f"== {case} ==")
            if case == "ident":
                out_json = tmp / "ident.json"
                raw = run("ident", out_json)
                if not out_json.exists():
                    print(raw["output_text"][-2000:])
                    print("[fatal] ident 未产出 JSON")
                    return 1
                payload = json.loads(out_json.read_text(encoding="utf-8"))
            else:
                raw = run(case, tmp / case)
                payload.setdefault("construction_defects", {})[case] = classify(raw)
                print(json.dumps(classify(raw), ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    payload["generated_by"] = "scripts/probe_sam_forward.py"
    payload["plan"] = "models/sam/validation/forward/PLAN.md"
    payload["coverage_computed"] = False
    payload["note"] = (
        "Feasibility probe only. No interval coverage was computed: the "
        "pre-registered coverage criteria (PLAN section 4.3) run only after "
        "the recovery gate (section 4.2) passes."
    )
    EVIDENCE.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")
    print(f"[done] {EVIDENCE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
