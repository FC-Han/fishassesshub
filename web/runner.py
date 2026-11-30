#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""网页端的运行调度：把一次「传 CSV → 跑 assess.py → 出报告」变成可轮询的任务。

刻意不做的事（与 assess.py 的立场一致）：
  · 不自动重试、不偷偷换模型。失败就停在失败，日志原样贴出来。
  · 不解析 stdout 猜结果。结论只从 assessment.json 读，读不到就是读不到。
  · 不允许任意命令。能被执行的只有 assess.py 这一条入口，参数走白名单。

状态机：pending → running → ok | failed | skipped | cancelled
  ok       子进程退出码 0 且 assessment.json 里有 executed 结果
  skipped  数据体检没过（退出码 3），属于正常的「不合格」，不是故障
  failed   模型执行失败（退出码 5）或环境未就绪（退出码 2）或内部异常
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
RUNS_DIR = ROOT / "web" / "runs"
PIPELINE = ROOT / "assess.py"

MAX_CSV_BYTES = 4 * 1024 * 1024
MAX_LOG_BYTES = 400 * 1024

# 退出码 → 人话（与 assess.py 文件头写的一致）
EXIT_MEANING = {
    0: ("ok", "已完成"),
    2: ("failed", "环境未就绪（缺 R 或缺包）"),
    3: ("skipped", "数据体检未通过，已停止"),
    4: ("failed", "没有可执行的模型"),
    5: ("failed", "模型执行失败"),
}

_NUM = re.compile(r"^-?\d+(\.\d+)?$")


class RunError(Exception):
    def __init__(self, message: str, code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _new_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]


def _write_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


# --------------------------------------------------------------------------- #
# 参数校验：凡是进子进程的东西都过一遍
# --------------------------------------------------------------------------- #
def _check_csv(text: str, label: str, required: bool) -> str | None:
    if not text or not text.strip():
        if required:
            raise RunError(f"{label}不能为空")
        return None
    if len(text.encode("utf-8")) > MAX_CSV_BYTES:
        raise RunError(f"{label}超过 {MAX_CSV_BYTES // 1024 // 1024} MB")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) < 2:
        raise RunError(f"{label}至少要有一行表头 + 一行数据")
    return text


def _check_num(raw: Any, label: str, *, lo: float | None = None,
               hi: float | None = None) -> float | None:
    if raw in (None, ""):
        return None
    s = str(raw).strip()
    if not _NUM.match(s):
        raise RunError(f"{label}必须是数字，收到 {raw!r}")
    v = float(s)
    if lo is not None and v < lo:
        raise RunError(f"{label}不能小于 {lo}")
    if hi is not None and v > hi:
        raise RunError(f"{label}不能大于 {hi}")
    return v


def _check_pair(raw: Any, label: str) -> str | None:
    """'0.2,0.7' 这类两数区间。"""
    if raw in (None, ""):
        return None
    parts = [p.strip() for p in str(raw).split(",")]
    if len(parts) != 2:
        raise RunError(f"{label}要写两个数，用逗号分隔，如 0.2,0.7")
    for p in parts:
        if not _NUM.match(p):
            raise RunError(f"{label}里出现了非数字：{p!r}")
    return ",".join(parts)


def build_argv(spec: dict[str, Any], run_dir: Path) -> list[str]:
    """把网页表单翻成 assess.py 的参数。这是唯一允许的入口。"""
    catch = _check_csv(spec.get("catch"), "渔获 CSV", True)
    index = _check_csv(spec.get("index"), "指数 CSV", False)
    age = _check_csv(spec.get("age_csv"), "年龄组成 CSV", False)

    inp = run_dir / "input"
    inp.mkdir(parents=True, exist_ok=True)
    (inp / "catch.csv").write_text(catch or "", encoding="utf-8")

    argv = [sys.executable, str(PIPELINE), "--catch", str(inp / "catch.csv"),
            "--out", str(run_dir)]

    if index:
        (inp / "index.csv").write_text(index, encoding="utf-8")
        argv += ["--index", str(inp / "index.csv")]
    if age:
        (inp / "age.csv").write_text(age, encoding="utf-8")
        argv += ["--age-csv", str(inp / "age.csv")]

    model = (spec.get("model") or "").strip()
    if model and model != "auto":
        from web.catalog import WEB_PIPELINE_MODELS
        if model not in WEB_PIPELINE_MODELS:
            raise RunError(f"网页端只接了 {', '.join(WEB_PIPELINE_MODELS)}；"
                           f"{model} 请用命令行（模型详情页有可复制的命令）")
        argv += ["--model", model]

    question = (spec.get("question") or "").strip()
    if question:
        if not re.match(r"^[a-z_,]+$", question):
            raise RunError("问题 id 只能是小写字母与下划线")
        argv += ["--question", question]

    agemat = _check_num(spec.get("agemat"), "成熟年龄", lo=0, hi=60)
    if agemat is not None:
        # assess.py 的 --agemat 是 int。写 4.5 会被 argparse 直接拒掉，
        # 那种报错在网页上看起来像「环境坏了」，所以在这里先拦成一句人话。
        if abs(agemat - round(agemat)) > 1e-9:
            raise RunError("成熟年龄要填整数（DB-SRA 的滞后项按整年取）")
        argv += ["--agemat", str(int(round(agemat)))]

    dep = _check_pair(spec.get("depletion"), "耗竭率先验")
    if dep:
        argv += ["--depletion", dep]

    mp = _check_pair(spec.get("m_prior"), "M 先验")
    if mp:
        argv += ["--m-prior", mp]

    res = (spec.get("resilience") or "").strip()
    if res:
        if res not in ("High", "Medium", "Low", "Very low"):
            raise RunError("恢复力档位只能是 High / Medium / Low / Very low")
        argv += ["--resilience", res]

    rr = _check_pair(spec.get("r_range"), "r 区间")
    if rr:
        argv += ["--r-range", rr]

    for key, flag, label, hi in (
        ("startbio", "--startbio", "起始生物量窗口", 1.2),
        ("endbio", "--endbio", "末端生物量窗口", 1.2),
    ):
        v = _check_pair(spec.get(key), label)
        if v:
            argv += [flag, v]

    nsims = _check_num(spec.get("nsims"), "模拟次数", lo=10, hi=20000)
    if nsims is not None:
        argv += ["--nsims", str(int(nsims))]

    npoints = _check_num(spec.get("npoints"), "采样点数", lo=100, hi=200000)
    if npoints is not None:
        argv += ["--npoints", str(int(npoints))]

    seed = _check_num(spec.get("seed"), "随机种子", lo=0, hi=1e9)
    if seed is not None:
        argv += ["--seed", str(int(seed))]

    timeout = _check_num(spec.get("timeout"), "超时", lo=10, hi=7200)
    if timeout is not None:
        argv += ["--timeout", str(int(timeout))]

    if spec.get("dry_run"):
        argv.append("--dry-run")
    if spec.get("reuse"):
        argv.append("--reuse")
    return argv


# --------------------------------------------------------------------------- #
# 运行
# --------------------------------------------------------------------------- #
class RunManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._procs: dict[str, subprocess.Popen] = {}
        RUNS_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ #
    def start(self, spec: dict[str, Any]) -> dict[str, Any]:
        run_id = _new_id()
        run_dir = RUNS_DIR / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        argv = build_argv(spec, run_dir)
        meta = {
            "id": run_id,
            "created": _now(),
            "status": "pending",
            "phase": "已排队",
            "argv": argv[1:],          # 去掉解释器路径，展示用
            "cwd": str(run_dir),
            "exit_code": None,
            "duration_s": None,
            "spec": {k: v for k, v in spec.items()
                     if k not in ("catch", "index", "age_csv")},
            "has_index": bool(spec.get("index")),
            "has_age": bool(spec.get("age_csv")),
        }
        _write_json(run_dir / "run.json", meta)

        t = threading.Thread(target=self._exec, args=(run_id, argv), daemon=True)
        t.start()
        return meta

    def _exec(self, run_id: str, argv: list[str]) -> None:
        run_dir = RUNS_DIR / run_id
        meta = _read_json(run_dir / "run.json") or {}
        log_path = run_dir / "stdout.log"

        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        env.setdefault("R_LANG", "en")

        meta.update(status="running", phase="启动中", started=_now())
        _write_json(run_dir / "run.json", meta)

        t0 = time.time()
        with log_path.open("w", encoding="utf-8", errors="replace") as logf:
            try:
                proc = subprocess.Popen(
                    argv, cwd=str(ROOT), stdout=logf, stderr=subprocess.STDOUT,
                    env=env, text=True, bufsize=1,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                with self._lock:
                    self._procs[run_id] = proc
                code = proc.wait()
            except Exception as exc:  # noqa: BLE001
                logf.write(f"\n[web] 启动失败：{exc}\n")
                code = -1
            finally:
                with self._lock:
                    self._procs.pop(run_id, None)

        dur = round(time.time() - t0, 1)
        status, meaning = EXIT_MEANING.get(code, ("failed", f"异常退出（{code}）"))
        # argparse 的参数错误也用退出码 2，与 assess.py 自己定义的「环境未就绪」撞车。
        # 这两件事对用户的意义完全不同（一个改参数、一个装 R），必须分开报。
        if code == 2 and _looks_like_usage_error(log_path):
            status, meaning = "failed", "参数不被接受（看日志里 usage 那几行）"
        meta = _read_json(run_dir / "run.json") or meta

        assessment = _read_json(run_dir / "assessment.json")
        if code == 0 and not assessment:
            status, meaning = "failed", "退出码 0 但没有生成 assessment.json"
        if meta.get("status") == "cancelled":
            status, meaning = "cancelled", "已取消"

        meta.update(status=status, phase=meaning, exit_code=code,
                    duration_s=dur, finished=_now())
        if assessment:
            meta["summary"] = summarise(assessment)
        _write_json(run_dir / "run.json", meta)

    # ------------------------------------------------------------------ #
    def get(self, run_id: str) -> dict[str, Any] | None:
        run_dir = RUNS_DIR / run_id
        if not run_dir.is_dir():
            return None
        meta = _read_json(run_dir / "run.json")
        if meta is None:
            return None
        meta["log_tail"] = tail(log_path(run_id), 120)
        meta["has_report"] = (run_dir / "assessment.html").exists()
        meta["stage"] = stage_of(meta)
        return meta

    def cancel(self, run_id: str) -> bool:
        with self._lock:
            proc = self._procs.get(run_id)
        if not proc:
            return False
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True)
            else:
                proc.kill()
        except Exception:  # noqa: BLE001
            return False
        run_dir = RUNS_DIR / run_id
        meta = _read_json(run_dir / "run.json") or {}
        meta.update(status="cancelled", phase="已取消")
        _write_json(run_dir / "run.json", meta)
        return True

    def list(self, limit: int = 50) -> list[dict[str, Any]]:
        out = []
        if RUNS_DIR.is_dir():
            for d in sorted(RUNS_DIR.iterdir(), reverse=True):
                if not d.is_dir():
                    continue
                meta = _read_json(d / "run.json")
                if not meta:
                    continue
                out.append({
                    "id": meta.get("id"), "created": meta.get("created"),
                    "status": meta.get("status"), "phase": meta.get("phase"),
                    "duration_s": meta.get("duration_s"),
                    "model": (meta.get("summary") or {}).get("model_id"),
                    "has_report": (d / "assessment.html").exists(),
                    "source": "web",
                })
                if len(out) >= limit:
                    break
        return out

    def history(self, limit: int = 40) -> list[dict[str, Any]]:
        """仓库里已有的运行（out/*/assessment.json），只读，供对照历史上的结论。"""
        out = []
        base = ROOT / "out"
        if not base.is_dir():
            return out
        for f in base.glob("*/assessment.json"):
            d = _read_json(f)
            if not d:
                continue
            try:
                ts = f.stat().st_mtime
            except OSError:
                continue
            ex = d.get("executed") or {}
            inp = d.get("input") or {}
            catch = inp.get("catch") or {}
            out.append({
                "id": f.parent.name,
                "created": datetime.fromtimestamp(ts).strftime("%Y-%m-%dT%H:%M:%S"),
                "status": ex.get("status") or "skipped",
                "phase": ex.get("reason") or (ex.get("artifact") or {}).get("run_dir", ""),
                "duration_s": (ex.get("artifact") or {}).get("duration_s"),
                "model": ex.get("model_id"),
                "years": f"{catch.get('year_min')}–{catch.get('year_max')}",
                "has_report": (f.parent / "assessment.html").exists(),
                "source": "repo",
            })
        out.sort(key=lambda x: x["created"], reverse=True)
        return out[:limit]


def log_path(run_id: str) -> Path:
    return RUNS_DIR / run_id / "stdout.log"


def tail(path: Path, n: int = 120) -> str:
    if not path.exists():
        return ""
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            if size > MAX_LOG_BYTES:
                fh.seek(-MAX_LOG_BYTES, os.SEEK_END)
            data = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""
    lines = data.splitlines()
    return "\n".join(lines[-n:])


_STAGE_RE = re.compile(r"\[(\d)/4\]\s*([^\n…]+)")


def _looks_like_usage_error(path: Path) -> bool:
    body = tail(path, 40)
    return "usage: assess.py" in body or "error: argument" in body or "unrecognized arguments" in body


def stage_of(meta: dict[str, Any]) -> str | None:
    """只为了让「运行中」显示走到哪一步。

    这不是解析结果——assess.py 的四步标记是它自己打印的固定进度，
    这里只取最后一个标记的标题文字。结论仍然只从 assessment.json 读。
    """
    if meta.get("status") not in ("running", "pending"):
        return None
    log = tail(log_path(str(meta.get("id"))), 200)
    hits = _STAGE_RE.findall(log)
    if not hits:
        return None
    n, title = hits[-1]
    return f"第 {n}/4 步 · {title.strip()}"


def summarise(assessment: dict[str, Any]) -> dict[str, Any]:
    """从 assessment.json 抽网页要显示的那几行。不推断，只搬运。"""
    ex = assessment.get("executed") or {}
    inp = assessment.get("input") or {}
    catch = inp.get("catch") or {}
    index = inp.get("index")
    sel = assessment.get("selection") or {}
    art = ex.get("artifact") or {}
    return {
        "question": assessment.get("question"),
        "question_label": assessment.get("question_label"),
        "status": ex.get("status"),
        "model_id": ex.get("model_id"),
        "reason": ex.get("reason"),
        "catch": {"n_years": catch.get("n_years"),
                  "year_min": catch.get("year_min"), "year_max": catch.get("year_max")},
        "index": {"n_years": (index or {}).get("n_years")} if index else None,
        "duration_s": art.get("duration_s"),
        "run_dir": art.get("run_dir"),
        "ready": [r.get("model_id") for r in (sel.get("ready") or [])],
        "conditional": [r.get("model_id") for r in (sel.get("conditional") or [])],
        "infeasible_n": len(sel.get("infeasible") or []),
        "findings": [f for f in (inp.get("findings") or [])],
        "environment": (assessment.get("environment") or {}).get("r_version"),
    }


def cleanup_orphans() -> int:
    """服务重启后，把「running」但其实已经没有进程的运行标成 interrupted。"""
    n = 0
    if not RUNS_DIR.is_dir():
        return 0
    for d in RUNS_DIR.iterdir():
        if not d.is_dir():
            continue
        meta = _read_json(d / "run.json")
        if meta and meta.get("status") in ("pending", "running"):
            meta.update(status="failed", phase="服务重启，中断")
            _write_json(d / "run.json", meta)
            n += 1
    return n


def purge(run_id: str) -> bool:
    d = RUNS_DIR / run_id
    if not d.is_dir():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True


_MANAGER = RunManager()


def manager() -> RunManager:
    return _MANAGER
