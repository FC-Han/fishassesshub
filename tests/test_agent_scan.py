# -*- coding: utf-8 -*-
"""数据侦察、参数收口、留痕的测试。

守四条不变式（每一条都对应一次实际踩过的坑）：
  1. **侦察只读**——扫完文件字节与 mtime 都不变。用户交出文件夹不是交出修改权。
  2. **拿不准就不猜**——多个同样像渔获的文件不会被自动挑一个。
     挑错会产出一份「看着合理但用错数据」的报告，比停下来问一句糟得多。
  3. **参数不串味**——给侦察角色用的 `data_dir` 不能透传给 assess.py。
     实测踩过：argparse 不认识它，退出码 2、stdout 为空，上层只看到「退出码 2:」，
     误以为是模型跑失败。
  4. **留痕不含凭据**——trace 里不能出现 key 的任何片段。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import scout, tools, trace  # noqa: E402


class TestScout(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="scout_test_"))

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write(self, name: str, text: str) -> Path:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def test_chinese_header_and_unit(self):
        """「年份 / 产量（吨）」必须认成渔获：括号里的单位不该影响列名匹配。"""
        self._write("渔获.csv",
                    "年份,产量（吨）\n" + "\n".join(f"{y},{1000 + y}" for y in range(2010, 2020)))
        res = scout.scan(self.dir)
        catch = res.best_catch
        self.assertIsNotNone(catch)
        self.assertEqual(catch.role, "catch")
        self.assertEqual((catch.year_min, catch.year_max), (2010, 2019))
        self.assertEqual(catch.n_rows, 10)

    def test_comment_lines_before_header(self):
        """表头前有 # 注释时，不能把注释当表头。"""
        self._write("old.csv",
                    "# 由某单位提供，单位吨\n# 2019 年口径变化\n"
                    "year,catch\n" + "\n".join(f"{y},{900 + y}" for y in range(2005, 2015)))
        res = scout.scan(self.dir)
        catch = res.best_catch
        self.assertIsNotNone(catch)
        self.assertEqual(catch.year_min, 2005)
        self.assertIn("year", [c.lower() for c in catch.columns])

    def test_unknown_column_is_low_confidence_not_guessed(self):
        """列名看不出是什么时报 timeseries + 低分，不能拍板当渔获。"""
        self._write("cpue.csv",
                    "year,value\n" + "\n".join(f"{y},{1.0 + y % 3 * 0.1:.2f}" for y in range(2000, 2015)))
        res = scout.scan(self.dir)
        self.assertEqual(len(res.candidates), 1)
        c = res.candidates[0]
        self.assertEqual(c.role, "timeseries")
        self.assertLess(c.score, 0.7)
        self.assertTrue(c.issues, "低置信候选必须带 issue 说明为什么不确定")

    def test_excel_is_skipped_not_crashed(self):
        (self.dir / "工作簿.xlsx").write_bytes(b"PK\x03\x04" + b"\x00" * 100)
        res = scout.scan(self.dir)
        self.assertTrue(any("Excel" in s["why"] for s in res.skipped))

    def test_multiple_catches_are_not_auto_picked(self):
        """两个同分渔获 → 不给唯一建议，并在 notes 里说明需要确认。"""
        body = "\n".join(f"{y},{1000 + y}" for y in range(2000, 2015))
        self._write("a/catch.csv", "year,catch\n" + body)
        self._write("b/catch.csv", "year,catch\n" + body)
        res = scout.scan(self.dir)
        self.assertEqual(len([c for c in res.candidates if c.role == "catch"]), 2)
        self.assertTrue(any("多个" in n for n in res.notes))

    def test_relative_paths_distinguish_same_filename(self):
        """同名文件必须能用相对路径区分，否则「用哪个」这句话没法说。"""
        body = "\n".join(f"{y},{1000 + y}" for y in range(2000, 2010))
        self._write("catch.csv", "year,catch\n" + body)
        self._write("sub/catch.csv", "year,catch\n" + body)
        res = scout.scan(self.dir)
        rels = {c.rel.replace("\\", "/") for c in res.candidates}
        self.assertEqual(rels, {"catch.csv", "sub/catch.csv"})

    def test_scan_is_read_only(self):
        """扫完文件内容与 mtime 都不变。"""
        p = self._write("catch.csv",
                        "year,catch\n" + "\n".join(f"{y},{1000 + y}" for y in range(2000, 2010)))
        before = (p.read_bytes(), p.stat().st_mtime_ns)
        time.sleep(0.01)
        scout.scan(self.dir)
        after = (p.read_bytes(), p.stat().st_mtime_ns)
        self.assertEqual(before, after)

    def test_missing_path_reports_not_exists(self):
        res = scout.scan(self.dir / "不存在的目录")
        self.assertFalse(res.exists)
        self.assertTrue(res.notes)

    def test_single_file_input(self):
        p = self._write("one.csv",
                        "year,catch\n" + "\n".join(f"{y},{500 + y}" for y in range(2000, 2010)))
        res = scout.scan(p)
        self.assertEqual(len(res.candidates), 1)
        self.assertEqual(res.candidates[0].rel, "one.csv")


class TestParamWhitelist(unittest.TestCase):
    def test_data_dir_not_forwarded_to_assess(self):
        """data_dir 是给侦察角色的，必须在白名单之外。"""
        self.assertNotIn("data_dir", tools.ASSESS_FLAGS)

    def test_whitelist_matches_assess_arguments(self):
        """白名单里的每一项都得是 assess.py 真认识的参数。

        反过来不检查：assess.py 有些参数（catch/index/out/model…）由
        tools 显式拼，不经过 params。
        """
        src = (ROOT / "assess.py").read_text(encoding="utf-8")
        for key in tools.ASSESS_FLAGS:
            flag = "--" + key.replace("_", "-")
            self.assertIn(flag, src, f"{key} 在白名单里，但 assess.py 没有 {flag}")


class TestTrace(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="trace_test_"))
        sys.path.insert(0, str(ROOT))
        from agent.orchestrator import Orchestrator
        self.turn = Orchestrator().handle("支持哪些模型", write_report=False)

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_write_and_load(self):
        path = trace.write(self.turn, self.dir)
        self.assertTrue(path and Path(path).exists())
        data = trace.load(path)
        self.assertIsNotNone(data)
        for key in ("schema", "ts", "user_text", "ask", "steps", "reply"):
            self.assertIn(key, data)

    def test_no_credential_in_trace(self):
        """留痕文件里不能出现任何 key 形态的串。"""
        path = trace.write(self.turn, self.dir)
        blob = Path(path).read_text(encoding="utf-8")
        self.assertNotIn("sk-", blob)
        # key_source 只记「从哪来」，不记值
        self.assertNotIn("@", blob)

    def test_turn_carries_trace_path(self):
        """正常一轮对话后，Turn 上应带 trace 路径。"""
        self.assertTrue(getattr(self.turn, "trace_path", None))


if __name__ == "__main__":
    unittest.main()
