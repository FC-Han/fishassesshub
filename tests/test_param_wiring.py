"""界面上能填的参数，脚本必须真的读得到。

这类错已经犯过两次，两次都不报错：

1. `--wa / --wb / --t0 / --a50-mat` 在脚本里写得出来，`param_ui` 里没声明，
   于是 `allowed_params()` 把它们当白名单外的键**静默丢掉**，脚本退回模板鱼
   （wa=1e-5 vs 真值 4.5e-6）。报告照样出，数字就是另一条鱼。
2. `--srv-sel-a50` 在 `param_ui` 与 `optional_args` 里都声明了，脚本也用
   `env_num("RCEATTLE_SRV_SEL_A50")` 读它，可中间那张 `.kv_map`
   （命令行 `--x-y` → 环境变量 `RCEATTLE_X_Y`）里没有这一行。于是两次
   不同的传参跑出**逐字节相同**的结果（0.175 / 0.175），看着像「这个假设
   不重要」，其实是参数没送到。

两个方向都要守：声明了必须能传下去（arg → kv_map），传下去了必须真被读
（kv_map 的环境变量 → env_num/Sys.getenv）。测试失败时不要改测试。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
REGISTRY = ROOT / "registry" / "executables.yaml"

# 这几个不是「模型参数」，而是在上游被消费掉的：路径由位置参数/`kv$index`
# 单独取，物种名由 agent/defaults.py 换成 L∞/K/M 再传。脚本不读是对的。
UPSTREAM_ARGS = {"index", "comp", "species"}


def _declared_args(entry: dict) -> set[str]:
    """一个模型对外声明的全部开关（去掉 -- 前缀）。"""
    args: set[str] = set()
    for a in entry.get("optional_args") or []:
        if isinstance(a, str) and a.startswith("--"):
            args.add(a[2:].replace("-", "_"))
    for row in entry.get("param_ui") or []:
        if isinstance(row, dict) and isinstance(row.get("arg"), str):
            args.add(row["arg"].lstrip("-").replace("-", "_"))
    return args


def _kv_map(text: str) -> dict[str, str]:
    """抽出脚本里 `.kv_map <- c(key = "ENV", ...)` 的 key → ENV。"""
    m = re.search(r"\.kv_map\s*<-\s*c\((.*?)\)\s*\n", text, re.S)
    if not m:
        return {}
    return dict(re.findall(r"(\w+)\s*=\s*\"([A-Z0-9_]+)\"", m.group(1)))


def _scripts() -> list[tuple[str, Path, dict]]:
    reg = yaml.safe_load(REGISTRY.read_text(encoding="utf-8")) or {}
    out = []
    for entry in reg.get("models") or []:
        de = entry.get("data_entry") or {}
        script = de.get("script")
        if not script:
            continue
        path = ROOT / script
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if ".kv_map" not in text:
            continue
        out.append((entry.get("model_id", "?"), path, de))
    return out


class DeclaredArgsReachTheScriptTest(unittest.TestCase):
    """`param_ui` / `optional_args` 里声明的开关，必须出现在 `.kv_map` 里。"""

    def test_every_declared_arg_is_mapped(self):
        scripts = _scripts()
        self.assertTrue(scripts, "一个带 .kv_map 的脚本都没找到？多半是 glob 坏了")
        bad: list[str] = []
        for model_id, path, entry in scripts:
            kv = _kv_map(path.read_text(encoding="utf-8", errors="ignore"))
            for arg in sorted(_declared_args(entry)):
                if arg in UPSTREAM_ARGS:
                    continue
                if arg not in kv:
                    bad.append(f"{model_id}: --{arg.replace('_', '-')} 声明了但 .kv_map 里没有")
        self.assertEqual(
            bad, [],
            "这些参数界面上能填、脚本却收不到（会被静默忽略，两次不同传参跑出同一个结果）：\n  "
            + "\n  ".join(bad))


class KvMapIsActuallyReadTest(unittest.TestCase):
    """`.kv_map` 映射到的环境变量，脚本里必须有人读它。"""

    def test_mapped_env_vars_are_read(self):
        bad: list[str] = []
        for model_id, path, _entry in _scripts():
            text = path.read_text(encoding="utf-8", errors="ignore")
            for key, env in _kv_map(text).items():
                # env_num("X", ...) / Sys.getenv("X") / def("X") / getenv("X", "")
                if not re.search(r"(?:env_num|env_str|Sys\.getenv|def)\(\s*\"" + env + r"\"", text):
                    bad.append(f"{model_id}: .kv_map 有 {key} → {env}，但脚本从不读 {env}")
        self.assertEqual(bad, [], "这些环境变量被映射了却没人读：\n  " + "\n  ".join(bad))


if __name__ == "__main__":
    unittest.main()
