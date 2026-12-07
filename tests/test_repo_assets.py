#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""仓库资产检查：gitlink 有没有登记、台账指的随包文档在不在。

为什么单独一个文件：这两条查的都不是台账里的字符串，而是字符串背后的东西。
它们坏起来没有声音——`models/cmsy/src` 以 gitlink 躺在索引里，缺了 .gitmodules
映射之后 `git submodule status` 才 fatal，而所有既有检查（schema、词表、
一致性）全绿，因为它们读的是 model.yaml 里的字。

真实发生过一次：两个 gitlink（cmsy/src、ss3/examples）都没有映射。前者挂着
cmsy 适配器的函数原文与 evidence 的行号引用，后者是 ss3 的模板目录——新克隆
之后这两个模型都跑不了，而台账看起来完全正常。

所以这里既测「真仓库通过」，也测「每种坏法必须被抓」：不测后者的检查，
和注释没有区别。
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import tools.check_registry as cr  # noqa: E402

YAML_SRC = "sources:\n  repo: null\n  docs: {docs}\n  website: null\n  license_evidence: null\n"


class RealRepoAssetTest(unittest.TestCase):
    def test_real_repo_has_no_asset_violations(self) -> None:
        errors: list[str] = []
        cr.check_repo_assets(errors)
        self.assertEqual(errors, [], "仓库自身的 gitlink/随包文档检查应全过")

    def test_both_known_gitlinks_are_mapped(self) -> None:
        """反证：光「没报错」不够——得确认这两个 gitlink 真的被看住了。

        如果 gitlinks() 因为某种原因返回空集，上面那条测试会永远绿，
        而它正是最容易失效的地方（换个目录跑、git 不在 PATH）。
        """
        links = cr.gitlinks()
        self.assertEqual(sorted(links), ["models/cmsy/src", "models/ss3/examples"])
        self.assertEqual(sorted(cr.submodule_paths()),
                         ["models/cmsy/src", "models/ss3/examples"])

    def test_every_mapped_path_is_populated(self) -> None:
        for path in cr.submodule_paths():
            target = ROOT / path
            self.assertTrue(target.is_dir() and any(target.iterdir()),
                            f"submodule {path} 目录是空的")


class ViolationIsDetectedTest(unittest.TestCase):
    """每种坏法都要能被单独抓出来。"""

    def _run(self, links: dict[str, str], mapped: dict[str, str],
             models_dir: Path | None = None) -> list[str]:
        errors: list[str] = []
        patch_mod = (mock.patch.object(cr, "MODELS_DIR", models_dir) if models_dir
                     else _null_ctx())
        with mock.patch.object(cr, "gitlinks", return_value=links), \
                mock.patch.object(cr, "submodule_paths", return_value=mapped), \
                patch_mod:
            cr.check_repo_assets(errors)
        return errors

    def test_gitlink_without_gitmodules_mapping(self) -> None:
        errors = self._run({"models/x/src": "abc123"}, {})
        self.assertTrue(errors, "缺映射必须报")
        self.assertIn(".gitmodules", errors[0])
        self.assertIn("models/x/src", errors[0])

    def test_empty_submodule_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            Path(td, "models", "x").mkdir(parents=True)
            with mock.patch.object(cr, "ROOT", Path(td)):
                errors = self._run({"models/x": "abc123"}, {"models/x": "x"})
        self.assertTrue(errors, "目录存在但空着也必须报")
        self.assertIn("update --init", errors[0])

    def test_docs_points_at_missing_file(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "y"
            pkg.mkdir()
            (pkg / "model.yaml").write_text(
                YAML_SRC.format(docs="models/y/reference/missing.pdf"), encoding="utf-8")
            errors = self._run({}, {}, Path(td))
        self.assertTrue(errors, "台账说这里有手册，盘上没有，必须报")
        self.assertIn("missing.pdf", errors[0])

    def test_missing_docs_inside_submodule_gets_init_hint(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as repo:
            pkg = Path(td) / "z"
            pkg.mkdir()
            (pkg / "model.yaml").write_text(
                YAML_SRC.format(docs="models/z/src/guide.pdf"), encoding="utf-8")
            (Path(repo) / "models" / "z" / "src").mkdir(parents=True)
            with mock.patch.object(cr, "ROOT", Path(repo)):
                errors = self._run({"models/z/src": "abc123"}, {"models/z/src": "z"},
                                   Path(td))
        self.assertTrue(errors)
        self.assertIn("git submodule update --init models/z/src", errors[0],
                      "指向 submodule 内的文件缺失时，得直接给出恢复命令")

    def test_url_docs_are_not_checked_on_disk(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "w"
            pkg.mkdir()
            (pkg / "model.yaml").write_text(
                YAML_SRC.format(docs="https://example.invalid/manual"), encoding="utf-8")
            self.assertEqual(self._run({}, {}, Path(td)), [], "网址不该被拿去查盘")

    def test_null_docs_is_schema_business_not_disk_business(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            pkg = Path(td) / "v"
            pkg.mkdir()
            (pkg / "model.yaml").write_text(YAML_SRC.format(docs="null"), encoding="utf-8")
            self.assertEqual(self._run({}, {}, Path(td)), [])


class _null_ctx:
    """nullcontext：没传 models_dir 时不动 MODELS_DIR。"""

    def __enter__(self) -> None:
        return None

    def __exit__(self, *args) -> bool:
        return False


if __name__ == "__main__":
    unittest.main(verbosity=2)
