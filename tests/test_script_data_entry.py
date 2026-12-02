# -*- coding: utf-8 -*-
"""脚本类模型「吃用户数据」这条链路的测试。

要守住的是一条约定：**manifest 里声明了 data_entry 的模型，必须真能跑起来**。
只写声明不给脚本、或脚本路径写错，是最容易发生也最难看出来的问题——
台账上写着「能吃用户数据」，用户照着跑，拿到一句「只跑示例」。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "registry" / "executables.yaml"

ARGS_OK = {"outdir", "cwd", "prefix_outdir", "csv_plus_outdir", "query_outdir"}


def entries() -> dict:
    d = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))
    return {m["model_id"]: m for m in d.get("models") or []}


class TestManifestDataEntry(unittest.TestCase):
    def test_every_data_entry_script_exists(self) -> None:
        for mid, e in entries().items():
            de = e.get("data_entry") or {}
            if not de:
                continue
            with self.subTest(model=mid):
                p = ROOT / str(de.get("script") or "")
                self.assertTrue(p.exists(), f"{mid} 的 data_entry.script 不存在：{p}")

    def test_every_data_entry_declares_style_and_inputs(self) -> None:
        for mid, e in entries().items():
            de = e.get("data_entry") or {}
            if not de:
                continue
            with self.subTest(model=mid):
                self.assertIn(de.get("arg_style"), ARGS_OK,
                              f"{mid} 的 data_entry.arg_style 不是已知取值")
                # 输入要么是一份数据（data_input），要么是一个查询串（query_args）。
                # fishbase 这类「输入就是一个物种名」的模型，逼它写 data_input
                # 只能填个假条目——那比留空更坏。
                self.assertTrue(de.get("data_input") or de.get("query_args"),
                                f"{mid} 声明了 data_entry 却没写 data_input / query_args，"
                                "上层无法判断该把什么交给它")

    def test_data_entry_models_are_marked_repro_still_or_unset(self) -> None:
        """双入口模型保留 repro_only=true 是对的（默认入口确实跑示例）。

        这条测试只防一种情况：有人把 data_entry 删了却忘了改 repro_only，
        于是模型从「能吃数据」悄悄退回「只跑示例」，而台账上看不出来。
        """
        for mid, e in entries().items():
            de = e.get("data_entry") or {}
            if de:
                continue
            if e.get("data_input"):
                with self.subTest(model=mid):
                    # 有 data_input 却没有 data_entry：只有 adapter 类能这么写
                    self.assertIn(e.get("kind"), ("adapter",),
                                  f"{mid} 是 {e.get('kind')}，声明了 data_input "
                                  "却没有 data_entry，等于承诺了跑不到的入口")


class TestArgv(unittest.TestCase):
    def test_csv_plus_outdir_passes_input_before_outdir(self) -> None:
        from adapters.script_adapter import ScriptAdapter

        a = ScriptAdapter(ROOT / "agent" / "runs", "jabba")
        # 真实调用时 run() 会按 data_entry 切到 csv_plus_outdir；这里直接模拟，
        # 否则走的是示例入口的 outdir 风格，测不到这条分支。
        a._style = "csv_plus_outdir"
        argv = a._argv(Path("/tmp/rundir"), {
            "input_csv": str(ROOT / "data" / "catch_ices.csv"),
            "extra_args": ["--index=/tmp/i.csv"],
        })
        self.assertIn("catch_ices.csv", argv[-3])
        self.assertEqual(argv[-1], "--index=/tmp/i.csv")
        self.assertEqual(argv[-2], str(Path("/tmp/rundir")))

    def test_missing_input_csv_raises(self) -> None:
        from adapters.script_adapter import ScriptAdapter
        from core.assessment_adapter import InputValidationError

        a = ScriptAdapter(ROOT / "agent" / "runs", "jabba")
        a._style = "csv_plus_outdir"
        with self.assertRaises(InputValidationError):
            a._argv(Path("/tmp/x"), {})

    def test_style_is_taken_from_data_entry(self) -> None:
        """示例入口 outdir、用户入口 csv_plus_outdir —— 两个不能串。

        输入文件在本测试里现造：仓库内不再放体长演示 CSV（它派生自 external/
        下的第三方数据，本库只做运行时使用、不再分发），拿一个不存在的数据
        路径去断言参数次序，测的其实是「文件不存在时会不会报错」。
        """
        from adapters.script_adapter import ScriptAdapter

        a = ScriptAdapter(ROOT / "agent" / "runs", "lbb")
        base = a._argv(Path("/tmp/rundir"), {})
        self.assertEqual(base[-1], str(Path("/tmp/rundir")))

        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "length_demo.csv"
            src.write_text("year,length_cm,count\n2020,12.5,3\n2020,13.5,5\n", encoding="utf-8")
            a._style = "csv_plus_outdir"
            withdata = a._argv(Path("/tmp/rundir"), {"input_csv": str(src)})
            self.assertEqual(Path(withdata[-2]).name, "length_demo.csv")
            self.assertEqual(withdata[-1], str(Path("/tmp/rundir")))


class TestCapabilityClassification(unittest.TestCase):
    """能力分类必须「说能跑就真能跑」。"""

    def test_csv_capable_only_lists_callable_models(self) -> None:
        from agent import tools

        csv_set = tools.csv_capable()
        ex = entries()
        for mid in csv_set:
            with self.subTest(model=mid):
                e = ex.get(mid)
                self.assertIsNotNone(e, f"{mid} 不在 executables.yaml 里")
                # adapter 类必须真在 assess.py 的 CSV 入口里
                if e.get("kind") == "adapter":
                    self.assertIn(mid, tools._assess_module().CSV_MODELS)

    def test_jabba_is_reachable_with_user_data(self) -> None:
        from agent import tools

        self.assertIn("jabba", tools.csv_capable())
        self.assertIn("catch_series", tools.input_items(entries()["jabba"]))

    def test_lbb_is_other_form_not_csv(self) -> None:
        """LBB 吃体长组成，不该出现在「渔获 CSV」那一档里。"""
        from agent import tools

        self.assertNotIn("lbb", tools.csv_capable())
        self.assertIn("lbb", tools.other_data_capable())

    def test_unwired_adapters_are_listed_separately(self) -> None:
        from agent import tools

        unwired = tools.adapter_not_wired()
        for mid in unwired:
            with self.subTest(model=mid):
                self.assertNotIn(mid, tools.csv_capable())
                self.assertNotIn(mid, tools.other_data_capable())

    def test_previously_unwired_adapters_now_take_user_data(self) -> None:
        """lbspr / rpath / sam / wham：适配器早就写好，缺的是入口。

        这四条曾经是「适配器已就绪，入口待接」——能力清单上看着有、真调返回
        skipped。现在各自另开了 data_entry，必须同时满足：
        不在「待接」里、在「吃其他形态数据」里、驱动脚本存在。
        """
        from agent import tools

        unwired = set(tools.adapter_not_wired())
        other = tools.other_data_capable()
        for mid in ("lbspr", "rpath", "sam", "wham"):
            with self.subTest(model=mid):
                self.assertNotIn(mid, unwired)
                self.assertIn(mid, other)
                de = entries()[mid]["data_entry"]
                self.assertTrue((ROOT / de["script"]).exists())


class TestParamWhitelist(unittest.TestCase):
    """参数白名单必须以 manifest 为准，否则会静默丢参数。"""

    def test_allowed_params_include_declared_optional_args(self) -> None:
        """回归：lbb 声明了 --linf / --years，但白名单只有 ASSESS_FLAGS 时，

        用户给的 --linf=23 会被 _run_via_script 静默丢掉——脚本收不到，
        改用自己估的 Linf 照常跑完，产出一份「看着正常、其实是另一组参数」的报告。
        """
        from agent import tools

        ex = entries()["lbb"]
        allowed = tools.allowed_params(ex)
        for name in ("linf", "years", "unit", "max_drop"):
            with self.subTest(param=name):
                self.assertIn(name, allowed, f"lbb 声明了 --{name}，白名单里却没有")
        # 没声明的不能被放行：放行等于把用户随手写的参数塞进脚本
        self.assertNotIn("nonexistent_flag", allowed)

    def test_every_declared_optional_arg_is_dash_key_form(self) -> None:
        """optional_args 必须写成 --dash-name，转成 --dash-name=value 才不会被吞。"""
        for mid, e in entries().items():
            for a in (e.get("data_entry") or {}).get("optional_args") or []:
                with self.subTest(model=mid, arg=a):
                    self.assertTrue(str(a).startswith("--"), f"{mid} 的 {a} 少了 --")
                    self.assertNotIn("_", str(a), f"{mid} 的 {a} 用了下划线，脚本按连字符解析")

    def test_directory_entries_use_prefix_outdir(self) -> None:
        """吃目录的模型（sam/wham）必须用 prefix_outdir：<输入目录> <输出目录>。

        写成 csv_plus_outdir 会让 _argv 去找 input_csv，而调用方给的是 input_dir，
        结果在「缺必需输入」上失败——看起来像用户没给数据。

        例外是**声明了 input_arg** 的模型（asap/amak/gmacs/casal）：它们的脚本
        把输入当自己的旗标（--dat / --dir / --model-dir），路径由
        _run_via_script 拼进 extra_args。这两条通道任一存在，目录才算真的送到；
        两条都没有，才是这条测试要抓的那个「给了目录却没人接」。
        """
        for mid, e in entries().items():
            de = e.get("data_entry") or {}
            if de.get("input_kind") != "directory":
                continue
            with self.subTest(model=mid):
                self.assertTrue(
                    de.get("arg_style") == "prefix_outdir" or de.get("input_arg"),
                    f"{mid} 吃目录，但既不是 prefix_outdir、也没声明 input_arg——"
                    "目录会静默丢掉，脚本退回跑自己的示例")


    def test_zero_valued_param_is_not_dropped(self) -> None:
        """回归：`--t0=0` 曾被当成空值丢掉。

        `_run_via_script` 原来写 `if val in (None, "", False)`，而 Python 里
        `0 == False`，于是数值 0 的参数整体被过滤。实测症状：用户给 `--t0=0`
        （von Bertalanffy 的 t0 常取 0），驱动脚本报「缺必需参数 --t0」，
        而参数明明在 params 里。这里直接测拼 argv 的那一段。
        """
        from unittest import mock

        from agent import tools

        captured: dict = {}

        class FakeAdapter:
            def __init__(self, *a, **k):
                pass

            def run(self, data, config, **k):
                captured["config"] = config
                # 用 AdapterError 收尾而不是普通异常：_run_via_script 只接这一类，
                # 抛别的会让测试在「异常没被接住」上失败，测不到参数拼装。
                from core.assessment_adapter import AdapterError
                raise AdapterError("到此为止")

        with mock.patch("adapters.script_adapter.ScriptAdapter", FakeAdapter):
            tools._run_via_script(
                "mlz", str(ROOT / "data" / "catch.csv"), None,
                ROOT / "agent" / "runs", 10.0, 0.0,
                {"t0": 0, "k": 0.16, "linf": 86.9, "m": 0.0}, None,
            )
        extra = captured["config"]["extra_args"]
        self.assertIn("--t0=0", extra)
        self.assertIn("--m=0.0", extra)
        self.assertIn("--k=0.16", extra)

    def test_query_models_are_reachable_without_files(self) -> None:
        """输入是查询串的模型（fishbase）不该被要求交文件。"""
        from agent import tools

        de = entries()["fishbase_fishlife"]["data_entry"]
        self.assertEqual(de.get("query_args"), ["species"])
        self.assertIn("fishbase_fishlife", tools.other_data_capable())


class TestResultKind(unittest.TestCase):
    """报表标题得说这份产物到底回答了什么。"""

    def test_rpath_is_not_labelled_stock_assessment(self) -> None:
        """rpath 是稳态质量平衡：没有 B/Bmsy、没有时间维度。

        标成「资源评估」会让系统总生物量被当成单种群资源量引用。
        """
        de = entries()["rpath"]["data_entry"]
        self.assertEqual(de.get("result_kind"), "ecosystem_model")

    def test_declared_result_kind_reaches_the_payload(self) -> None:
        """声明的 result_kind 要被 script_adapter 真的用上，不是写在那里好看。"""
        import json
        import tempfile

        from adapters.script_adapter import ScriptAdapter
        from core.assessment_adapter import RunArtifact

        a = ScriptAdapter(ROOT / "agent" / "runs", "rpath")
        a.report_name = "rpath_report.json"
        a._user_input = True
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "rpath_report.json").write_text(json.dumps({
                "model": "Rpath", "ok": True,
                "headline": [{"label": "total_biomass", "value": 44.2, "unit": "t/km²"}],
            }), encoding="utf-8")
            res = a.extract_results(RunArtifact("t" * 12, d, 0, 1.0))
        self.assertEqual(res["result_kind"], "ecosystem_model")
        self.assertEqual(res["headline"][0]["value"], 44.2)


if __name__ == "__main__":
    unittest.main()
