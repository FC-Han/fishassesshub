# -*- coding: utf-8 -*-
"""可选的 LLM 接入。没有凭据时，整条链路照常工作，只是理解与措辞退化成规则。

这个模块的立场：
  1. **LLM 不产数字**。它只做两件事——把用户口语转成结构化参数、把已经算好的
     结果讲成人话。任何一个数都必须能追到工具输出或模型报告。
  2. **没有 LLM 时，两条路要分清**。工作台默认的多智能体模式会明确返回
     「需要模型凭据」，不假装思考；`--rules` 的确定性规则模式则完整可用。
     两者不互相冒充——最坏的做法是静默降级，让用户以为智能体在决策。
  3. **失败不重试到天荒地老**。一次超时就退回规则，不阻塞用户。

配置来源（优先级从高到低，任一即可）：
  · 环境变量 DEEPSEEK_API_KEY / FISHASSESS_LLM_KEY（推荐，不落盘）
  · 环境变量 FISHASSESS_LLM_BASE / FISHASSESS_LLM_MODEL（不填则用 DeepSeek 预设）
  · config/llm.json  {"api_key": "...", "base_url": "...", "model": "...", "key_file": "..."}
    —— `key_file` 指向一个含 `KEY=VALUE` 的 .env 文件，用于「凭据已在别处、不想再复制一份」
    的场景。只读取、不回显、不搬运。

DeepSeek 预设：base_url=https://api.deepseek.com/v1，model=deepseek-chat。
只要给了 key，其余两项不用写。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CFG = ROOT / "config" / "llm.json"

# DeepSeek 官方接口是 OpenAI 兼容的，所以只要 key 就能用；换别家改这两项或写进 config。
DEEPSEEK_BASE = "https://api.deepseek.com/v1"
DEEPSEEK_MODEL = "deepseek-chat"

_KEY_PAT = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def _read_key_file(path: str) -> str:
    """从 .env 里取 key。只认 `KEY=VALUE`，返回值给调用方，不写日志、不回显。"""
    p = Path(path).expanduser()
    if not p.exists():
        return ""
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _KEY_PAT.match(line)
        if m and "KEY" in m.group(1).upper():
            return m.group(2).strip().strip('"').strip("'")
    return ""


def _file_cfg() -> dict[str, str]:
    if not CFG.exists():
        return {}
    try:
        raw = json.loads(CFG.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return {k: str(v) for k, v in raw.items() if v is not None}


def _config() -> dict[str, str]:
    f = _file_cfg()
    # key 的四个来源，先到先得。环境变量优先于文件——同一台机器上换 key 不该改文件。
    key = (os.environ.get("DEEPSEEK_API_KEY")
           or os.environ.get("FISHASSESS_LLM_KEY")
           or f.get("api_key")
           or "")
    if not key and f.get("key_file"):
        key = _read_key_file(f["key_file"])
    base = os.environ.get("FISHASSESS_LLM_BASE") or f.get("base_url") or ""
    model = os.environ.get("FISHASSESS_LLM_MODEL") or f.get("model") or ""
    # 有 key 但没指定地址 → 按 DeepSeek 预设补全。反过来（没 key）不补，
    # 否则 status() 会显示「已配置地址和模型」，让人以为只差点一下就能用。
    if key:
        base = base or DEEPSEEK_BASE
        model = model or DEEPSEEK_MODEL
    return {"base_url": base.rstrip("/"), "api_key": key, "model": model}


def available() -> bool:
    c = _config()
    return bool(c["base_url"] and c["api_key"] and c["model"])


def status() -> dict[str, Any]:
    c = _config()
    f = _file_cfg()
    return {
        "available": available(),
        "model": c["model"] or None,
        "base_url": c["base_url"] or None,
        # 只报「有没有」和「从哪来」，不回显 key 的任何片段
        "has_key": bool(c["api_key"]),
        "key_source": _key_source(f),
        "provider": "deepseek" if "deepseek" in (c["base_url"] or "") else None,
    }


def _key_source(f: dict[str, str]) -> str | None:
    """key 从哪来的。排查「明明填了却不生效」时，这一项比有没有 key 更有用。"""
    if os.environ.get("DEEPSEEK_API_KEY"):
        return "env:DEEPSEEK_API_KEY"
    if os.environ.get("FISHASSESS_LLM_KEY"):
        return "env:FISHASSESS_LLM_KEY"
    if f.get("api_key"):
        return "file:config/llm.json"
    if f.get("key_file"):
        return f"key_file:{f['key_file']}"
    return None


def chat(messages: list[dict[str, str]], *, temperature: float = 0.0,
         timeout: float = 25.0, max_tokens: int = 900) -> str | None:
    """一次非流式调用。任何异常都返回 None，由调用方退回规则。"""
    c = _config()
    if not available():
        return None
    url = f"{c['base_url']}/chat/completions"
    body = json.dumps({
        "model": c["model"],
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {c['api_key']}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("choices") or [{}])[0].get("message", {}).get("content")
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, OSError):
        return None


def _parse_json(raw: str | None) -> dict[str, Any] | None:
    if not raw:
        return None
    s = raw.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[-1]
        if s.endswith("```"):
            s = s[:-3]
        s = s.strip()
    start, end = s.find("{"), s.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        obj = json.loads(s[start:end + 1])
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        return None


def json_chat(messages: list[dict[str, str]], *, timeout: float = 25.0,
              max_tokens: int = 900) -> dict[str, Any] | None:
    """要求返回 JSON 对象。模型多包一层 ```json 也能剥掉。

    被截断的长回答要自动扩容重试一次：选型智能体要把候选卡的理由一条条写出来，
    900 token 经常不够，JSON 少了右括号——这时它不是「不会回答」，是字数被掐了。
    当成失败直接丢掉，用户看到的就是「选型连续报错」，然后整条链路空转。
    """
    raw = chat(messages, timeout=timeout, max_tokens=max_tokens)
    got = _parse_json(raw)
    if got is not None:
        return got
    # 花括号不平衡 = 被截断，不是格式错。扩一倍再要一次（上限 4000）。
    if raw and raw.count("{") > raw.count("}") and max_tokens < 4000:
        return _parse_json(chat(messages, timeout=timeout,
                                max_tokens=min(max_tokens * 2, 4000)))
    return None


def selfcheck(timeout: float = 30.0) -> dict[str, Any]:
    """真发一次最小请求。返回的是实况，不是「配置看起来对」。

    为什么要有这个：`available()=True` 只说明三项都填了，不说明 key 有效、
    余额够、网络通。配 LLM 最常见的失败是「都填了但 401」，而那时规则引擎
    会安静地接管，用户以为模型在思考，其实是正则在匹配。
    """
    c = _config()
    out: dict[str, Any] = {
        "available": available(),
        "model": c["model"] or None,
        "base_url": c["base_url"] or None,
        "key_source": _key_source(_file_cfg()),
        "ok": False,
        "latency_ms": None,
        "reply": None,
        "error": None,
    }
    if not out["available"]:
        out["error"] = "未配置（缺 key 或地址）。设置 DEEPSEEK_API_KEY 即可启用。"
        return out

    body = json.dumps({
        "model": c["model"],
        "messages": [{"role": "user", "content": "只回复两个字：通了"}],
        "temperature": 0.0,
        "max_tokens": 16,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{c['base_url']}/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {c['api_key']}"},
        method="POST",
    )
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        out["latency_ms"] = int((time.monotonic() - t0) * 1000)
        out["ok"] = True
        out["reply"] = (data.get("choices") or [{}])[0].get("message", {}).get("content")
        out["usage"] = data.get("usage")
    except urllib.error.HTTPError as exc:
        out["latency_ms"] = int((time.monotonic() - t0) * 1000)
        # 401/402/429 的含义完全不同，原样报出去才有用
        hint = {401: "key 无效或已过期", 402: "账户余额不足",
                429: "触发限流", 404: "base_url 或 model 名不对"}.get(exc.code, "")
        out["error"] = f"HTTP {exc.code} {hint}".strip()
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        out["latency_ms"] = int((time.monotonic() - t0) * 1000)
        out["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
    except json.JSONDecodeError:
        out["error"] = "响应不是 JSON，可能 base_url 指向了非 OpenAI 兼容接口"
    return out
