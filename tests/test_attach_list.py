"""网页上传把多张表挂在 `files["attach"]`（**列表**）上，而编排层把它当单个路径用。

网页那条路 `chat._upload` 落下文件后写 `files["attach"] = [p1, p2, ...]`，命令行那条
路从来没有这个键。于是 `_normalize` 里 `attach[0]` 拿到的是整个列表，接着
`preprocess.model_ready(路径)` 收到 list，抛

    TypeError: argument should be a str or an os.PathLike object where
    __fspath__ returns a str, not 'list'

用户看到的是「内部异常，已中止。这类错误通常意味着编排层有 bug」——而它确实是
编排层的 bug：同一条链路，命令行能跑完，网页上传必崩。

这不是「少整理一份表」的小事：`_normalize` 抛异常，这一轮直接中止，后面选型、
执行一步都没走。所以判据是「上传路径不崩」，不是「整理得对不对」。
"""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from agent.agents.base import State
from agent.agents.runtime import AgentRuntime


class AttachListTest(unittest.TestCase):
    def setUp(self) -> None:
        self.rt = AgentRuntime()
        self.tmp = Path(tempfile.mkdtemp())
        clean = ["year,catch"] + [f"{y},{900 + y % 40}" for y in range(2009, 2021)]
        (self.tmp / "catch.csv").write_text("\n".join(clean) + "\n", encoding="utf-8")
        self.catch = str(self.tmp / "catch.csv")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_attach_as_list_does_not_crash_normalize(self) -> None:
        """网页上传的形状：attach 是列表，catch 也已按内容认出来。"""
        st = State(user_text="x", files={"catch": self.catch, "attach": [self.catch]})
        self.rt._normalize(st)                      # 旧代码在这里 TypeError
        self.assertEqual(st.files["catch"], self.catch)
        # 附件被整理出来的 comp 必须是路径字符串，不能是把整个列表塞回去
        comp = st.files.get("comp")
        self.assertTrue(comp is None or isinstance(comp, str), comp)

    def test_messy_attachment_becomes_comp(self) -> None:
        """附件里那张脏年龄表要整理成 comp，主表不能被顶替。"""
        messy = self.tmp / "年龄.csv"
        messy.write_text("统计年,年龄(龄),尾数\n2020,1,1204\n2020,2,2133\n",
                         encoding="gbk")
        st = State(user_text="x",
                   files={"catch": self.catch, "attach": [str(messy), self.catch]})
        self.rt._normalize(st)
        comp = st.files.get("comp")
        self.assertIsInstance(comp, str)
        self.assertTrue(Path(comp).is_file())
        self.assertEqual(Path(comp).read_text(encoding="utf-8-sig").splitlines()[0],
                         "year,age,count")
        self.assertEqual(st.files["catch"], self.catch)

    def test_attach_holding_the_main_table_is_not_treated_as_composition(self) -> None:
        """附件里的那张就是渔获表本身，不能再当年龄组成表整理一遍。

        网页上传时 `attach` 装的是**全部**附件，主表也在里面。整理环节按
        「attach 的第一张 = 组成表」取，于是同一份 `year,catch` 被当成年龄表，
        报「年龄组成表需要年龄+数量两列」——报告里出现一条
        `normalize_failed`，用户看到的是「catch.csv 自动整理没成功」，
        可那张表本来就是干净的。更糟的是编排层据此认为数据有问题，
        整轮的执行条件被带偏。
        """
        st = State(user_text="x", files={"catch": self.catch, "attach": [self.catch]})
        self.rt._normalize(st)
        bad = [r for r in st.normalized if not r.get("ok")]
        self.assertEqual(bad, [], f"把渔获表当组成表了：{bad}")
        self.assertIsNone(st.files.get("comp"))

    def test_attach_as_plain_string_still_works(self) -> None:
        """老的单附件形状（attach 是字符串）不能被改坏。"""
        messy = self.tmp / "messy.csv"
        messy.write_text("统计年,年龄(龄),尾数\n2020,1,1204\n2020,2,2133\n",
                         encoding="gbk")
        st = State(user_text="x", files={"catch": self.catch, "attach": str(messy)})
        self.rt._normalize(st)
        self.assertNotEqual(st.files.get("comp"), str(messy))
        self.assertTrue(Path(st.files["comp"]).is_file())


class SameDataTest(unittest.TestCase):
    """追问轮的判据是「数据有没有换」，不是「files 这个 dict 像不像」。

    网页上传那条路 `files` 长这样：`{"catch": "p.csv", "attach": ["p.csv"]}`；
    会话把上一轮收进 `self.files` 时只留下角色键，下一轮变成 `{"catch": "p.csv"}`。
    两边比对整个 dict 必然不等，于是每一句追问都被判成「你换了新数据」，
    上一轮选定的模型直接丢掉：实测第二轮回「低」，它没有接着 cmsy 跑，
    而是重新选到 dbsra，再要五个先验——用户明明已经说清了。
    """

    def test_attach_shape_does_not_make_it_new_data(self) -> None:
        from agent.agents.runtime import _same_data

        self.assertTrue(_same_data({"catch": "a.csv", "attach": ["a.csv"]},
                                   {"catch": "a.csv"}))
        self.assertTrue(_same_data({"catch": "a.csv"},
                                   {"catch": "a.csv", "attach": ["a.csv"]}))
        # 整理产物把 catch 换成了另一个路径时，两边都换过才叫一致
        self.assertTrue(_same_data({"catch": "norm/a.csv", "attach": ["a.csv"]},
                                   {"catch": "norm/a.csv"}))

    def test_different_catch_is_new_data(self) -> None:
        from agent.agents.runtime import _same_data

        self.assertFalse(_same_data({"catch": "b.csv"}, {"catch": "a.csv"}))

    def test_different_attachment_is_new_data(self) -> None:
        """换了附件就是换了数据。附件里可能装着体长或年龄组成，不能当没变。"""
        from agent.agents.runtime import _same_data

        self.assertFalse(_same_data({"catch": "a.csv", "attach": ["x.csv"]},
                                    {"catch": "a.csv", "attach": ["y.csv"]}))

    def test_no_files_on_one_side_is_resume(self) -> None:
        """命令行追问不带文件，这时沿用上一轮是默认行为，不该判成新数据。"""
        from agent.agents.runtime import _same_data

        self.assertTrue(_same_data({}, {"catch": "a.csv"}))


class SaveOneTest(unittest.TestCase):
    """同一份表，传两次，应该落在同一个路径上。

    原来按「时间戳目录 + 原文件名」落盘，每次上传都是一条新路径。后果不是
    多占几 MB，而是同一份数据在系统眼里变了：上一轮的 catch 是
    `uploads/20261207-113000/catch.csv`，这一轮是 `uploads/20261207-114500/catch.csv`，
    追问轮据此判定「你换了数据」，把选好的模型和已定的先验全丢掉。
    文件身份应该由内容决定，不该由上传的先后决定。
    """

    DATA = "year,catch\n2020,100\n2021,120\n"

    def setUp(self) -> None:
        from agent import chat as chat_mod

        self.chat = chat_mod
        self.tmp = Path(tempfile.mkdtemp())
        self._orig = chat_mod.UPLOADS
        chat_mod.UPLOADS = self.tmp
        self.h = object.__new__(chat_mod.Handler)   # 只要方法，不要起 HTTP

    def tearDown(self) -> None:
        self.chat.UPLOADS = self._orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_same_content_twice_lands_on_same_path(self) -> None:
        a = self.h._save_one({"name": "catch.csv", "content": self.DATA},
                             "20261207-113000", 0)
        b = self.h._save_one({"name": "catch.csv", "content": self.DATA},
                             "20261207-114500", 0)
        self.assertEqual(a, b)
        self.assertTrue(Path(a).is_file())

    def test_different_content_same_name_is_kept_apart(self) -> None:
        """同名不同内容不能互相覆盖——那是用户换了一份表，两份都得留。"""
        a = self.h._save_one({"name": "catch.csv", "content": self.DATA}, "s1", 0)
        b = self.h._save_one({"name": "catch.csv",
                              "content": "year,catch\n2020,999\n"}, "s2", 0)
        self.assertNotEqual(a, b)
        self.assertEqual(Path(a).read_text(encoding="utf-8"), self.DATA)
        self.assertIn("999", Path(b).read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
