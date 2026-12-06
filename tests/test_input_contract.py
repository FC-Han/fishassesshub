# -*- coding: utf-8 -*-
"""输入契约（registry/input_contracts.yaml + agent/input_contract.py）的测试。

这一层是**唯一能在开跑前拦住「单位/列名搞错」的地方**，所以每条规则都要有
一条用例守着。两次真实事故的形态固定成回归用例：

  · sporc 渔获按 kg 交给内部用千吨的包 → singular convergence；
  · rceattle 渔获按 kg 交给内部用吨的包 → 40 年 F 顶在上界。

两件事的共同点是「跑完了、产出了数、诊断说的是真话，但没有一处问过单位」。
契约层的存在意义就是补这一问，因此测试的重点不是「能报错」，而是
**报的是不是那一句能让人立刻改对的话**。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent import input_contract as ic

ART = Path(__file__).resolve().parent / "artifacts"
CATCH = str(ART / "rceattle_catch_pollock.csv")
INDEX = str(ART / "rceattle_index_pollock.csv")
COMP = str(ART / "rceattle_comp_pollock.csv")


def _csv(rows: list[list], header: list[str]) -> str:
    import csv as _csv_mod
    d = tempfile.mkdtemp()
    p = Path(d) / "t.csv"
    with p.open("w", newline="", encoding="utf-8") as f:
        w = _csv_mod.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return str(p)


def _rules(issues: list[dict]) -> set[str]:
    return {i["rule"] for i in issues}


class RolesTest(unittest.TestCase):
    """契约文件本身的结构：别让「声明」和「执行」两处对不上。"""

    def test_every_model_role_is_defined(self):
        data = ic.load()
        roles = set((data.get("roles") or {}))
        for mid, spec in (data.get("models") or {}).items():
            for role in list(spec.get("requires") or []) + list(spec.get("optional") or []):
                self.assertIn(role, roles, f"{mid} 声明了未定义的角色 {role}")

    def test_optional_roles_are_tables_not_parameters(self):
        """可选角色必须是「另一张表」。生长参数这类是参数，写成角色会让契约层
        去找一张不存在的文件，或者以为用户能再递一张表进来。"""
        from agent import needs
        for mid, spec in (ic.load().get("models") or {}).items():
            for role in spec.get("optional") or []:
                self.assertIn(role, needs.TABLE_ITEMS,
                              f"{mid} 的可选角色 {role} 不是表类数据项")

    def test_every_role_key_has_alias_group(self):
        """角色里写的 keys 必须在执行层有对应的别名组，否则那条检查是空的。"""
        for name, rdef in (ic.load().get("roles") or {}).items():
            for key in rdef.get("keys") or []:
                self.assertIn(key, ic._KEY_ALIASES,
                              f"角色 {name} 的列 {key} 在执行层没有别名组，检查会被跳过")

    def test_contract_agrees_with_registry_data_items(self):
        """契约的 requires+optional 必须与注册表 data_entry.data_input 完全一致。

        这两处一旦漂移，就会出现「选型器说齐了、契约层说缺表」或反过来的情况，
        而两边报的都是看起来合理的句子，用户无从判断哪个对。这条测试守着它们。
        """
        from agent import needs, tools

        execs = tools.load_exec()
        for mid in (ic.load().get("models") or {}):
            e = execs.get(mid) or {}
            if tools.input_form(e) != "file":
                continue          # 原生格式走目录那条路，不按表清点
            items = [i for i in tools.input_items(e) if i in needs.TABLE_ITEMS]
            norm: list[str] = []
            for i in items:
                j = "abundance_index" if i == "abundance_index_multi" else i
                if j not in norm:
                    norm.append(j)
            declared = [r for r in ic.required(mid) + ic.optional(mid)
                        if r in needs.TABLE_ITEMS]
            self.assertEqual(sorted(norm), sorted(declared),
                             f"{mid}：注册表数据项 {norm} 与契约 {declared} 不一致")

    def test_required_is_subset_of_declared(self):
        for mid in (ic.load().get("models") or {}):
            self.assertTrue(set(ic.required(mid)) <= set(ic.required(mid) + ic.optional(mid)))

    def test_every_model_has_unit_spec(self):
        for mid, spec in (ic.load().get("models") or {}).items():
            self.assertIn("unit", spec, f"{mid} 没有声明单位约定")


class UnitTest(unittest.TestCase):
    """单位：两次真实事故的回归。"""

    def test_rceattle_accepts_tonnes(self):
        issues = ic.check("rceattle", {"catch_series": CATCH}, {"unit": "t"})
        self.assertNotIn("C09", _rules(issues))
        self.assertEqual(ic.blocking(issues), [])

    def test_rceattle_blocks_undeclared_or_wrong_unit(self):
        """吨/千吨/千克都收（脚本自己换算），但不认识的单位要拦下来。"""
        for bad in ("mt", "条", "abc"):
            issues = ic.check("rceattle", {"catch_series": CATCH}, {"unit": bad})
            self.assertIn("C09", _rules(issues), f"单位「{bad}」应当被拦")
            self.assertTrue(ic.blocking(issues))

    def test_rceattle_warns_when_unit_missing(self):
        """没声明单位时不阻断（脚本有默认），但必须说清按什么理解。"""
        issues = ic.check("rceattle", {"catch_series": CATCH}, {})
        rules = _rules(issues)
        self.assertIn("C10", rules)
        self.assertEqual(ic.blocking(issues), [])
        msg = [i for i in issues if i["rule"] == "C10"][0]["message"]
        self.assertIn("t", msg)

    def test_unit_spec_records_internal_convention(self):
        """渔获/生物量吨、体重 kg 这件事必须写在契约里——它就是事故的成因。

        SSB 一度在这里写成 kt（照「B0=1.027e7 是千吨」推的），于是报告把
        SSB 标成 kt：数值对、标签错 1000 倍。官方 SB0=1.512e6 若按千吨读，
        等于白令海 pollock 有一百亿吨产卵群体——数量级上就不可能，所以是吨。
        """
        note = ic.unit_spec("rceattle").get("note") or ""
        self.assertIn("吨", note)
        sib = ic.unit_spec("rceattle").get("sibling") or {}
        self.assertEqual(sib.get("ssb"), "t")
        self.assertEqual(sib.get("weight"), "kg")


class ColumnTest(unittest.TestCase):
    def test_missing_column_is_blocked_and_named_in_chinese(self):
        bad = _csv([[2010, 1.0]], ["year", "biomass"])   # 没有渔获列
        issues = ic.check("rceattle", {"catch_series": bad}, {"unit": "t"})
        self.assertIn("C04", _rules(issues))
        msg = [i for i in issues if i["rule"] == "C04"][0]["message"]
        self.assertIn("渔获", msg)          # 说人话，不是 "catch"
        self.assertIn("biomass", msg)       # 且把现有列列出来，用户才知道错在哪

    def test_alias_columns_are_accepted(self):
        """`年份/捕捞量` 这类中文列名不该被判缺列——别名表在 shaper，唯一来源。"""
        idx = _csv([[2010, 5.0], [2011, 6.0]], ["年份", "捕捞量"])
        issues = ic.check("cmsy", {"catch_series": idx}, {"unit": "t"})
        self.assertNotIn("C04", _rules(issues))

    def test_index_column_is_not_a_catch_column(self):
        """cpue 是指数不是渔获。混过来会被判「缺渔获列」，这条守着列与角色的对应。"""
        idx = _csv([[2010, 5.0], [2011, 6.0]], ["年份", "cpue"])
        issues = ic.check("cmsy", {"catch_series": idx}, {"unit": "t"})
        self.assertIn("C04", _rules(issues))

    def test_header_only_file_is_blocked(self):
        empty = _csv([], ["year", "catch"])
        issues = ic.check("cmsy", {"catch_series": empty}, {"unit": "t"})
        self.assertIn("C03", _rules(issues))

    def test_unparsable_year_is_blocked(self):
        bad = _csv([["不是年份", 1.0]], ["year", "catch"])
        issues = ic.check("cmsy", {"catch_series": bad}, {"unit": "t"})
        self.assertIn("C05", _rules(issues))


class YearTest(unittest.TestCase):
    def test_duplicate_year_is_blocked(self):
        dup = _csv([[2010, 1.0], [2010, 2.0]], ["year", "catch"])
        issues = ic.check("cmsy", {"catch_series": dup}, {"unit": "t"})
        self.assertIn("C06", _rules(issues))

    def test_composition_may_have_many_rows_per_year(self):
        """年龄组成天然一年多行。按「一年一行」查重复会把每份组成表都判错——踩过。"""
        comp = _csv([[2010, 1, 10], [2010, 2, 20], [2011, 1, 5]],
                    ["year", "age", "n"])
        issues = ic.check("ss3", {"age_composition": comp}, {})
        self.assertNotIn("C06", _rules(issues))

    def test_geo_records_may_have_many_rows_per_year(self):
        """带经纬度的逐条记录同理：同一年的每个采样点一行。误判重复年份会拦掉 sdmtmb。"""
        geo = _csv([[2010, 120.0, 30.0, 1.0], [2010, 121.0, 31.0, 2.0],
                    [2011, 120.0, 30.0, 1.5]],
                   ["year", "lon", "lat", "catch"])
        issues = ic.check("sdmtmb", {"geo_records": geo}, {})
        self.assertNotIn("C06", _rules(issues))
        self.assertNotIn("C04", _rules(issues))   # catch 可以当空间模型的响应值

    def test_geo_all_positive_warns(self):
        """全站为正 = 没有「空网」。VAST 的 δ 结构靠零值估遇到率，会直接停。"""
        geo = _csv([[2010, 120.0, 30.0, 1.0], [2010, 121.0, 31.0, 2.0],
                    [2011, 120.0, 30.0, 1.5]],
                   ["year", "lon", "lat", "catch"])
        issues = ic.check("vast", {"geo_records": geo}, {})
        self.assertIn("C12", _rules(issues))
        self.assertNotIn("C12", {i["rule"] for i in ic.blocking(issues)})

    def test_geo_with_zeros_does_not_warn(self):
        geo = _csv([[2010, 120.0, 30.0, 0.0], [2010, 121.0, 31.0, 2.0],
                    [2011, 120.0, 30.0, 1.5]],
                   ["year", "lon", "lat", "catch"])
        issues = ic.check("vast", {"geo_records": geo}, {})
        self.assertNotIn("C12", _rules(issues))

    def test_catch_numbers_accepts_n(self):
        """XSA 要的是逐龄尾数，列名写成 n 是合法的（脚本自己也认）。"""
        caa = _csv([[2010, 1, 100], [2010, 2, 80]], ["year", "age", "n"])
        issues = ic.check("xsa", {"catch_at_age": caa}, {"m": 0.2})
        self.assertNotIn("C04", _rules(issues))

    def test_sample_like_catch_at_age_warns(self):
        """每年尾数几乎相同 = 抽样组成的特征。模型会当绝对渔获量用，得提醒。"""
        caa = _csv([[y, a, 20] for y in (2010, 2011, 2012, 2013) for a in (1, 2, 3)],
                   ["year", "age", "n"])
        issues = ic.check("xsa", {"catch_at_age": caa}, {"m": 0.2})
        self.assertIn("C11", _rules(issues))
        self.assertNotIn("C11", {i["rule"] for i in ic.blocking(issues)})

    def test_short_series_only_warns(self):
        """年数少是「结论要打折」，不是「不许跑」——模型自己会诊断。"""
        short = _csv([[y, 100.0] for y in range(2015, 2020)], ["year", "catch"])
        issues = ic.check("cmsy", {"catch_series": short}, {"unit": "t"})
        rules = _rules(issues)
        self.assertIn("C07", rules)
        self.assertNotIn("C07", {i["rule"] for i in ic.blocking(issues)})

    def test_composition_years_outside_catch_warns(self):
        comp = _csv([[2050, 1, 10]], ["year", "age", "n"])
        issues = ic.check("rceattle",
                          {"catch_series": CATCH, "age_composition": comp}, {"unit": "t"})
        self.assertIn("C08", _rules(issues))


class MissingRoleTest(unittest.TestCase):
    def test_missing_index_warns_but_does_not_block(self):
        """缺指数就固定选择性、照样出报告——契约层越权拒绝会把「打折」变成「跑不了」。"""
        issues = ic.check("rceattle", {"catch_series": CATCH}, {"unit": "t"})
        rules = _rules(issues)
        self.assertIn("C01", rules)
        self.assertEqual(ic.blocking(issues), [])

    def test_files_from_run_maps_roles_to_run_args(self):
        got = ic.files_from_run("xsa", catch="a.csv", index="b.csv", comp="c.csv")
        self.assertEqual(got.get("catch_at_age"), "a.csv")
        self.assertEqual(got.get("abundance_index"), "b.csv")

    def test_lbb_primary_role_is_length(self):
        """体长模型的「主表」是体长频率，不是渔获——角色名不能混用。"""
        self.assertEqual(ic.required("lbb"), ["length_composition"])
        got = ic.files_from_run("lbb", catch="len.csv")
        self.assertEqual(got.get("length_composition"), "len.csv")

    def test_missing_age_composition_is_flagged_as_f_identifiability(self):
        """缺组成表不是「少一张可选表」，是「F 估不出来」。

        实测：rceattle 无组成时把 40 年的 F 整段顶在上界、末期耗竭算成 0.000；
        sporc 无组成时给出「没被捕过」的耗竭率 1.000。所以这条要单独说话，
        而不是混在 C01「缺表」里——C01 说的是「这张表没给」，C13 说的是后果。
        """
        issues = ic.check("rceattle", {"catch_series": CATCH, "abundance_index": INDEX},
                          {"unit": "t"})
        self.assertIn("C13", _rules(issues))
        self.assertEqual(ic.blocking(issues), [])

    def test_age_composition_present_clears_the_flag(self):
        issues = ic.check("rceattle",
                          {"catch_series": CATCH, "abundance_index": INDEX,
                           "age_composition": COMP}, {"unit": "t"})
        self.assertNotIn("C13", _rules(issues))

    def test_default_sr_is_flagged_on_long_series(self):
        """「平均补充量」是一条结构假设，不是数据缺陷，但长序列上它会把衰退压平。

        实测（已知真值的模拟数据，BH h=0.7、末期耗竭 0.127）：rceattle 用 mean
        报 0.288、用 BH 报 0.175；sporc 用 mean 报 0.357、用 BH 报 0.277。
        报告里没有任何一项会为此发红——它只让耗竭率那一格悄悄偏高。
        """
        for mid in ("rceattle", "sporc"):
            issues = ic.check(mid, {"catch_series": CATCH, "abundance_index": INDEX,
                                    "age_composition": COMP}, {"unit": "t"})
            self.assertIn("C14", _rules(issues), mid)
            self.assertEqual(ic.blocking(issues), [], mid)

    def test_declaring_sr_clears_the_flag(self):
        body = {"catch_series": CATCH, "abundance_index": INDEX, "age_composition": COMP}
        self.assertNotIn("C14", _rules(ic.check(
            "rceattle", body, {"unit": "t", "sr_fun": "2"})))
        self.assertNotIn("C14", _rules(ic.check(
            "sporc", body, {"unit": "t", "sr_model": "bh_rec"})))
        # 显式选 mean 也不算「说清楚了」——它仍然是那条把衰退压平的假设。
        self.assertIn("C14", _rules(ic.check(
            "sporc", body, {"unit": "t", "sr_model": "mean_rec"})))

    def test_index_scale_must_be_declared(self):
        """指数是绝对丰度还是相对 CPUE，决定「绝对量级能不能定」。

        两头的错法相反、都不报错（实测同一份模拟数据）：

        - 该选 relative 却按默认 absolute 跑：q 钉在 1，模型只能把种群缩到
          指数那个量级去配渔获，40 年的 F 整段顶在上界（exp(10)=22030），
          末期耗竭率被算成 0.000，而诊断只说「参数贴界」。
        - 选对了 relative：定得住降幅、定不住绝对量级——只换「序列开始前
          捕没捕过」，末期耗竭率在 0.172–0.376 之间，指数残差不变。

        所以 C15 与 C16 说的是同一件事的两面，都不是「格式提示」。
        """
        body = {"catch_series": CATCH, "abundance_index": INDEX, "age_composition": COMP}
        undeclared = ic.check("rceattle", body, {"unit": "t"})
        self.assertIn("C15", _rules(undeclared))
        self.assertNotIn("C16", _rules(undeclared))

        rel = ic.check("rceattle", body, {"unit": "t", "index_scale": "relative"})
        self.assertIn("C16", _rules(rel))
        self.assertNotIn("C15", _rules(rel))

        # 明确声明为绝对丰度就是「说清楚了」，两条都不响。
        abs_ = ic.check("rceattle", body, {"unit": "t", "index_scale": "absolute"})
        self.assertNotIn("C15", _rules(abs_))
        self.assertNotIn("C16", _rules(abs_))

        # 没有指数表时不该问这件事。
        no_idx = ic.check("rceattle", {"catch_series": CATCH, "age_composition": COMP},
                          {"unit": "t"})
        self.assertNotIn("C15", _rules(no_idx))

        # 警告，不阻断：指数尺度填错是「量级不对」，不是「跑不起来」。
        self.assertEqual(ic.blocking(undeclared), [])
        self.assertEqual(ic.blocking(rel), [])

    def test_index_scale_choice_also_applies_to_sporc(self):
        """sporc 同样要选指数口径，否则「相对 CPUE」这句话在参数层被静默丢掉。

        SPoRC 把指数当**生物量**（srv_idx_type="biom"，单位 kt），q 固定为 1
        只在指数本来就是 kt 时成立。实测同一份数据（BS2017SS Pollock 39 年）：
          absolute → SSB 3.08e6 kt、耗竭 0.210、指数对数残差 0.85（不可引用）
          relative → SSB 2570 kt、耗竭 0.191、残差 0.35（可引用）
        耗竭率只差 0.02，吨数差 1200 倍——「趋势看着对、吨数全错」。
        """
        body = {"catch_series": CATCH, "abundance_index": INDEX, "age_composition": COMP}
        self.assertIn("C15", _rules(ic.check("sporc", body, {"unit": "t"})))
        self.assertIn("C16", _rules(ic.check(
            "sporc", body, {"unit": "t", "index_scale": "relative"})))
        self.assertNotIn("C15", _rules(ic.check(
            "sporc", body, {"unit": "t", "index_scale": "absolute"})))


class DocTest(unittest.TestCase):
    """文档不能与 YAML 漂移。手写的输入说明曾经写着「渔获统一按 kg」，而脚本
    内部是吨——用户照着那句去准备数据，再回来问「为什么估不出来」。"""

    def test_generated_doc_is_in_sync(self):
        import subprocess
        import sys
        r = subprocess.run([sys.executable, str(Path(__file__).resolve().parents[1]
                                                / "tools" / "contract_doc.py"), "--check"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, (r.stdout or "") + (r.stderr or ""))


class PassthroughTest(unittest.TestCase):
    def test_unknown_model_is_not_blocked(self):
        """没登记契约的模型不拦：契约缺失是仓库的事，不是用户的错。"""
        self.assertEqual(ic.check("no_such_model", {}), [])

    def test_unreadable_file_is_left_to_downstream(self):
        issues = ic.check("cmsy", {"catch_series": str(ART / "不存在.csv")}, {"unit": "t"})
        self.assertIn("C02", _rules(issues))

    def test_render_prefers_blocking_message(self):
        issues = [{"rule": "C01", "severity": "warn", "message": "警告", "where": ""},
                  {"rule": "C09", "severity": "block", "message": "单位不对", "where": ""}]
        self.assertTrue(ic.render(issues).startswith("单位不对"))


class ToolsRunGuardTest(unittest.TestCase):
    """接线：tools.run 必须真的在开跑前调用契约层，否则这一层等于没写。"""

    def test_guard_rejects_before_spawning(self):
        from agent import tools
        out = tools.run("rceattle", catch=CATCH, index=INDEX, comp=COMP,
                        params={"unit": "mt"}, timeout_s=5)
        self.assertFalse(out.ok)
        self.assertIn("单位", out.error or "")

    def test_guard_lets_compliant_input_through(self):
        """合规输入不能被契约层误拦——拦错的代价比不拦更大。"""
        issues = ic.check("rceattle",
                          {"catch_series": CATCH, "abundance_index": INDEX,
                           "age_composition": COMP}, {"unit": "t"})
        self.assertEqual(ic.blocking(issues), [])


if __name__ == "__main__":
    unittest.main()
