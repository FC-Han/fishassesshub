"""脚本报告里的数字，必须取自**估计结果**与**实际传进去的设置**，不是起点、也不是字面量。

这一类错已经犯过三次，三次都不报错、只是数字不对：

1. `rceattle` 用 `tail(ssb, 1)` 取「末期」——而那条序列覆盖到 endyr+10 的
   投影年，拿到的是「不捕鱼」的第十年：F=0、耗竭率从 0.383 变成 0.904。
2. `sporc` 用 `r$fn(r$par)` 当 nll——`r$par` 是 AD 对象的**起始参数**，
   RTMB 优化时不会回写它。于是报告写着「nll 4.16e5」，而最优点是 3500.7，
   差两个数量级。读的人会以为「模型根本没拟合上」，其实它拟合得极好。
3. `sporc` 的假设表里，「补充量-亲体关系」写死成字面量 `"mean_rec（均值补充）"`，
   而 `--sr-model bh_rec` 跑的是 Beverton-Holt。报告说的和模型做的不是一回事。

三次的共同点：报告取了一个**语法上通得过、语义上不是它**的对象。
静态检查抓不住全部，但抓得住这几种写法。测试失败时不要改测试。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = sorted(ROOT.glob("models/*/reference/*.R"))

# `\bnll\b` 不匹配 `nll_start`——后者是「起点处的 nll」，单独存一份是对的，
# 它的存在本身就是这次修正的产物（用来算目标函数降了多少）。
_START_PAR_AS_NLL = re.compile(r"\bnll\s*(?:<-|=)[^\n]*r\$fn\(\s*r\$par\s*\)")
# 优化器自己的目标值。允许写成 r$optim$objective 或 optim$objective。
_OPT_OBJ = re.compile(r"\boptim\$objective\b")


def _code_lines(text: str) -> list[tuple[int, str]]:
    """去掉注释行。注释里写「以前错误地用 r$fn(r$par)」不算违规。"""
    out = []
    for i, line in enumerate(text.splitlines(), 1):
        stripped = line.lstrip()
        if stripped.startswith("#"):
            continue
        out.append((i, line))
    return out


class NllSourceTest(unittest.TestCase):
    def test_nll_is_not_taken_from_the_starting_parameters(self):
        bad: list[str] = []
        for path in SCRIPTS:
            text = path.read_text(encoding="utf-8", errors="ignore")
            for lineno, line in _code_lines(text):
                if _START_PAR_AS_NLL.search(line):
                    bad.append(f"{path.relative_to(ROOT).as_posix()}:{lineno} {line.strip()[:70]}")
        self.assertEqual(
            bad, [],
            "这些地方把「起点处的 nll」当成了「最优点处的 nll」：\n  "
            + "\n  ".join(bad)
            + "\n应改用 r$optim$objective（或 optim$objective）。"
              "差两个数量级时，报告会让人以为模型没拟合上。")

    def test_scripts_that_report_nll_use_the_optimizer_value(self):
        """把 nll 算出来往外写的脚本，必须同时有 optim$objective 这条路。

        只看「真的用 `$fn(` 算 nll」的脚本——单纯出现 "nll" 字样的（比如
        示例脚本里的注释）不算。这条守的是「修了一半」：删掉 `r$fn(r$par)`
        却没接上 optim$objective，报告里就变成空的 nll，比写错更难发现。
        """
        users = []
        for path in SCRIPTS:
            text = path.read_text(encoding="utf-8", errors="ignore")
            if "nll" in text and re.search(r"\$fn\(", text):
                users.append(path)
        self.assertTrue(users, "一个算 nll 的脚本都没有？多半是 glob 坏了")
        missing = [p.relative_to(ROOT).as_posix() for p in users
                   if not _OPT_OBJ.search(p.read_text(encoding="utf-8", errors="ignore"))]
        self.assertEqual(missing, [],
                         "这些脚本算 nll 却没读 optim$objective：" + "、".join(missing))


class AssumptionMirrorTest(unittest.TestCase):
    """假设表里的值，必须跟着**实际传进模型的参数**走，不能写死字面量。

    起因：`--sr-model bh_rec` 跑的是 BH，假设表却报「mean_rec（均值补充）」。
    用户看的是假设表，读到的是一件没发生过的事。
    """

    # 开关名 → 它在假设表里必须被引用的变量
    SWITCHED = {
        "SPORC_SR_MODEL": "P$sr_model",
    }

    def test_sr_model_assumption_is_wired_to_the_switch(self):
        path = ROOT / "models/sporc/reference/run_sporc_from_csv.R"
        text = path.read_text(encoding="utf-8", errors="ignore")
        for switch, var in self.SWITCHED.items():
            self.assertIn(switch, text, f"{switch} 在脚本里没被读过？")
            # 找到 assumptions 列表里那一行的 value = ... 表达式
            m = re.search(r'key = "rec".*?source =', text, re.S)
            self.assertIsNotNone(m, '假设表里找不到 key = "rec" 这一行')
            block = m.group(0)
            self.assertIn(var, block,
                          f'假设表里「补充量-亲体关系」没有引用 {var}：'
                          f"跑 {switch} 时报告会继续说另一件事")


if __name__ == "__main__":
    unittest.main()
