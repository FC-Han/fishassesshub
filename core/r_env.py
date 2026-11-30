"""统一的 R 运行时定位与子进程环境构造。

存在理由
--------
SPiCT / LBSPR / JABBA / SS3 之后每个适配器都要调 R，如果各自 ``shutil.which("Rscript")``，
会退化成「谁在 PATH 里就用谁」。本项目有两条硬约束，必须由单一模块统一兜住：

1. **包必须来自项目私有库** ``<root>/.rlib``，不能从 R 的系统库或用户库解析到同名包。
   否则同一个 ``spict`` 到底是不是我们审计过的那个版本，无法回答。
2. **不能污染用户环境**：不写 ``~/.Rprofile``、不改注册表、不往
   ``Documents/R/win-library`` 里装东西。所有影响只存在于本进程的子环境变量里。

因此这里只做三件事：找 Rscript、算私有库路径、构造子进程 env。不做任何安装。
安装见 ``tools/install_r_deps.R``。
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PRIVATE_LIB = PROJECT_ROOT / ".rlib"
CONFIG_FILE = PROJECT_ROOT / "config" / "r_env.json"

# 显式列出的候选路径。不扫全盘：扫盘在 Windows 上慢且可能触发权限问题。
_RSCRIPT_CANDIDATES = (
    "D:/R-4.6.1/bin/x64/Rscript.exe",
    "D:/R-4.6.1/bin/Rscript.exe",
    "C:/Program Files/R/R-4.6.1/bin/x64/Rscript.exe",
)


def _read_config() -> dict[str, Any]:
    if not CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _rscript_from_registry() -> str | None:
    """从 Windows 注册表读 R 安装路径。

    比扫目录可靠，且是 R 官方安装器自己写的键。
    """
    if sys.platform != "win32":
        return None
    try:
        import winreg  # noqa: PLC0415 - 仅 Windows 可用，延迟导入
    except ImportError:
        return None

    views = [winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY]
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in views:
            try:
                with winreg.OpenKey(root, r"SOFTWARE\R-core\R", 0, winreg.KEY_READ | view) as key:
                    install_path, _ = winreg.QueryValueEx(key, "InstallPath")
            except OSError:
                continue
            for rel in ("bin/x64/Rscript.exe", "bin/Rscript.exe"):
                cand = Path(install_path) / rel
                if cand.exists():
                    return str(cand)
    return None


def resolve_rscript(explicit: str | None = None, autodiscover: bool = True) -> str | None:
    """按确定性顺序定位 Rscript。

    顺序：显式参数 → FISHASSESS_RSCRIPT → config/r_env.json → PATH → 注册表 → 候选路径。
    PATH 排在配置文件之前是有意的：容器/CI 里用 PATH 覆盖更自然。

    两条刻意的「不回落」规则：
      * 显式参数或已设置的 FISHASSESS_RSCRIPT **一律原样返回**，不做存在性检查、不回落。
        若该路径不存在，应由调用方报「指定的 R 不可用」，而不是悄悄换成另一个 R——
        否则「我们审计的到底是哪个解释器」这个问题就答不上来了。
      * 该变量被设为空字符串，表示「明确断言本机没有可用 R」，直接返回 None，
        用于在测试/CI 里验证环境缺失的分支，而不必去 mock 整条探测链。
    """
    if explicit is not None:
        return str(explicit)

    if "FISHASSESS_RSCRIPT" in os.environ:
        return os.environ["FISHASSESS_RSCRIPT"] or None  # 空字符串 = 显式禁用

    if not autodiscover:
        return None

    cfg_val = _read_config().get("rscript")
    if cfg_val and Path(cfg_val).exists():
        return str(Path(cfg_val))

    which = shutil.which("Rscript")
    if which:
        return which

    from_reg = _rscript_from_registry()
    if from_reg:
        return from_reg

    for cand in _RSCRIPT_CANDIDATES:
        if Path(cand).exists():
            return str(Path(cand))

    for pattern in ("C:/Program Files/R/*/bin/x64/Rscript.exe", "D:/R-*/bin/x64/Rscript.exe"):
        hits = sorted(glob.glob(pattern), reverse=True)
        if hits:
            return hits[0]

    return None


def resolve_rlib(explicit: str | Path | None = None) -> Path:
    """返回私有库路径。

    顺序：显式参数 → FISHASSESS_R_LIBS → config/r_env.json → ``<root>/.rlib``。
    默认值始终存在，所以调用方永远拿到一个可用（可能尚未创建）的路径。
    """
    if explicit:
        return Path(explicit)
    env_val = os.environ.get("FISHASSESS_R_LIBS")
    if env_val:
        return Path(env_val)
    cfg_val = _read_config().get("r_libs")
    if cfg_val:
        return Path(cfg_val)
    return PRIVATE_LIB


def build_env(rlib: str | Path | None = None, base: dict[str, str] | None = None) -> dict[str, str]:
    """构造调用 R 的子进程环境。

    要点：把 ``R_LIBS_USER`` **整体替换**为私有库，而不是追加。
    追加会让用户级 ``Documents/R/win-library`` 里的同名包有机会被解析到，
    「装在哪」和「用哪个」就脱钩了 —— 这正是要避免的。
    需要同时用多个库时，传逗号分隔的字符串，R 会按顺序解析。
    """
    env = dict(base if base is not None else os.environ)
    lib = Path(rlib) if rlib is not None else resolve_rlib()
    env["R_LIBS_USER"] = str(lib).replace("\\", "/")
    # R 4.2+ 在 Windows 上按 ucrt 构建，关闭 RTools 的自动探测噪音
    env.setdefault("R_INSTALL_STAGED", "true")
    return env


def describe(explicit_rscript: str | None = None, rlib: str | Path | None = None) -> dict[str, Any]:
    """给 preflight / 运行产物用的一份自述信息。"""
    lib = Path(resolve_rlib(rlib))
    return {
        "rscript": resolve_rscript(explicit_rscript),
        "private_lib": str(lib).replace("\\", "/"),
        "private_lib_exists": lib.exists(),
        "project_root": str(PROJECT_ROOT).replace("\\", "/"),
        "config_file": str(CONFIG_FILE).replace("\\", "/") if CONFIG_FILE.exists() else None,
    }


def is_in_private_lib(path: str | Path, rlib: str | Path | None = None) -> bool:
    """判断某个路径是否落在私有库内。

    同时接受两种入参，因为调用方给出的层级不一样：
      - 包目录 ``<lib>/spict``（``system.file(package=)`` 的返回值）
      - 库根目录 ``<lib>``（对包目录取 ``dirname`` 之后）
    只要目标等于库根、或库根在其祖先链上，就算命中。
    """
    lib = Path(resolve_rlib(rlib)).resolve()
    try:
        target = Path(path).resolve()
    except OSError:
        return False
    return target == lib or lib in target.parents
