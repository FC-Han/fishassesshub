"""`--list` 是纯词表查询，不该逼人先编一个 `--catch`。

实测：README 与推文都写 `python assess.py --list questions`，照着敲会得到

    assess.py: error: the following arguments are required: --catch

原因是 `--catch` 被写成了 argparse 的 `required=True`，而词表分支在 `parse_args`
之后才走——参数校验先于分支。读者看到的是「命令不存在」，实际是参数约束放错了位置。

这个文件守两件事：
1. `--list` 不带 `--catch` 能跑，且真的列出了词表；
2. 真要评估时不给 `--catch` 仍然退 2——放宽约束不能把「必须给数据」这条一起放宽。
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "assess.py"), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


class ListNeedsNoCatchTest(unittest.TestCase):
    def test_list_questions_without_catch(self) -> None:
        out = run("--list", "questions")
        self.assertEqual(out.returncode, 0, out.stderr[-800:])
        self.assertIn("status_vs_reference", out.stdout)
        self.assertIn("method_selection", out.stdout)

    def test_list_data_without_catch(self) -> None:
        out = run("--list", "data")
        self.assertEqual(out.returncode, 0, out.stderr[-800:])
        self.assertIn("catch_series", out.stdout)
        self.assertIn("age_composition", out.stdout)

    def test_assess_without_catch_still_exits_2(self) -> None:
        """放宽 `--list` 不能顺手放宽「评估必须给数据」。"""
        out = run("--out", "out/_never")
        self.assertEqual(out.returncode, 2)
        self.assertIn("--catch", out.stderr)
        self.assertFalse((ROOT / "out" / "_never").exists(), "参数不合格时不该建输出目录")


if __name__ == "__main__":
    unittest.main()
