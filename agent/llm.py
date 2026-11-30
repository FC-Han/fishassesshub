# -*- coding: utf-8 -*-
"""可选的 LLM 接入。没有凭据时，整条链路照常工作，只是理解与措辞退化成规则。

这个模块的立场：
  1. **LLM 不产数字**。它只做两件事——把用户口语转成结构化参数、把已经算好的
     结果讲成人话。任何一个数都必须能追到工具输出或模型报告。
  2. **没有 LLM 也能跑**。本机当前没有任何可用的 API key，如果整条链路依赖
     LLM，那这个多智能体就是个演示品。所以规则引擎是主路径，LLM 是可选的
     增强项——有就用，没有就退。
  3. **失败不重试到天荒地老**。一次超时就退回规则，不阻塞用户。

配置来源（任一即可）：
  · 环境变量 FISHASSESS_LLM_BASE / FISHASSESS_LLM_KEY / FISHASSESS_LLM_MODEL
  · config/llm.json  {"base_url": "...", "api_key": "...", "model": "..."}
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CFG = ROOT / "config" / "llm.json"


def _config() -> dict[str, str]:
    cfg: dict[str, str] = {}
    if CFG.exists():
        try:
            cfg = {k: str(v) for k, v in json.loads(CFG.read_text(encoding="utf-8")).items()}
        except Exception:
            cfg = {}
    base = os.environ.get("FISHASSESS_LLM_BASE") or cfg.get("base_url") or ""
    key = os.environ.get("FISHASSESS_LLM_KEY") or cfg.get("api_key") or ""
    model = os.environ.get("FISHASSESS_LLM_MODEL") or cfg.get("model") or ""
    return {"base_url": base.rstrip("/"), "api_key": key, "model": model}


def available() -> bool:
    c = _config()
    return bool(c["base_url"] and c["api_key"] and c["model"])


def status() -> dict[str, Any]:
    c = _config()
    return {
        "available": available(),
        "model": c["model"] or None,
        "base_url": c["base_url"] or None,
        # 只报「有没有」，不回显 key 的任何片段
        "has_key": bool(c["api_key"]),
    }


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


def json_chat(messages: list[dict[str, str]], *, timeout: float = 25.0) -> dict[str, Any] | None:
    """要求返回 JSON 对象。模型多包一层 ```json 也能剥掉。"""
    raw = chat(messages, timeout=timeout)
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
