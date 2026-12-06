# -*- coding: utf-8 -*-
"""预处理层的测试：它改的是用户的数据，改错一次就没人再信它。

这几条覆盖的都是真实数据里见过的形态：GBK 编码、表头前有说明行、
「1,234」千分位、从新到旧、Excel 的 xlsx、以及「同一年出现多行」
这种必须停下来问、不能替用户求和的情况。
"""

from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path

from agent import preprocess


def _col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, rem = divmod(i - 1, 26)
        s = chr(65 + rem) + s
    return s


def _xlsx(path: Path, rows: list[list[str]]) -> None:
    sheet = ['<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/'
             'spreadsheetml/2006/main"><sheetData>']
    for ri, row in enumerate(rows, 1):
        sheet.append(f'<row r="{ri}">')
        for ci, v in enumerate(row):
            if str(v).replace("-", "").isdigit():
                sheet.append(f'<c r="{_col(ci)}{ri}"><v>{v}</v></c>')
            else:
                sheet.append(f'<c r="{_col(ci)}{ri}" t="inlineStr"><is><t>{v}</t></is></c>')
        sheet.append("</row>")
    sheet.append("</sheetData></worksheet>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml",
                   '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/'
                   'package/2006/content-types"/>')
        z.writestr("xl/worksheets/sheet1.xml", "".join(sheet))


class PreprocessTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.out = self.tmp / "out"

    def test_gbk_comments_thousands_and_descending(self) -> None:
        """GBK + 两行注释 + 中文带单位表头 + 千分位 + 倒序：一次全都要修对。"""
        raw = ("# 数据来源：某公司年报\n"
               "# 单位：吨\n"
               "年份,渔获量（吨）\n"
               "2015,\"1,234\"\n"
               "2014,\"1,100\"\n"
               "2013,980\n")
        src = self.tmp / "gbk.csv"
        src.write_bytes(raw.encode("gbk"))
        before = src.read_bytes()

        res = preprocess.normalize(src, self.out, role_hint="catch")

        self.assertTrue(res.ok, res.blocking)
        self.assertEqual(res.role, "catch")
        self.assertEqual(res.n_rows, 3)
        self.assertEqual(res.years, (2013, 2015))
        text = Path(res.path).read_text(encoding="utf-8-sig")
        self.assertIn("year,catch", text)
        self.assertIn("2015,1234", text)          # 千分位被剥掉
        self.assertLess(text.index("2013"), text.index("2015"))   # 升序
        joined = "；".join(res.changes)
        for frag in ("gb18030", "表头", "升序"):
            self.assertIn(frag, joined)
        # 原文件一个字节都不能动
        self.assertEqual(src.read_bytes(), before)
        self.assertNotEqual(str(res.path), str(src))

    def test_xlsx_first_sheet_only(self) -> None:
        src = self.tmp / "渔获.xlsx"
        _xlsx(src, [["year", "catch"], ["2010", "1000"], ["2011", "1200"]])
        res = preprocess.normalize(src, self.out, role_hint="catch")
        self.assertTrue(res.ok, res.blocking)
        self.assertEqual(res.n_rows, 2)
        self.assertIn("Excel", "；".join(res.changes))

    def test_broken_xlsx_reports_instead_of_raising(self) -> None:
        src = self.tmp / "坏.xlsx"
        src.write_bytes(b"not a zip at all")
        res = preprocess.normalize(src, self.out, role_hint="catch")
        self.assertFalse(res.ok)
        self.assertTrue(res.blocking)

    def test_duplicate_years_are_not_summed(self) -> None:
        """同年多行＝多物种/多船队，求和是业务口径，不能替用户决定。"""
        src = self.tmp / "dup.csv"
        src.write_text("year,catch\n2010,10\n2010,20\n2011,30\n", encoding="utf-8")
        res = preprocess.normalize(src, self.out, role_hint="catch")
        self.assertFalse(res.ok)
        self.assertIn("多行", "；".join(res.blocking))
        self.assertIsNone(res.path)

    def test_age_table_may_repeat_years(self) -> None:
        """年龄组成是长表，同一年多个年龄是正常的——不能当成重复年份拒掉。"""
        src = self.tmp / "age.csv"
        src.write_text("year,age,count\n2011,3,9\n2010,4,25\n2010,3,12\n", encoding="utf-8")
        res = preprocess.normalize(src, self.out)
        self.assertTrue(res.ok, res.blocking)
        self.assertEqual(res.role, "age")
        rows = Path(res.path).read_text(encoding="utf-8-sig").splitlines()
        self.assertEqual(rows[0], "year,age,count")
        self.assertEqual(rows[1:], ["2010,3,12", "2010,4,25", "2011,3,9"])

    def test_index_role_selfchecks_as_index(self) -> None:
        src = self.tmp / "cpue.csv"
        src.write_text("年度,单位努力渔获量\n2010,1.2\n2011,1.5\n2012,1.1\n", encoding="utf-8")
        res = preprocess.normalize(src, self.out)
        self.assertTrue(res.ok, res.blocking)
        self.assertEqual(res.role, "index")
        self.assertEqual(Path(res.path).read_text(encoding="utf-8-sig").splitlines()[0], "year,index")

    def test_comment_line_containing_统计年_is_not_header(self) -> None:
        """注释里的「统计年鉴」不能把真表头顶掉。

        这是「统计年鉴」这个词的经典陷阱：`_looks_like_header` 认「统计年」
        三个字做年份列名，而注释行「# 数据来源：2023 年统计年鉴」恰好含它。
        真表头在下一行，单看内容是认不出来的——只能靠「注释行不是表头」
        和「表头至少两列」两条格式事实。
        """
        raw = ("# 黄海某渔业资源调查  内部资料\n"
               "# 数据来源：2023 年统计年鉴（表 3-2）\n"
               "统计年,渔获量,备注\n"
               "（年）,（吨）,\n"
               "2020,\"12,400\",\n"
               "2019,\"11,900\",\n"
               "合计,\"24,300\",\n")
        src = self.tmp / "年鉴.csv"
        src.write_bytes(raw.encode("gbk"))

        res = preprocess.normalize_with_retry(src, self.out, role_hint="catch")

        self.assertTrue(res.ok, res.blocking)
        self.assertEqual(res.n_rows, 2)          # 单位行与合计行都不算
        self.assertEqual(res.years, (2019, 2020))
        text = Path(res.path).read_text(encoding="utf-8-sig")
        self.assertIn("2020,12400", text)

    def test_header_candidates_take_last_one(self) -> None:
        """说明行在前、真表头在后：取最后一条候选，不取第一个。

        两行都像表头（都含「年份」），取第一个会拿到「表 1 年份：2020」，
        后面整张表按一行表头解析，数据区全军覆没。
        """
        raw = ("表 1 年份与鱼类组成,单位,备注\n"
               "年份,渔获量\n"
               "2019,100\n"
               "2020,120\n")
        src = self.tmp / "两行像表头.csv"
        src.write_text(raw, encoding="utf-8")
        res = preprocess.normalize(src, self.out, role_hint="catch")
        self.assertTrue(res.ok, res.blocking)
        self.assertEqual(res.n_rows, 2)

    def test_missing_year_column_says_what_it_saw(self) -> None:
        src = self.tmp / "无年份.csv"
        src.write_text("站点,数量\nA,10\n", encoding="utf-8")
        res = preprocess.normalize(src, self.out)
        self.assertFalse(res.ok)
        self.assertIn("年份", "；".join(res.blocking))

    def test_unsupported_suffix_refused(self) -> None:
        src = self.tmp / "data.pdf"
        src.write_bytes(b"%PDF-1.4")
        res = preprocess.normalize(src, self.out)
        self.assertFalse(res.ok)
        self.assertIn("不支持", "；".join(res.blocking))


if __name__ == "__main__":
    unittest.main()
