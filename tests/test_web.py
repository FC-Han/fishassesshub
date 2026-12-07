#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""网页层的契约测试。

这里测的不是「页面好不好看」，而是三条会悄悄坏掉的东西：
  1. 网页认定的「能跑」与 assess.py 认定的「能跑」是不是同一份——
     两边各有一份清单，漂移之后页面会说「可以跑」而命令行直接报错；
  2. 表单参数是否真的过白名单——网页是唯一把用户输入拼进子进程的地方；
  3. 列表接口是否还在吐不该吐的东西（profile 全文曾让首包 228 KB）。

真正的端到端（起服务、传 CSV、跑 R）不在单测里跑：它要几分钟，
跑不动的人会把它注释掉，那比没有测试更坏。手动验证记录见 docs/v0.1-status.md。
"""

from __future__ import annotations

import ast
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from web import catalog, runner  # noqa: E402


def assess_csv_models() -> set[str]:
    """从 assess 模块读 CSV_MODELS。

    以前这里是 `ast.literal_eval`——因为那是个字面集合。2026-12-01 起它由
    `models/*/csv_model.py` 自注册得到（`core.csv_registry`），源码里已经
    没有字面量了，再对着语法树取值只会拿到空。读属性才是现在的事实来源。
    """
    import assess

    models = set(assess.CSV_MODELS)
    assert models, "assess.CSV_MODELS 为空：插件发现没跑起来，这条断言会失去意义"
    return models


class TestCatalogContract(unittest.TestCase):
    def setUp(self) -> None:
        self.cat = catalog.catalog()
        self.models = self.cat.models_full()

    def test_model_count_matches_registry_file(self) -> None:
        import yaml
        reg = yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))
        self.assertEqual(len(self.models), len(reg["models"]),
                         "catalog 与 registry 的条目数不一致")

    def test_web_pipeline_is_the_same_list_as_assess_cli(self) -> None:
        # 这条是本文件最重要的断言。网页说「能跑」而 assess.py 不认，
        # 用户会拿到一句 argparse 报错，看起来像环境坏了。
        self.assertEqual(set(catalog.WEB_PIPELINE_MODELS), assess_csv_models())

    def test_web_runnable_requires_existing_adapter(self) -> None:
        for m in self.models:
            if m["web_runnable"]:
                self.assertIn(m["id"], catalog.WEB_PIPELINE_MODELS)
                self.assertTrue(m["has_adapter"], f"{m['id']} 标了 web_runnable 却没有适配器")

    def test_every_model_carries_state_fields(self) -> None:
        need = {"id", "name", "family", "role", "license_status", "execution_status",
                "validation_status", "agent_ready", "profile", "docs"}
        for m in self.models:
            self.assertTrue(need <= set(m), f"{m['id']} 缺字段 {need - set(m)}")
            self.assertIsNotNone(m["profile"], f"{m['id']} 没有选型档案")

    def test_list_payload_is_light_but_detail_is_full(self) -> None:
        light = self.cat.models()
        sample = next(m for m in light if m["profile"])
        self.assertNotIn("caveats", sample["profile"],
                         "列表接口不该带 caveats 全文（首包会翻倍）")
        self.assertNotIn("sources", sample)
        self.assertIn("notes", sample, "notes 参与搜索，列表要保留")

        full = self.cat.model(sample["id"])
        self.assertIsNotNone(full)
        for key in ("caveats", "assumptions", "data_requirements", "scope"):
            self.assertIn(key, full["profile"], f"详情缺 {key}")

    def test_unknown_model_returns_none(self) -> None:
        self.assertIsNone(self.cat.model("no_such_model"))

    def test_state_enums_never_leak_as_raw_values(self) -> None:
        """状态字段要在页面上说人话。

        source_status 与 documentation_status 此前只活在台账里，界面一个字都没有：
        来源空着时，读者分不清「本库没登记」和「页面漏了」。
        """
        for m in self.models:
            self.assertTrue(m.get("source_status_zh"),
                            f"{m['id']} 的 source_status={m.get('source_status')} 没有中文，页面会露裸值")
            self.assertTrue(m.get("documentation_status_zh"),
                            f"{m['id']} 的 documentation_status 没有中文，页面会露裸值")
        self.assertEqual(catalog._sources_view(None), [])
        self.assertEqual(catalog._sources_view({}), [])

    def test_sources_are_a_list_the_page_can_iterate(self) -> None:
        """sources 曾是字典，页面却对它调 .map()。

        字典没有 length，`(m.sources || []).length` 恒为 undefined，整段
        「来源」于是从来没渲染过——不报错、不空白，只是安静地不出现。
        """
        import yaml
        reg = {m["model_id"]: m for m in
               yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))["models"]}
        for mid, m in reg.items():
            got = self.cat.model(mid)["sources"]
            self.assertIsInstance(got, list, f"{mid} 的 sources 不是列表，前端 .map() 会静默失效")
            want = [k for k in ("repo", "docs", "website", "license_evidence")
                    if (m.get("sources") or {}).get(k)]
            self.assertEqual([s["key"] for s in got], want,
                             f"{mid} 的来源条目与台账不一致（漏了或凭空多了）")
            for s in got:
                self.assertTrue(s["label"] and s["value"], f"{mid} 的来源条目缺 label/value")
                self.assertEqual(bool(s["href"]), s["value"].startswith("http"),
                                 f"{mid} 的 {s['key']} 把本地路径当成了可点链接")

    def test_docs_read_is_visible_where_a_human_reads(self) -> None:
        """未读标记只活在 yaml 里等于不存在。

        docs 从字符串改成「URL + docs_read」之后，网页上只剩一个干净的网址，
        读者会当成核过——这正是当初拆字段要解决的那个「两个读者两个结论」。
        所以它必须在返回体里落成一句人话。
        """
        import yaml
        reg = {m["model_id"]: m for m in
               yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))["models"]}
        unread = [mid for mid, m in reg.items()
                  if (m.get("sources") or {}).get("docs") and m["sources"].get("docs_read") is False]
        self.assertTrue(unread, "没有任何一条标了 docs_read: false，这条用例就失去意义")
        for mid in unread:
            docs = next(s for s in self.cat.model(mid)["sources"] if s["key"] == "docs")
            self.assertIn("未读", docs["note"], f"{mid} 的文档未读状态没传到界面")
        for mid, m in reg.items():
            src = m.get("sources") or {}
            if src.get("docs") and "docs_read" not in src:
                docs = next(s for s in self.cat.model(mid)["sources"] if s["key"] == "docs")
                self.assertNotIn("未读", docs["note"], f"{mid} 读过了却被标成未读")

    def test_overview_counts_agree_with_list(self) -> None:
        ov = self.cat.overview()
        c = ov["counts"]
        self.assertEqual(c["models"], len(self.models))
        self.assertEqual(c["web_runnable"],
                         sum(1 for m in self.models if m["web_runnable"]))
        self.assertEqual(sum(f["n"] for f in ov["families"]), c["models"])

    def test_commands_only_reference_real_files(self) -> None:
        # 命令里的脚本必须真的在仓库里，否则「复制即可跑」是句空话。
        for m in self.models:
            for cmd in catalog._commands(m["id"]):
                for tok in cmd["cmd"].split():
                    if tok.startswith("models/") or tok.startswith("tools/"):
                        self.assertTrue((ROOT / tok).exists(),
                                        f"{m['id']} 的命令引用了不存在的 {tok}")


class TestRunSpec(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def build(self, **spec):
        base = {"catch": "year,catch\n2000,10\n2001,12"}
        base.update(spec)
        return runner.build_argv(base, self.dir / "run")

    def test_requires_catch(self) -> None:
        with self.assertRaises(runner.RunError):
            runner.build_argv({}, self.dir / "run")

    def test_rejects_model_without_web_route(self) -> None:
        with self.assertRaises(runner.RunError) as ctx:
            self.build(model="jabba")
        self.assertIn("命令行", str(ctx.exception))

    def test_accepts_pipeline_model(self) -> None:
        argv = self.build(model="spict")
        self.assertIn("--model", argv)
        self.assertIn("spict", argv)

    def test_rejects_non_integer_agemat(self) -> None:
        # assess.py 的 --agemat 是 int，4.5 会在 argparse 里炸成「环境未就绪」的样子。
        with self.assertRaises(runner.RunError) as ctx:
            self.build(model="dbsra", agemat="4.5")
        self.assertIn("整数", str(ctx.exception))

    def test_passes_integer_agemat_without_decimal(self) -> None:
        argv = self.build(model="dbsra", agemat="4")
        self.assertEqual(argv[argv.index("--agemat") + 1], "4")

    def test_rejects_bad_pair(self) -> None:
        with self.assertRaises(runner.RunError):
            self.build(depletion="0.2")
        with self.assertRaises(runner.RunError):
            self.build(depletion="a,b")

    def test_rejects_unknown_resilience(self) -> None:
        with self.assertRaises(runner.RunError):
            self.build(resilience="Turbo")

    def test_rejects_non_numeric_nsims(self) -> None:
        with self.assertRaises(runner.RunError):
            self.build(nsims="many")

    def test_rejects_bad_question_id(self) -> None:
        with self.assertRaises(runner.RunError):
            self.build(question="status_vs_reference; rm -rf /")

    def test_writes_inputs_into_run_dir_only(self) -> None:
        self.build(model="cmsy")
        self.assertTrue((self.dir / "run" / "input" / "catch.csv").exists())

    def test_english_headers_are_not_normalised_here(self) -> None:
        # 列名识别是 data_probe 的事；这里只负责原样落盘，不猜。
        argv = self.build()
        self.assertEqual(argv[1], str(ROOT / "assess.py"))
        self.assertIn("--catch", argv)


class TestSummarise(unittest.TestCase):
    def test_pulls_the_fields_the_page_shows(self) -> None:
        payload = {
            "question": "status_vs_reference",
            "question_label": "资源状态相对参考点",
            "input": {"catch": {"n_years": 30, "year_min": 1986, "year_max": 2015},
                      "index": None, "findings": ["[WARN/foo] bar"]},
            "selection": {"ready": [{"model_id": "spict"}], "conditional": [], "infeasible": []},
            "executed": {"status": "ok", "model_id": "spict",
                         "artifact": {"duration_s": 12.5, "run_dir": "/x"}},
            "environment": {"r_version": "R version 4.6.1"},
        }
        s = runner.summarise(payload)
        self.assertEqual(s["model_id"], "spict")
        self.assertEqual(s["status"], "ok")
        self.assertEqual(s["catch"]["n_years"], 30)
        self.assertIsNone(s["index"])
        self.assertEqual(s["ready"], ["spict"])
        self.assertEqual(s["findings"], ["[WARN/foo] bar"])

    def test_missing_blocks_do_not_raise(self) -> None:
        s = runner.summarise({})
        self.assertIsNone(s["model_id"])
        self.assertEqual(s["ready"], [])


class TestStageLabel(unittest.TestCase):
    def test_reads_last_progress_marker(self) -> None:
        rid = "unit-stage-test"
        d = runner.RUNS_DIR / rid
        d.mkdir(parents=True, exist_ok=True)
        try:
            (d / "stdout.log").write_text(
                "[1/4] 数据体检 …\n ok\n[2/4] 模型选型 …\n", encoding="utf-8")
            (d / "run.json").write_text(json.dumps({"id": rid, "status": "running"}),
                                        encoding="utf-8")
            got = runner.stage_of({"id": rid, "status": "running"})
            self.assertIsNotNone(got)
            self.assertIn("2/4", got)
            self.assertIn("模型选型", got)
        finally:
            for f in d.iterdir():
                f.unlink()
            d.rmdir()

    def test_finished_run_has_no_stage(self) -> None:
        self.assertIsNone(runner.stage_of({"id": "x", "status": "ok"}))


class TestReportPath(unittest.TestCase):
    def test_rejects_traversal(self) -> None:
        from web import server
        self.assertIsNone(server.report_html("web", "../../etc"))
        self.assertIsNone(server.report_html("web", "a/b"))
        self.assertIsNone(server.report_html("web", "no_such_run"))

    def test_example_lookup_is_whitelisted(self) -> None:
        from web import server
        self.assertIsNone(server.example_text("../assess"))
        self.assertIsNotNone(server.example_text("ices_anglerfish_catch"))


class TestStaticAssets(unittest.TestCase):
    def test_page_has_the_five_views(self) -> None:
        html = (ROOT / "web" / "static" / "index.html").read_text(encoding="utf-8")
        for view in ("overview", "models", "select", "run", "results"):
            self.assertIn(f'data-view="{view}"', html)

    def test_assets_exist_and_have_no_placeholder_markers(self) -> None:
        for name in ("app.css", "app.js"):
            text = (ROOT / "web" / "static" / name).read_text(encoding="utf-8")
            self.assertGreater(len(text), 2000, f"{name} 太短，像是没写完")
            self.assertNotIn("TODO", text)


if __name__ == "__main__":
    unittest.main()
