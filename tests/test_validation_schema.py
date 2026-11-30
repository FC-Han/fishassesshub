"""validation.schema.json 的纪律测试。

这些测试针对的不是「字段有没有填」，而是「纪律能不能真的拦住人」：

  - 标 pass 却没有证据；
  - 把失败项标成 gating=false 却不解释为什么；
  - 声明 L2 但还有 gating 项没过；
  - 声明 L2 但还有 pending 项（没做过的不许靠「非 gating」绕过）；
  - 声明 L2 却没有参考示例。

其中第三条是关键：L2 从「所有检查都 pass」改成「所有 gating 检查都 pass，
且没有未决项」之后，必须证明放宽的那一半不会顺手放走真正的流程缺陷。

运行：python -m unittest tests.test_validation_schema -v
"""

from __future__ import annotations

import copy
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from jsonschema import Draft202012Validator  # noqa: E402

SCHEMA_PATH = ROOT / "schemas" / "validation.schema.json"


def load_schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def base_doc() -> dict:
    """一个在结构上完全合法的 L2 记录：三项 gating 全 pass，一项非 gating 失败。"""
    return {
        "model_id": "demo",
        "plan_version": "0.3.0",
        "reference_example": {
            "name": "demo example",
            "dataset": "built-in demo data",
            "script": "models/demo/reference/fit.R",
            "expected": [
                {
                    "metric": "B_Bmsy",
                    "value": 0.5,
                    "tolerance_abs": None,
                    "tolerance_rel": 1e-9,
                    "unit": "ratio",
                }
            ],
        },
        "environment": {
            "os": "Windows",
            "r_version": "4.6.1",
            "package_version": "1.0.0",
            "commit": "0123456789abcdef",
            "locked_at": "2026-11-18T10:00:00+08:00",
            "lockfile": "models/demo/validation/lock.json",
        },
        "checks": [
            {
                "check_id": "runs",
                "benchmark": "software_repro",
                "category": "official_example",
                "description": "官方示例能跑",
                "method": "Rscript fit.R",
                "pass_criteria": "退出码 0",
                "status": "pass",
                "gating": True,
                "evidence": "models/demo/validation/evidence/summary.txt",
            },
            {
                "check_id": "calibration",
                "benchmark": "simulated_truth",
                "category": "statistical_validation",
                "description": "覆盖率与名义水平相容",
                "method": "Rscript validate.R",
                "pass_criteria": "Wilson 区间包含 0.95",
                "status": "pass",
                "gating": True,
                "evidence": "models/demo/validation/evidence/validation.json",
            },
            {
                "check_id": "retrospective",
                "benchmark": "software_repro",
                "category": "diagnostics",
                "description": "回顾性无方向性偏差",
                "method": "retro()",
                "pass_criteria": "各 peel 偏差方向不一致",
                "status": "fail",
                "gating": False,
                "evidence": "models/demo/validation/evidence/retro.csv",
                "notes": "这是被验证数据集本身的性质，不是适配器缺陷：只调用了官方 retro 与 mohns_rho，未改动任何计算过程；换 5 年与 7 年 peel 结论一致。",
            },
        ],
        "overall_status": "l2_statistical_validated",
    }


class TestValidationSchemaDiscipline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        schema = load_schema()
        Draft202012Validator.check_schema(schema)
        cls.validator = Draft202012Validator(schema)

    def errors(self, doc: dict) -> list[str]:
        return [e.message for e in self.validator.iter_errors(doc)]

    def test_base_document_is_valid(self) -> None:
        """基准文档必须合法，否则下面的反例没有意义。"""
        self.assertEqual(self.errors(base_doc()), [])

    def test_pass_without_evidence_rejected(self) -> None:
        doc = base_doc()
        del doc["checks"][0]["evidence"]
        self.assertTrue(self.errors(doc), "标 pass 却没有 evidence，必须被拒绝")

    def test_non_gating_failure_requires_explanation(self) -> None:
        doc = base_doc()
        doc["checks"][2]["notes"] = "太短"
        self.assertTrue(
            self.errors(doc), "把失败项标成 gating=false 却不解释，必须被拒绝"
        )

    def test_l2_rejected_when_gating_check_not_pass(self) -> None:
        doc = base_doc()
        doc["checks"][1]["status"] = "fail"
        self.assertTrue(self.errors(doc), "有 gating 项没过却声明 L2，必须被拒绝")

    def test_l2_rejected_when_check_pending(self) -> None:
        """没做过的检查不能靠「非 gating」绕过。"""
        doc = base_doc()
        doc["checks"][0]["status"] = "pending"
        self.assertTrue(self.errors(doc), "声明 L2 但仍有 pending 项，必须被拒绝")

    def test_l2_rejected_without_reference_example(self) -> None:
        doc = base_doc()
        doc["reference_example"] = None
        self.assertTrue(self.errors(doc), "声明 L2 却没有参考示例，必须被拒绝")

    def test_l2_rejected_without_commit(self) -> None:
        doc = base_doc()
        doc["environment"]["commit"] = None
        self.assertTrue(self.errors(doc), "声明 L2 却没有提交号，必须被拒绝")

    def test_missing_gating_field_rejected(self) -> None:
        doc = base_doc()
        del doc["checks"][0]["gating"]
        self.assertTrue(self.errors(doc), "gating 是必填字段，缺失必须被拒绝")


if __name__ == "__main__":
    unittest.main(verbosity=2)
