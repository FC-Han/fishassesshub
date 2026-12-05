# -*- coding: utf-8 -*-
"""单位声明的一致性审计：不让「报告标的单位和实际不符」再靠人肉发现。

为什么要有这个文件：这一层连续被抓出三个同类的错，形态完全一样——
**数值算对了，标签写错了**。
  · 2026-12-04：rceattle 把渔获按 kg 传（内部是吨）→ F 顶到 22030；
  · 2026-12-05：rceattle 报告把 SSB 标成 kt（实际是吨）→ 243200「kt」= 2.4 亿吨；
  · 2026-12-05：dbsra 在 _meta 里写死 unit_catch="MT"，用户按千吨给也照样标 MT。

前两个是人在看数字时觉得「量级不对」才挖出来的，第三个是 grep 才发现的。
三个都不该靠这两种方式。所以这里把它变成自动检查：

  1. 每个模型必须声明 unit.mode（convert / asis / from_file）与 unit.output。
     「用户单位」这种自由文本没法被任何代码使用，等于没声明。
  2. mode=convert 的模型，脚本里出现的**质量单位字面量**必须落在它自己声明的
     canonical ∪ sibling 里。标错一个就失败——这是那两个 kt 事故的判据。
  3. mode≠convert 的模型不做换算，脚本里若仍写死质量单位，必须登记在下面的
     _REVIEWED 里并写出理由。新写死一个没有登记的，测试失败。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from agent import input_contract as ic

ROOT = Path(__file__).resolve().parents[1]

# 质量单位字面量。写死它们等于对用户宣称「这个数是吨/千吨」，而这层可能并不知道。
MASS_UNITS = {"t", "MT", "kt", "kg", "g", "吨", "千吨", "万吨", "mt"}

# `unit = "t"` / `"unit": "t"` 两种写法都算。括号里的长度限制是为了别把
# 一整句说明误当成单位（例如「同渔获重量单位」这种描述会被单独放过）。
LITERAL = re.compile(r"""unit\s*[=:]\s*["']([^"']{1,12})["']""")

# mode≠convert 的模型允许写死的质量单位：{模型: {单位: 理由}}
# 加一条就必须写清「凭什么敢替用户断言单位」。
_REVIEWED = {
    "sam": {"t": "ICES .dat 里 SSB 与渔获同单位，官方示例就是吨；读取时不换算"},
    "wham": {"t": "ASAP3 .dat 的渔获按吨装，官方示例 1979 年 pollock = 935714 t"},
}


def _scripts_of(mid: str) -> list[Path]:
    """一个模型所有会产出报告的脚本（示例脚本也算——它也写 unit 字段）。"""
    out = list((ROOT / "models" / mid / "reference").glob("*"))
    out += list((ROOT / "adapters").glob(f"{mid}*_adapter.py"))
    return [p for p in out if p.suffix.lower() in (".r", ".py")]


def _literals(mid: str) -> dict[str, list[str]]:
    """{单位字面量: [出现在哪个文件]}，只收质量单位。"""
    found: dict[str, list[str]] = {}
    for p in _scripts_of(mid):
        text = p.read_text(encoding="utf-8", errors="ignore")
        for lit in LITERAL.findall(text):
            if lit in MASS_UNITS:
                found.setdefault(lit, []).append(p.name)
    return found


class DeclarationShapeTest(unittest.TestCase):
    """先保证「声明是结构化的」——自由文本再准确也无法被代码约束。"""

    def test_every_model_declares_mode_and_output(self):
        models = ic.load().get("models") or {}
        bad = []
        for mid, spec in models.items():
            unit = (spec or {}).get("unit") or {}
            if unit.get("mode") not in ("convert", "asis", "from_file"):
                bad.append((mid, "mode", unit.get("mode")))
            if not str(unit.get("output") or "").strip():
                bad.append((mid, "output", None))
        self.assertEqual(bad, [], f"这些模型的单位声明不完整：{bad}")

    def test_convert_models_have_a_real_internal_unit(self):
        """说「本层会换算」就必须说清换算到哪个单位，且该单位在可接受集里。

        否则脚本按 t 算、契约写着「用户单位」，两边都不认为自己错。
        """
        models = ic.load().get("models") or {}
        for mid, spec in models.items():
            unit = (spec or {}).get("unit") or {}
            if unit.get("mode") != "convert":
                continue
            with self.subTest(model=mid):
                self.assertIn(unit.get("canonical"), MASS_UNITS)
                accepted = [str(a) for a in (unit.get("accepted") or [])]
                self.assertTrue(accepted, "convert 模型必须声明接受哪些单位")
                self.assertIn(unit.get("canonical"), accepted,
                              "内部单位必须也是接受输入的一种，否则换算目标不在集合里")

    def test_from_file_models_do_not_claim_validation(self):
        """原生格式的单位由文件自己带，本层没有 accepted 就没有校验动作。

        留一个 accepted 在这里，会让 C09 在「用户根本没声明单位」时也去拦，
        而这条通道上那个值是无意义的。
        """
        models = ic.load().get("models") or {}
        for mid, spec in models.items():
            unit = (spec or {}).get("unit") or {}
            if unit.get("mode") == "from_file":
                self.assertIsNone(unit.get("accepted"), f"{mid} 不该有 accepted")


class LiteralAuditTest(unittest.TestCase):
    """报告里写死的质量单位，必须与声明对得上。"""

    def test_convert_model_literals_match_declared_units(self):
        models = ic.load().get("models") or {}
        for mid, spec in models.items():
            unit = (spec or {}).get("unit") or {}
            if unit.get("mode") != "convert":
                continue
            allowed = {str(unit.get("canonical"))}
            allowed |= {str(v) for v in (unit.get("sibling") or {}).values()}
            for lit, where in _literals(mid).items():
                with self.subTest(model=mid, unit=lit):
                    self.assertIn(
                        lit, allowed,
                        f"{mid} 的脚本在 {where} 里把单位写成「{lit}」，"
                        f"而契约声明的内部单位是 {sorted(allowed)}。"
                        "标错单位不会报错，只会让人把吨读成千吨。")

    def test_other_models_have_no_unreviewed_mass_literal(self):
        models = ic.load().get("models") or {}
        for mid, spec in models.items():
            unit = (spec or {}).get("unit") or {}
            if unit.get("mode") == "convert":
                continue
            reviewed = _REVIEWED.get(mid) or {}
            for lit, where in _literals(mid).items():
                with self.subTest(model=mid, unit=lit):
                    self.assertIn(
                        lit, reviewed,
                        f"{mid}（{unit.get('mode')}）在 {where} 里写死了质量单位「{lit}」。"
                        "这一档模型不换算、输出继承用户单位，替用户断言单位就是编。"
                        f"要么改成 as_supplied / 同渔获单位，要么在 _REVIEWED 里登记理由。")

    def test_reviewed_entries_are_actually_still_there(self):
        """登记表不能变成垃圾桶：模型改成不再写死单位后，条目要删掉。"""
        for mid, entries in _REVIEWED.items():
            present = _literals(mid)
            for lit in entries:
                with self.subTest(model=mid, unit=lit):
                    self.assertIn(lit, present,
                                  f"{mid} 已经不再写死「{lit}」，"
                                  "请把 _REVIEWED 里这条删掉")


class LengthUnitTest(unittest.TestCase):
    """体长模型的 --unit 声明的是体长单位，措辞不能混成渔获单位。"""

    def test_length_models_get_length_wording(self):
        self.assertEqual(ic.unit_what("lbb"), "体长单位")
        self.assertEqual(ic.unit_what("rceattle"), "渔获单位")

    def test_length_unit_outside_cm_mm_is_blocked(self):
        issues = ic.check("lbb", {"length_composition": None}, {"unit": "m"})
        self.assertIn("C09", {i["rule"] for i in issues})

    def test_missing_length_unit_says_length_not_catch(self):
        issues = ic.check("lbb", {"length_composition": None}, {})
        msg = " ".join(i["message"] for i in issues if i["rule"] == "C10")
        self.assertIn("体长单位", msg)
        self.assertNotIn("渔获单位", msg)


if __name__ == "__main__":
    unittest.main()
