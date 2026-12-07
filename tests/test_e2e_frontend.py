# -*- coding: utf-8 -*-
"""浏览器端全链路测试：真开 Chromium、真起服务、真发消息。

test_frontend_entry.py 用替身验证了后端派发，但网页自己有没有把数据传下去、
标签有没有自相矛盾、折叠块有没有生效，只有真跑浏览器才知道。此前这些
全靠手工截图核对，改一次前端就得人盯一次，这里固化下来。

运行：
    python -m unittest tests.test_e2e_frontend -v
    E2E_FAST=1 python -m unittest tests.test_e2e_frontend -v   # 只跑不依赖服务的静态断言
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
A = ROOT / "tests" / "artifacts"
FILES = [str(A / "rceattle_catch_pollock.csv"),
         str(A / "rceattle_index_pollock.csv"),
         str(A / "rceattle_comp_pollock.csv")]
FAST = os.environ.get("E2E_FAST") == "1"


def _has_playwright() -> bool:
    """缺依赖要报「跳过」，不能报「错误」。

    这条用例集合此前在没装 playwright 的机器上会以 7 个 ERROR 的形式出现：
    setUpClass 里一句 import 就炸，看起来像代码坏了，实际是环境没备。
    与本仓其它用例（缺 R、缺 ASPIC、缺示例数据）一致，环境不到位就跳过并写清
    怎么补，否则「红灯」会失去含义——真有 bug 时没人分得清它与缺包。
    """
    try:
        import playwright.sync_api  # noqa: F401
    except Exception:
        return False
    return True


HAVE_PLAYWRIGHT = _has_playwright()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_ready(url: str, seconds: float = 30) -> bool:
    import urllib.request
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


class StaticAssetTest(unittest.TestCase):
    """不需要起服务的静态断言，Fast 模式也跑。"""

    def test_chat_html_js_parses(self) -> None:
        """前端 JS 有语法错时整页交互全死，并且服务端测试一条都发现不了。"""
        import shutil

        if not shutil.which("node"):
            self.skipTest("环境里没有 node，跳过 JS 语法检查")
        html = (ROOT / "agent" / "static" / "chat.html").read_text(encoding="utf-8")
        blocks = re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)
        self.assertTrue(blocks, "chat.html 里没有 script 块")
        with temp_js("\n".join(blocks)) as p:
            r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_catalog_js_parses(self) -> None:
        import shutil

        if not shutil.which("node"):
            self.skipTest("环境里没有 node，跳过 JS 语法检查")
        p = ROOT / "web" / "static" / "app.js"
        r = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_dead_filters_are_gone(self) -> None:
        """「能吃我的数据 / 还没接我的数据」在 25 个模型全接上后已经归零。

        只看用户可见的按钮：代码注释里保留「为什么换掉它」是有价值的，
        不能把注释里的历史术语也当成界面上的死组件。
        """
        html = (ROOT / "agent" / "static" / "chat.html").read_text(encoding="utf-8")
        filters = re.search(r'<div class="filters" id="mFilters">(.*?)</div>', html, re.S)
        self.assertIsNotNone(filters)
        labels = re.findall(r"<button[^>]*>(.*?)</button>", filters.group(1), re.S)
        for dead in ("能吃我的数据", "还没接我的数据"):
            self.assertNotIn(dead, labels)
        self.assertIn("表格", labels)
        self.assertIn("模型目录", labels)


class temp_js:
    def __init__(self, text: str) -> None:
        import tempfile

        self._tmp = tempfile.NamedTemporaryFile(suffix=".js", mode="w",
                                                encoding="utf-8", delete=False)
        self._tmp.write(text)
        self._tmp.close()

    def __enter__(self) -> Path:
        return Path(self._tmp.name)

    def __exit__(self, *args) -> None:
        Path(self._tmp.name).unlink(missing_ok=True)


@unittest.skipIf(FAST, "E2E_FAST=1：跳过浏览器测试")
@unittest.skipUnless(HAVE_PLAYWRIGHT, "缺 playwright：pip install playwright && playwright install chromium")
class BrowserFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright

        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}/"
        cls.proc = subprocess.Popen(
            # 浏览器回归测的是界面，不是决策路径。智能体模式会调 LLM 并真跑模型，
            # 放在这里会让 UI 测试依赖网络与几十秒的模型时间；智能体链路由
            # tests/test_agents.py 单独覆盖。
            [sys.executable, "-m", "agent.chat", "--serve", "--rules",
             "--port", str(cls.port)],
            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not _wait_ready(cls.base):
            cls.proc.terminate()
            raise RuntimeError("工作台服务没起来")
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as exc:  # 包在、浏览器没下
            cls.pw.stop()
            cls.proc.terminate()
            raise unittest.SkipTest(
                f"playwright 在，但 Chromium 起不来（{type(exc).__name__}）："
                "先跑 playwright install chromium") from exc

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.pw.stop()
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def _page(self):
        pg = self.browser.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(self.base, wait_until="networkidle")
        pg.wait_for_timeout(600)
        return pg

    def _ask(self, pg, text: str, timeout_s: int = 90) -> str:
        # 必须在按回车**之前**记数：网页收到消息后 1 秒内就把「用户 + 正在整理」
        # 两条都加上了，事后记数会把起点记成 2，于是永远等不到「新增」。
        before = pg.eval_on_selector_all(".msg", "e => e.length")
        pg.fill("#ta", text)
        pg.press("#ta", "Enter")
        deadline = time.monotonic() + timeout_s
        last = ""
        stable = 0
        while time.monotonic() < deadline:
            pg.wait_for_timeout(700)
            if pg.eval_on_selector_all(".msg", "e => e.length") <= before:
                continue
            cur = pg.inner_text(".msg:last-child")
            # 「正在整理数据…」是占位气泡，不是结论。等它换成真回复并稳定下来。
            if any(k in cur for k in ("正在", "读取中", "执行中")):
                stable = 0
                continue
            if cur and cur == last:
                stable += 1
                if stable >= 2:
                    return cur
            else:
                stable = 0
            last = cur
        raise AssertionError(f"等不到回复：{text[:40]}")

    def test_home_loads_model_library(self) -> None:
        pg = self._page()
        try:
            count = pg.inner_text("#mCount")
            self.assertRegex(count, r"\d+")
            self.assertGreater(pg.eval_on_selector_all(".mitem", "e => e.length"), 20)
        finally:
            pg.close()

    def test_filter_and_empty_search(self) -> None:
        pg = self._page()
        try:
            pg.click('#mFilters button[data-f="dir"]')
            pg.wait_for_timeout(250)
            n_dir = pg.eval_on_selector_all(".mitem", "e => e.length")
            self.assertGreater(n_dir, 0)
            pg.click('#mFilters button[data-f="all"]')
            n_all = pg.eval_on_selector_all(".mitem", "e => e.length")
            self.assertGreater(n_all, n_dir)

            pg.fill("#mSearch", "zzzznotamodel")
            pg.wait_for_timeout(250)
            txt = pg.inner_text("#mList")
            self.assertIn("没有匹配的模型", txt)
        finally:
            pg.close()

    def test_click_model_selects_without_sending(self) -> None:
        pg = self._page()
        try:
            pg.click('.mitem[data-id="spict"]')
            pg.wait_for_timeout(300)
            active = pg.eval_on_selector_all(".mitem.active", "e => e.map(x => x.dataset.id)")
            self.assertIn("spict", active)
            self.assertIn("spict", pg.input_value("#ta"))
            self.assertEqual(pg.eval_on_selector_all(".msg", "e => e.length"), 0)
        finally:
            pg.close()

    def test_click_tool_sends_immediately(self) -> None:
        pg = self._page()
        try:
            pg.click('.mitem[data-id="mizer"]')
            pg.wait_for_timeout(1200)
            self.assertGreater(pg.eval_on_selector_all(".msg", "e => e.length"), 0)
        finally:
            pg.close()

    def test_missing_param_says_missing_and_shows_no_diagnosis(self) -> None:
        """推不出来的参数要如实说「还缺」，且不能渲染成「诊断通过」。

        原先用 xsa 测，只要不填 M 就会说「还缺」。现在 M 能从年龄表的最大年龄
        推出来，这条路不再是「缺参数」的场景——用它测就变成测「自动推断能否跑通」，
        而那条由 test_defaults.py 管。这里换成 mlz：它要的 Linf/K/t0 只能来自
        生长研究，从数据里推不出来，才是真正「必须问用户」的那一类。
        """
        pg = self._page()
        try:
            pg.set_input_files("#fileIn", [str(A / "mlz_mean_length_demo.csv")])
            pg.wait_for_timeout(500)
            pg.click('.mitem[data-id="mlz"]')
            pg.wait_for_timeout(300)
            text = self._ask(pg, pg.input_value("#ta") or "跑一下 mlz")
            self.assertIn("还缺", text)
            tags = pg.eval_on_selector_all(".msg:last-child .tag",
                                            "e => e.map(x => x.textContent)")
            self.assertFalse(any("诊断通过" in t for t in tags), tags)
        finally:
            pg.close()

    def test_unusable_result_collapses_metrics(self) -> None:
        pg = self._page()
        try:
            pg.set_input_files("#fileIn", FILES)
            pg.wait_for_timeout(500)
            # rceattle 是这套里最慢的一个：60 轮迭代 + 单物种年龄结构，
            # 实测 100 秒上下（模板鱼参数下更慢）。90 秒的上限会把「慢」误报成
            # 「没回复」，所以这条单独放宽。
            text = self._ask(pg, "跑一下 rceattle", timeout_s=240)
            self.assertIn("不能用", text)
            details = pg.eval_on_selector_all(".msg:last-child details", "e => e.length")
            self.assertGreater(details, 0, "诊断没过时关键量要收进 details")
            open_state = pg.eval_on_selector_all(".msg:last-child details",
                                                  "e => e.map(x => x.open)")
            self.assertFalse(any(open_state), "折叠块默认该是收起的")
            tags = pg.eval_on_selector_all(".msg:last-child .tag",
                                            "e => e.map(x => x.textContent)")
            self.assertTrue(any("数不可用" in t for t in tags), tags)
        finally:
            pg.close()

    def test_usable_result_shows_metrics_openly(self) -> None:
        """可引用时关键量直接摆出来，不折叠。

        用 jabba 而不是 xsa：这套 fixture 的第三张表是 `year,age,n`，n 是采样
        计数，按年龄组成用（见 needs._age_items）；xsa 要的是年龄别**渔获量**，
        它的列值该叫 catch。拿采样计数去喂 VPA，绝对量级会差几个数量级且不报错
        —— 这条测试原本就依赖那个错觉，所以换成只要渔获+指数的 jabba。
        """
        pg = self._page()
        try:
            pg.set_input_files("#fileIn", FILES)
            pg.wait_for_timeout(500)
            pg.click('.mitem[data-id="jabba"]')
            pg.wait_for_timeout(300)
            self._ask(pg, pg.input_value("#ta") or "跑一下 jabba", timeout_s=240)
            pg.wait_for_timeout(600)
            cards = pg.eval_on_selector_all(".msg:last-child .metrics > .metric",
                                             "e => e.length")
            self.assertGreater(cards, 0, "可引用时关键量要直接摆出来")
            tags = pg.eval_on_selector_all(".msg:last-child .tag",
                                            "e => e.map(x => x.textContent)")
            self.assertTrue(any("诊断通过" in t for t in tags), tags)
        finally:
            pg.close()


@unittest.skipIf(FAST, "E2E_FAST=1：跳过浏览器测试")
@unittest.skipUnless(HAVE_PLAYWRIGHT, "缺 playwright：pip install playwright && playwright install chromium")
class CatalogPageFlowTest(unittest.TestCase):
    """模型库页面（web.server），与上面的聊天页（agent.chat）是两个服务。

    「来源」段只存在于这一页。曾经 catalog 返回字典、页面却对它调 .map()，
    两边各自看都正常：接口没报错，页面没空白，只是那一段永远不出现。
    """

    @classmethod
    def setUpClass(cls) -> None:
        from playwright.sync_api import sync_playwright

        cls.port = _free_port()
        cls.base = f"http://127.0.0.1:{cls.port}/"
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "web.server", "--port", str(cls.port)],
            cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not _wait_ready(cls.base):
            cls.proc.terminate()
            raise RuntimeError("模型库服务没起来")
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as exc:  # 包在、浏览器没下
            cls.pw.stop()
            cls.proc.terminate()
            raise unittest.SkipTest(
                f"playwright 在，但 Chromium 起不来（{type(exc).__name__}）："
                "先跑 playwright install chromium") from exc

    @classmethod
    def tearDownClass(cls) -> None:
        cls.browser.close()
        cls.pw.stop()
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.proc.kill()

    def _open(self, model_id: str):
        pg = self.browser.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(self.base + "#/models", wait_until="networkidle")
        pg.wait_for_selector(f'.mcard[data-id="{model_id}"]', timeout=10000)
        pg.click(f'.mcard[data-id="{model_id}"]')
        pg.wait_for_selector("#drawerBody .d-sec", timeout=8000)
        pg.wait_for_timeout(400)
        return pg

    def test_drawer_shows_where_the_model_came_from(self) -> None:
        pg = self._open("spict")
        try:
            txt = pg.inner_text("#drawerBody")
            self.assertIn("来源", txt)
            self.assertIn("代码仓库", txt)
            self.assertIn("项目主页", txt)
            self.assertIn("github.com/DTUAqua/spict", txt)
            self.assertIn("来源状态", txt)
            self.assertIn("本站文档", txt)
            # 本地路径不能渲染成可点链接——点了会 404。
            hrefs = pg.eval_on_selector_all(
                "#drawerBody a", "e => e.map(x => x.getAttribute('href'))")
            self.assertTrue(all(h and h.startswith("http") for h in hrefs), hrefs)
        finally:
            pg.close()

    def test_unread_docs_say_so_on_screen(self) -> None:
        pg = self._open("vast")
        try:
            txt = pg.inner_text("#drawerBody")
            self.assertIn("正文未读", txt,
                          "docs_read: false 没在界面上说出来，读者会把入口当成已核")
        finally:
            pg.close()


if __name__ == "__main__":
    unittest.main()
