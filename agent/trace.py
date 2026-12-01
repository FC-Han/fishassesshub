# -*- coding: utf-8 -*-
"""一轮对话的完整痕迹，落盘成 JSON。

为什么必须落盘
--------------
`Turn.steps` 在内存里，进程一退就没了。而这个系统对外最硬的承诺是
「每个数都能追到出处」——追不了就只能信，信不是证据。

trace 里记的是**发生了什么**，不是**结论对不对**。它包含：
  · 用户原话（一字不改）
  · 接待角色怎么理解这句话的（含 confidence 与 rationale）
  · 侦察看到了哪些文件、为什么那样分类
  · 数据体检的原始 findings
  · 选型选了谁、排除了谁、理由是什么
  · 执行的真实耗时、退出码、诊断
  · 最终回复与报表路径
  · 这一轮 LLM 有没有参与、用的哪个模型

不记的东西：api_key（任何形式，含片段）、用户环境变量、与结论无关的调试输出。
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TRACES = ROOT / "agent" / "traces"


def _plain(obj: Any) -> Any:
    """把 dataclass / Path / 自定义对象转成可 JSON 化的结构。"""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, Path):
        return str(obj)
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: _plain(v) for k, v in asdict(obj).items()}
    if hasattr(obj, "to_dict"):
        try:
            return _plain(obj.to_dict())
        except Exception:
            return repr(obj)
    if isinstance(obj, (list, tuple)):
        return [_plain(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _plain(v) for k, v in obj.items()}
    return str(obj)


def build(turn: Any) -> dict[str, Any]:
    from agent import llm  # 延迟导入：trace 可能在无凭据环境下被调用

    st = llm.status()
    return {
        "schema": "fah-trace/1",
        "ts": datetime.now().isoformat(timespec="seconds"),
        "user_text": turn.user_text,
        "final_kind": (turn.ask.kind if turn.ask else None),
        "llm": {
            "used": bool(st.get("available")),
            "model": st.get("model"),
            "provider": st.get("provider"),
        },
        "ask": _plain(turn.ask),
        "scan": _plain(turn.scan),
        "data": _plain(turn.data),
        "choice": _plain(turn.choice),
        "outcome": _plain(turn.outcome),
        "steps": _plain(turn.steps),
        "reply": turn.reply,
        "report_path": turn.report_path,
    }


def write(turn: Any, out_dir: str | Path | None = None) -> str:
    """写一份 trace，返回路径。失败不抛——报表与答复不能因为留痕失败而丢。"""
    d = Path(out_dir) if out_dir else TRACES
    try:
        d.mkdir(parents=True, exist_ok=True)
        payload = build(turn)
        blob = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        # 文件名带内容指纹：同样输入重跑不会互相覆盖（例如换模型再跑一次）
        digest = hashlib.sha256(
            (payload["user_text"] + payload["ts"]).encode("utf-8")
        ).hexdigest()[:8]
        path = d / f"{time.strftime('%Y%m%d-%H%M%S')}-{digest}.json"
        path.write_text(blob, encoding="utf-8")
        return str(path)
    except OSError:
        return ""


def load(path: str | Path) -> dict[str, Any] | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def recent(n: int = 10) -> list[dict[str, Any]]:
    """最近 n 条 trace 的摘要，按时间倒序。"""
    if not TRACES.exists():
        return []
    rows: list[dict[str, Any]] = []
    for f in sorted(TRACES.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:n]:
        data = load(f)
        if not data:
            continue
        out = data.get("outcome") or {}
        rows.append({
            "path": str(f),
            "ts": data.get("ts"),
            "user_text": data.get("user_text"),
            "kind": data.get("final_kind"),
            "model": (out or {}).get("model_id") or ((data.get("choice") or {}).get("model_id")),
            "ok": (out or {}).get("ok"),
            "usable": (out or {}).get("usable"),
            "seconds": (out or {}).get("seconds"),
            "llm_used": (data.get("llm") or {}).get("used"),
        })
    return rows
