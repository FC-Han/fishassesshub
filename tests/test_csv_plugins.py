#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""CSV 模型插件层与脚手架的测试。

这一层守的是「加模型不再改主程序」这件事本身。要守住的不是某个模型能不能跑
（那些在各自的 test_<model>.py 里），而是：

  · 插件放进去就会被发现，不用在别处登记第二遍；
  · 占位插件（ready=False）不会出现在「能吃你的数据」里；
  · 一个插件写崩了，其余模型照常可用——接模型的人正在改代码，
    不该连累「用 spict 跑一份老数据」；
  · 脚手架插 YAML 插对列表（`models:` 而不是文件末尾），插错会回滚而不是留半截。

运行：python -m unittest tests.test_csv_plugins -v
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import assess  # noqa: E402
import tools.check_registry as cr  # noqa: E402
from core import csv_registry  # noqa: E402

BUILTIN = {"spict", "aspic", "dbsra", "cmsy", "ss3"}


class PluginDiscoveryTest(unittest.TestCase):
    def tearDown(self) -> None:
        csv_registry.reload()          # 别把临时插件留给后面的测试

    def test_builtin_plugins_are_discovered(self) -> None:
        self.assertEqual(csv_registry.ids(), BUILTIN)
        self.assertEqual(csv_registry.problems(), [])

    def test_assess_csv_models_comes_from_registry(self) -> None:
        """assess.CSV_MODELS 必须是注册表的投影，不是另一份手写清单。"""
        self.assertEqual(set(assess.CSV_MODELS), csv_registry.ids())

    def test_plugin_is_picked_up_from_models_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "demo_model"
            pkg.mkdir()
            (pkg / "csv_model.py").write_text(textwrap.dedent('''
                from core.csv_registry import CsvModel, register


                def run(bundle, opts):
                    return {"status": "ok", "model_id": "demo_model"}


                register(CsvModel(model_id="demo_model", title="Demo", handler=run))
            '''), encoding="utf-8")

            found = csv_registry.reload(Path(td))
            self.assertIn("demo_model", found)
            self.assertIn("demo_model", csv_registry.ids())

    def test_not_ready_plugin_is_hidden_from_dispatch(self) -> None:
        """占位插件：查得到（能给出准确答复），但不进可调度集合。"""
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "stub_model"
            pkg.mkdir()
            (pkg / "csv_model.py").write_text(textwrap.dedent('''
                from core.csv_registry import CsvModel, register


                def run(bundle, opts):
                    return {"status": "skipped", "model_id": "stub_model"}


                register(CsvModel(model_id="stub_model", title="Stub", handler=run,
                                  ready=False))
            '''), encoding="utf-8")

            csv_registry.reload(Path(td))
            self.assertNotIn("stub_model", csv_registry.ids())
            self.assertIsNotNone(csv_registry.get("stub_model"),
                                 "占位插件仍要能被查到，否则答复只能说「不支持」")

    def test_broken_plugin_does_not_take_down_the_others(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            good = Path(td) / "good_model"
            bad = Path(td) / "bad_model"
            good.mkdir()
            bad.mkdir()
            (good / "csv_model.py").write_text(textwrap.dedent('''
                from core.csv_registry import CsvModel, register


                def run(bundle, opts):
                    return {}


                register(CsvModel(model_id="good_model", title="Good", handler=run))
            '''), encoding="utf-8")
            (bad / "csv_model.py").write_text("raise RuntimeError('插件写崩了')\n",
                                              encoding="utf-8")

            csv_registry.reload(Path(td))
            self.assertIn("good_model", csv_registry.ids(), "一个坏插件不该连累好的")
            probs = csv_registry.problems()
            self.assertTrue(any("bad_model" in p["path"] for p in probs),
                            f"坏插件必须被记下来，否则等于静默少一个模型: {probs}")

    def test_duplicate_registration_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for name in ("dup_a", "dup_b"):
                pkg = Path(td) / name
                pkg.mkdir()
                (pkg / "csv_model.py").write_text(textwrap.dedent(f'''
                    from core.csv_registry import CsvModel, register


                    def run(bundle, opts):
                        return {{}}


                    register(CsvModel(model_id="same_id", title="Dup", handler=run))
                '''), encoding="utf-8")
            csv_registry.reload(Path(td))
            # 第二个同名注册会抛错，discover 把它收进 problems 而不是让进程死掉
            probs = csv_registry.problems()
            self.assertTrue(any("注册了两次" in p["error"] for p in probs),
                            f"同名插件必须被拦下，否则跑哪个取决于 import 顺序: {probs}")


class ExecuteUnknownModelTest(unittest.TestCase):
    def test_unknown_model_says_what_is_supported(self) -> None:
        out = assess.execute("nope_model", None, None)  # 未知名不该用到 bundle/opts
        self.assertEqual(out["status"], "skipped")
        for mid in BUILTIN:
            self.assertIn(mid, out["reason"], "答复里要带上真正可用的模型，否则用户只能猜")

    def test_plugin_load_failure_is_not_reported_as_unsupported(self) -> None:
        """插件坏掉和「不在支持范围」是两件事，说的方向不同：一个改代码，一个换模型。"""
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "broken_one"
            pkg.mkdir()
            (pkg / "csv_model.py").write_text("raise RuntimeError('坏了')\n", encoding="utf-8")
            try:
                csv_registry.reload(Path(td))
                out = assess.execute("broken_one", None, None)
            finally:
                csv_registry.reload()
        self.assertEqual(out["status"], "skipped")
        self.assertIn("加载失败", out["reason"])
        self.assertIn("models/broken_one/csv_model.py", out["reason"])


class ScaffoldInsertTest(unittest.TestCase):
    """脚手架往 YAML 里插图，必须插进对的列表。"""

    def _write(self, text: str) -> Path:
        td = tempfile.mkdtemp()
        path = Path(td) / "ledger.yaml"
        path.write_text(textwrap.dedent(text), encoding="utf-8")
        return path

    def test_insert_lands_inside_models_not_at_eof(self) -> None:
        """真踩过的坑：往文件末尾追加，条目就落进了后面的另一个列表。

        注册表里 `models:` 之后还有 `candidate_watchlist:`。追加到 EOF 的 YAML
        仍然是合法的（甚至更"整齐"），只是模型根本没登记上，
        自检报的是「模型包存在、注册表里没有」——指不到真正的原因。
        """
        sys.path.insert(0, str(ROOT / "tools"))
        import new_model  # noqa: E402

        path = self._write("""\
            schema_version: "2"
            models:
              - model_id: first
                name: "First"
            # 下面是另一个列表，不是 models
            candidate_watchlist:
              - id: legacy
                note: "旧条目"
        """)
        new_model.insert_in_list(path, "models",
                                 "  # 新条目\n  - model_id: added\n    name: \"Added\"\n")
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        self.assertEqual([m["model_id"] for m in doc["models"]], ["first", "added"])
        self.assertEqual([m["id"] for m in doc["candidate_watchlist"]], ["legacy"],
                         "插入不该碰后面那个列表")

    def test_bad_indent_rolls_back(self) -> None:
        """缩进写错会让整份 YAML 解析失败。这种情况必须回滚，不留半截文件。"""
        sys.path.insert(0, str(ROOT / "tools"))
        import new_model  # noqa: E402

        path = self._write("""\
            models:
              - model_id: first
                name: "First"
            other:
              k: v
        """)
        before = path.read_text(encoding="utf-8")
        with self.assertRaises(SystemExit):
            # 顶格 `- ` 会让 models 的映射提前结束，YAML 直接解析失败
            new_model.insert_in_list(path, "models", "- model_id: bad\n  name: \"Bad\"\n")
        self.assertEqual(path.read_text(encoding="utf-8"), before, "解析失败必须原样回滚")

    def test_dry_run_writes_nothing(self) -> None:
        rc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "new_model.py"), "zz_dryrun",
             "--name", "Dry", "--kind", "repro", "--dry-run"],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(rc.returncode, 0, rc.stderr)
        self.assertIn("model.yaml", rc.stdout)
        self.assertFalse((ROOT / "models" / "zz_dryrun").exists(), "dry-run 不许落盘")


class RegistryRobustnessTest(unittest.TestCase):
    def test_package_without_registry_entry_reports_instead_of_crashing(self) -> None:
        """模型包在、注册表没登记：应当报一条错，而不是 AttributeError。

        这个 bug 是试脚手架时撞出来的：校验器在「注册表里没这条」之后
        仍然去 `reg.get(...)`，整份自检崩在 traceback 上。
        """
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "orphan_model"
            (pkg / "reference").mkdir(parents=True)
            entry = yaml.safe_load((ROOT / "models" / "lbb" / "model.yaml").read_text(encoding="utf-8"))
            entry["model_id"] = "orphan_model"
            (pkg / "model.yaml").write_text(
                yaml.safe_dump(entry, allow_unicode=True, sort_keys=False), encoding="utf-8")
            (pkg / "validation.yaml").write_text(
                (ROOT / "models" / "lbb" / "validation.yaml").read_text(encoding="utf-8"),
                encoding="utf-8")

            errors: list[str] = []
            with mock.patch.object(cr, "MODELS_DIR", Path(td)):
                cr.check_model_packages(errors, {"models": []})

        self.assertTrue(any("orphan_model" in e and "注册表中不存在" in e for e in errors),
                        f"应当报「注册表里没有」，实际: {errors}")


if __name__ == "__main__":
    unittest.main()
