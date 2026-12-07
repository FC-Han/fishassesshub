#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""脚手架必须把 docs_read 落进生成的台账，而不是留给人补。

背景：`sources.docs` 曾经一个字段扛两件事——文档在哪 + 读没读过。拆开之后
（`docs` 只放定位，`docs_read: false` 表示入口找到但正文没读）出现一个空洞：
新建模型时脚手架只写 `docs: null`，于是「未读」这个状态永远没人填，
新条目和「读过了」看起来一模一样。

写这一格的时候撞上了既有纪律一：**source_status=unverified 的条目不许带任何
URL**（防下游照着猜的地址 clone）。所以「写个网址」和「实测过这个网址」不能
分成两步——脚手架要么不写 docs，要么同时把 source_status 记成 verified 并留下
accessed_on（纪律二、三）。`--docs` 必须配 `--docs-verified` 才被接受。

取向仍是「默认没读」：给 source_status 默认 unverified、license 默认 unknown，
文档同理。给个网址就说读过，和凭印象填 source_status 是同一个毛病。
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jsonschema  # noqa: E402
import yaml  # noqa: E402

import tools.new_model as nm  # noqa: E402

MODEL_SCHEMA = json.loads((ROOT / "schemas" / "model.schema.json").read_text(encoding="utf-8"))
# 与真闸门同一套：Draft 2020-12 + FormatChecker。不带格式校验的校验器会把
# `format: uri-reference` 当注释，测出来的东西和实际拦的东西不是一回事。
GATE = jsonschema.Draft202012Validator(MODEL_SCHEMA, format_checker=jsonschema.FormatChecker())


def ns(**kw) -> argparse.Namespace:
    base = dict(id="demo", name="Demo", name_zh=None, role="assessment_model",
                family="surplus_production", engine="R", batch=1,
                needs="catch_series", today="2026-12-07",
                now="2026-12-07T10:30:00+08:00",
                docs=None, docs_verified=False, docs_read=False,
                kind="repro", profile_file=None)
    base.update(kw)
    return argparse.Namespace(**base)


class DocsReadLineTest(unittest.TestCase):
    def test_docs_given_is_written_unread_by_default(self) -> None:
        doc = yaml.safe_load(nm.model_yaml(
            ns(docs="https://example.invalid/manual", docs_verified=True)))
        self.assertEqual(doc["sources"]["docs"], "https://example.invalid/manual")
        self.assertIs(doc["sources"].get("docs_read"), False,
                      "只给了入口就该按「没读」落笔")

    def test_declaring_read_omits_the_flag(self) -> None:
        doc = yaml.safe_load(nm.model_yaml(
            ns(docs="https://example.invalid/manual", docs_verified=True, docs_read=True)))
        self.assertNotIn("docs_read", doc["sources"], "声明读过就不写这一行")

    def test_no_docs_means_no_flag(self) -> None:
        doc = yaml.safe_load(nm.model_yaml(ns()))
        self.assertIsNone(doc["sources"]["docs"])
        self.assertNotIn("docs_read", doc["sources"], "没有入口不许留 docs_read")

    def test_bundled_pdf_path_survives_as_written(self) -> None:
        """相对路径不许被引号/转义弄坏——它是 uri-reference，不是自由文本。"""
        path = "models/demo/reference/guide.pdf"
        doc = yaml.safe_load(nm.model_yaml(ns(docs=path, docs_verified=True)))
        self.assertEqual(doc["sources"]["docs"], path)

    # ---- 生成的整份文档必须过得了真闸门 ----
    def test_generated_entry_passes_the_gate(self) -> None:
        for kw in ({}, {"docs": "https://example.invalid/x", "docs_verified": True}):
            with self.subTest(**kw):
                doc = yaml.safe_load(nm.model_yaml(ns(**kw)))
                errs = [f"{list(e.path)}: {e.message}" for e in GATE.iter_errors(doc)]
                self.assertEqual(errs, [], f"脚手架生成的 model.yaml 过不了 schema: {errs}")

    def test_registry_block_indents_and_parses(self) -> None:
        """台账块缩进是 6 空格，插进去之后必须仍是一段合法 YAML。"""
        block = nm.registry_block(ns(docs="https://example.invalid/x", docs_verified=True))
        reg = yaml.safe_load("models:" + block)
        entry = reg["models"][0]
        self.assertEqual(entry["model_id"], "demo")
        self.assertIs(entry["sources"]["docs_read"], False)
        self.assertIsNone(entry["sources"]["website"])
        # 纪律二/三：verified 必须同时有入口和 accessed_on，缺一样就红。
        self.assertEqual(entry["source_status"], "verified")
        self.assertEqual(entry["version_pin"]["accessed_on"], "2026-12-07")

    def test_registry_block_without_docs_stays_unverified(self) -> None:
        reg = yaml.safe_load("models:" + nm.registry_block(ns()))
        entry = reg["models"][0]
        self.assertNotIn("docs_read", entry["sources"])
        self.assertEqual(entry["source_status"], "unverified", "没核过的不许写成 verified")
        self.assertIsNone(entry["version_pin"]["accessed_on"])

    def test_locked_at_is_a_real_timestamp(self) -> None:
        """脚手架曾经写 `{today}T00:00:00`——没有时区，format: date-time 直接拒，
        于是新生成的模型第一步自检就红。这不是「严格」，是格式写错了。
        """
        doc = yaml.safe_load(nm.validation_yaml(ns()))
        stamp = doc["environment"]["locked_at"]
        self.assertEqual(stamp, "2026-12-07T10:30:00+08:00")
        jsonschema.FormatChecker().check(stamp, "date-time")  # 不抛异常即合法


class CliContractTest(unittest.TestCase):
    """命令行这一层的三条规则，都对应 schema 里的一条纪律。"""

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "tools/new_model.py", *args],
                              cwd=str(ROOT), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)

    def test_docs_with_verification_is_accepted(self) -> None:
        out = self._run("demo_zz", "--docs", "https://example.invalid/x",
                        "--docs-verified", "--dry-run")
        self.assertEqual(out.returncode, 0, out.stderr or out.stdout)
        self.assertIn("demo_zz", out.stdout)

    def test_docs_without_verification_is_rejected(self) -> None:
        """纪律一：没核实来源的条目不许带 URL。光给网址不够，得声明核过。"""
        out = self._run("demo_zz", "--docs", "https://example.invalid/x", "--dry-run")
        self.assertEqual(out.returncode, 2)
        self.assertIn("--docs-verified", out.stderr)
        self.assertIn("纪律一", out.stderr, "报错要能对上 schema 里那条规则的名字")
        self.assertNotIn("将生成", out.stdout, "被拒时不许先打印计划再报错")

    def test_read_without_docs_is_rejected(self) -> None:
        out = self._run("demo_zz", "--docs-read", "--dry-run")
        self.assertEqual(out.returncode, 2, "没有入口却声明读过，必须在命令行就被拒")
        self.assertIn("--docs", out.stderr, "报错得指出缺哪个参数")
        self.assertNotIn("将生成", out.stdout, "被拒时不许先打印计划再报错")

    def test_verified_without_docs_is_rejected(self) -> None:
        out = self._run("demo_zz", "--docs-verified", "--dry-run")
        self.assertEqual(out.returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
