#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把脚本类模型挨个跑一遍，验证调度层真的能调起它们。

为什么值得单独留一个脚本：registry 里的 `runs_example` 是「人手工跑通过」，
不等于「机器能调度」。两者的差别恰好是这次要交付的东西——多智能体只会
走调度路径，一条调度不通，那个模型对 agent 就等于不存在。

输出一行一个模型，只报事实：耗时、报告名、诊断是否全过。
失败的把错误码与首行原因带出来，不做「环境问题」这类模糊归因。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.script_adapter import ScriptAdapter, schedulable  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402


def run_one(mid: str, workdir: Path, timeout: float) -> dict:
    started = time.monotonic()
    try:
        a = ScriptAdapter(workdir, mid)
        pre = a.preflight()
        art = a.run({}, {}, timeout_s=timeout, reuse=False)
        res = a.extract_results(art)
        dg = a.diagnose(art)
        return {
            "model_id": mid,
            "status": "ok",
            "seconds": round(time.monotonic() - started, 1),
            "report": res["report_file"],
            "n_headline": len(res["headline"]),
            "diagnostics_passed": dg["all_passed"],
            "exit_code": art.exit_code,
            "runner": pre.get("runner"),
        }
    except AdapterError as exc:
        return {
            "model_id": mid,
            "status": "failed",
            "code": exc.code,
            "message": exc.message,
            "seconds": round(time.monotonic() - started, 1),
            "detail": (exc.detail or {}).get("tail") or (exc.detail or {}).get("stdout_tail"),
        }
    except Exception as exc:  # 调度层自身的缺陷也要暴露，不吞
        return {"model_id": mid, "status": "error", "message": f"{type(exc).__name__}: {exc}"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("models", nargs="*", help="留空 = 全部可调度脚本类模型")
    ap.add_argument("--workdir", default="out/sched_probe")
    ap.add_argument("--timeout", type=float, default=1200)
    ap.add_argument("--json-out", default="")
    args = ap.parse_args()

    targets = args.models or [m for m in schedulable() if m not in {
        "spict", "cmsy", "dbsra", "aspic", "lbspr", "rpath", "ss3", "sam", "wham",
    }]
    rows = []
    for mid in targets:
        row = run_one(mid, Path(args.workdir), args.timeout)
        rows.append(row)
        if row["status"] == "ok":
            print(f"  ok   {mid:16s} {row['seconds']:7.1f}s  {row['report']:24s} "
                  f"hl={row['n_headline']:2d} diag={row['diagnostics_passed']}", flush=True)
        else:
            print(f"  FAIL {mid:16s} {row.get('code','')} {str(row.get('message'))[:110]}", flush=True)

    ok = sum(1 for r in rows if r["status"] == "ok")
    print(f"\n合计 {ok}/{len(rows)} 通过")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
