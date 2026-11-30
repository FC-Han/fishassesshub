"""跨文件一致性检查的测试。

`tools/check_registry.py` 里有一条规则：`validation.yaml` 的 `overall_status`
必须等于 `model.yaml` 的 `validation_status`。

这条规则值得单独测，因为它防的是最隐蔽的一类错误：**两份文件都合法，但说的不是一件事**。
Schema 各自通过，人查哪份就信哪份，下游智能体读到的状态取决于它先打开哪个文件。

测试做法：把真实的 spict 模型包复制到临时目录，改一处状态，确认检查会报出来。
不用 mock 规则本身——那样只能证明「我写的 if 会执行」，证明不了「真实文件能被拦住」。

运行：python -m unittest tests.test_cross_file_consistency -v
"""

from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

import tools.check_registry as cr  # noqa: E402

PKG = ROOT / "models" / "spict"


class TestCrossFileConsistency(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.models = Path(self.tmp.name) / "models"
        (self.models / "spict").mkdir(parents=True)
        for name in ("model.yaml", "validation.yaml"):
            shutil.copy2(PKG / name, self.models / "spict" / name)

        entry = yaml.safe_load((PKG / "model.yaml").read_text(encoding="utf-8"))
        # 从真实注册表里取该条目，而不是手写一份精简版。
        # 手写的那份会随着 model.yaml 增字段而悄悄落后——加 execution.evidence 时
        # 它就成了「注册表=null」，让 test_real_package_is_consistent 误报。
        # 夹具复制真实结构，才不会测一个不存在的世界。
        real_registry = yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))
        reg_entry = next(m for m in real_registry["models"] if m.get("model_id") == entry["model_id"])
        self.registry = {"models": [dict(reg_entry)]}
        assert self.registry["models"][0]["role"] == entry["role"]

        self._orig_models_dir = cr.MODELS_DIR
        cr.MODELS_DIR = self.models

    def tearDown(self) -> None:
        cr.MODELS_DIR = self._orig_models_dir
        self.tmp.cleanup()

    def run_check(self) -> list[str]:
        errors: list[str] = []
        cr.check_model_packages(errors, self.registry)
        return errors

    def test_real_package_is_consistent(self) -> None:
        self.assertEqual(self.run_check(), [], "真实模型包本身应当一致，否则下面的反例没意义")

    def test_status_mismatch_detected(self) -> None:
        path = self.models / "spict" / "validation.yaml"
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        doc["overall_status"] = "not_tested"
        path.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

        errors = self.run_check()
        self.assertTrue(
            any("overall_status 与 validation_status 不一致" in e for e in errors), errors
        )

    def test_blocked_maps_to_execution_status(self) -> None:
        """blocked 表达「外部条件不允许」，应落到 execution_status 上，而不是强行对齐枚举。"""
        vpath = self.models / "spict" / "validation.yaml"
        vdoc = yaml.safe_load(vpath.read_text(encoding="utf-8"))
        vdoc["overall_status"] = "blocked"
        vpath.write_text(yaml.safe_dump(vdoc, allow_unicode=True, sort_keys=False), encoding="utf-8")

        # execution_status 仍是 runs_example → 应当报错
        errors = self.run_check()
        self.assertTrue(any("execution_status" in e for e in errors), errors)

        mpath = self.models / "spict" / "model.yaml"
        mdoc = yaml.safe_load(mpath.read_text(encoding="utf-8"))
        mdoc["execution_status"] = "blocked"
        mpath.write_text(yaml.safe_dump(mdoc, allow_unicode=True, sort_keys=False), encoding="utf-8")

        self.registry["models"][0]["execution_status"] = "blocked"
        errors = self.run_check()
        self.assertFalse(any("execution_status" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
