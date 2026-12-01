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


def _utf8_stdio() -> None:
    """把标准流统一成 UTF-8。

    Windows 控制台默认是 cp936，而管道（echo ... | python -m agent.chat）里
    流进来的是 UTF-8 字节。不统一的话，中文指令在第二行开始就会被解成乱码，
    表现为「问了一句，它没反应」——最难查的那种静默失败。
    """
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


def _payload(turn) -> dict[str, Any]:
    """一轮对话的对外形状。原始报告单独放，避免把大 JSON 塞进对话气泡。"""
    from agent import trace as tr

    out = turn.outcome
    scan = turn.scan
    return {
        "reply": turn.reply,
        # 网页有卡片时用短版：同一份文件清单不必「文本一遍 + 卡片一遍」
        "reply_brief": getattr(turn, "reply_brief", "") or None,
        "kind": turn.ask.kind if turn.ask else "unclear",
        "report_url": ("/reports/" + Path(turn.report_path).name) if turn.report_path else None,
        "trace_url": ("/traces/" + Path(turn.trace_path).name) if turn.trace_path else None,
        "model_id": out.model_id if out else (turn.choice.model_id if turn.choice else None),
        "result_kind": out.result_kind if out else None,
        "usable": out.usable if out else None,
        "headline": out.headline if out else [],
        "seconds": out.seconds if out else None,
        "failed_checks": (out.failed_checks if out else [])[:8],
        "error": (out.error if out else None),
        "steps": turn.steps,
        # 侦察与选型的细节放这里，前端用折叠区展示——它们不该抢结论的位置，
        # 但缺了就没法回答「你凭什么这么选」。
        "scan": scan.to_dict() if scan is not None and hasattr(scan, "to_dict") else None,
        "data": tr._plain(turn.data),
        "choice": tr._plain(turn.choice),
        "llm": llm.status(),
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
        if p == "/api/traces":
            from agent import trace as tr
            self._json(200, {"rows": tr.recent(30)})
            return
        if p.startswith("/traces/"):
            # 追溯文件以 JSON 返回，前端折叠区直接渲染
            f = (ROOT / "agent" / "traces") / Path(p).name
            if f.exists() and f.suffix == ".json":
                self._send(200, f.read_bytes(), "application/json; charset=utf-8")
            else:
                self._json(404, {"error": "trace 不存在"})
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
        # 网页上填的数据文件夹：与命令行 --data-dir 等价，交给侦察角色。
        # 只接受本机路径——这个服务默认绑 127.0.0.1，不对外暴露。
        data_dir = body.get("data_dir")
        if isinstance(data_dir, str) and data_dir.strip():
            params = dict(params, data_dir=data_dir.strip())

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
def cli(text: str | None, catch: str | None, index: str | None,
        data_dir: str | None = None) -> int:
    o = get_orchestrator()
    files = {"catch": catch, "index": index} if catch else {}
    params = {"data_dir": data_dir} if data_dir else {}

    def run_one(line: str) -> None:
        turn = o.handle(line, files=files, params=params)
        print()
        print(turn.reply)
        if turn.report_path:
            print(f"\n报表：{turn.report_path}")
        if turn.trace_path:
            print(f"追溯：{turn.trace_path}")

    if text:
        run_one(text)
        return 0

    print("模型评估助手。输入 q 退出。")
    print("可以问：「支持哪些模型」「vast 是干什么的」，")
    print("也可以只说数据在哪：「数据在 D:\\项目\\蓝鳕，看看资源状态」。")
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
        run_one(line)


def show_trace(arg: str) -> int:
    """追溯：列最近几轮，或展开某一轮的全部步骤。"""
    from agent import trace as tr

    if arg in ("recent", "list", ""):
        rows = tr.recent(15)
        if not rows:
            print("还没有留痕记录。跑一轮对话就有了。")
            return 0
        print(f"{'时间':20s} {'类型':8s} {'模型':14s} {'结果':10s} 用户原话")
        for r in rows:
            verdict = ("可用" if r["usable"] else "诊断未过") if r["ok"] else "未执行"
            if r["ok"] is None:
                verdict = "—"
            print(f"{(r['ts'] or '')[:19]:20s} {(r['kind'] or ''):8s} "
                  f"{(r['model'] or '—'):14s} {verdict:10s} {(r['user_text'] or '')[:40]}")
        print(f"\n共 {len(rows)} 条。看单条详情：python -m agent.chat --trace <路径>")
        return 0

    data = tr.load(arg)
    if not data:
        print(f"读不到这个 trace：{arg}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def main() -> int:
    _utf8_stdio()
    ap = argparse.ArgumentParser(description="模型评估多智能体：对话入口")
    ap.add_argument("text", nargs="?", help="一句话提问；留空进入交互模式")
    ap.add_argument("--catch", help="渔获 CSV")
    ap.add_argument("--index", help="丰度指数 CSV")
    ap.add_argument("--data-dir", help="数据文件夹：让智能体自己进去找渔获与指数")
    ap.add_argument("--serve", action="store_true", help="启动网页对话服务")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--llm-check", action="store_true", help="实测 LLM 连通性后退出")
    ap.add_argument("--trace", nargs="?", const="recent",
                    help="查看追痕：不给值=列最近几轮；给路径=看那一轮的全部细节")
    args = ap.parse_args()

    if args.trace:
        return show_trace(args.trace)

    if args.llm_check:
        s = llm.selfcheck()
        print(f"模型：{s['model'] or '未配置'}　地址：{s['base_url'] or '未配置'}")
        print(f"凭据来源：{s['key_source'] or '无'}")
        if s["ok"]:
            print(f"连通正常（{s['latency_ms']} ms），回复：{s['reply']}")
            return 0
        print(f"不通：{s['error']}")
        return 1

    if args.serve:
        return serve(args.port, args.host)
    return cli(args.text, args.catch, args.index, args.data_dir)


if __name__ == "__main__":
    raise SystemExit(main())
