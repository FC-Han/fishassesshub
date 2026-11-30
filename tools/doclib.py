#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""资料库索引工具：查、看、核、下载。

不做的三件事（刻意的）：
  1. 不把官方 PDF 收进仓库——许可证没清，见 docs/license-audit.md；
  2. 不因为链接返回 200 就认为内容对——只核可达性，不核内容；
  3. 不在 catalog 里补「看起来像」的 URL——未核实就留空。

用法：
  python tools/doclib.py search <关键词> [--model spict] [--type paper]
  python tools/doclib.py show <doc_id>
  python tools/doclib.py coverage
  python tools/doclib.py check
  python tools/doclib.py verify            # 只写 link-check.json，不改 catalog
  python tools/doclib.py fetch <doc_id>

退出码：0 正常；1 结构校验失败；2 文件缺失。
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "library" / "catalog.yaml"
REGISTRY = ROOT / "registry" / "models.yaml"
LINKCHECK = ROOT / "library" / "link-check.json"
CACHE = ROOT / "library" / "cache"

REQUIRED_DOC_FIELDS = ("doc_id", "model_id", "doc_type", "title", "access", "redistribution", "link_status")


def load_catalog() -> dict[str, Any]:
    if not CATALOG.exists():
        print(f"缺少 {CATALOG}", file=sys.stderr)
        sys.exit(2)
    with CATALOG.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def load_registry_ids() -> dict[str, dict[str, Any]]:
    with REGISTRY.open(encoding="utf-8") as fh:
        reg = yaml.safe_load(fh)
    return {m["model_id"]: m for m in reg["models"]}


def cmd_search(args: argparse.Namespace) -> int:
    cat = load_catalog()
    q = (args.query or "").lower()
    hits = []
    for d in cat["documents"]:
        if args.model and d["model_id"] != args.model:
            continue
        if args.type and d["doc_type"] != args.type:
            continue
        haystack = " ".join(
            [d.get("title", ""), d.get("note", ""), d.get("use_when", ""), " ".join(d.get("topics") or [])]
        ).lower()
        if q and q not in haystack:
            continue
        hits.append(d)

    if not hits:
        print(f"没有命中：{args.query or '(空)'}")
        return 0

    print(f"命中 {len(hits)} 条：\n")
    for d in hits:
        print(f"  {d['doc_id']:<20} [{d['doc_type']:<10}] {d['model_id']}")
        print(f"    {d['title']}")
        if d.get("use_when"):
            print(f"    什么时候用：{d['use_when']}")
        print(f"    链接：{d.get('url') or '(未核实，故意留空)'}  状态={d['link_status']}")
        print()
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    cat = load_catalog()
    for d in cat["documents"]:
        if d["doc_id"] == args.doc_id:
            for k, v in d.items():
                print(f"{k:<16} {v}")
            return 0
    print(f"没有 doc_id = {args.doc_id}")
    return 1


def cmd_coverage(_: argparse.Namespace) -> int:
    cat = load_catalog()
    reg = load_registry_ids()
    by_model: Counter[str] = Counter(d["model_id"] for d in cat["documents"])

    print(f"文档条目：{len(cat['documents'])}   覆盖模型：{len(by_model)}\n")
    print("按批次看覆盖（批次来自 registry）：")
    for batch in (1, 2, 3):
        ids = [m for m, v in reg.items() if v.get("batch") == batch]
        zero = [m for m in ids if m not in by_model]
        print(f"  批次 {batch}: {len(ids)} 个模型中 {len(ids) - len(zero)} 个有文档，{len(zero)} 个没有")
        if zero:
            print(f"    缺口：{', '.join(sorted(zero)[:12])}{' ...' if len(zero) > 12 else ''}")

    orphans = sorted(m for m in by_model if m not in reg)
    if orphans:
        print(f"\n⚠ 有文档但 registry 里没有这个 model_id：{', '.join(orphans)}")
    print("\n文档最多的模型：")
    for m, n in by_model.most_common(6):
        print(f"  {m:<14} {n}")
    return 0


def cmd_check(_: argparse.Namespace) -> int:
    cat = load_catalog()
    reg = load_registry_ids()
    errors: list[str] = []
    seen: set[str] = set()

    for d in cat["documents"]:
        tag = d.get("doc_id", "<无 doc_id>")
        for f in REQUIRED_DOC_FIELDS:
            if not d.get(f):
                errors.append(f"[{tag}] 缺必填字段 {f}")
        if tag in seen:
            errors.append(f"[{tag}] doc_id 重复")
        seen.add(tag)
        if d.get("model_id") not in reg:
            errors.append(f"[{tag}] model_id={d.get('model_id')} 不在 registry 中")
        if d.get("link_status") == "verified":
            if not d.get("url"):
                errors.append(f"[{tag}] 声明 verified 却没有 url")
            if not d.get("verified_on"):
                errors.append(f"[{tag}] 声明 verified 却没有 verified_on")
        if d.get("link_status") not in ("verified", "unverified", "broken"):
            errors.append(f"[{tag}] 非法 link_status={d.get('link_status')}")
        if d.get("link_status") == "unverified" and d.get("verified_on"):
            errors.append(f"[{tag}] 未核实却填了 verified_on")
        if d.get("link_status") == "broken" and not d.get("url"):
            errors.append(f"[{tag}] 标记 broken 必须有 url（否则不知道哪条坏了）")

    total = len(cat["documents"])
    verified = sum(1 for d in cat["documents"] if d.get("link_status") == "verified")
    broken = sum(1 for d in cat["documents"] if d.get("link_status") == "broken")
    openacc = sum(1 for d in cat["documents"] if d.get("access") == "open")
    print(f"条目总数: {total}")
    print(f"link_status: verified={verified}  unverified={total - verified - broken}  broken={broken}")
    print(f"开放获取: {openacc} / {total}")
    print(f"可再分发(redistribution=allowed): {sum(1 for d in cat['documents'] if d.get('redistribution') == 'allowed')}")

    if errors:
        print(f"\n发现 {len(errors)} 条违规：")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("\n通过：字段、唯一性、model_id 归属与链接纪律均符合规范。")
    return 0


def _probe_curl(url: str, timeout: float = 20.0) -> int | None:
    """urllib 在这台机器上连 GitHub 会失败、curl 却能通（2026-11-18 实测）。
    探测工具本身不可靠时不能把结论当事实，所以这里做一次独立兜底。"""
    import subprocess
    import tempfile

    with tempfile.NamedTemporaryFile(delete=True) as tmp:
        proc = subprocess.run(
            ["curl", "-sS", "-L", "-m", str(int(timeout)), "-o", tmp.name, "-w", "%{http_code}", url],
            capture_output=True,
            text=True,
        )
    raw = (proc.stdout or "").strip()
    try:
        code = int(raw)
    except ValueError:
        return None
    return code if code > 0 else None


def _probe(url: str, timeout: float = 15.0) -> tuple[int | None, str]:
    headers = {"User-Agent": "FishAssessHub-doclib/0.1 (+link check)"}
    last: int | None = None
    last_err = "unreachable"
    for method in ("HEAD", "GET"):
        req = urllib.request.Request(url, method=method, headers=headers)
        if method == "GET":
            req.add_header("Range", "bytes=0-1024")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status, resp.geturl()
        except urllib.error.HTTPError as exc:
            last = exc.code
            if exc.code in (403, 405, 429) and method == "HEAD":
                continue
            return exc.code, url
        except Exception as exc:  # noqa: BLE001
            last_err = f"{type(exc).__name__}: {exc}"
            continue

    # urllib 全军覆没：不直接判死，换 curl 再问一次
    code = _probe_curl(url, timeout)
    if code is not None:
        return code, f"curl fallback (urllib: {last_err})"
    return last, last_err


def cmd_verify(args: argparse.Namespace) -> int:
    cat = load_catalog()
    targets = [d for d in cat["documents"] if d.get("url")]
    print(f"核验 {len(targets)} 条链接（只核可达性，不核内容）...\n")
    results = []
    for d in targets:
        code, final = _probe(d["url"])
        if code is not None and 200 <= code < 400:
            verdict = "ok"
        elif code in (404, 410):
            # 服务器明确说「没有这个页面」——这才叫死链
            verdict = "broken"
        else:
            # 连不上 / 403 / 503：可能是网络、UA 或临时故障，不能据此判定链接失效
            verdict = "inconclusive"
        results.append(
            {
                "doc_id": d["doc_id"],
                "url": d["url"],
                "http_status": code,
                "verdict": verdict,
                "final_url": final if verdict == "ok" else None,
                "error": None if verdict != "inconclusive" else final,
            }
        )
        mark = {"ok": "ok", "broken": "DEAD", "inconclusive": "????"}[verdict]
        print(f"  [{mark:^4}] {str(code):<5} {d['doc_id']:<20} {d['url'][:66]}")

        if verdict == "ok":
            d["link_status"] = "verified"
            d["verified_on"] = date.today().isoformat()
            d.pop("last_check", None)
        elif verdict == "broken":
            d["link_status"] = "broken"
            d["verified_on"] = None
            d["last_check"] = {"on": date.today().isoformat(), "http_status": code}
        else:
            # 结论不明时保持原状态，只记录这一次核验的事实
            d["last_check"] = {"on": date.today().isoformat(), "http_status": code, "error": final}

    cat["checked_on"] = date.today().isoformat()
    LINKCHECK.write_text(
        json.dumps({"checked_on": cat["checked_on"], "results": results}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    # 刻意不自动改写 catalog.yaml：yaml.safe_dump 会把文件里的纪律注释全部抹掉，
    # 而注释正是这份索引的价值所在（2026-11-18 踩过）。改为输出待应用的变更。
    print("\n未改写 catalog.yaml（自动重写会抹掉注释）。需要手动应用的变更：")
    for r in results:
        if r["verdict"] == "ok":
            print(f"  {r['doc_id']}: link_status -> verified, verified_on -> {date.today().isoformat()}")
        elif r["verdict"] == "broken":
            print(f"  {r['doc_id']}: link_status -> broken（HTTP {r['http_status']}，地址错了或页面已删）")

    ok = sum(1 for r in results if r["verdict"] == "ok")
    dead = [r for r in results if r["verdict"] == "broken"]
    unclear = [r for r in results if r["verdict"] == "inconclusive"]
    print(f"\n结果：可达 {ok}，确认失效 {len(dead)}，无法判定 {len(unclear)}")
    for r in dead:
        print(f"  确认失效 {r['http_status']}: {r['doc_id']} {r['url']}")
    if unclear:
        print("  无法判定不等于失效：可能是网络/UA/临时故障，未改动其 link_status")
    print(f"明细：{LINKCHECK.relative_to(ROOT)}")
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    cat = load_catalog()
    doc = next((d for d in cat["documents"] if d["doc_id"] == args.doc_id), None)
    if doc is None:
        print(f"没有 doc_id = {args.doc_id}")
        return 1
    if not doc.get("url"):
        print("该条目没有已核实的 URL，无法下载")
        return 1
    CACHE.mkdir(parents=True, exist_ok=True)
    suffix = doc["url"].split("?")[0].rsplit(".", 1)[-1][:5] if "." in doc["url"] else "bin"
    out = CACHE / f"{doc['doc_id']}.{suffix}"
    print(f"下载 {doc['url']}\n  -> {out}")
    urllib.request.urlretrieve(doc["url"], out)  # noqa: S310
    print(f"完成：{out.stat().st_size / 1024:.0f} KB（该目录已 gitignore，仅本地保留）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="FishAssessHub 资料库索引工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("search", help="按关键词/模型/类型检索")
    p.add_argument("query", nargs="?", default="")
    p.add_argument("--model")
    p.add_argument("--type")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("show", help="显示单条完整记录")
    p.add_argument("doc_id")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("coverage", help="文档覆盖缺口")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("check", help="结构校验（不联网）")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("verify", help="链接可达性核验（联网，只写 link-check.json）")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("fetch", help="下载全文到 library/cache（本地）")
    p.add_argument("doc_id")
    p.set_defaults(func=cmd_fetch)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
