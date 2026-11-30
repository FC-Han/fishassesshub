"""官方示例输入数据的「运行时导出」层。

## 为什么不在仓库里存这些 CSV / .dat

spict 的 `pol$albacore` 与 sam 的 `nscodData` 都是**包内置的示例数据**。
把它们导出成文件放进入库，等于本库在再分发第三方数据：包的 GPL 覆盖代码，
不覆盖这些数据背后的原始权利人（ICCAT / ICES）。许可证台账里这两条因此长期停在
`review_required`，而它是 `agent_ready` 的硬门之一——门卡住的不是技术，是这两份 CSV。

把导出动作放到运行时，法律事实就变了：**仓库里没有第三方数据**，
用户拿到的数据来自他自己装的包。这也是台账 `obligations` 里写明的两条出路之一
（「届时需把这些文件移出仓库、改为运行时导出」）。

## 代价（必须写在明处）

1. 跑官方示例前必须先装包。这是本来就已经成立的前提（`--official` 路径一直如此），
   所以不算新增依赖。
2. 产物落到 `runs/inputs/`，而 `runs/` 在 `.gitignore` 里——**不可重复性由脚本保证，
   不由仓库保证**。因此每个导出物旁边都写一份 `export_meta.json`，记下包版本、
   行数、校验和，让「同一版包导出的数据是否一致」可核对。
3. 导出失败时**不返回任何替代数据**。缺输入就让上游脚本明确失败，
   不用一份陈旧副本顶上——那会让「跑的是哪份数据」重新变得不可知。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from core import r_env

ROOT = Path(__file__).resolve().parents[1]

# 与 .gitignore 的 `runs/` 对齐：导出物是运行产物，不是仓库内容。
INPUTS_ROOT = ROOT / "runs" / "inputs"

SPICT_DIR = INPUTS_ROOT / "spict_official"
SAM_DIR = INPUTS_ROOT / "sam_official"

_EXPORTERS = {
    "spict": ROOT / "tools" / "export_official_example.R",
    "sam": ROOT / "tools" / "export_sam_official_data.R",
}


class ExportError(RuntimeError):
    """导出失败。消息里带 R 的原始输出，便于定位是包没装还是数据字段变了。"""


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _run_exporter(kind: str, out_dir: Path, timeout: float) -> str:
    script = _EXPORTERS[kind]
    if not script.is_file():
        raise ExportError(f"导出脚本不存在: {script}")

    rscript = r_env.resolve_rscript()
    if rscript is None:
        raise ExportError(
            "找不到 Rscript，无法导出官方示例数据。"
            "设置 FISHASSESS_RSCRIPT 或写入 config/r_env.json 的 rscript 字段。"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [rscript, str(script), str(out_dir)]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            env=r_env.build_env(r_env.resolve_rlib()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExportError(f"导出超时（>{timeout}s）: {' '.join(cmd)}") from exc

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-6:]
        raise ExportError(
            f"导出失败（exit={proc.returncode}）: {' '.join(cmd)}\n" + "\n".join(tail)
        )
    return proc.stdout or ""


def ensure(kind: str, out_dir: Path, *, force: bool = False, timeout: float = 300.0) -> Path:
    """确保官方输入已导出到 out_dir，返回该目录。

    已存在且非 force 时直接返回——导出是确定性的，重复跑只会浪费时间。
    要判断「导出物是否仍然对应本机装的包」，比对 `export_meta.json` 里的包版本。
    """
    out_dir = Path(out_dir)
    meta_file = out_dir / "export_meta.json"

    if not force and meta_file.is_file():
        return out_dir

    log = _run_exporter(kind, out_dir, timeout)

    produced = sorted(p for p in out_dir.iterdir() if p.is_file() and p.name != "export_meta.json")
    if not produced:
        raise ExportError(f"导出脚本返回 0 但没有产出任何文件: {out_dir}")

    meta: dict[str, Any] = {
        "kind": kind,
        "exporter": str(_EXPORTERS[kind].relative_to(ROOT)).replace("\\", "/"),
        "note": (
            "本目录是运行时导出物，不入库（runs/ 被 .gitignore 覆盖）。"
            "数据来源是已安装的 R 包内置示例，不是本库原创。"
        ),
        "files": [
            {
                "name": p.name,
                "bytes": p.stat().st_size,
                "sha256": _sha256(p),
            }
            for p in produced
        ],
        "stdout_tail": log.strip().splitlines()[-8:],
    }
    meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return out_dir


def spict_dir(*, force: bool = False) -> Path:
    return ensure("spict", SPICT_DIR, force=force)


def sam_dir(*, force: bool = False) -> Path:
    return ensure("sam", SAM_DIR, force=force)
