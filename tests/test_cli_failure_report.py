"""子进程以非零码退出、却一个字都没留下时，错误信息不能是空的。

实测：网页上传跑了三轮 cmsy，每轮都得到「退出码 5: 」，冒号后面什么都没有，
`agent_stdout.log` 也是空的。执行智能体拿着这条空错误连试三次，最后只能对
用户说「错误原文只有退出码 5，我无法判断成因」——这句话是对的，但用户拿不到
任何可排查的东西：不知道跑了哪条命令、不知道是启动失败还是跑挂了。

所以这里守两件事：错的时候必须说清楚「什么都没输出」，并且把实际命令留下来。
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agent import tools


class EmptyCliFailureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.csv = self.tmp / "catch.csv"
        rows = "".join(f"{y},{100 + y % 30}\n" for y in range(1990, 2020))
        self.csv.write_text("year,catch\n" + rows, encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_empty_output_still_explains_itself(self) -> None:
        fake = mock.Mock(returncode=5, stdout="", stderr="")
        with mock.patch("agent.tools.subprocess.run", return_value=fake):
            out = tools.run("cmsy", catch=str(self.csv),
                            params={"resilience": "Low"}, outdir=self.tmp / "run")
        self.assertFalse(out.ok)
        self.assertIn("退出码 5", out.error)
        self.assertIn("没有任何输出", out.error)
        self.assertNotRegex(out.error, r"退出码 5:\s*$")   # 冒号后面不能空着

    def test_command_line_is_kept_for_diagnosis(self) -> None:
        fake = mock.Mock(returncode=5, stdout="", stderr="")
        with mock.patch("agent.tools.subprocess.run", return_value=fake):
            tools.run("cmsy", catch=str(self.csv),
                      params={"resilience": "Low"}, outdir=self.tmp / "run")
        argv = (self.tmp / "run" / "cli_argv.txt")
        self.assertTrue(argv.is_file(), "没留下命令，用户没法自己复现")
        self.assertIn("assess.py", argv.read_text(encoding="utf-8"))

    def test_real_stderr_still_wins(self) -> None:
        """有真报错就照实报，不要被「没有输出」这句话盖住。"""
        fake = mock.Mock(returncode=2, stdout="", stderr="error: unrecognized arguments: --x")
        with mock.patch("agent.tools.subprocess.run", return_value=fake):
            out = tools.run("cmsy", catch=str(self.csv),
                            params={"resilience": "Low"}, outdir=self.tmp / "run2")
        self.assertIn("unrecognized arguments", out.error)
        self.assertNotIn("没有任何输出", out.error)


class SpawnBlockedTest(unittest.TestCase):
    """子进程在解释器启动之前就被终止：0 秒级、零输出、没有产物。

    实测到的样子：同一份渔获、同一条命令、同一个解释器，在服务进程的请求线程里
    0.02 秒就以退出码 5 结束、stdout/stderr 全空；把那条命令原样贴到终端里跑，
    80 秒正常出结果。命令没问题，数据没问题，环境变量也不是（已逐条比较过）。

    能在 0.02 秒里结束，说明它连 Python 都没加载完——这不是「模型跑挂了」，
    是一次瞬时的进程创建受阻（刚写过的 .py 正被安全软件扫描、文件被独占、
    进程/句柄配额占满，都会这个样子）。这类受阻通常几十毫秒后就过去了。

    所以对它的处理不是「报个空白错误让用户换模型」，而是：
    认得出这个形状、重试一次（让网页这条路自己过去），真过不去再说清楚方向。
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.csv = self.tmp / "catch.csv"
        rows = "".join(f"{y},{100 + y % 30}\n" for y in range(1990, 2020))
        self.csv.write_text("year,catch\n" + rows, encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    @staticmethod
    def _proc(rc: int, out: str = "", err: str = ""):
        return mock.Mock(returncode=rc, stdout=out, stderr=err)

    def test_transient_spawn_failure_is_retried_once(self) -> None:
        """0 秒级零输出失败要重试：不重试的话网页这条路只能让用户换模型。"""
        import time
        import json as _json

        calls: list[list[str]] = []

        def fake(argv, **kw):
            calls.append(list(argv))
            if len(calls) == 1:
                return self._proc(5)
            outdir = Path(argv[argv.index("--out") + 1])
            (outdir / "assessment.json").write_text(
                _json.dumps({"executed": {"status": "ok", "results": {},
                                          "artifact": {}, "diagnostics": {}}}),
                encoding="utf-8")
            return self._proc(0, "done")

        with mock.patch("agent.tools.subprocess.run", side_effect=fake), \
                mock.patch("agent.tools._SPAWN_RETRY_DELAY", 0):
            t0 = time.monotonic()
            out = tools.run("cmsy", catch=str(self.csv),
                            params={"resilience": "Low"}, outdir=self.tmp / "retry")
            spent = time.monotonic() - t0

        self.assertEqual(len(calls), 2, "瞬时失败没被重试，网页这条路就断了")
        self.assertTrue(out.ok, "重试成功后不该把这次失败上报给用户")
        self.assertLess(spent, 5, "重试的等待不该让用户以为卡死")

    def test_slow_failure_is_not_retried(self) -> None:
        """真跑了一段才失败的，别再赔一遍时间。"""
        import time

        calls: list[list[str]] = []

        def fake(argv, **kw):
            calls.append(list(argv))
            time.sleep(0.08)
            return self._proc(5)

        with mock.patch("agent.tools.subprocess.run", side_effect=fake), \
                mock.patch("agent.tools._SPAWN_FAST_FAIL_S", 0.05), \
                mock.patch("agent.tools._SPAWN_RETRY_DELAY", 0):
            out = tools.run("cmsy", catch=str(self.csv),
                            params={"resilience": "Low"}, outdir=self.tmp / "slow")

        self.assertEqual(len(calls), 1, "跑了很久才失败的，重试只会让用户白等")
        self.assertFalse(out.ok)

    def test_final_failure_points_at_the_start_phase(self) -> None:
        """重试也没过去时，错误信息要能指向「启动阶段被终止」，而不是一片空白。"""
        with mock.patch("agent.tools.subprocess.run", return_value=self._proc(5)), \
                mock.patch("agent.tools._SPAWN_RETRY_DELAY", 0):
            out = tools.run("cmsy", catch=str(self.csv),
                            params={"resilience": "Low"}, outdir=self.tmp / "dead")

        self.assertFalse(out.ok)
        self.assertIn("启动", out.error)
        self.assertNotRegex(out.error, r"退出码 5:\s*$")


class CleanEnvTest(unittest.TestCase):
    """子进程不能继承宿主塞进来的 PYTHONPATH。

    服务进程从宿主那里继承了

        PYTHONPATH=...\\sandbox-center-runtime-kit\\shim

    那个目录里有 `sitecustomize.py`，Python 一启动就加载它，把 `os.remove` /
    `shutil.rmtree` 之类的删文件操作全 hook 掉。跑用户的模型不该被宿主的钩子
    改变行为，所以显式给一份干净环境。

    这条**不是**「网页上 cmsy 退出码 5」的解法：剥掉之后照样复现。它只是
    把「不该传的东西传下去了」这件事收拾掉。
    """

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.csv = self.tmp / "catch.csv"
        rows = "".join(f"{y},{100 + y % 30}\n" for y in range(1990, 2020))
        self.csv.write_text("year,catch\n" + rows, encoding="utf-8")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pythonpath_is_stripped_from_child_env(self) -> None:
        seen: dict = {}
        fake = mock.Mock(returncode=0, stdout="", stderr="")

        def spy(*a, **kw):
            seen.update(kw)
            return fake

        with mock.patch.dict("os.environ", {"PYTHONPATH": r"D:\shim",
                                            "PYTHONHOME": r"D:\py"}, clear=False):
            with mock.patch("agent.tools.subprocess.run", spy):
                tools.run("cmsy", catch=str(self.csv),
                          params={"resilience": "Low"}, outdir=self.tmp / "run")
        env = seen.get("env") or {}
        self.assertNotIn("PYTHONPATH", env)
        self.assertNotIn("PYTHONHOME", env)
        # PATH 必须留着：Rscript 要靠它找
        self.assertIn("PATH", env)


if __name__ == "__main__":
    unittest.main()
