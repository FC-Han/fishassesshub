#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""SAM 适配器测试。

重点不是「能不能跑」，而是「坏配置有没有在启动前被拦住」。
SAM 的两类坏配置后果不同：
  - fbarRange 反向：跑得完、收敛、SSB 不变，只有 fbartable 整表为零（R02）
  - fbarRange 越界 / 维度不符：TMB 的 Eigen 断言直接杀进程，tryCatch 接不住（R03/R04）
第二种无法靠「试一次」发现——试一次就是一次崩溃。所以这些断言测的是前置校验。

运行：python -m unittest tests.test_sam_adapter -v
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from adapters.sam_adapter import (  # noqa: E402
    REQUIRED_DAT,
    VALID_COR_FLAGS,
    SamAdapter,
    SamInput,
)
from core.assessment_adapter import RunArtifact  # noqa: E402

OFFICIAL = ROOT / "models" / "sam" / "validation" / "evidence" / "official"

# 官方示例数据不再入库（2026-11-23）：它属于上游 tests/nscod/，复制进本库就是
# 再分发第三方数据，许可证台账据此一直停在 review_required。现在改为运行时从
# 已安装的 stockassessment 包还原到 runs/inputs/sam_official（见
# tools/export_sam_official_data.R）。取不到就 skip，不用陈旧副本顶上。
_DATA_DIR: Path | None = None
_DATA_TRIED = False


def sam_data_dir() -> Path | None:
    """首次调用时导出一次，失败返回 None。缓存是为了别让每个用例都起一次 R。"""
    global _DATA_DIR, _DATA_TRIED
    if _DATA_TRIED:
        return _DATA_DIR
    _DATA_TRIED = True
    try:
        from core.official_inputs import sam_dir

        _DATA_DIR = sam_dir()
    except Exception:  # ExportError / 包缺失 / 没有 R
        _DATA_DIR = None
    return _DATA_DIR


class ValidateInputTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        # 不起 R：这些用例只验参数校验，与解释器无关。
        # 但 _probe_age_count 需要 R，所以 data_dir 相关的上界校验在这里退化成 warn，
        # 越界由 R 端拦（fail 早于 sam.fit）。带 R 的用例见 RealEnvironmentTest。
        self.ad = SamAdapter(self.tmp.name, rscript=None, autodiscover=False)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def blocking(self, data: SamInput) -> list[str]:
        return [i.rule_id for i in self.ad.validate_input(data) if i.severity == "block"]

    def test_official_passes(self) -> None:
        """反证：官方示例不该被任何规则拦。没有这条，全拦也能让下面全过。"""
        self.assertEqual(self.blocking(SamInput(official=True)), [])

    def test_no_input_blocks(self) -> None:
        self.assertIn("E_INPUT_UNSPECIFIED", self.blocking(SamInput(official=False)))

    def test_both_inputs_blocks(self) -> None:
        # 只验「两个入口同时给出」这条歧义规则，data_dir 是否有效与它无关
        data = SamInput(official=True, data_dir=self.tmp.name)
        self.assertIn("E_INPUT_AMBIGUOUS", self.blocking(data))

    def test_missing_data_dir_blocks(self) -> None:
        data = SamInput(official=False, data_dir=str(ROOT / "no_such_dir"))
        self.assertIn("E_DATA_DIR_MISSING", self.blocking(data))

    def test_missing_dat_files_block(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "cn.dat").write_text("x\n", encoding="utf-8")
            self.assertIn("E_DAT_FILES_MISSING",
                          self.blocking(SamInput(official=False, data_dir=d)))

    def test_reversed_fbar_blocks(self) -> None:
        """R02：反向不报错、收敛照常、SSB 不变，只有 Fbar 整表为零。必须拦。"""
        data = SamInput(official=True, fbar_range=(4, 2))
        self.assertIn("E_FBAR_REVERSED", self.blocking(data))

    def test_fbar_below_one_blocks(self) -> None:
        data = SamInput(official=True, fbar_range=(0, 3))
        self.assertIn("E_FBAR_BELOW_RANGE", self.blocking(data))

    def test_fbar_above_age_count_blocks_on_official(self) -> None:
        """官方示例的年龄组数已知（6），所以越界能在 Python 侧拦住（R03）。"""
        data = SamInput(official=True, fbar_range=(2, 99))
        self.assertIn("E_FBAR_ABOVE_RANGE", self.blocking(data))

    def test_fbar_shape_blocks(self) -> None:
        data = SamInput(official=True, fbar_range=(2,))
        self.assertIn("E_FBAR_SHAPE", self.blocking(data))

    def test_cor_flag_three_blocks(self) -> None:
        """R05：corFlag=3 不在文档定义内，不报错且目标函数反而更低。"""
        self.assertIn("E_COR_FLAG_INVALID", self.blocking(SamInput(official=True, cor_flag=3)))

    def test_valid_cor_flags_pass(self) -> None:
        for f in VALID_COR_FLAGS:
            self.assertEqual(self.blocking(SamInput(official=True, cor_flag=f)), [], f"corFlag={f} 应放行")

    def test_negative_cor_flag_blocks(self) -> None:
        self.assertIn("E_COR_FLAG_INVALID", self.blocking(SamInput(official=True, cor_flag=-1)))

    def test_official_override_warns_upstream_comparison_void(self) -> None:
        """在官方示例上改配置，与上游基准的比对就不成立了——必须说清，不能不吭声。"""
        issues = self.ad.validate_input(SamInput(official=True, cor_flag=2))
        self.assertIn("W_OFFICIAL_CONFIG_OVERRIDDEN", [i.rule_id for i in issues])


class RequiredFilesTest(unittest.TestCase):
    def test_required_dat_is_the_ten_fixed_files(self) -> None:
        """清单本身是被测对象：少一个文件名，缺文件检查就失效。

        survey 不在这个元组里（它有两种合法命名，见下一条测试），所以是 10 个。
        """
        self.assertEqual(len(REQUIRED_DAT), 10)
        self.assertNotIn("survey.dat", REQUIRED_DAT,
                         "survey 有两种命名，写死成 survey.dat 会误判 survey_00001.dat 为缺项")
        for f in REQUIRED_DAT:
            self.assertTrue(f.endswith(".dat"), f"{f} 不是 .dat")

    def test_survey_accepts_both_namings(self) -> None:
        """survey 单份、多份都算齐——不然照 SAM 规范给文件的用户会被判缺数据。"""
        for names in (["survey.dat"], ["survey_00001.dat", "survey_00002.dat"],
                      ["survey1.dat"]):
            with tempfile.TemporaryDirectory() as td:
                d = Path(td)
                for f in REQUIRED_DAT:
                    (d / f).write_text("0\n", encoding="utf-8")
                for f in names:
                    (d / f).write_text("0\n", encoding="utf-8")
                ad = SamAdapter(td)
                ad._probe_age_count = lambda _d: 6  # type: ignore[method-assign]
                codes = [i.rule_id for i in ad.validate_input(SamInput(official=False, data_dir=td))]
                self.assertNotIn("E_DAT_FILES_MISSING", codes, f"{names} 应被视为齐全")

    def test_missing_survey_blocks(self) -> None:
        """一份 survey 都没有就真的缺项：setup.sam.data 会静默当成没有该 fleet。"""
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            for f in REQUIRED_DAT:
                (d / f).write_text("0\n", encoding="utf-8")
            ad = SamAdapter(td)
            ad._probe_age_count = lambda _d: 6  # type: ignore[method-assign]
            issues = ad.validate_input(SamInput(official=False, data_dir=td))
            block = [i for i in issues if i.rule_id == "E_DAT_FILES_MISSING"]
            self.assertEqual(len(block), 1)
            self.assertIn("survey", block[0].message)

    def test_runtime_export_produces_the_standard_files(self) -> None:
        """--dir 路径的输入由导出脚本在运行时还原，不是仓库里的副本。

        这条同时守住两件事：清单里的文件名与导出脚本对得上；导出确实能跑出
        完整一套（含 survey）。取不到就 skip——不用旧副本伪装成通过。
        """
        d = sam_data_dir()
        if d is None:
            self.skipTest("本机无法导出官方示例（缺 R / stockassessment）")
        miss = [f for f in REQUIRED_DAT if not (d / f).is_file()]
        has_survey = (d / "survey.dat").is_file() or bool(
            list(d.glob("survey_*.dat")) or list(d.glob("survey*.dat")))
        if not has_survey:
            miss.append("survey")
        self.assertEqual(miss, [], f"导出目录缺 {miss}，--dir 路径的测试会失真")


class RealEnvironmentTest(unittest.TestCase):
    """需要本机 R + stockassessment。缺了 skip，不假装通过。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.ad = SamAdapter(cls.tmp.name)
        try:
            cls.ad.preflight()
            cls.ready = True
        except Exception as exc:  # EnvironmentNotReady
            cls.ready = False
            cls.reason = str(exc)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def setUp(self) -> None:
        if not self.ready:
            self.skipTest(f"本机没有可用的 stockassessment: {self.reason}")

    def test_preflight_pins_package_name(self) -> None:
        """R01：必须是 stockassessment。CRAN 上的 SAM 是另一个模型。"""
        pf = self.ad.preflight()
        self.assertEqual(pf["package"], "stockassessment")
        self.assertEqual(pf["private_lib_ok"], True)
        self.assertTrue(pf["tmb_version"], "TMB 版本必须记录：跨 TMB 版本数值会漂")

    def test_age_count_probe_reads_real_dimension(self) -> None:
        """cn.dat 是 ICES 格式（标题 + 年龄范围 + 年份范围 + 数据），不能自己猜列数。

        实测按「第一行数据行列数减一」会得到 3（把标题行当数据），真值是 6。
        猜错的后果是误拦合法输入。
        """
        d = sam_data_dir()
        self.assertIsNotNone(d, "导出失败")
        self.assertEqual(self.ad._probe_age_count(d), 6)

    def test_age_count_cached(self) -> None:
        d = sam_data_dir()
        self.assertIsNotNone(d, "导出失败")
        first = self.ad._probe_age_count(d)
        second = self.ad._probe_age_count(d)
        self.assertEqual(first, second)
        self.assertIn(str(d.resolve()), self.ad._age_cache)

    def test_data_dir_upper_bound_checked_with_real_age_count(self) -> None:
        data = SamInput(official=False, data_dir=str(sam_data_dir()), fbar_range=(2, 99))
        self.assertIn("E_FBAR_ABOVE_RANGE",
                      [i.rule_id for i in self.ad.validate_input(data) if i.severity == "block"])

    def test_data_dir_valid_fbar_passes(self) -> None:
        data = SamInput(official=False, data_dir=str(sam_data_dir()), fbar_range=(2, 4))
        self.assertEqual([i.rule_id for i in self.ad.validate_input(data) if i.severity == "block"], [])


class ExtractResultsTest(unittest.TestCase):
    """用归档的真实产物，不跑 R。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ad = SamAdapter(self.tmp.name, rscript=None, autodiscover=False)
        self.res = self.ad.extract_results(RunArtifact("t", OFFICIAL, 0, 0.0))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_passes_output_schema(self) -> None:
        import jsonschema
        schema = json.loads((ROOT / "schemas" / "output.schema.json").read_text(encoding="utf-8"))
        errs = list(jsonschema.Draft7Validator(schema).iter_errors(self.res))
        self.assertEqual(errs, [], f"真实产物未过输出契约: {[e.message for e in errs]}")

    def test_terminal_ssb_matches_archive(self) -> None:
        diag = json.loads((OFFICIAL / "diagnostics.json").read_text(encoding="utf-8"))
        self.assertAlmostEqual(self.res["quantities"]["series"]["ssb"]["terminal"]["value"],
                               diag["ssb_terminal"], places=6)

    def test_interval_is_nominal_confidence_not_calibrated(self) -> None:
        """sdreport 的沃尔德区间名义上是 95%，但本库没校准过——两个字段必须分开。"""
        pol = self.res["limitations"]["interval_semantics"]
        self.assertEqual(pol["semantics"], "confidence")
        self.assertFalse(pol["calibrated"], "没做过覆盖率校准就不能声称 calibrated")
        self.assertTrue(any("置信" in s for s in self.res["limitations"]["must_not_say"]))

    def test_l02_points_at_the_three_series(self) -> None:
        """接适配器时才发现 L02（区间不可信）一个字段都没指；现在必须挂在三张表上。"""
        run_scope = {x["limitation_id"]: x for x in self.res["limitations"]["run_scope"]}
        self.assertIn("L02", run_scope)
        self.assertEqual(
            sorted(run_scope["L02"]["affected_fields"]),
            ["/quantities/series/fbar", "/quantities/series/recruitment", "/quantities/series/ssb"],
        )

    def test_every_limitation_lands_exactly_once(self) -> None:
        ids = {l.limitation_id for l in self.ad._ledger.limitations}
        placed = ([x["limitation_id"] for x in self.res["limitations"]["run_scope"]]
                  + [x["limitation_id"] for x in self.res["limitations"]["model_scope"]])
        self.assertEqual(sorted(placed), sorted(ids))
        self.assertEqual(len(placed), len(set(placed)))


class DiagnoseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.ad = SamAdapter(self.tmp.name, rscript=None, autodiscover=False)
        self.artifact = RunArtifact("t", OFFICIAL, 0, 0.0)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_archive_is_usable(self) -> None:
        diag = self.ad.diagnose(self.artifact)
        self.assertEqual(diag["failed_items"], [], f"归档证据未通过: {diag['items']}")
        self.assertTrue(diag["usable"])

    def test_fbar_all_zero_would_fail(self) -> None:
        """把 series.csv 的 fbar 列清零，模拟 R02 的产物特征，诊断必须报出来。"""
        import csv as _csv

        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            for f in OFFICIAL.iterdir():
                if f.is_file():
                    (d / f.name).write_bytes(f.read_bytes())
            csv_path = d / "series.csv"
            with csv_path.open(encoding="utf-8", newline="") as fh:
                rows = list(_csv.DictReader(fh))
            for r in rows:
                r["fbar"] = "0"
            with csv_path.open("w", encoding="utf-8", newline="") as fh:
                w = _csv.DictWriter(fh, fieldnames=list(rows[0].keys()), quoting=_csv.QUOTE_ALL)
                w.writeheader()
                w.writerows(rows)
            diag = self.ad.diagnose(RunArtifact("t", d, 0, 0.0))
            self.assertIn("fbar_not_all_zero", diag["failed_items"])
            self.assertFalse(diag["usable"])

    def test_diagnose_reports_upstream_comparison(self) -> None:
        diag = self.ad.diagnose(self.artifact)
        up = diag["upstream_check"]
        self.assertTrue(up["compared"])
        self.assertLess(up["objective_abs_diff"], 1e-8)


if __name__ == "__main__":
    unittest.main(verbosity=2)
