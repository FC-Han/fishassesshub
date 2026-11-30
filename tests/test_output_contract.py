#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""输出契约与限制台账的测试。

这里要证明的不是「代码能跑」，而是三件容易假成立的事：
  1. 限制真的挂到了产物上（而不是被写进文档就没人管）；
  2. ``affects`` 词表是封闭的，拼错会死而不是静默不触发；
  3. 措辞守卫本身有效——它必须能在一个故意写坏的产物上报错，
     否则「有检查」和「检查有用」是两回事。
"""

from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402
import yaml  # noqa: E402

from adapters.lbsp_adapter import LbspAdapter  # noqa: E402
from adapters.spict_adapter import SpictAdapter  # noqa: E402
from core.assessment_adapter import RunArtifact  # noqa: E402
from core.limitations import (  # noqa: E402
    FIELD_TOKENS,
    INTERVAL_POLICIES,
    MODEL_CLAIM_TOKENS,
    OUTPUT_USE_TOKENS,
    Limitation,
    LimitationLedger,
    OutputContractError,
    UnknownAffectsToken,
    classify_token,
    is_populated,
    resolve_pointer,
)

OUTPUT_SCHEMA = json.loads((ROOT / "schemas" / "output.schema.json").read_text(encoding="utf-8"))
MODEL_IDS = ("spict", "lbspr", "sam", "dbsra")


def validate_output(payload: dict) -> list[str]:
    return [f"{list(e.path)}: {e.message}" for e in jsonschema.Draft7Validator(OUTPUT_SCHEMA).iter_errors(payload)]


# --------------------------------------------------------------------------- #
# 夹具
# --------------------------------------------------------------------------- #
def spict_artifact(tmp: str) -> RunArtifact:
    run_dir = Path(tmp) / "runs" / "spict01"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "key_quantities.json").write_text(
        json.dumps(
            {
                "B_Bmsy": 0.62,
                "F_Fmsy": 1.31,
                "MSY": 120000.0,
                "Fmsy": 0.28,
                "Bmsy": 410000.0,
                "spict_version": "1.3.8",
                "r_version": "R version 4.6.1",
                "nobs_catch": 40,
                "nobs_index": 35,
                "warnings": [],
            }
        ),
        encoding="utf-8",
    )
    (run_dir / "params.csv").write_text("parameter,estimate\nK,500000\nr,0.4\n", encoding="utf-8")
    (run_dir / "sd.csv").write_text("par,sd\nlogK,0.12\n", encoding="utf-8")
    (run_dir / "diagnostics.json").write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "items": {
                    "convergence": {"pass": True, "value": 0},
                    "sd_finite": {"pass": True, "value": 0},
                },
                "failed_items": [],
                "unknown_items": [],
                "usable": True,
            }
        ),
        encoding="utf-8",
    )
    return RunArtifact("spict01", run_dir, 0, 1.0)


def lbspr_artifact(tmp: str) -> RunArtifact:
    run_dir = Path(tmp) / "runs" / "lbspr01"
    run_dir.mkdir(parents=True, exist_ok=True)
    key = {
        "spr": [0.4372, 0.5405],
        "fm": [0.56, 0.37],
        "sl50": [49.1, 46.35],
        "sl95": [62.9, 59.79],
        "spr_smoothed": [0.44, 0.45],
        "fm_smoothed": [0.55, 0.54],
        "spr_mean": 0.48885,
        "years": [2014, 2015],
        "l_units": "mm",
        "bin_width_used": 5.0,
        "use_cpp": True,
        "n_years": 2,
        "n_bins": 26,
        "sample_size_total": 2868,
        "package_version": "0.1.6",
        "r_version": "4.6.1",
        "convergence_note": "LBSPR 不提供收敛码",
    }
    (run_dir / "key_quantities.json").write_text(json.dumps(key, ensure_ascii=False), encoding="utf-8")
    (run_dir / "diagnostics.json").write_text(
        json.dumps({"items": {"spr_finite": {"pass": True}}, "usable": True}, ensure_ascii=False),
        encoding="utf-8",
    )
    return RunArtifact("lbspr01", run_dir, 0, 1.0)


def dbsra_payload() -> dict:
    """把 dbsra 的真实证据产物（official/key_quantities.json）转成统一输出形状。

    dbsra 还没有适配器，但限制台账必须能作用于它——否则「区间是先验分位数」
    这条只活在 dbsra 的 validation.yaml 里，跟产物仍然脱钩。
    """
    raw = json.loads(
        (ROOT / "models" / "dbsra" / "validation" / "evidence" / "official" / "key_quantities.json").read_text(
            encoding="utf-8"
        )
    )

    def q(name: str, unit: str, stats: dict, description: str) -> dict:
        return {
            "name": name,
            "value": stats["median"],
            "unit": unit,
            "p025": stats["p025"],
            "p975": stats["p975"],
            "note": description,
        }

    return {
        "status": "ok",
        "model_id": "dbsra",
        "quantities": {
            "stock_status": {
                "depletion": {
                    "name": "B/B0 at refyr",
                    "value": raw["Brefyr"]["median"] / raw["K"]["median"],
                    "unit": "ratio",
                }
            },
            "reference_points": {
                "MSY": q("MSY", "biomass/time", raw["MSY"], "先验分位数"),
                "Bmsy": q("Bmsy", "biomass", raw["Bmsy"], "先验分位数"),
                "Fmsy": q("Fmsy", "1/time", raw["Fmsy"], "先验分位数"),
            },
            "management": {
                "OFL": q("OFL", "biomass", raw["OFL"], "由 Brefyr 与 Fmsy 派生"),
            },
        },
        "provenance": {
            "trace_id": "dbsra-evidence",
            "model_id": "dbsra",
            "adapter_version": "0.0.0-evidence",
            "package_version": "1.13.1",
        },
    }


# --------------------------------------------------------------------------- #
# 1. 词表封闭性
# --------------------------------------------------------------------------- #
class TestVocabulary(unittest.TestCase):
    def test_three_vocabularies_are_disjoint(self) -> None:
        field = set(FIELD_TOKENS)
        self.assertEqual(field & OUTPUT_USE_TOKENS, set())
        self.assertEqual(field & MODEL_CLAIM_TOKENS, set())
        self.assertEqual(OUTPUT_USE_TOKENS & MODEL_CLAIM_TOKENS, set())

    def test_every_declared_affect_token_is_classifiable(self) -> None:
        """四个 model.yaml 里出现过的每个 token 都必须落进三类之一。

        这条是「检查项存在 ≠ 检查有效」的直接应用：词表外 token 的后果不是报错，
        而是那条限制永远匹配不上任何产物字段，产物看起来完全正常。
        """
        seen: set[str] = set()
        for model_id in MODEL_IDS:
            doc = yaml.safe_load((ROOT / "models" / model_id / "model.yaml").read_text(encoding="utf-8"))
            for lim in doc["known_limitations"]:
                for token in lim["affects"]:
                    self.assertIn(classify_token(token), ("field", "output_use", "model_claim"))
                    seen.add(token)
        self.assertGreaterEqual(len(seen), 30, f"词表覆盖的 token 只有 {len(seen)} 个，疑似扫描不全")

    def test_unknown_token_raises_at_construction(self) -> None:
        with self.assertRaises(UnknownAffectsToken):
            LimitationLedger(
                "spict",
                [Limitation("L99", "x" * 25, ("B_Bmsy_typo",), "e")],
                INTERVAL_POLICIES["spict"],
            )

    def test_empty_limitations_is_an_error_not_an_empty_block(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "spict"
            d.mkdir()
            (d / "model.yaml").write_text(
                yaml.safe_dump({"model_id": "spict", "known_limitations": []}, allow_unicode=True),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                LimitationLedger.load("spict", models_root=tmp)

    def test_model_yaml_id_mismatch_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "spict"
            d.mkdir()
            (d / "model.yaml").write_text(
                yaml.safe_dump({"model_id": "lbspr", "known_limitations": []}, allow_unicode=True),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                LimitationLedger.load("spict", models_root=tmp)


# --------------------------------------------------------------------------- #
# 2. 指针取值语义
# --------------------------------------------------------------------------- #
class TestPointerResolution(unittest.TestCase):
    def test_missing_path_is_none(self) -> None:
        self.assertIsNone(resolve_pointer({"a": {"b": 1}}, "/a/c"))
        self.assertIsNone(resolve_pointer({"a": []}, "/a/0"))

    def test_quantity_with_null_value_is_not_populated(self) -> None:
        node = {"name": "B/Bmsy", "value": None, "unit": "ratio"}
        self.assertTrue(resolve_pointer({"q": node}, "/q") is node)
        self.assertFalse(is_populated(node), "value=None 表示缺失，不能算作「有这个数」")

    def test_note_only_placeholder_is_not_populated(self) -> None:
        self.assertFalse(is_populated({"note": "LBSPR 不估计参考点"}))
        self.assertTrue(is_populated({"note": "x", "MSY": {"value": 1}}))

    def test_zero_is_populated(self) -> None:
        self.assertTrue(is_populated({"value": 0}), "0 是有效数值，不能被当成缺失")


# --------------------------------------------------------------------------- #
# 3. 挂载行为
# --------------------------------------------------------------------------- #
class TestAttachBehaviour(unittest.TestCase):
    def test_attach_does_not_mutate_input(self) -> None:
        ledger = LimitationLedger.load("dbsra")
        payload = dbsra_payload()
        before = copy.deepcopy(payload)
        out = ledger.attach(payload)
        self.assertNotIn("limitations", payload)
        self.assertEqual(payload, before, "attach 必须返回新对象，不能就地改")
        self.assertIn("limitations", out)

    def test_run_scope_records_resolved_pointers(self) -> None:
        ledger = LimitationLedger.load("spict")
        out = ledger.attach(
            {
                "status": "ok",
                "model_id": "spict",
                "quantities": {
                    "stock_status": {
                        "B_over_Bmsy": {"name": "B/Bmsy", "value": 0.62, "unit": "ratio"},
                        "F_over_Fmsy": {"name": "F/Fmsy", "value": None, "unit": "ratio"},
                    }
                },
            }
        )
        l01 = next(x for x in out["limitations"]["run_scope"] if x["limitation_id"] == "L01")
        self.assertEqual(l01["affected_fields"], ["/quantities/stock_status/B_over_Bmsy"])
        self.assertIn("F_Fmsy", l01["unresolved_fields"], "没产出的字段必须登记，不能假装覆盖了")

    def test_hollow_run_scope_entry_is_impossible(self) -> None:
        """run_scope 里不允许出现「既没有字段也没有用途」的空条目。"""
        for model_id in ("spict", "lbspr"):
            ledger = LimitationLedger.load(model_id)
            with tempfile.TemporaryDirectory() as tmp:
                adapter = SpictAdapter(tmp) if model_id == "spict" else LbspAdapter(tmp)
                art = spict_artifact(tmp) if model_id == "spict" else lbspr_artifact(tmp)
                out = adapter.extract_results(art)
            for item in out["limitations"]["run_scope"]:
                self.assertTrue(
                    item["affected_fields"] or item["constrains_use"],
                    f"{model_id}/{item['limitation_id']} 是空条目",
                )

    def test_use_case_index_points_to_real_limitations(self) -> None:
        ledger = LimitationLedger.load("dbsra")
        out = ledger.attach(dbsra_payload())
        block = out["limitations"]
        ids = {x["limitation_id"] for x in block["run_scope"]} | {x["limitation_id"] for x in block["model_scope"]}
        for token, owners in block["use_case_index"].items():
            self.assertIn(classify_token(token), ("output_use", "model_claim"))
            for oid in owners:
                self.assertIn(oid, ids, f"use_case_index[{token}] 指向了不存在的 {oid}")

    def test_every_limitation_lands_somewhere(self) -> None:
        """没有任何一条限制可以「消失」：要么 run_scope，要么 model_scope。"""
        for model_id, payload in (
            ("spict", None), ("lbspr", None), ("dbsra", dbsra_payload()),
        ):
            ledger = LimitationLedger.load(model_id)
            if payload is None:
                with tempfile.TemporaryDirectory() as tmp:
                    adapter = SpictAdapter(tmp) if model_id == "spict" else LbspAdapter(tmp)
                    art = spict_artifact(tmp) if model_id == "spict" else lbspr_artifact(tmp)
                    out = adapter.extract_results(art)
            else:
                out = ledger.attach(payload)
            block = out["limitations"]
            placed = {x["limitation_id"] for x in block["run_scope"]} | {
                x["limitation_id"] for x in block["model_scope"]
            }
            self.assertEqual(placed, {lim.limitation_id for lim in ledger.limitations})

    def test_dbsra_is_prior_quantile_not_confidence(self) -> None:
        out = LimitationLedger.load("dbsra").attach(dbsra_payload())
        pol = out["limitations"]["interval_semantics"]
        self.assertEqual(pol["semantics"], "prior_quantile")
        self.assertFalse(pol["calibrated"], "没有似然就没有覆盖率，calibrated 必须为 false")
        self.assertTrue(any("置信" in s for s in out["limitations"]["must_not_say"]))

    def test_dbsra_prior_decides_limitation_points_at_ofl(self) -> None:
        """「结论由先验决定」必须挂在 OFL 这个数上。

        接台账前，dbsra 的五条限制一条都没指向具体数字——它们全落在「用途」层，
        于是最该被看到的那条（OFL 中位数随先验 42.3→99.5）藏在一句与数字无关的说明里。
        """
        out = LimitationLedger.load("dbsra").attach(dbsra_payload())
        l01 = next(x for x in out["limitations"]["run_scope"] if x["limitation_id"] == "L01")
        self.assertEqual(l01["affected_fields"], ["/quantities/management/OFL"])
        self.assertIn("management_advice", l01["constrains_use"])


# --------------------------------------------------------------------------- #
# 4. 措辞守卫——必须能被证伪
# --------------------------------------------------------------------------- #
class TestWordingGuard(unittest.TestCase):
    def test_guard_fires_on_overclaiming_payload(self) -> None:
        ledger = LimitationLedger.load("spict")
        bad = {
            "status": "ok",
            "model_id": "spict",
            "quantities": {
                "stock_status": {
                    "B_over_Bmsy": {
                        "name": "B/Bmsy",
                        "value": 0.62,
                        "unit": "ratio",
                        "note": "95% 置信区间为 0.41-0.83",
                    }
                }
            },
            "provenance": {"trace_id": "x", "model_id": "spict", "adapter_version": "0.1.0"},
        }
        with self.assertRaises(OutputContractError) as ctx:
            ledger.attach(bad)
        self.assertEqual(ctx.exception.code, "E_CONTRACT")
        hits = ctx.exception.detail["violations"]
        self.assertTrue(hits)
        self.assertEqual(hits[0]["path"], "/quantities/stock_status/B_over_Bmsy/note")

    def test_negated_mention_is_allowed(self) -> None:
        """说明「这不是置信区间」是必须允许的，否则守卫会打自己的说明文字。"""
        ledger = LimitationLedger.load("spict")
        out = ledger.attach(
            {
                "status": "ok",
                "model_id": "spict",
                "quantities": {"note": "该区间不是置信区间，覆盖率实测不足"},
                "provenance": {"trace_id": "x", "model_id": "spict", "adapter_version": "0.1.0"},
            }
        )
        self.assertIn("limitations", out)

    def test_guard_is_not_vacuous_per_model(self) -> None:
        """每个模型的 must_not_say 都非空，且确实能被触发。"""
        for model_id in MODEL_IDS:
            ledger = LimitationLedger.load(model_id)
            self.assertTrue(ledger.policy.forbidden, f"{model_id} 没有声明任何禁止措辞")
            probe = ledger.policy.forbidden[0]
            with self.assertRaises(OutputContractError, msg=f"{model_id} 的守卫对 {probe!r} 不生效"):
                ledger.attach(
                    {
                        "status": "ok",
                        "model_id": model_id,
                        "quantities": {"note": f"结果用 {probe} 表述"},
                        "provenance": {"trace_id": "x", "model_id": model_id, "adapter_version": "0.1.0"},
                    }
                )

    def test_limitations_block_itself_is_not_scanned(self) -> None:
        """再次 attach 时，上一轮的 limitations（里面必然含“置信”）不得触发违规。"""
        ledger = LimitationLedger.load("dbsra")
        once = ledger.attach(dbsra_payload())
        twice = ledger.attach(once)
        self.assertEqual(once["limitations"]["run_scope"], twice["limitations"]["run_scope"])

    def test_adapter_path_blocks_overclaiming_warning(self) -> None:
        """台账必须真的挂在适配器上，而不只是能单独调用。

        用 R 端 warning 当入口：那段文字会被原样带进 ``r_warnings``，
        如果适配器没走向台账，越界措辞就会直接出现在产物里。
        """
        with tempfile.TemporaryDirectory() as tmp:
            art = spict_artifact(tmp)
            key_file = art.path("key_quantities.json")
            key = json.loads(key_file.read_text(encoding="utf-8"))
            key["warnings"] = ["B/Bmsy 的 95% 置信区间为 0.41-0.83"]
            key_file.write_text(json.dumps(key), encoding="utf-8")

            with self.assertRaises(OutputContractError) as ctx:
                SpictAdapter(tmp).extract_results(art)
            self.assertEqual(ctx.exception.code, "E_CONTRACT")
            hits = ctx.exception.detail["violations"]
            self.assertTrue(any(h["path"] == "/r_warnings/0" for h in hits), hits)


# --------------------------------------------------------------------------- #
# 5. 与已有产物/schema 的一致性
# --------------------------------------------------------------------------- #
class TestContractWithRealOutputs(unittest.TestCase):
    def test_spict_output_matches_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = SpictAdapter(tmp).extract_results(spict_artifact(tmp))
        self.assertEqual(validate_output(out), [])
        self.assertEqual(out["limitations"]["interval_semantics"]["semantics"], "confidence")
        self.assertFalse(out["limitations"]["interval_semantics"]["calibrated"])

    def test_lbspr_output_matches_schema(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = LbspAdapter(tmp).extract_results(lbspr_artifact(tmp))
        self.assertEqual(validate_output(out), [])
        self.assertEqual(out["limitations"]["interval_semantics"]["semantics"], "none")
        block = out["limitations"]
        # LBSPR 的限制几乎全是「平衡假定/无收敛诊断」这类跟字段无关的边界
        self.assertTrue(block["run_scope"] or block["model_scope"])

    def test_dbsra_payload_matches_schema_after_attach(self) -> None:
        out = LimitationLedger.load("dbsra").attach(dbsra_payload())
        self.assertEqual(validate_output(out), [])

    def test_schema_rejects_missing_limitations(self) -> None:
        payload = {"status": "ok", "model_id": "spict", "quantities": {"x": 1},
                   "provenance": {"trace_id": "t", "model_id": "spict", "adapter_version": "0.1.0"}}
        self.assertTrue(validate_output(payload), "缺 limitations 必须被 schema 拒绝")

    def test_calibrated_requires_l2_in_registry(self) -> None:
        """calibrated=true 是「覆盖率实测达标」的声明，必须与 validation_status 自洽。"""
        for model_id, policy in INTERVAL_POLICIES.items():
            doc = yaml.safe_load((ROOT / "models" / model_id / "model.yaml").read_text(encoding="utf-8"))
            if policy.calibrated:
                self.assertEqual(
                    doc["validation_status"],
                    "l2_statistical_validated",
                    f"{model_id} 声称区间已校准，但 validation_status={doc['validation_status']}",
                )

    def test_confidence_semantics_requires_forbidden_list(self) -> None:
        for model_id, policy in INTERVAL_POLICIES.items():
            if policy.semantics == "confidence" and not policy.calibrated:
                self.assertTrue(policy.forbidden, f"{model_id} 声明置信区间但未校准，却没列禁止措辞")
                self.assertTrue(any("95" in f or "置信" in f for f in policy.forbidden))

    def test_real_evidence_outputs_satisfy_contract(self) -> None:
        """用仓库里已归档的**真实**运行产物（不是夹具）过一遍契约。

        夹具能证明代码路径通，证明不了「真实产物里的措辞也合规」——
        后者才是守卫的意义所在。
        """
        cases = [
            ("spict", SpictAdapter, ROOT / "models" / "spict" / "validation" / "evidence"),
            ("lbspr", LbspAdapter, ROOT / "models" / "lbspr" / "validation" / "evidence" / "official"),
        ]
        checked = 0
        for model_id, cls, evidence_dir in cases:
            if not (evidence_dir / "key_quantities.json").exists():
                continue
            with tempfile.TemporaryDirectory() as tmp:
                res = cls(tmp).extract_results(RunArtifact("real-evidence", evidence_dir, 0, 0.0))
            self.assertEqual(validate_output(res), [], f"{model_id} 的真实产物不符契约")
            self.assertTrue(res["limitations"]["run_scope"], f"{model_id} 的真实产物没有任何 run_scope 限制")
            checked += 1
        self.assertGreaterEqual(checked, 1, "一个真实证据目录都没找到，这条测试等于没跑")


if __name__ == "__main__":
    unittest.main(verbosity=2)
