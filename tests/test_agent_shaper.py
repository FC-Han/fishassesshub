# -*- coding: utf-8 -*-
"""形态路由：数据长什么样，决定交给谁。

这一层的存在理由是一条实测事故：一份 `year,length_mm,count` 的体长频率表，
不带模型名交给系统，得到的是「[BLOCK/E_NO_VALUE_COL] 找不到 catch 列」——
而 lbb/lbspr 就在库里等着吃这张表。用户读到的是「你的数据不合格」，
事实是系统拿渔获的尺子去量体长分布。

所以要钉住三件事：
  1. 认形态只看数据自己的证据（列名、目录里的 Report.sso），不猜；
  2. 唯一一个零必填的入口才自动跑，两个都能跑时交给用户选——替他选等于换问题；
  3. 渔获序列这条主路径一个字都不许变，回归比新功能更贵。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from agent import shaper
from agent.contracts import Ask
from agent.orchestrator import Orchestrator

ROOT = Path(__file__).resolve().parents[1]


def _csv(rows: list[list[object]], header: list[str], name: str = "x.csv") -> Path:
    import csv
    d = Path(tempfile.mkdtemp())
    p = d / name
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    return p


class DetectTest(unittest.TestCase):
    def test_length_frequency(self) -> None:
        p = _csv([[2015, 120, 3], [2015, 135, 9]], ["year", "length_mm", "count"])
        s = shaper.detect(p)
        self.assertEqual(s.kind, shaper.LENGTH_COMP)
        self.assertIn("length_mm", s.evidence)
        self.assertGreater(s.confidence, 0.8)

    def test_mean_length_is_not_length_frequency(self) -> None:
        """平均体长丢了分布形状，LBB/LBSPR 吃不了它——两者必须分开认。

        混为一谈的后果不是报错，是跑出来一个数：把 mean_length 当年年体长档
        计数喂给 LBB，它会当成「每年只有一个体长档、计数是平均体长」。
        """
        p = _csv([[y, 42.0] for y in range(2015, 2020)], ["year", "mean_length"])
        s = shaper.detect(p)
        self.assertEqual(s.kind, shaper.MEAN_LENGTH)

    def test_catch_series_stays_on_main_path(self) -> None:
        p = _csv([[2015, 900], [2016, 800]], ["year", "catch"])
        self.assertEqual(shaper.detect(p).kind, shaper.CATCH_SERIES)

    def test_index_only_is_named_as_such(self) -> None:
        p = _csv([[2015, 1.2], [2016, 1.1]], ["year", "cpue"])
        self.assertEqual(shaper.detect(p).kind, shaper.INDEX_ONLY)

    def test_unknown_says_what_it_saw(self) -> None:
        p = _csv([[2015, "a"], [2016, "b"]], ["year", "备注"])
        s = shaper.detect(p)
        self.assertEqual(s.kind, shaper.UNKNOWN)
        self.assertIn("表头", s.evidence)

    def test_ss3_dir_by_report_sso(self) -> None:
        d = Path(tempfile.mkdtemp())
        (d / "Report.sso").write_text("x", encoding="utf-8")
        s = shaper.detect_dir(d)
        self.assertEqual(s.kind, shaper.SS3_OUTPUT)
        self.assertIn("Report.sso", s.evidence)

    def test_plain_data_dir_is_not_ss3(self) -> None:
        """仓库自带的 data/ 是渔获+指数，不该被认成任何目录形态。

        认错的代价很具体：用户说「数据在 data/」，系统却去读 SS3——
        那个目录里根本没有 Report.sso。
        """
        s = shaper.detect_dir(ROOT / "data")
        self.assertNotIn(s.kind, shaper.DIR_SHAPES)


class RouteTest(unittest.TestCase):
    def test_length_table_has_exactly_one_zero_param_entry(self) -> None:
        """体长频率表 → 只有 lbb 能立刻跑（其余要 Linf/M/K/L50/L95）。"""
        mid, cand = shaper.route(shaper.Shape(kind=shaper.LENGTH_COMP))
        # 三张牌都能吃这张表，但 lbb 标了 default（零必填、直接给相对生物量趋势），
        # 所以仍自动定它；tropfishr 出现在候选里是让用户能改问「生长」。
        self.assertEqual(mid, "lbb")
        self.assertEqual(sorted(f.model_id for f in cand), ["lbb", "lbspr", "tropfishr"])
        missing = {f.model_id: {m["arg"] for m in f.missing} for f in cand}
        self.assertEqual(missing["lbb"], set())
        self.assertIn("--linf", missing["lbspr"])

    def test_mean_length_needs_params_so_no_auto_pick(self) -> None:
        mid, cand = shaper.route(shaper.Shape(kind=shaper.MEAN_LENGTH))
        self.assertIsNone(mid, "mlz 缺 Linf/K/t0，不能自动跑")
        self.assertEqual(cand[0].model_id, "mlz")
        self.assertEqual(len(cand[0].missing), 4)   # Linf / K / t0 / Lc（Lc 缺了 JAGS 会报 length=0）

    def test_ss3_dir_asks_instead_of_picking(self) -> None:
        """r4ss 与 ss3diags 读同一份 Report.sso，但一个给状态量、一个给诊断。
        两个都能跑时自动挑一个，等于替用户把问题换了。"""
        mid, cand = shaper.route(shaper.Shape(kind=shaper.SS3_OUTPUT))
        self.assertIsNone(mid)
        self.assertEqual(sorted(f.model_id for f in cand), ["r4ss", "ss3diags"])

    def test_provided_params_count_as_having_them(self) -> None:
        """用户已经填了 Linf，就不能再说「缺 Linf」——他会以为没生效。"""
        _, cand = shaper.route(shaper.Shape(kind=shaper.LENGTH_COMP),
                               {"linf": 23, "mk": 1.5})
        lbspr = next(f for f in cand if f.model_id == "lbspr")
        self.assertEqual({m["arg"] for m in lbspr.missing}, {"--l50", "--l95"})

    def test_index_only_has_a_reason_not_a_model(self) -> None:
        mid, cand = shaper.route(shaper.Shape(kind=shaper.INDEX_ONLY))
        self.assertIsNone(mid)
        self.assertEqual(cand, [])
        self.assertIn(shaper.INDEX_ONLY, shaper.HINTS)


class RegistryGuardTest(unittest.TestCase):
    """新接一条入口，必须同时在 FIT_TABLE 里登记它吃什么形态。

    不做这条守卫，下一个模型会重演同一个坑：manifest 上写着「能吃用户数据」，
    形态路由却不知道这份数据该给它，用户照样撞「找不到 catch 列」。
    """

    def test_every_file_or_dir_entry_appears_in_fit_table(self) -> None:
        from agent import tools
        known = {row["model_id"] for rows in shaper.FIT_TABLE.values() for row in rows}
        reg = tools.load_registry()
        for mid, ex in tools.load_exec().items():
            de = ex.get("data_entry") or {}
            if not de.get("script"):
                continue
            if tools.input_form(ex) == "query":
                continue   # 输入是一个物种名，没有「文件形态」可言
            if "catch_series" in ((ex.get("data_input") or [])
                                  + (de.get("data_input") or [])):
                continue   # 吃渔获序列的走主路径（体检 → 选型），不经形态路由
            if (reg.get(mid) or {}).get("execution_status") != "runs_example":
                continue   # 还没真跑通过，不该出现在任何推荐里
            with self.subTest(model=mid):
                self.assertIn(mid, known,
                              f"{mid} 声明了 data_entry 但没在 shaper.FIT_TABLE 里登记形态")

    def test_fit_table_entries_exist_and_have_entry(self) -> None:
        from agent import tools
        execs = tools.load_exec()
        for shape, rows in shaper.FIT_TABLE.items():
            for row in rows:
                with self.subTest(shape=shape, model=row["model_id"]):
                    ex = execs.get(row["model_id"])
                    self.assertIsNotNone(ex, f"FIT_TABLE 里的 {row['model_id']} 不在台账")
                    self.assertTrue((ex.get("data_entry") or {}).get("script"),
                                    f"{row['model_id']} 没有用户入口")

    def test_mlz_declares_mean_length_not_length_composition(self) -> None:
        """MLZ 的公式要的是「逐年平均体长」，不是体长频率矩阵。

        登记成 length_composition 会让形态路由把一张体长频率表派给它，
        而它会把每年的体长档计数当成平均体长用——不报错，数的含义是错的。
        """
        from agent import tools
        de = (tools.load_exec()["mlz"]).get("data_entry") or {}
        self.assertIn("mean_length", de.get("data_input") or [])
        self.assertNotIn("length_composition", de.get("data_input") or [])


class UnitInferenceTest(unittest.TestCase):
    """列名写了单位就按列名传，没写就不动参数。

    实测事故：`length_mm` 的表交给 lbb，lbb 默认按 cm 读，把 120–405 mm
    当成 120–405 cm，Linf 估成 407（cm）——全程零报错，报告看着完全正常。
    """

    def _ask(self) -> Ask:
        return Ask(kind="run_one", catch_path="x.csv")

    def test_mm_column_sets_unit(self) -> None:
        ask = self._ask()
        sh = shaper.Shape(kind=shaper.LENGTH_COMP, columns=["year", "length_mm", "count"])
        Orchestrator._infer_units(None, ask, sh)
        self.assertEqual(ask.params.get("unit"), "mm")

    def test_cm_column_sets_unit(self) -> None:
        ask = self._ask()
        sh = shaper.Shape(kind=shaper.LENGTH_COMP, columns=["year", "length_cm", "count"])
        Orchestrator._infer_units(None, ask, sh)
        self.assertEqual(ask.params.get("unit"), "cm")

    def test_bare_length_column_does_not_guess(self) -> None:
        ask = self._ask()
        sh = shaper.Shape(kind=shaper.LENGTH_COMP, columns=["year", "length", "count"])
        Orchestrator._infer_units(None, ask, sh)
        self.assertNotIn("unit", ask.params, "列名没写单位时不许替用户选一个默认值")

    def test_user_supplied_unit_wins(self) -> None:
        ask = Ask(kind="run_one", catch_path="x.csv", params={"unit": "cm"})
        sh = shaper.Shape(kind=shaper.LENGTH_COMP, columns=["year", "length_mm", "count"])
        Orchestrator._infer_units(None, ask, sh)
        self.assertEqual(ask.params["unit"], "cm")


class LengthGuardTest(unittest.TestCase):
    """Linf 与数据里的最大体长对不上时，必须在启动前拦住。

    实测：体长表 120–405 mm，`--linf=42`（本意 42 cm）传进去，LBSPR 照常收敛，
    报出 SPR=0、F/M=361.6。两个数都荒谬，模型一句抱怨都没有——这类错只能靠
    「参数 vs 数据」的核对拦。
    """

    def setUp(self) -> None:
        from agent import tools
        self.tools = tools
        self.path = str(_csv([[2015, 120, 10], [2015, 405, 4], [2016, 260, 20]],
                             ["year", "length_mm", "count"]))
        self.ex = tools.load_exec()["lbspr"]

    def test_linf_below_observed_max_is_blocked(self) -> None:
        msg = self.tools._length_guard(self.ex, self.path, {"linf": 42})
        self.assertIn("Linf=42", msg)
        self.assertIn("405", msg)

    def test_sane_linf_passes(self) -> None:
        self.assertEqual(self.tools._length_guard(self.ex, self.path, {"linf": 420}), "")

    def test_linf_way_too_large_is_blocked(self) -> None:
        self.assertIn("单位很可能填反", self.tools._length_guard(self.ex, self.path, {"linf": 40500}))

    def test_non_length_model_is_not_checked(self) -> None:
        """cmsy 吃的是渔获序列，它的参数里没有 Linf，不该被这条规则碰。"""
        ex = self.tools.load_exec()["cmsy"]
        self.assertEqual(self.tools._length_guard(ex, self.path, {"linf": 1}), "")

    def test_no_linf_no_check(self) -> None:
        self.assertEqual(self.tools._length_guard(self.ex, self.path, {}), "")


class PathIsNotAModelNameTest(unittest.TestCase):
    """目录名里出现模型 id 不是「点名要用它」。"""

    def test_model_id_inside_path_is_not_a_mention(self) -> None:
        o = Orchestrator()
        ask = o.intake.interpret(r"数据在 G:\work\r4ss\out，看看是什么状态", {})
        self.assertIsNone(ask.model_id, "路径里的 r4ss 被当成了用户点名")

    def test_explicit_mention_still_works(self) -> None:
        o = Orchestrator()
        ask = o.intake.interpret(r"跑一下 r4ss G:\work\out", {})
        self.assertEqual(ask.model_id, "r4ss")


class CatchAtAgeTest(unittest.TestCase):
    """年龄结构表：认成「逐年逐龄渔获」，不是体长表，也不是渔获总量。

    为什么值得单独钉：`year,age,count` 里 count 既像体长频数也像渔获尾数。
    认成体长表会把它送进 LBB——LBB 拿 1..25 当体长(cm)照样算得出东西，
    报告上是一个数，实际毫无意义。这类错比崩溃更贵。
    """

    def setUp(self) -> None:
        self.ex, self.tools, self.shaper = None, None, None
        from agent import shaper, tools
        self.shaper, self.tools = shaper, tools
        self.dir = tempfile.TemporaryDirectory()
        self.base = Path(self.dir.name)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def _write(self, name: str, text: str) -> str:
        p = self.base / name
        p.write_text(text, encoding="utf-8")
        return str(p)

    def test_age_table_is_catch_at_age_not_length(self) -> None:
        p = self._write("cata.csv", "year,age,count\n2015,1,120\n2015,2,80\n2016,1,90\n")
        sh = self.shaper.detect(p)
        self.assertEqual(sh.kind, self.shaper.CATCH_AT_AGE, sh.evidence)

    def test_catch_at_age_with_catch_column_is_high_confidence(self) -> None:
        p = self._write("cata2.csv", "year,age,catch\n2015,1,120\n2015,2,80\n")
        sh = self.shaper.detect(p)
        self.assertEqual(sh.kind, self.shaper.CATCH_AT_AGE)
        self.assertGreaterEqual(sh.confidence, 0.85)

    def test_length_table_still_wins_when_no_age_column(self) -> None:
        """有体长、没年龄：不能被年龄那条规则抢走。"""
        p = self._write("lf.csv", "year,length_mm,count\n2015,120,3\n2015,135,7\n")
        self.assertEqual(self.shaper.detect(p).kind, self.shaper.LENGTH_COMP)

    def test_xsa_is_the_candidate_and_it_asks_for_m_and_an_index(self) -> None:
        cand = self.shaper.fits(self.shaper.CATCH_AT_AGE)
        self.assertTrue(cand, "逐龄渔获表没有候选模型")
        xsa = next((f for f in cand if f.model_id == "xsa"), None)
        self.assertIsNotNone(xsa)
        self.assertTrue(xsa.runnable)
        missing = [str(m.get("arg")) for m in xsa.missing]
        self.assertIn("--m", missing, "M 是输入不是输出，必须问用户要")
        # 指数是**文件**不是参数：不写出来，用户补完 M 仍会卡在「没有指数」
        self.assertTrue(any("指数" in x for x in xsa.also), xsa.also)


class NativeInputTest(unittest.TestCase):
    """「模型自己的输入」这一档：ADMB / CASAL2 吃的是 .dat/.ctl/.csl2。

    这类不需要装配层——用户的输入本来就是配置文件。缺的只是「把路径指过去」
    这一步，所以它属于「接不上」里最容易补的一类，也最容易被误判成
    「这个模型只会跑示例」。
    """

    def _d(self, rel: str):
        from agent.tools import ROOT
        return ROOT / rel

    def test_casal_dir_is_recognised_and_routed(self) -> None:
        import unittest as _u
        d = self._d("out/_probe/casal_user/model")
        if not d.exists():
            _u.skipTest("没有本轮实测用的 CASAL2 目录")
        s = shaper.detect(d)
        self.assertEqual(s.kind, shaper.NATIVE_DIR, s.evidence)
        mid, cand = shaper.route(s, path=d)
        self.assertEqual(mid, "casal")
        # 四个候选都在，但只有关键文件对得上的那个 runnable
        self.assertEqual(sorted(f.model_id for f in cand),
                         ["amak", "asap", "casal", "gmacs"])
        self.assertEqual([f.model_id for f in cand if f.matched], ["casal"])

    def test_marker_mismatch_is_reported_not_guessed(self) -> None:
        """同一个目录只属于一个模型：其余候选要明确说「不是它的输入」。"""
        d = self._d("out/_probe/casal_user/model")
        if not d.exists():
            import unittest as _u
            _u.skipTest("没有本轮实测用的 CASAL2 目录")
        _, cand = shaper.route(shaper.Shape(kind=shaper.NATIVE_DIR), path=d)
        others = [f for f in cand if f.model_id != "casal"]
        for f in others:
            self.assertFalse(f.runnable)
            self.assertIn("不是这个模型的输入", f.why_not)

    def test_asap_dat_file_routes_to_asap_not_wham(self) -> None:
        """ASAP 的 .dat 有 asap 与 wham 两个入口都能跑，但这份数据是 ASAP 的
        格式，原样跑 ASAP 才是「你的模型说了什么」；wham 是换模型重估。"""
        d = self._d("external/asap/app/app/Example")
        if not d.exists():
            import unittest as _u
            _u.skipTest("本机没有解包后的 ASAP 官方示例")
        s = shaper.detect(d)
        self.assertEqual(s.kind, shaper.ASAP_DAT, s.evidence)
        mid, cand = shaper.route(s, path=d)
        self.assertEqual(mid, "asap")
        self.assertEqual(sorted(f.model_id for f in cand), ["asap", "wham"])

    def test_tropfishr_is_a_candidate_for_length_tables(self) -> None:
        cand = shaper.fits(shaper.LENGTH_COMP)
        tf = next((f for f in cand if f.model_id == "tropfishr"), None)
        self.assertIsNotNone(tf, "体长频率表没有 tropfishr 候选")
        self.assertTrue(tf.runnable)
        self.assertFalse(tf.missing, "tropfishr 不该有必填参数")


class InputArgTest(unittest.TestCase):
    """原生输入类模型的路径必须真的送到脚本里。

    这类模型的输入不叫 catch 也不叫 data_dir，而是模型自己的旗标
    （--dat / --dir / --model-dir）。不把它拼进 extra_args，脚本会退回
    跑包内示例，产出一份「与你无关」的报告——而流程上一切正常。
    """

    def test_input_arg_is_passed_as_flag(self) -> None:
        from agent import tools
        for mid, flag in (("asap", "--dat"), ("amak", "--dir"),
                          ("gmacs", "--dir"), ("casal", "--model-dir")):
            ex = tools.load_exec()[mid]
            with self.subTest(model=mid):
                self.assertEqual((ex.get("data_entry") or {}).get("input_arg"), flag)

    def test_path_kind_counts_as_directory_so_data_dir_survives(self) -> None:
        """asap 收「一个 .dat 或装着它的目录」。归到 directory 那一支
        才能把 data_dir 透传下去；单文件仍走 catch，两条都不丢。"""
        from agent import tools
        self.assertEqual(tools.input_form(tools.load_exec()["asap"]), "directory")
        self.assertEqual(tools.input_form(tools.load_exec()["tropfishr"]), "file")


class SpatialRecordsTest(unittest.TestCase):
    """带经纬度的逐条取样记录。

    这份表的特别之处：`year,lon,lat,catch` 里 catch 也命中渔获别名，但它的
    信息是「在哪取的样」。送进渔获类模型会只读值列、扔掉坐标，
    把分层取样当成同一资源的时间序列——结论毫无意义却不报错。
    """

    def test_geo_table_is_recognised_before_catch(self) -> None:
        import tempfile, os
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         encoding="utf-8") as f:
            f.write("year,lon,lat,catch\n2001,120.5,31.2,12\n2002,121.0,31.8,9\n")
            path = f.name
        try:
            s = shaper.detect(path)
            self.assertEqual(s.kind, shaper.GEO_RECORDS, s.evidence)
            mid, cand = shaper.route(s)
            self.assertEqual(mid, "sdmtmb")
        finally:
            os.unlink(path)

    def test_plain_catch_table_is_still_catch(self) -> None:
        """没有坐标列的渔获表不能因为「加了 geo 判据」被改判。"""
        import tempfile, os
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         encoding="utf-8") as f:
            f.write("year,catch\n2001,12\n2002,9\n")
            path = f.name
        try:
            self.assertEqual(shaper.detect(path).kind, shaper.CATCH_SERIES)
        finally:
            os.unlink(path)

    def test_sdmtmb_takes_the_table_and_asks_nothing(self) -> None:
        cand = shaper.fits(shaper.GEO_RECORDS)
        sdm = next((f for f in cand if f.model_id == "sdmtmb"), None)
        self.assertIsNotNone(sdm)
        self.assertTrue(sdm.runnable)
        self.assertFalse(sdm.missing, "sdmtmb 不该有必填参数：网格与时空结构它自己定")


class CandidateHonestyTest(unittest.TestCase):
    """候选列表不能出现「能选中但根本跑不了」的条目。"""

    def test_every_candidate_has_a_user_entry(self) -> None:
        from agent import tools
        ex = tools.load_exec()
        for shape, rows in shaper.FIT_TABLE.items():
            for row in rows:
                mid = row["model_id"]
                with self.subTest(shape=shape, model=mid):
                    self.assertTrue(tools.has_user_entry(ex.get(mid) or {}),
                                    f"{mid} 出现在 {shape} 的候选里，却没有吃用户数据的入口")

    def test_required_params_are_reported(self) -> None:
        """cmsypp 的恢复力档是必填：它决定 r 的先验，换档 MSY 成倍变化。"""
        from agent import tools
        ex = tools.load_exec()["cmsypp"]
        self.assertEqual([tools._arg_key(p["arg"]) for p in tools.required_params(ex)],
                         ["resilience"])
        # 而且必须出声：缺它时脚本要明确拒绝，不能偷偷按 Medium 跑。
        self.assertTrue((ex.get("data_entry") or {}).get("param_ui"))


class ConclusionRoleTest(unittest.TestCase):
    """不产出资源结论的角色不能混进模型清单。"""

    def test_toolbox_roles_are_excluded(self) -> None:
        from agent import tools
        rows = {r["model_id"]: r for r in tools.catalog()}
        for mid in ("flr", "mizer", "ramlegacy", "ss3sim", "ssmse", "openmse"):
            with self.subTest(model=mid):
                self.assertFalse(rows[mid]["conclusion"],
                                 f"{mid} 不是评估模型，不该出现在模型清单的结论里")

    def test_assessment_models_are_kept(self) -> None:
        from agent import tools
        rows = {r["model_id"]: r for r in tools.catalog()}
        for mid in ("xsa", "sdmtmb", "cmsypp", "lbb", "r4ss"):
            with self.subTest(model=mid):
                self.assertTrue(rows[mid]["conclusion"])


if __name__ == "__main__":
    unittest.main()
