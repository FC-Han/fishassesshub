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
from unittest import mock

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


class CliEntryWiringTest(unittest.TestCase):
    """走 assess.py 命令行的模型（ss3 / db-sra 这类），组成表也得送到。

    这与 `.kv_map` 是同一类错的第三个变体：`tools.run(comp=...)` 收下了、
    `_run_via_script` 也拼了 `--comp`，但 `_run_via_cli` 这条分支只拼
    `--catch / --index`，一个文件参数都没带。于是 ss3 明明拿到了整理好的
    组成表，入口照样报「缺年龄组成」——用户看到的是「我给了，你说没给」。
    """

    def setUp(self) -> None:
        from agent import tools
        self.tools = tools

    # ss3 在跑之前会先查必填项（缺 M / agemat 就直接返回，不发起子进程），
    # 再查输入契约（表不存在也直接返回）。这两道门都在 `_run_via_cli` 之前，
    # 所以要给齐参数、也要给真实文件，否则测到的是「提前拒绝」而不是接线。
    BASE = {"m": 0.2, "linf": 71.12, "k": 0.14, "agemat": 5}

    def setUp(self) -> None:
        import tempfile
        from agent import tools
        self.tools = tools
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.catch = d / "catch.csv"
        self.catch.write_text(
            "year,catch\n" + "\n".join(f"{y},{1000 + y % 17}" for y in range(2001, 2021)) + "\n",
            encoding="utf-8")
        self.comp = d / "comp.csv"
        self.comp.write_text(
            "year,age,n\n" + "\n".join(f"{y},{a},{200 - 5 * a}" for y in (2018, 2019, 2020)
                                       for a in range(1, 11)) + "\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _capture(self, **kw) -> list:
        seen: list = []

        class Done:
            returncode = 2
            stdout = ""
            stderr = "assess.py: error: 故意失败"

        def fake(argv, **_kw):
            seen.append(list(argv))
            return Done()

        kw.setdefault("params", dict(self.BASE))
        kw.setdefault("catch", str(self.catch))
        with mock.patch.object(self.tools.subprocess, "run", fake):
            self.last = self.tools.run("ss3", timeout_s=1, **kw)
        return seen[0] if seen else []

    def test_composition_goes_through_age_csv(self) -> None:
        argv = self._capture(comp=str(self.comp))
        self.assertIn("--age-csv", argv, "组成表没送到命令行入口")
        self.assertEqual(argv[argv.index("--age-csv") + 1], str(self.comp))

    def test_no_duplicate_when_param_already_has_it(self) -> None:
        """params 里也可能带 age_csv（白名单放行），不能拼两次。"""
        argv = self._capture(comp=str(self.comp),
                             params=dict(self.BASE, age_csv=str(self.comp)))
        self.assertEqual(argv.count("--age-csv"), 1)

    def test_stderr_is_used_as_reason_when_stdout_empty(self) -> None:
        """argparse 的参数错误只写 stderr，只读 stdout 会得到一句空白。"""
        argv = self._capture(comp=None)
        self.assertTrue(argv, "命令没发起")
        self.assertIn("故意失败", self.last.error)


    def test_integer_param_refuses_fraction_before_starting(self) -> None:
        """`--agemat` 是年龄组索引，而成熟年龄 4.5 龄是常见值。

        以前只能让 argparse 拒，用户看到「退出码 2」。现在在启动前就说清，
        并给出取整后的两个可选项。
        """
        from agent import tools
        msg = tools._cli_type_guard("ss3", {"agemat": 4.5})
        self.assertIsNotNone(msg)
        self.assertIn("--agemat", msg)
        self.assertIn("4.5", msg)
        self.assertIn("4 或 5", msg)

    def test_integer_param_accepts_whole_numbers(self) -> None:
        from agent import tools
        self.assertIsNone(tools._cli_type_guard("ss3", {"agemat": 5}))
        self.assertIsNone(tools._cli_type_guard("ss3", {"agemat": "5"}))
        # 非整数型参数照旧放行
        self.assertIsNone(tools._cli_type_guard("ss3", {"m": 0.2}))


class PathKeyTest(unittest.TestCase):
    """文件路径只从 run() 的形参进来，params 里的一律不认。

    实测过的坏情况：用户说「指数是相对 CPUE」，参数智能体把这句话塞进
    params["index"]，于是拼出 `--index=相对CPUE`，把真正的路径覆盖掉，
    模型报 `cannot open file '相对CPUE'`——一条读起来像文件系统故障的错。
    """

    def test_paths_are_not_model_params(self) -> None:
        from agent import tools
        for mid in ("sporc", "rceattle", "spict"):
            keys = tools.allowed_params(tools.load_exec().get(mid) or {})
            for k in ("index", "comp", "catch", "data_dir"):
                self.assertNotIn(k, keys, f"{mid} 把路径 {k} 当成了模型参数")

    def test_index_still_arrives_as_a_real_argument(self) -> None:
        """不许当参数，不等于不许传——路径由 run() 单独拼。"""
        from agent import tools
        ex = tools.load_exec().get("sporc") or {}
        self.assertIn("--index", (ex.get("data_entry") or {}).get("optional_args") or [])


RSCRIPT = Path("D:/R-4.6.1/bin/x64/Rscript.exe")
SPORC_SCRIPT = ROOT / "models" / "sporc" / "reference" / "run_sporc_from_csv.R"
ART = ROOT / "tests" / "artifacts"


@unittest.skipUnless(RSCRIPT.exists() and SPORC_SCRIPT.exists(), "本机没有 R，跳过真跑")
class SporcIndexScaleRunTest(unittest.TestCase):
    """`--index-scale` 必须真的改变 q 的处理方式，而不只是被声明。

    同一份数据（BS2017SS Pollock 39 年）实测：
      absolute → SSB 3.08e6 kt、耗竭 0.210、指数对数残差 0.85
      relative → SSB 2570 kt、耗竭 0.191、残差 0.35
    吨数差 1200 倍而耗竭率只差 0.02。这不是「调参」，是把 q 钉住还是放开。
    """

    def _run(self, scale: str) -> dict:
        import json
        import os
        import subprocess
        import tempfile

        tmp = Path(tempfile.mkdtemp())
        try:
            env = dict(os.environ, FAH_ROOT=str(ROOT))
            proc = subprocess.run(
                [str(RSCRIPT), str(SPORC_SCRIPT),
                 str(ART / "rceattle_catch_pollock.csv"), str(tmp),
                 str(ART / "rceattle_index_pollock.csv"),
                 str(ART / "rceattle_comp_pollock.csv"),
                 f"--index-scale={scale}"],
                env=env, capture_output=True, text=True, timeout=300,
                encoding="utf-8", errors="replace")
            report = tmp / "sporc_report.json"
            self.assertTrue(report.exists(), f"没有产出报告。stdout={proc.stdout[-800:]}")
            return json.loads(report.read_text(encoding="utf-8"))
        finally:
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    def _ssb(self, r: dict) -> float:
        return next(h["value"] for h in r["headline"] if "SSB" in str(h.get("name_zh")))

    def _scale_assumption(self, r: dict) -> dict:
        return next(a for a in r["assumptions"] if a.get("key") == "index_scale")

    def test_relative_is_registered_as_user_choice(self) -> None:
        r = self._run("relative")
        a = self._scale_assumption(r)
        self.assertIn("relative", str(a["value"]))
        self.assertEqual(a["source"], "user")

    def test_absolute_flags_quantity_mismatch(self) -> None:
        """这份数据的指数是尾数不是吨：absolute 必须自己说出来，不能悄悄给个数。"""
        r = self._run("absolute")
        self.assertFalse(r["usable"])
        self.assertTrue(any("量级" in str(x) for x in r["why_not"]),
                        f"没提到量级错配：{r['why_not']}")

    def test_absolute_and_relative_differ_by_orders_of_magnitude(self) -> None:
        """钉不钉 q，吨数差三个数量级——这一项没接上就等于没做。"""
        rel = self._ssb(self._run("relative"))
        abs_ = self._ssb(self._run("absolute"))
        self.assertGreater(abs_ / rel, 100,
                           f"absolute={abs_} relative={rel}：q 没有被固定，参数没送到")

    def test_chinese_alias_is_accepted(self) -> None:
        """用户在对话里说的是「相对 CPUE」，透传下来也要能用。"""
        r = self._run("相对CPUE")
        self.assertIn("relative", str(self._scale_assumption(r)["value"]))


if __name__ == "__main__":
    unittest.main()
