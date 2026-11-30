#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""包覆盖：注册表说「跑通了」，模型包里就必须有对应的东西。

这组测试防的是一个**看着绿的漏洞**：

  check_model_packages 是正向遍历 models/ 下的目录——先有目录，再找 model.yaml，
  没有就 continue。所以「注册表写成 runs_example，但目录里什么都没有」
  这类缺失它永远看不见。

2026-11-29 就撞上了：``casal`` 在注册表里是 runs_example / l1_software_repro，
而 ``models/casal2/`` 下只有一个脚本，既没有 model.yaml 也没有 validation.yaml，
三审计全绿。同一天还发现 ``cmsy`` 与 ``ss3`` 有 model.yaml 但缺 validation.yaml，
同样是绿的。

所以这里既测「真数据通过」，也测「造假必须被抓」——后者才是检查有效的证据。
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


def entry(model_id: str, execution: str = "runs_example", validation: str = "l1_software_repro") -> dict:
    return {
        "model_id": model_id,
        "execution_status": execution,
        "validation_status": validation,
    }


class TestPackageCoverage(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.models = Path(self.tmp.name)
        self._patch = mock.patch.object(cr, "MODELS_DIR", self.models)
        self._patch.start()

    def tearDown(self) -> None:
        self._patch.stop()
        self.tmp.cleanup()

    def make_pkg(self, model_id: str, *, model_yaml: bool = True, validation_yaml: bool = True) -> None:
        pkg = self.models / model_id
        pkg.mkdir(parents=True)
        if model_yaml:
            (pkg / "model.yaml").write_text(f"model_id: {model_id}\n", encoding="utf-8")
        if validation_yaml:
            (pkg / "validation.yaml").write_text(f"model_id: {model_id}\n", encoding="utf-8")

    def run_check(self, models: list[dict]) -> list[str]:
        errors: list[str] = []
        cr.check_package_coverage(errors, {"models": models})
        return errors

    # ---- 真实仓库必须通过 -------------------------------------------------

    def test_real_repository_passes(self) -> None:
        """当前仓库不应有包覆盖违规。"""
        with mock.patch.object(cr, "MODELS_DIR", ROOT / "models"):
            errors: list[str] = []
            cr.check_package_coverage(errors, cr.load_yaml(cr.REGISTRY))
        self.assertEqual(errors, [], f"真实仓库出现包覆盖违规: {errors}")

    # ---- 造假必须被抓 -----------------------------------------------------

    def test_missing_package_dir_is_caught(self) -> None:
        """注册表说 runs_example，但 models/ 下没有这个目录。"""
        errors = self.run_check([entry("ghost")])
        self.assertTrue(
            any("ghost" in e and "没有 models/ghost/ 目录" in e for e in errors),
            f"缺少包目录应被拦下: {errors}",
        )

    def test_near_miss_dir_name_is_caught(self) -> None:
        """目录名必须等于 model_id——casal2 对 casal 这种近似不算通过。"""
        self.make_pkg("casal2")
        errors = self.run_check([entry("casal")])
        self.assertTrue(
            any("casal" in e and "casal2" in e for e in errors),
            f"目录名近似应被拦下且给出提示: {errors}",
        )

    def test_missing_model_yaml_is_caught(self) -> None:
        """目录在，但没有 model.yaml。"""
        self.make_pkg("hollow", model_yaml=False)
        errors = self.run_check([entry("hollow")])
        self.assertTrue(
            any("hollow" in e and "model.yaml 不存在" in e for e in errors),
            f"缺 model.yaml 应被拦下: {errors}",
        )

    def test_missing_validation_yaml_is_caught(self) -> None:
        """有 model.yaml 但缺 validation.yaml，而注册表已写验证等级。"""
        self.make_pkg("halfbaked", validation_yaml=False)
        errors = self.run_check([entry("halfbaked")])
        self.assertTrue(
            any("halfbaked" in e and "validation.yaml 不存在" in e for e in errors),
            f"缺 validation.yaml 应被拦下: {errors}",
        )

    def test_validation_without_execution_is_caught(self) -> None:
        """没跑过却有验证结论——这在逻辑上不可能成立。"""
        self.make_pkg("impossible", model_yaml=False, validation_yaml=False)
        errors = self.run_check([entry("impossible", execution="not_tested", validation="l2_statistical_validated")])
        self.assertTrue(
            any("impossible" in e and "不可能有验证结论" in e for e in errors),
            f"未跑却有验证结论应被拦下: {errors}",
        )

    # ---- 不该误伤的情形 ---------------------------------------------------

    def test_not_tested_is_allowed_to_have_no_package(self) -> None:
        """未测试的模型不需要模型包——那是正常状态，不是缺失。"""
        errors = self.run_check([entry("later", execution="not_tested", validation="not_tested")])
        self.assertEqual(errors, [], f"not_tested 不该被拦: {errors}")

    def test_dropped_is_allowed_to_have_no_package(self) -> None:
        """主动放弃的模型同样不需要模型包。

        这条与 blocked 的区别要留住：blocked 是「装好了、跑起来了、结不出数」，
        所以必须有 model.yaml 记录卡在哪；dropped 是「压根没跑，也不打算跑」，
        硬要它有包，等于逼人为一个不做的决定写一堆文档。
        """
        errors = self.run_check([entry("gone", execution="dropped", validation="not_tested")])
        self.assertEqual(errors, [], f"dropped 不该被要求模型包: {errors}")

    def test_dropped_with_validation_is_caught(self) -> None:
        """放弃了的模型不可能有验证结论——有就说明状态写错了。"""
        errors = self.run_check([entry("gone", execution="dropped", validation="l1_software_repro")])
        self.assertTrue(
            any("gone" in e and "不可能有验证结论" in e for e in errors),
            f"dropped 却有验证结论应被拦下: {errors}",
        )

    def test_blocked_requires_model_yaml_but_not_validation(self) -> None:
        """blocked 也要有 model.yaml（记录卡在哪），但不要求 validation.yaml。"""
        self.make_pkg("stuck", validation_yaml=False)
        errors = self.run_check([entry("stuck", execution="blocked", validation="not_tested")])
        self.assertEqual(errors, [], f"blocked + 有 model.yaml 不该被拦: {errors}")

    def test_complete_package_passes(self) -> None:
        """东西齐了就该通过。"""
        self.make_pkg("done")
        errors = self.run_check([entry("done")])
        self.assertEqual(errors, [], f"完整包应通过: {errors}")


if __name__ == "__main__":
    unittest.main()
