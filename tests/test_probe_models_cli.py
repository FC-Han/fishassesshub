"""`tools/probe_models.py` 的命令行契约。

这个工具是回答「这台机器现在还能不能跑」的唯一手段，所以它自己的命令行
必须不能骗人。原先有一个很实际的问题：

    groups = [g for g in argv if g in CASES] or list(CASES)

`--help` 不是组名 → 被过滤掉 → 剩下为空 → 跑全部。于是「我想看看怎么用」
这个动作，会静默启动一次约 20 分钟的全量探测。实测就是这么被挂住的
（`timeout 120 ... --help` 到点被 SIGTERM，一个字都没输出）。

这个文件守三条：

1. `--help` 只打印用法就返回，不跑任何模型；
2. `--list` 只列用例，不跑；
3. 组名写错必须报错（退出码 2），不能退回「跑全部」。

第 3 条是重点。静默改变行为比报错难查得多：用户以为自己只是问了一句，
实际在等一个二十分钟的任务。

运行：python -m unittest tests.test_probe_models_cli -v
"""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tools.probe_models as probe  # noqa: E402


class ProbeCliTest(unittest.TestCase):
    def run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = probe.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_help_prints_usage_and_runs_nothing(self) -> None:
        """`--help` 不许跑模型。用「有没有出现 ==== 分组头」判断，不靠计时。"""
        for flag in ("--help", "-h"):
            with self.subTest(flag=flag):
                code, out, _ = self.run_main([flag])
                self.assertEqual(code, 0)
                self.assertIn("用法", out)
                self.assertIn("--fast", out)
                self.assertNotIn("=====", out, "--help 不该进入跑模型的循环")
                self.assertNotIn("本次汇总", out)

    def test_list_only_lists(self) -> None:
        code, out, _ = self.run_main(["--list"])
        self.assertEqual(code, 0)
        for group in probe.CASES:
            self.assertIn(group, out)
        self.assertNotIn("=====", out)

    def test_typo_in_group_name_fails_loudly(self) -> None:
        """写错组名必须退出码 2 并列出可选项，不能静默跑全部。"""
        for bad in ("serie", "--hlep", "sereis"):
            with self.subTest(arg=bad):
                code, out, err = self.run_main([bad])
                self.assertEqual(code, 2, f"{bad} 应该报错而不是跑全部")
                self.assertIn("不认识", err)
                self.assertIn("series", err, "报错时要把可选的组名给出来")
                self.assertNotIn("=====", out)

    def test_fast_covers_every_data_family(self) -> None:
        """`--fast` 要覆盖四个「用户数据」族，且**只**排除 geo（有理由）。

        只断言「这些 mid 都在 CASES 里」——不跑模型，跑起来是集成测试的事。

        为什么允许漏 geo：那一族是 `sdmtmb`（实测 87 秒）与 `vast`（276 秒）。
        把它们塞进来，`--fast` 就变成 6 分钟，没人会在改完代码后跑一遍，
        这个开关就失去意义了。所以是**刻意排除**，并且要排除得只剩它一个——
        以后新增数据族时，这个断言会红，逼着人决定「新的这族算不算快速检查」。
        """
        by_mid = {c["mid"]: group for group, cases in probe.CASES.items() for c in cases}
        missing = [m for m in probe.FAST_MIDS if m not in by_mid]
        self.assertEqual(missing, [], f"--fast 里有点不存在的模型：{missing}")
        families = {by_mid[m] for m in probe.FAST_MIDS}
        self.assertEqual(set(probe.CASES) - families, {"geo"},
                         f"--fast 的排除面变了，实际覆盖：{sorted(families)}")


if __name__ == "__main__":
    unittest.main()
