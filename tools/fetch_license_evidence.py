#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""许可证证据抓取（探测用，不写库）。

为什么不用 GitHub API 的 /license 端点：
未认证配额是 60 次/小时，43 条模型每条至少一次就会耗尽，重跑一次就锁死。
raw.githubusercontent.com 不走那个配额，代价是要自己猜分支名与文件名。

这条脚本只做一件事：把「能抓到的原文」落到磁盘上，不做任何判定。
判定必须基于原文，且必须区分「代码许可证」与「示例数据再分发」两层——
GPL 覆盖代码，不覆盖数据集。

用法：
  python tools/fetch_license_evidence.py --out .scratch/licenses
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]

# 分支名按命中率排序：master/main 覆盖绝大多数，其余是长尾。
BRANCHES = ("master", "main", "develop", "dev", "trunk")

# 文件名按规范化程度排序。LICENSE 优先于 COPYING（后者常是旧式 GPL 附件）。
LICENSE_NAMES = (
    "LICENSE",
    "LICENSE.md",
    "LICENSE.txt",
    "LICENCE",
    "LICENSE.rst",
    "COPYING",
    "COPYING.txt",
    "license",
)

# R 包把 License 写在 DESCRIPTION 的字段里，没有独立文件时这是唯一证据。
META_NAMES = ("DESCRIPTION", "pyproject.toml", "setup.py", "Cargo.toml")

# 非 GitHub 的包，走 CRAN 元信息。鱼评领域绝大多数 R 包在 CRAN 上。
CRAN_DESC = "https://cloud.r-project.org/web/packages/{pkg}/DESCRIPTION"

TIMEOUT = 25
UA = {"User-Agent": "FishAssessHub-license-audit/0.1 (research; contact via repo)"}


def fetch(url: str) -> tuple[int, str]:
    req = urllib.request.Request(url, headers=UA)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read()
            return resp.status, raw.decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # 网络抖动、DNS、TLS 都归到这里，但不静默
        return -1, f"{type(exc).__name__}: {exc}"


def probe_repo(repo_url: str) -> dict:
    """在 raw 上探 LICENSE / DESCRIPTION，返回第一个命中的原文。"""
    slug = repo_url.rstrip("/").split("github.com/")[-1]
    slug = "/".join(slug.split("/")[:2])
    tried = []
    for branch in BRANCHES:
        for name in LICENSE_NAMES + META_NAMES:
            url = f"https://raw.githubusercontent.com/{slug}/{branch}/{name}"
            status, text = fetch(url)
            tried.append({"url": url, "status": status})
            if status == 200 and text.strip():
                return {"repo": repo_url, "slug": slug, "branch": branch,
                        "file": name, "url": url, "text": text, "tried": len(tried)}
            if status == 404:
                continue
    return {"repo": repo_url, "slug": slug, "hit": None, "tried": len(tried)}


def probe_cran(pkg: str) -> dict:
    url = CRAN_DESC.format(pkg=pkg)
    status, text = fetch(url)
    return {"cran_pkg": pkg, "url": url, "status": status, "text": text}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=".scratch/licenses")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    out_dir = ROOT / args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    reg = yaml.safe_load((ROOT / "registry/models.yaml").read_text(encoding="utf-8"))
    models = reg["models"]

    # 已知的 CRAN 包名映射：registry 的 model_id 不等于包名，硬映射比猜可靠。
    # 只列本轮确实需要核实的，猜不出来的留空等人工判定。
    cran_map = {
        "dbsra": "fishmethods",
        "lbspr": "LBSPR",
        "tropfishr": "TropFishR",
        "mlz": "MLZ",
        "lfda": "LFDA",
        "fisat": "FSA",
        "r4ss": "r4ss",
        "ss3sim": "ss3sim",
        "ss3diags": "ss3diags",
        "ramlegacy": "ramlegacy",
        "sdmtmb": "sdmTMB",
        "vast": "VAST",
        "mizer": "mizer",
        "rpath": "Rpath",
        "rceattle": "Rceattle",
        "fims": "FIMS",
        "openmse": "openMSE",
        "ssmse": "SSMSE",
        "dcac": "DCA",
        "asap": None,
    }

    jobs = []
    for m in models:
        repo = m["sources"].get("repo")
        if repo and "github.com" in repo:
            jobs.append(("repo", m["model_id"], repo))
        elif cran_map.get(m["model_id"]):
            jobs.append(("cran", m["model_id"], cran_map[m["model_id"]]))

    results: dict[str, dict] = {}

    def work(job):
        kind, mid, target = job
        if kind == "repo":
            return mid, probe_repo(target)
        return mid, probe_cran(target)

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        for mid, res in pool.map(work, jobs):
            results[mid] = res

    (out_dir / "raw.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # 原文单独落盘，便于人工核读；JSON 里只留定位信息。
    for mid, res in results.items():
        text = res.get("text") or ""
        if text:
            safe = res.get("file") or "CRAN_DESCRIPTION"
            (out_dir / f"{mid}__{safe}").write_text(text, encoding="utf-8")

    hit = sum(1 for r in results.values() if r.get("text"))
    print(f"共 {len(models)} 条模型，发起 {len(jobs)} 次探测，命中原文 {hit} 条")
    for mid, res in sorted(results.items()):
        if res.get("text"):
            print(f"  OK   {mid:18s} {res.get('url')}")
        else:
            print(f"  MISS {mid:18s} tried={res.get('tried')} status={res.get('status')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
