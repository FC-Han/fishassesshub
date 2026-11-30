# -*- coding: utf-8 -*-
"""对话入口：命令行与网页。

两种用法都走同一个 Orchestrator，不各写一套逻辑——否则「网页能答、命令行不能答」
这种不一致会变成最难查的 bug。

    python -m agent.chat                          # 交互
    python -m agent.chat "支持哪些模型"            # 单问
    python -m agent.chat --catch c.csv "看看状态"  # 带数据
    python -m agent.chat --serve --port 8765      # 网页

网页端刻意不做的事：
  · 不在服务端保存用户上传的原始数据到长期目录（只写进本轮 run 目录，随 run 清理）；
  · 不把失败包装成「请稍后重试」——失败原因原样返回，包括模型自己报的错；
  · 不隐藏「这一步用了哪个模型、为什么」——每轮都带 steps 回去。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import llm  # noqa: E402
from agent.orchestrator import get as get_orchestrator  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
UPLOADS = ROOT / "agent" / "uploads"


def _payload(turn) -> dict[str, Any]:
    """一轮对话的对外形状。原始报告单独放，避免把大 JSON 塞进对话气泡。"""
    out = turn.outcome
    return {
        "reply": turn.reply,
        "kind": turn.ask.kind if turn.ask else "unclear",
        "report_url": ("/reports/" + Path(turn.report_path).name) if turn.report_path else None,
        "model_id": out.model_id if out else (turn.choice.model_id if turn.choice else None),
        "result_kind": out.result_kind if out else None,
        "headline": out.headline if out else [],
        "seconds": out.seconds if out else None,
        "steps": turn.steps,
    }


# --------------------------------------------------------------------------- #
# 网页
# --------------------------------------------------------------------------- #
class Handler(BaseHTTPRequestHandler):
    server_version = "FishAssessAgent/0.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # 静音默认访问日志
        return

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, obj: Any) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            f = STATIC / "chat.html"
            if not f.exists():
                self._json(500, {"error": "缺少 agent/static/chat.html"})
                return
            self._send(200, f.read_bytes(), "text/html; charset=utf-8")
            return
        if p == "/api/status":
            from agent import tools
            self._json(200, {"llm": llm.status(), "catalog": tools.catalog_digest()})
            return
        if p.startswith("/reports/"):
            f = (ROOT / "agent" / "reports") / Path(p).name
            if f.exists() and f.suffix == ".html":
                self._send(200, f.read_bytes(), "text/html; charset=utf-8")
            else:
                self._json(404, {"error": "报告不存在"})
            return
        self._json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if urlparse(self.path).path != "/api/chat":
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 8 * 1024 * 1024))
            body = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError) as exc:
            self._json(400, {"error": f"请求体不是合法 JSON: {exc}"})
            return

        text = str(body.get("text") or "").strip()
        files: dict[str, str] = {}
        UPLOADS.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        for key in ("catch", "index"):
            f = body.get(key)
            if isinstance(f, dict) and f.get("content"):
                # 文件名只取 basename，防目录穿越
                name = Path(str(f.get("name") or f"{key}.csv")).name
                dest = UPLOADS / f"{stamp}-{len(files)}-{name}"
                dest.write_text(str(f["content"]), encoding="utf-8")
                files[key] = str(dest)

        params = body.get("params") if isinstance(body.get("params"), dict) else {}

        try:
            turn = get_orchestrator().handle(text, files=files, params=params)
            self._json(200, _payload(turn))
        except Exception as exc:  # 未预期异常必须原样暴露，不吞
            self._json(500, {"error": f"{type(exc).__name__}: {exc}", "reply":
                             "内部异常，已中止。这类错误通常意味着编排层有 bug，不是数据问题。"})


def serve(port: int, host: str) -> int:
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"对话服务已启动： http://127.0.0.1:{port}/", flush=True)
    print("LLM:", "已接入 " + str(llm.status()["model"]) if llm.available() else "未接入（走规则引擎，功能完整）", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)
    return 0


# --------------------------------------------------------------------------- #
# 命令行
# --------------------------------------------------------------------------- #
def cli(text: str | None, catch: str | None, index: str | None) -> int:
    o = get_orchestrator()
    if text:
        turn = o.handle(text, files={"catch": catch, "index": index} if catch else {})
        print(turn.reply)
        if turn.report_path:
            print(f"\n报表：{turn.report_path}")
        return 0

    print("模型评估助手。输入 q 退出。")
    print("可以问：「支持哪些模型」「vast 是干什么的」，或先给数据再问「看看资源状态」。")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line.lower() in {"q", "quit", "exit"}:
            return 0
        if not line:
            continue
        turn = o.handle(line, files={"catch": catch, "index": index} if catch else {})
        print()
        print(turn.reply)
        if turn.report_path:
            print(f"\n报表：{turn.report_path}")


def main() -> int:
    ap = argparse.ArgumentParser(description="模型评估多智能体：对话入口")
    ap.add_argument("text", nargs="?", help="一句话提问；留空进入交互模式")
    ap.add_argument("--catch", help="渔获 CSV")
    ap.add_argument("--index", help="丰度指数 CSV")
    ap.add_argument("--serve", action="store_true", help="启动网页对话服务")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    if args.serve:
        return serve(args.port, args.host)
    return cli(args.text, args.catch, args.index)


if __name__ == "__main__":
    raise SystemExit(main())
