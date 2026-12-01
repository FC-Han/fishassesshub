# -*- coding: utf-8 -*-
"""选型档案与选择器的测试。

为什么这些测试值得写：
选型档案是本库唯一一处「用自然语言断言科学适用性」的地方，最容易退化成一堆乐观的形容词。
所以这里测的不是「我的 if 会不会执行」，而是三件真事：
  1. 真实 43 条档案本身是否守纪律（全问题表态、角色不越界、词表不漂移）；
  2. 违反纪律时，校验器**是否真的会报**（拿真实文件改一处，看它拦不拦得住）；
  3. 选择器给出的分档是否符合语义（缺必需数据不能算「可以回答」）。

运行：python -m unittest tests.test_selection_profiles -v
"""

from __future__ import annotations

import argparse
import glob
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
import tools.select_model as sm  # noqa: E402

PROFILES = ROOT / "library" / "selection" / "profiles"


def load_profiles() -> list[dict]:
    out: list[dict] = []
    for path in sorted(glob.glob(str(PROFILES / "*.yaml"))):
        doc = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        out.extend(doc.get("profiles") or [])
    return out


def fake_args(**kw) -> argparse.Namespace:
    base = dict(questions=[], taxa=[], structure=[], spatial="", runnable=False, min_confidence="")
    base.update(kw)
    return argparse.Namespace(**base)


class TestSelectionProfilesReal(unittest.TestCase):
    """真实档案的纪律检查。这一层失败说明是数据问题，不是代码问题。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.registry = yaml.safe_load(cr.REGISTRY.read_text(encoding="utf-8"))
        cls.dims = yaml.safe_load(cr.DIMENSIONS.read_text(encoding="utf-8"))
        cls.profiles = load_profiles()
        cls.by_id = {p["model_id"]: p for p in cls.profiles}

    def test_cross_file_check_passes(self) -> None:
        errors: list[str] = []
        checked = cr.check_selection_profiles(errors, self.registry)
        self.assertEqual(errors, [])
        # 数目不写死：写死 43 的那一版在删掉 11 条已放弃模型后变成「代码没错、
        # 断言过期」，还得回来改数。真正要守的是「档案与注册表一一对应」。
        self.assertEqual(checked, len(self.registry["models"]),
                         "档案条数必须等于注册表条数，否则有一方是凭空多出来的")

    def test_every_profile_answers_all_questions(self) -> None:
        qids = {q["id"] for q in self.dims["questions"]}
        self.assertEqual(len(qids), 13)
        for p in self.profiles:
            got = [q["id"] for q in p["questions"]]
            self.assertEqual(len(got), len(set(got)), f"{p['model_id']} 问题重复")
            self.assertEqual(set(got), qids, f"{p['model_id']} 未对全部问题表态")

    def test_conditional_always_has_condition(self) -> None:
        """schema 已强制，这里再验一次：条件是 conditional 的唯一意义所在。"""
        for p in self.profiles:
            for q in p["questions"]:
                if q["level"] == "conditional":
                    self.assertTrue(q.get("condition"), f"{p['model_id']}/{q['id']} 缺 condition")
                if q["level"] == "not_supported":
                    self.assertEqual(q["outputs"], [], f"{p['model_id']}/{q['id']} 不该有 outputs")

    def test_single_domain_models_do_not_claim_ecosystem(self) -> None:
        """单种评估模型声称能答种间效应，是明显的能力夸大。"""
        for p in self.profiles:
            role = next(m["role"] for m in self.registry["models"] if m["model_id"] == p["model_id"])
            qmap = {q["id"]: q["level"] for q in p["questions"]}
            if role == "assessment_model" and "multispecies" not in p["scope"]["stock_structure"]:
                self.assertEqual(qmap["ecosystem_interactions"], "not_supported", p["model_id"])


class TestMutationDetected(unittest.TestCase):
    """拿真实档案改一处，确认校验器会拦。改的是文件，不是 mock 规则。"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "profiles"
        shutil.copytree(PROFILES, self.dir)
        self._orig = cr.PROFILE_GLOB
        cr.PROFILE_GLOB = str(self.dir / "*.yaml")
        self.registry = yaml.safe_load(cr.REGISTRY.read_text(encoding="utf-8"))

    def tearDown(self) -> None:
        cr.PROFILE_GLOB = self._orig
        self.tmp.cleanup()

    def _patch(self, filename: str, model_id: str, fn) -> None:
        path = self.dir / filename
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for prof in doc["profiles"]:
            if prof["model_id"] == model_id:
                fn(prof)
                break
        else:
            self.fail(f"临时档案里找不到 {model_id}")
        path.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

    def run_check(self) -> list[str]:
        errors: list[str] = []
        cr.check_selection_profiles(errors, self.registry)
        return errors

    def test_baseline_is_clean(self) -> None:
        self.assertEqual(self.run_check(), [], "复制过来的真实档案应当零违规，否则反例无意义")

    def test_interface_claiming_answer(self) -> None:
        def mutate(p):
            for q in p["questions"]:
                if q["id"] == "status_vs_reference":
                    q["level"] = "primary"
                    q["outputs"] = ["B/Bmsy"]

        self._patch("mse_advisory_tooling.yaml", "r4ss", mutate)
        errors = self.run_check()
        self.assertTrue(any("role=interface" in e for e in errors), errors)

    def test_data_source_claiming_status(self) -> None:
        def mutate(p):
            for q in p["questions"]:
                if q["id"] == "status_vs_reference":
                    q["level"] = "conditional"
                    q["outputs"] = ["B/Bmsy"]
                    q["condition"] = "只要把它当成评估模型就能给"

        self._patch("mse_advisory_tooling.yaml", "fishbase_fishlife", mutate)
        errors = self.run_check()
        self.assertTrue(any("role=data_source" in e for e in errors), errors)

    def test_toolkit_claiming_primary_status(self) -> None:
        def mutate(p):
            for q in p["questions"]:
                if q["id"] == "status_vs_reference":
                    q["level"] = "primary"

        self._patch("mse_advisory_tooling.yaml", "openmse", mutate)
        errors = self.run_check()
        self.assertTrue(any("mse_toolkit" in e and "status_vs_reference" in e for e in errors), errors)

    def test_dropping_a_question(self) -> None:
        def mutate(p):
            p["questions"] = [q for q in p["questions"] if q["id"] != "mse_evaluation"]

        self._patch("surplus_production.yaml", "spict", mutate)
        errors = self.run_check()
        self.assertTrue(any("未对全部问题表态" in e for e in errors), errors)

    def test_orphan_profile(self) -> None:
        path = self.dir / "surplus_production.yaml"
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        ghost = dict(doc["profiles"][0])
        ghost["model_id"] = "ghost_model"
        doc["profiles"].append(ghost)
        path.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")

        errors = self.run_check()
        self.assertTrue(any("ghost_model" in e and "注册表中不存在" in e for e in errors), errors)

    def test_empty_essential_for_assessment_model(self) -> None:
        def mutate(p):
            p["data_requirements"]["essential"] = []

        self._patch("surplus_production.yaml", "spict", mutate)
        errors = self.run_check()
        self.assertTrue(any("essential 数据项不能为空" in e for e in errors), errors)

    def test_tested_here_requires_actual_run(self) -> None:
        """tested_here 是「本项目实跑过」的硬声明，不能靠改档案自称。

        这个反例换过三次样板：最初用 cmsy，2026-11-28 换到 cmsypp，之后 dcac。
        2026-12-01 之后活跃池 32 条全部 runs_example（11 条 dropped 已移出
        registry），真实台账里再也找不到「没跑过」的条目当反例。
        所以改成在内存里把一条改回 not_tested——造的正是这条规则要拦的组合：
        **档案自称 tested_here，注册表说它没跑过**。
        靠改数据造反例，比等一个天然反例更可靠：它不会因为某天所有模型都跑通了而失效。
        """
        for m in self.registry["models"]:
            if m["model_id"] == "cmsy":
                m["execution_status"] = "not_tested"
                break
        else:
            self.fail("注册表里没有 cmsy，这条反例失去样板")

        def mutate(p):
            p["provenance"] = "tested_here"
            p["evidence"] = "models/cmsy/validation.yaml"

        self._patch("surplus_production.yaml", "cmsy", mutate)
        errors = self.run_check()
        self.assertTrue(
            any("tested_here" in e and "execution_status" in e for e in errors),
            f"未跑过的模型自称 tested_here 应被拦下: {errors}",
        )

    def test_tested_here_requires_validation_status(self) -> None:
        """跑通过但没做过任何验证，仍不许标 tested_here。"""
        reg = next(m for m in self.registry["models"] if m["model_id"] == "cmsy")
        reg["execution_status"] = "runs_example"
        reg["validation_status"] = "not_tested"

        def mutate(p):
            p["provenance"] = "tested_here"
            p["evidence"] = "models/cmsy/validation.yaml"

        self._patch("surplus_production.yaml", "cmsy", mutate)
        errors = self.run_check()
        self.assertTrue(
            any("validation_status=not_tested" in e for e in errors), errors
        )


class TestSelectorSemantics(unittest.TestCase):
    """分档语义：缺必需数据不能算「可以回答」，角色越界不能进候选。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.dims = yaml.safe_load(cr.DIMENSIONS.read_text(encoding="utf-8"))
        cls.registry = yaml.safe_load(cr.REGISTRY.read_text(encoding="utf-8"))
        cls.reg_by_id = {m["model_id"]: m for m in cls.registry["models"]}
        cls.profiles = {p["model_id"]: p for p in load_profiles()}

    def ev(self, model_id: str, args, have):
        return sm.evaluate(self.profiles[model_id], self.reg_by_id[model_id], args, have)

    def test_full_data_makes_surplus_production_ready(self) -> None:
        r = self.ev("spict", fake_args(questions=["status_vs_reference"]),
                    {"catch_series": 30, "abundance_index": 12})
        self.assertEqual(r["tier"], "ready")
        self.assertEqual(r["level"], "primary")

    def test_missing_prior_blocks_cmsy(self) -> None:
        """CMsy 缺恢复力先验就跑不了，不能因为「渔获够 30 年」就放行。"""
        r = self.ev("cmsy", fake_args(questions=["status_vs_reference"]),
                    {"catch_series": 30, "abundance_index": 12})
        self.assertEqual(r["tier"], "infeasible")
        self.assertTrue(any("stock_recruit_prior" in x for x in r["reasons"]), r["reasons"])

    def test_short_series_downgrades_to_conditional(self) -> None:
        """年限不足不是「不可行」：模型能跑，但结论站不住，应落到有条件并说明差几年。"""
        r = self.ev("spict", fake_args(questions=["status_vs_reference"]),
                    {"catch_series": 5, "abundance_index": 12})
        self.assertEqual(r["tier"], "conditional")
        self.assertTrue(any("catch_series" in x and "20" in x for x in r["shortfalls"]), r["shortfalls"])

    def test_missing_recommended_does_not_downgrade(self) -> None:
        """缺建议项只是变弱，不该把直接回答问题的模型踢到「有条件」。"""
        r = self.ev("spict", fake_args(questions=["status_vs_reference"]),
                    {"catch_series": 30, "abundance_index": 12})
        self.assertTrue(r["missing_recommended"])
        self.assertEqual(r["tier"], "ready")

    def test_interface_never_candidate_for_status(self) -> None:
        r = self.ev("r4ss", fake_args(questions=["status_vs_reference"]),
                    {"catch_series": 30, "abundance_index": 12, "existing_assessment": None})
        self.assertEqual(r["tier"], "infeasible")
        self.assertTrue(any("role=interface" in x for x in r["reasons"]), r["reasons"])

    def test_question_only_mode_skips_data_filter(self) -> None:
        """只问「谁能回答」时不该用「没给数据」否决全部候选。"""
        r = self.ev("ss3", fake_args(questions=["status_vs_reference"]), {})
        self.assertEqual(r["tier"], "ready")

    def test_confidence_beats_data_completeness_in_order(self) -> None:
        """同问题下，置信度高的排在前面（排序键第二项），不按缺项多少排。

        这条测试以前拿真实模型当参照物，结果每轮都被「参照物刚被接入」搞坏：
        aspic（2026-11-28 接入）→ jabba（同轮）→ cmsypp（2026-11-29）。
        与其第四次换样板，不如把参照物改成构造的：同一个档案只改 confidence，
        其余全不动，排序键第二项必须跟着变。这样它只测排序逻辑，
        不再依赖「仓库里哪个模型还没被接入」这种会过期的外部事实。
        """
        import copy

        base = copy.deepcopy(self.profiles["spict"])
        low = copy.deepcopy(base)
        low["confidence"] = "low"
        args = fake_args(questions=["status_vs_reference"])
        have = {"catch_series": 30, "abundance_index": 12}
        reg = self.reg_by_id["spict"]

        a = sm.evaluate(base, reg, args, have)
        b = sm.evaluate(low, reg, args, have)
        self.assertEqual(a["level"], b["level"], "只改 confidence 不应改变问题契合等级")
        self.assertGreater(a["sort"][1], b["sort"][1],
                           f"high 的排序键应高于 low: {a['sort']} vs {b['sort']}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
