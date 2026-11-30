#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""本库的网页界面：模型库 + 选型 + 运行台 + 结果浏览。

    python web/server.py                 # 默认 http://127.0.0.1:8848
    python web/server.py --port 9000 --open

为什么用标准库而不是 Flask：这台机器上没装 Flask，而且这个界面要能在
断网的校园网、只装了本仓库的机器上直接起。引入一个 web 框架并不会让
「跑一条 R 命令」更容易，反而多一处版本要维护。静态文件 + JSON API 用
http.server 足够，出错时栈也更好读。

一条原则：**页面上的每个数都能指回仓库里的某个文件**。
模型状态来自 registry/models.yaml，能力来自 profiles，检查项来自 validation.yaml，
运行结论来自 assessment.json。后端不生成任何「好看的估计值」。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import sys
import threading
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web import catalog as cat  # noqa: E402
from web import runner  # noqa: E402

STATIC = ROOT / "web" / "static"
EXAMPLES = ROOT / "web" / "examples"
SAFE_ID = re.compile(r"^[A-Za-z0-9_.\-]+$")

_SELECTOR_LOCK = threading.Lock()


# --------------------------------------------------------------------------- #
# 业务
# --------------------------------------------------------------------------- #
def api_overview() -> dict[str, Any]:
    ov = cat.catalog().overview()
    ov["runs"] = runner.manager().list(limit=6)
    ov["environment"] = api_health()
    return ov


_HEALTH_CACHE: dict[str, Any] | None = None


def api_health() -> dict[str, Any]:
    """R 环境自述。R 版本要起一个进程去问，所以进程内缓存一次。"""
    global _HEALTH_CACHE
    if _HEALTH_CACHE is not None:
        return _HEALTH_CACHE

    out: dict[str, Any] = {"python": sys.version.split()[0], "ok": False}
    try:
        from core import r_env
        d = r_env.describe()
        out.update({
            "rscript": d.get("rscript"),
            "rlib": d.get("private_lib"),
            "rlib_exists": d.get("private_lib_exists"),
            "ok": bool(d.get("rscript")),
        })
        if out["ok"]:
            import subprocess
            try:
                env = r_env.build_env()
                p = subprocess.run([str(d["rscript"]), "-e", "cat(R.version.string)"],
                                   capture_output=True, text=True, timeout=20, env=env)
                out["r_version"] = (p.stdout or "").strip() or None
            except Exception:  # noqa: BLE001 - 取不到版本不影响「能不能跑」的判断
                out["r_version"] = None
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"{type(exc).__name__}: {exc}"

    _HEALTH_CACHE = out
    return out


def api_select(body: dict[str, Any]) -> dict[str, Any]:
    """调用仓库里那个选型器，不另写一套判断。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "select_model", ROOT / "tools" / "select_model.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    with _SELECTOR_LOCK:
        spec.loader.exec_module(mod)
        dims, reg_by_id, profiles = mod.load_all()

    questions = [q for q in (body.get("questions") or []) if isinstance(q, str)]
    raw_have = body.get("have") or {}
    have: dict[str, int | None] = {}
    for k, v in raw_have.items():
        if not isinstance(k, str) or not re.match(r"^[a-z_]+$", k):
            continue
        if v in (None, True, ""):
            have[k] = None
        else:
            try:
                have[k] = int(v)
            except (TypeError, ValueError):
                have[k] = None

    args = SimpleNamespace(
        questions=questions,
        taxa=body.get("taxa") or [],
        structure=body.get("structure") or [],
        spatial=body.get("spatial") or None,
        runnable=bool(body.get("runnable")),
        min_confidence=body.get("min_confidence") or None,
    )

    buckets: dict[str, list[dict[str, Any]]] = {"ready": [], "conditional": [], "infeasible": []}
    for prof in profiles:
        reg = reg_by_id.get(prof["model_id"], {})
        r = mod.evaluate(prof, reg, args, have)
        r.pop("sort", None)
        r["name"] = reg.get("name")
        r["name_zh"] = reg.get("name_zh")
        r["license_status"] = reg.get("license_status")
        r["agent_ready"] = bool(reg.get("agent_ready"))
        r["web_runnable"] = prof["model_id"] in cat.WEB_PIPELINE_MODELS
        buckets[r["tier"]].append(r)

    for k in buckets:
        buckets[k].sort(key=lambda r: (
            {"primary": 0, "conditional": 1, None: 2}.get(r["level"], 2),
            {"high": 0, "medium": 1, "low": 2}.get(r["confidence"], 3),
            r["model_id"],
        ))

    return {
        "query": {"questions": questions, "have": raw_have,
                  "runnable": args.runnable, "min_confidence": args.min_confidence},
        "ready": buckets["ready"],
        "conditional": buckets["conditional"],
        "infeasible": buckets["infeasible"],
        "counts": {k: len(v) for k, v in buckets.items()},
        "questions_meta": {q["id"]: q for q in dims.get("questions") or []},
        "data_meta": {d["id"]: d for d in dims.get("data_items") or []},
    }


def api_examples() -> dict[str, Any]:
    out = []
    if EXAMPLES.is_dir():
        for f in sorted(EXAMPLES.glob("*.csv")):
            lines = f.read_text(encoding="utf-8").splitlines()
            out.append({
                "name": f.stem,
                "file": f.name,
                "rows": max(0, len(lines) - 1),
                "preview": "\n".join(lines[:4]),
            })
    return {"examples": out}


def example_text(name: str) -> str | None:
    if not SAFE_ID.match(name):
        return None
    f = EXAMPLES / f"{name}.csv"
    if not f.exists():
        return None
    return f.read_text(encoding="utf-8")


def report_html(kind: str, rid: str) -> str | None:
    if not SAFE_ID.match(rid):
        return None
    base = runner.RUNS_DIR if kind == "web" else ROOT / "out"
    p = base / rid / "assessment.html"
    if not p.exists():
        return None
    return p.read_text(encoding="utf-8", errors="replace")


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "assess-web/0.1"
    protocol_version = "HTTP/1.1"

    # ---- 基础 ----
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: D401
        if self.path.startswith("/api/run/") and self.command == "GET":
            return  # 轮询日志太吵
        sys.stderr.write("[web] %s %s\n" % (self.command, self.path))

    def _send(self, code: int, body: bytes, ctype: str,
              extra: dict[str, str] | None = None) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj: Any, code: int = 200) -> None:
        self._send(code, cat.to_json(obj).encode("utf-8"),
                   "application/json; charset=utf-8")

    def fail(self, code: int, message: str) -> None:
        self.json({"error": message}, code)

    def body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise runner.RunError(f"请求体不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise runner.RunError("请求体必须是 JSON 对象")
        return data

    # ---- 路由 ----
    def do_GET(self) -> None:  # noqa: N802
        u = urlparse(self.path)
        path, qs = u.path, parse_qs(u.query)
        try:
            if path in ("/", "/index.html"):
                return self.static("index.html")
            if path.startswith("/static/"):
                return self.static(path[len("/static/"):])
            if path.startswith("/api/"):
                return self.api_get(path, qs)
            if path.startswith("/report/"):
                _, _, kind, rid = path.split("/", 3)
                html = report_html(kind, rid)
                if html is None:
                    return self.fail(404, "报告不存在")
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
            return self.fail(404, "没有这个地址")
        except BrokenPipeError:
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self.fail(500, f"{type(exc).__name__}: {exc}")

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        try:
            if path == "/api/select":
                return self.json(api_select(self.body()))
            if path == "/api/run":
                meta = runner.manager().start(self.body())
                return self.json(meta, 201)
            m = re.match(r"^/api/run/([^/]+)/cancel$", path)
            if m:
                return self.json({"cancelled": runner.manager().cancel(m.group(1))})
            m = re.match(r"^/api/run/([^/]+)/delete$", path)
            if m:
                return self.json({"deleted": runner.purge(m.group(1))})
            return self.fail(404, "没有这个地址")
        except runner.RunError as exc:
            return self.fail(exc.code, exc.message)
        except BrokenPipeError:
            return
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            return self.fail(500, f"{type(exc).__name__}: {exc}")

    def do_HEAD(self) -> None:  # noqa: N802
        self.do_GET()

    # ---- 静态 ----
    def static(self, rel: str) -> None:
        if not rel or rel.startswith("..") or ".." in rel.replace("\\", "/"):
            return self.fail(403, "路径不允许")
        p = (STATIC / rel).resolve()
        if not str(p).startswith(str(STATIC.resolve())) or not p.is_file():
            return self.fail(404, "文件不存在")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, p.read_bytes(), ctype)

    # ---- API ----
    def api_get(self, path: str, qs: dict[str, list[str]]) -> None:
        if path == "/api/overview":
            return self.json(api_overview())
        if path == "/api/catalog":
            return self.json({
                "models": cat.catalog().models(),
                "dimensions": cat.catalog().dimensions(),
                "overview": cat.catalog().overview(),
            })
        if path == "/api/health":
            return self.json(api_health())
        if path == "/api/examples":
            return self.json(api_examples())
        if path.startswith("/api/example/"):
            name = path.split("/")[-1]
            txt = example_text(name)
            if txt is None:
                return self.fail(404, "示例不存在")
            return self._send(200, txt.encode("utf-8"), "text/csv; charset=utf-8")
        if path == "/api/runs":
            return self.json({"runs": runner.manager().list()})
        if path == "/api/history":
            return self.json({"runs": runner.manager().history()})
        if path.startswith("/api/model/"):
            mid = path.split("/")[-1]
            m = cat.catalog().model(mid)
            if m is None:
                return self.fail(404, f"没有模型 {mid}")
            return self.json(m)
        if path.startswith("/api/run/"):
            rid = path.split("/")[-1]
            r = runner.manager().get(rid)
            if r is None:
                return self.fail(404, "运行不存在")
            return self.json(r)
        return self.fail(404, "没有这个地址")


def serve(port: int, host: str, open_browser: bool) -> None:
    runner.cleanup_orphans()
    mimetypes.add_type("application/javascript", ".js")
    mimetypes.add_type("text/css", ".css")
    httpd = ThreadingHTTPServer((host, port), Handler)
    url = f"http://{host}:{port}/"
    print(f"[web] 模型库已启动：{url}")
    print(f"[web] 运行产物写到 {runner.RUNS_DIR}")
    print("[web] Ctrl+C 停止")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[web] 已停止")
    finally:
        httpd.server_close()


def main() -> int:
    ap = argparse.ArgumentParser(description="模型库网页界面")
    ap.add_argument("--port", type=int, default=8848)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--open", action="store_true", help="启动后打开浏览器")
    args = ap.parse_args()
    serve(args.port, args.host, args.open)
    return 0


if __name__ == "__main__":
    sys.exit(main())
