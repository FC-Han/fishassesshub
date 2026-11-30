"""解释层的测试。

守的是「解释会不会比结果更自信」这一类错：
  · 区间跨过 1.0 时不许给出方向性判断
  · B/B0 不许套用 B/Bmsy 的分级措辞
  · 先验驱动的模型不许说成「数据满足」
  · 知识库分类必须覆盖全部登记模型，不能漏
"""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


import sys

sys.path.insert(0, str(ROOT))
from core import explain  # noqa: E402

KB = _load("_kb_test", ROOT / "tools" / "kb.py")


class SelectionNoteTest(unittest.TestCase):
    """选型解释：说清楚为什么是它、同档还有谁。"""

    @classmethod
    def setUpClass(cls):
        cls.rows = {r["model_id"]: r for r in KB.merge()}

    def test_spict_matches_both_essential_inputs(self):
        have = {"catch_series": 23, "abundance_index": 23}
        note = explain.selection_note("spict", have, {}, None)
        items = [m["item"] for m in note["matched"]]
        self.assertIn("逐年渔获量", items)
        self.assertIn("单条丰度指数", items)
        self.assertEqual(note["missing"], [])
        # 两项都是观测序列，不该被标成先验驱动
        self.assertFalse(note["prior_driven"])

    def test_spict_sees_jabba_as_tier_rival(self):
        """同档位必须能说出「谁也在这一档、为什么没选」。

        这条测试的判据始终是一件事：**同档里还有别人，必须在解释里出现**，
        否则用户会以为那一档只有手上这一个。断言的措辞随事实改过三次：
        2026-11-28 之前 jabba 是「被环境挡住」（JAGS 装不上）→ JAGS 装好后变
        「未接入本入口」→ 2026-11-29 jabba 在本机实跑通过，现在是「可跑但未选」。
        改的是事实描述，不是判据。
        """
        note = explain.selection_note("spict", {"catch_series": 23, "abundance_index": 23}, {}, None)
        ids = [r["model_id"] for r in note["rivals"]]
        self.assertIn("jabba", ids)
        jabba = next(r for r in note["rivals"] if r["model_id"] == "jabba")
        self.assertEqual(jabba["verdict"], "可跑但未选")
        # 「可跑但未选」的理由必须说清为什么没选它，而不是只说它在
        self.assertTrue(jabba["reason"])

    def test_dbsra_is_marked_prior_driven(self):
        """dbsra 的 4 项必需输入里 3 项来自命令行先验。
        说成「你的数据刚好满足要求」会让人高估结论可信度。
        """
        have = {"catch_series": 23, "natural_mortality": None,
                "depletion_prior": None, "maturity_selectivity": None}
        note = explain.selection_note("dbsra", have, {}, None)
        self.assertTrue(note["prior_driven"])
        self.assertEqual(note["n_param"], 3)
        self.assertEqual(note["n_essential"], 4)
        rendered = explain.format_selection(note)
        self.assertIn("参数不是观测", rendered)
        self.assertIn("先验决定", rendered)

    def test_unused_data_is_flagged(self):
        """用户给了指数但模型不吃 → 必须说，否则不知道信息被浪费了。"""
        have = {"catch_series": 23, "abundance_index": 23, "natural_mortality": None,
                "depletion_prior": None, "maturity_selectivity": None}
        note = explain.selection_note("dbsra", have, {}, None)
        self.assertIn("单条丰度指数", note["unused"])

    def test_will_output_is_prefilled(self):
        note = explain.selection_note("spict", {"catch_series": 23, "abundance_index": 23}, {}, None)
        joined = " ".join(note["will_output"])
        self.assertIn("B/Bmsy", joined)
        self.assertIn("MSY", joined)

    def test_tier_stats_counts_other_models(self):
        note = explain.selection_note("spict", {"catch_series": 23, "abundance_index": 23}, {}, None)
        stats = note["tier_stats"]
        self.assertIsInstance(stats, dict)
        # T1 里除 spict 外至少还有 jabba（env_blocked）和 aspic（native_build）
        self.assertGreaterEqual(sum(stats.values()), 2)


class ResultNoteTest(unittest.TestCase):
    """结果解释：不许比结果本身更自信。"""

    def _payload(self, name: str) -> dict:
        path = ROOT / "out" / name / "assessment.json"
        if not path.exists():
            self.skipTest(f"{name} 的产物不存在，先跑一次 assess.py")
        return json.loads(path.read_text(encoding="utf-8"))

    def test_spict_wide_interval_downgrades_verdict(self):
        """spict 的 B/Bmsy 区间若跨过 1.0，不能说「略低于 MSY 水平」。

        这是本项目最容易犯的错：点估计 0.93 看着像「略低」，但区间
        [0.30, 2.94] 根本不支持方向判断。
        """
        payload = self._payload("spict_catch_index")
        res = payload["executed"]["results"]
        notes = explain.result_note("spict", res)
        text = " ".join(n["text"] for n in notes)
        kinds = [n["kind"] for n in notes]
        self.assertIn("判据", kinds)
        self.assertIn("方向不确定", text)
        self.assertNotIn("过度捕捞的典型组合", text)

    def test_spict_never_claims_narrow_interval(self):
        payload = self._payload("spict_catch_index")
        text = " ".join(n["text"] for n in explain.result_note("spict", payload["executed"]["results"]))
        # 覆盖率不足这条必须出现，且不能出现「95% 置信」这种正面表述
        self.assertIn("未经覆盖率校准", text)
        self.assertIn("0.78-0.92", text)

    def test_dbsra_depletion_not_graded_as_bmsy(self):
        """B/B0 不能套 B/Bmsy 的分级措辞。

        depletion=0.46 若被读成「低于 MSY 水平」，方向就反了——
        它的分母是未捕捞生物量，不是 MSY 水平。
        """
        payload = self._payload("catch_only_dbsra")
        res = payload["executed"]["results"]
        notes = explain.result_note("dbsra", res)
        text = " ".join(n["text"] for n in notes)
        self.assertIn("B/B0", text)
        self.assertIn("不是 B/Bmsy", text)
        # 第一人称读法里不许直接对它下 B/Bmsy 的分级
        first = next(n for n in notes if n["text"].startswith("耗竭率"))
        self.assertNotIn("MSY 水平", first["text"])

    def test_dbsra_derives_comparable_ratio_and_labels_it(self):
        """推算出的 B/Bmsy 必须标明是推导值，不是模型输出。"""
        payload = self._payload("catch_only_dbsra")
        res = payload["executed"]["results"]
        notes = explain.result_note("dbsra", res)
        derived = [n for n in notes if n["kind"] == "推导"]
        self.assertTrue(derived, "应给出一条推导条目")
        self.assertIn("推导值", derived[0]["text"])
        self.assertIn("不是模型直接输出", derived[0]["text"])

    def test_dbsra_warns_about_prior_dependency(self):
        payload = self._payload("catch_only_dbsra")
        text = " ".join(n["text"] for n in explain.result_note("dbsra", payload["executed"]["results"]))
        self.assertIn("先验", text)
        self.assertIn("3.25", text)

    def test_unknown_model_degrades_gracefully(self):
        notes = explain.result_note("some_model_that_does_not_exist", {})
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["kind"], "提示")


class KnowledgeBaseTest(unittest.TestCase):
    """知识库分类必须覆盖全部登记模型，且与台账状态不矛盾。"""

    def test_all_registry_models_are_classified(self):
        reg = KB.load_registry()
        rows = KB.merge()
        self.assertEqual(len(rows), len(reg))
        self.assertEqual({r["model_id"] for r in rows}, set(reg))

    def test_every_model_has_a_tier(self):
        for r in KB.merge():
            self.assertIsNotNone(r["tier"], f"{r['model_id']} 没有数据档位")

    def test_tested_set_matches_registry(self):
        """「已实测跑通」这一格必须与 registry 的 runs_example 严格对齐。

        2026-11-30 改：tropfishr / mlz 跑通后曾落进 tested，结果在可用性表上
        与评估模型长得一模一样。现在参数估算模块即便跑通也单独归在 param_module
        （依据里会写明「已实测跑通……但产出是参数不是资源状态」），
        所以这里按角色拆成两半查——两半合起来仍必须等于 runs_example 全集，
        这样既不会谎报「跑过」，也不会把参数模块混进评估模型。
        """
        rows = KB.merge()
        reg = KB.load_registry()
        expect = {m for m, v in reg.items() if v.get("execution_status") == "runs_example"}
        expect_param = {m for m in expect if reg[m].get("role") == "estimation_module"}
        expect_norm = expect - expect_param

        self.assertEqual({r["model_id"] for r in rows if r["bucket"] == "tested"}, expect_norm)
        self.assertEqual({r["model_id"] for r in rows if r["bucket"] == "param_module"} & expect,
                         expect_param)
        # 反向：param_module 这一格里凡是标了「已实测跑通」的，依据里必须有实测痕迹
        for r in rows:
            if r["model_id"] in expect_param:
                self.assertEqual(r["bucket"], "param_module", r["model_id"])
                self.assertIn("已实测跑通", r["bucket_why"], r["model_id"])

    def test_xsa_is_not_marked_as_needing_native_build(self):
        """xsa 的 engine 字段同时写了 R(FLXSA) 与历史独立程序，
        字面会命中 NATIVE_HINTS。它跑通的是 R 路径，不该被归成「需编译」。
        注意这里不断言具体 bucket：xsa 已在本机跑通（runs_example），
        断言 bucket == "not_scheduled" 会在它跑通后必然失败——那说明的是测试过期，
        不是代码错了。
        """
        row = next(r for r in KB.merge() if r["model_id"] == "xsa")
        self.assertNotEqual(row["bucket"], "native_build")

    def test_estimation_modules_are_separate(self):
        """tropfishr / mlz 能跑，但产出是参数不是资源状态。
        与评估模型混在一起会让人以为「跑通 = 能做评估」。
        """
        for mid in ("tropfishr", "mlz"):
            row = next(r for r in KB.merge() if r["model_id"] == mid)
            self.assertEqual(row["bucket"], "param_module", mid)

    def test_audit_passes(self):
        self.assertEqual(KB.audit(KB.merge()), 0)


class ReportSectionTest(unittest.TestCase):
    """新章节必须真的出现在 HTML 里，且编号连续。"""

    def test_sections_present(self):
        path = ROOT / "out" / "spict_catch_index" / "assessment.html"
        if not path.exists():
            self.skipTest("还没生成 spict 报告")
        html = path.read_text(encoding="utf-8")
        for needle in ("为什么是 spict", "这些数怎么读", 'class="whybox"', 'class="reads"'):
            self.assertIn(needle, html)

    def test_section_numbers_are_ordered(self):
        path = ROOT / "out" / "spict_catch_index" / "assessment.html"
        if not path.exists():
            self.skipTest("还没生成 spict 报告")
        html = path.read_text(encoding="utf-8")
        order = [f'<span class="idx">{i:02d}</span>' for i in range(1, 7)]
        positions = [html.find(o) for o in order]
        self.assertTrue(all(p >= 0 for p in positions), f"缺章节：{positions}")
        self.assertEqual(sorted(positions), positions, "章节编号顺序错乱")


if __name__ == "__main__":
    unittest.main()
