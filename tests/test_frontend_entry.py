# -*- coding: utf-8 -*-
"""前端对话能不能真调用「吃用户数据」的那批模型。

这一层以前是断的，且断在三个互不相干的地方，症状却很像同一个：
网页里说「跑一下 lbspr」→ 报「找不到 catch 列」；补上 catch 列 → 报
「缺必需参数」；参数栏填了 → 还是「缺必需参数」。而命令行一行
`python models/lbspr/reference/run_lbsp_from_csv.py ...` 就能跑。

三处断点：
  1. 接待层：只要给了文件就判成 assess（渔获评估），体长表被送进渔获体检。
  2. 参数收口：白名单用 assess.py 的 argparse 名单，模型自己的 --linf 被丢。
  3. 执行层：不传 data_dir，目录类模型（r4ss/sam/wham）拿不到输入。

这份测试逐个钉住，且不真跑模型：执行层用替身记录「收到什么」。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from agent import tools
from agent.contracts import Outcome
from agent.orchestrator import Orchestrator

ROOT = Path(__file__).resolve().parents[1]
CATCH = str(ROOT / "data" / "catch_ices.csv")
# 体长频率表：必须是一个「不是渔获表」的真文件，否则测的就不是分派逻辑。
LENGTH = str(ROOT / "tests" / "artifacts" / "length_demo.csv")


def _make_length_csv() -> str:
    p = ROOT / "tests" / "artifacts" / "length_demo.csv"
    if not p.exists():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            "year,length_mm,count\n"
            + "\n".join(f"{y},{L},{n}"
                        for y in (2018, 2019, 2020)
                        for L, n in ((300, 12), (320, 30), (340, 44), (360, 18)))
            + "\n",
            encoding="utf-8",
        )
    return str(p)


class Capture:
    """替身执行器：只记录 tools.run 收到什么，不真跑。"""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, model_id, **kw):
        self.calls.append({"model_id": model_id, **kw})
        return Outcome(ok=True, model_id=model_id, seconds=0.1,
                       result_kind="stock_assessment",
                       headline=[{"name": "x", "name_zh": "占位", "value": 1.0,
                                  "lo": 0.5, "hi": 1.5, "unit": "ratio"}])


class FrontendDispatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.o = Orchestrator()
        self.cap = Capture()
        self._real_run = tools.run
        tools.run = self.cap          # orchestrator 通过模块属性调用，替身生效

    def tearDown(self) -> None:
        tools.run = self._real_run

    def test_named_length_model_does_not_go_through_catch_check(self) -> None:
        """点名 lbspr + 体长表 → run_one，不是 assess。

        走 assess 的后果不只是「报错」：预处理会把 year,length_mm,count 改写成
        year,catch（实测产物 `2005,900`），模型照常收敛，数是假的。
        """
        t = self.o.handle("跑一下 lbspr", files={"catch": _make_length_csv()},
                          params={"model_id": "lbspr", "linf": 40, "mk": 1.5,
                                  "l50": 30, "l95": 33, "unit": "mm"},
                          write_report=False)
        self.assertEqual(t.ask.kind, "run_one")
        self.assertNotIn("catch 列", t.reply or "")
        self.assertEqual(t.preprocess, None)          # 没有做渔获改写
        self.assertEqual(self.cap.calls[0]["model_id"], "lbspr")

    def test_model_params_reach_the_runner(self) -> None:
        """参数收口按模型白名单，不按 assess.py 的 argparse 名单。"""
        self.o.handle("跑一下 lbspr", files={"catch": _make_length_csv()},
                      params={"model_id": "lbspr", "linf": 40, "mk": 1.5,
                              "l50": 30, "l95": 33, "unit": "mm"},
                      write_report=False)
        params = self.cap.calls[0]["params"]
        for k, v in (("linf", 40), ("mk", 1.5), ("l50", 30), ("l95", 33),
                     ("unit", "mm")):
            self.assertEqual(params.get(k), v, f"{k} 被丢在接待层了")

    def test_directory_model_gets_data_dir(self) -> None:
        """r4ss 的输入是目录：要作为 data_dir 传下去，不能塞进 catch。"""
        d = str(ROOT / "external" / "SPoRC" / "dev" / "dev_data" / "goapcod")
        if not Path(d).exists():
            self.skipTest("goapcod 示例目录不在本机")
        self.o.handle("跑一下 r4ss", params={"model_id": "r4ss", "data_dir": d},
                      write_report=False)
        call = self.cap.calls[0]
        self.assertEqual(call["model_id"], "r4ss")
        self.assertEqual(Path(call["data_dir"]).name, "goapcod")
        self.assertIsNone(call["catch"])

    def test_catch_csv_model_does_not_get_data_dir(self) -> None:
        """反过来：渔获 CSV 模型不能收到 data_dir。

        收到就会改用目录里的文件、把用户给的那份 CSV 丢在一边——一份无关的
        评估，报告上却写着用户的资源名。
        """
        d = str(ROOT / "data")
        self.o.handle("看看状态", files={"catch": CATCH},
                      params={"resilience": "Low", "data_dir": d},
                      write_report=False)
        self.assertIsNone(self.cap.calls[0].get("data_dir"))

    def test_missing_required_params_are_named_not_crashed(self) -> None:
        """缺参数要说「缺哪几项」，且不许启动模型。"""
        r = self._real_run("lbspr", catch=_make_length_csv(),
                           outdir=ROOT / ".scratch" / "probe_need", timeout_s=5)
        self.assertFalse(r.ok)
        self.assertTrue(r.need, "缺参数时必须给出 need 列表，否则前端只能猜")
        names = {tools._arg_key(x["arg"]) for x in r.need}
        self.assertIn("linf", names)


class MissingParamsReplyTest(unittest.TestCase):
    """缺参数时的答复：这是最容易被写成「模型跑挂了」的一处。

    真实执行器（不打替身）——它只做前置校验、不启动脚本，所以很便宜。
    """

    def test_reply_lists_missing_inputs(self) -> None:
        """推不出来的参数要逐项列出，且不许启动模型。

        改用 mlz 而不是 lbspr：lbspr 的 Linf/L50/L95 现在能从体长表推出来，
        已经不走「缺参数」这条分支了（那条由 tests/test_defaults.py 守）。
        mlz 要的 Linf/K/t0 只能来自生长研究——只有年均体长时推不出来，
        才是真正「必须问用户」的那一类。
        """
        o = Orchestrator()
        t = o.handle("跑一下 mlz",
                     files={"catch": str(ROOT / "tests" / "artifacts"
                                         / "mlz_mean_length_demo.csv")},
                     params={"model_id": "mlz"}, write_report=False)
        self.assertIn("缺", t.reply or "")
        self.assertIn("--linf", t.reply or "")
        self.assertIn("没有启动模型", t.reply or "")


class DeclaredFormConsistencyTest(unittest.TestCase):
    """manifest 里的参数表单必须与执行层的白名单对齐。

    不对齐的症状是「表单画了、填了、被丢了」——用户以为用了自己的 Linf，
    模型用的是脚本内默认值，报告上看不出区别。
    """

    def test_every_form_field_is_accepted_by_executor(self) -> None:
        for mid, ex in tools.load_exec().items():
            allowed = tools.allowed_params(ex)
            for item in tools.param_ui(ex):
                with self.subTest(model=mid, arg=item["arg"]):
                    self.assertIn(tools._arg_key(item["arg"]), allowed)

    def test_required_fields_are_declared_for_known_models(self) -> None:
        ex = tools.load_exec()
        self.assertTrue(tools.required_params(ex["lbspr"]))
        self.assertTrue(tools.required_params(ex["mlz"]))
        # fishbase 缺 species 时会静默退回 Gadus morhua，必须当必填拦住
        self.assertIn("species",
                      {tools._arg_key(x["arg"]) for x in tools.required_params(ex["fishbase_fishlife"])})

    def test_payload_carries_form_for_frontend(self) -> None:
        from agent.chat import _models_payload

        rows = {r["model_id"]: r for r in _models_payload()["rows"]}
        self.assertIn("param_ui", rows["lbspr"])
        self.assertEqual(rows["r4ss"]["input_form"], "directory")
        self.assertEqual(rows["lbspr"]["input_form"], "file")
        self.assertIn("linf", rows["lbspr"]["required_args"])


class PreprocessGuardTest(unittest.TestCase):
    def test_normalize_is_skipped_for_length_models(self) -> None:
        o = Orchestrator()
        called: list[str] = []
        real = o._normalize_inputs

        def spy(turn, *, force=False):
            called.append(turn.ask.model_id or "auto")
            return real(turn, force=force)

        o._normalize_inputs = spy       # type: ignore[assignment]
        tools_run = tools.run
        tools.run = lambda mid, **kw: Outcome(ok=True, model_id=mid, seconds=0.0)
        try:
            o.handle("跑一下 mlz", files={"catch": _make_length_csv()},
                     params={"model_id": "mlz", "linf": 40, "k": 0.3, "t0": 0},
                     write_report=False)
        finally:
            tools.run = tools_run
        self.assertEqual(called, [], "体长模型不该走渔获预处理")


if __name__ == "__main__":
    unittest.main()
