"""模拟-重估产物的校验器测试。

针对的是一个真出现过的失效模式：产物看起来"有数据"，但结构不全、编码损坏或取值越界，
下游照样能解析出一堆数字。这里逐条反证 check_outputs 会拒绝：

  - 机器可读文件里混进中文（Windows 下编码会坏，已踩过两次）；
  - 缺 truth / levels / 必需字段；
  - coverage 越出 [0, 1]；
  - levels 为空（一个档位都没跑）；
  - 缺明细与摘要文件。

运行：python -m unittest tests.test_simulation_artifacts -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.validate_spict_simulation import check_outputs  # noqa: E402


def valid_doc() -> dict:
    return {
        "schema_version": "1.1",
        "generated_at": "2026-11-18T11:34:12+0800",
        "model_id": "spict",
        "benchmark": "simulated_truth",
        "procedure": "official sim.spict -> fit.spict -> extract.simstats",
        "spict_version": "1.3.9",
        "r_version": "R version 4.6.1",
        "seed": 20261118,
        "seed_mode": "per_rep",
        "nsim_per_level": 50,
        "nobs_levels": [60],
        "truth": {"r": 0.2556, "K": 201.475, "q": 0.3513},
        "params": ["logFmsy", "MSY"],
        "levels": {
            "60": {
                "n_attempted": 50,
                "n_fitted": 50,
                "n_fit_failed": 0,
                "fit_failure_rate": 0.0,
                "params": {
                    "logFmsy": {
                        "n": 49,
                        "coverage": 0.837,
                        "coverage_wilson95": [0.710, 0.915],
                        "coverage_consistent_with_nominal": False,
                        "median_cv": 0.613,
                        "median_ci_width": 1.37,
                        "median_rel_err": -0.061,
                    }
                },
            }
        },
        "caveats": ["priors used in fitting are not simulated (spict warning)"],
    }


class TestSimulationArtifacts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        for name in ("validation_raw.csv", "validation_summary.txt", "sessioninfo.txt"):
            (self.dir / name).write_text("placeholder\n", encoding="utf-8")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write(self, doc: dict, encoding: str = "utf-8") -> None:
        (self.dir / "validation.json").write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding=encoding
        )

    def test_valid_document_passes(self) -> None:
        self.write(valid_doc())
        self.assertEqual(check_outputs(self.dir), [])

    def test_non_ascii_rejected(self) -> None:
        doc = valid_doc()
        doc["caveats"] = ["估计侧有先验，模拟侧没有"]
        self.write(doc)
        errors = check_outputs(self.dir)
        self.assertTrue(any("非 ASCII" in e for e in errors), errors)

    def test_missing_truth_rejected(self) -> None:
        doc = valid_doc()
        doc["truth"] = {}
        self.write(doc)
        self.assertTrue(check_outputs(self.dir))

    def test_missing_top_field_rejected(self) -> None:
        doc = valid_doc()
        del doc["seed_mode"]
        self.write(doc)
        errors = check_outputs(self.dir)
        self.assertTrue(any("seed_mode" in e for e in errors), errors)

    def test_coverage_out_of_range_rejected(self) -> None:
        doc = valid_doc()
        doc["levels"]["60"]["params"]["logFmsy"]["coverage"] = 1.5
        self.write(doc)
        errors = check_outputs(self.dir)
        self.assertTrue(any("越界" in e for e in errors), errors)

    def test_empty_levels_rejected(self) -> None:
        doc = valid_doc()
        doc["levels"] = {}
        self.write(doc)
        errors = check_outputs(self.dir)
        self.assertTrue(any("levels" in e for e in errors), errors)

    def test_missing_raw_file_rejected(self) -> None:
        (self.dir / "validation_raw.csv").unlink()
        self.write(valid_doc())
        errors = check_outputs(self.dir)
        self.assertTrue(any("validation_raw.csv" in e for e in errors), errors)

    def test_missing_param_field_rejected(self) -> None:
        doc = valid_doc()
        del doc["levels"]["60"]["params"]["logFmsy"]["median_rel_err"]
        self.write(doc)
        errors = check_outputs(self.dir)
        self.assertTrue(any("median_rel_err" in e for e in errors), errors)


if __name__ == "__main__":
    unittest.main(verbosity=2)
