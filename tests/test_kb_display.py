#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""知识库视图的四张展示表必须覆盖全部「可用性分桶」。

这组测试的由来是一次真实事故：2026-11-30 给台账加了 `dropped` 之后，
档位表里 T2 显示 3 可跑 + 1 卡住 + 3 已弃 = 7 条，但那一档实际有 9 条
——`param_module` 那 2 条从来没有进过档位表。表格照样打印，没有任何报错，
只是各列加起来不等于总数。这种错最难被发现：读的人只会觉得「数好像不对」，
然后怀疑数据，而不是怀疑表格。

根因是同一个桶名列表在四处各写了一份（总览顺序、档位表列、单档标记、HTML 徽标/筛选片），
新增一个桶时漏改任何一处都静默通过。现在提成模块常量，这里逐张断言它们齐全。

运行：python -m unittest tests.test_kb_display -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import tools.kb as kb  # noqa: E402


class TestBucketCoverage(unittest.TestCase):
    def setUp(self) -> None:
        self.all_buckets = set(kb.AVAILABILITY)
        self.rows = kb.merge()

    def test_every_bucket_is_ordered(self) -> None:
        self.assertEqual(set(kb.BUCKET_ORDER), self.all_buckets,
                         "总览顺序漏了某些桶——它们会在页面上直接消失")
        self.assertEqual(len(kb.BUCKET_ORDER), len(self.all_buckets), "顺序表有重复桶")

    def test_every_bucket_has_mark_and_badge(self) -> None:
        self.assertEqual(set(kb.BUCKET_MARK), self.all_buckets, "单档标记漏了某些桶")
        self.assertEqual(set(kb.BUCKET_BADGE), self.all_buckets, "HTML 徽标漏了某些桶")

    def test_tier_columns_partition_buckets(self) -> None:
        """档位表的列必须是全部桶的一个划分：不重叠、无遗漏。

        只有是划分，「各列之和 == 该档总数」才恒成立。重叠会让同一条被数两次，
        遗漏会让总数悄悄少几行——两种都不会报错。
        """
        flat = [b for _, buckets, _ in kb.TIER_COLUMNS for b in buckets]
        duplicated = sorted({b for b in flat if flat.count(b) > 1})
        self.assertEqual(duplicated, [], f"这些桶被数了两次: {duplicated}")
        self.assertEqual(set(flat), self.all_buckets,
                         f"档位表漏掉的桶: {sorted(self.all_buckets - set(flat))}")

    def test_tier_table_sums_to_row_count(self) -> None:
        """逐档核对：各列之和必须等于该档的真实条数。"""
        from collections import Counter

        by_tier: dict[int, Counter] = {}
        for r in self.rows:
            by_tier.setdefault(r["tier"], Counter())[r["bucket"]] += 1

        for tier, counter in sorted(by_tier.items()):
            total = sum(counter.values())
            shown = sum(
                sum(n for b, n in counter.items() if b in buckets)
                for _, buckets, _ in kb.TIER_COLUMNS
            )
            self.assertEqual(shown, total, f"T{tier} 表格显示 {shown} 条，实际 {total} 条")

    def test_no_row_uses_an_unknown_bucket(self) -> None:
        unknown = sorted({r["bucket"] for r in self.rows} - self.all_buckets)
        self.assertEqual(unknown, [], f"出现未登记的分桶: {unknown}")

    def test_overview_renders_every_row(self) -> None:
        """总览里每个桶的条数之和必须等于总条数。"""
        text = kb.overview(self.rows)
        counted = 0
        for label, _ in kb.AVAILABILITY.values():
            for line in text.split("\n"):
                stripped = line.strip()
                if stripped.startswith(label + " ") and "条" in stripped:
                    counted += int(stripped.split()[1])
                    break
        self.assertEqual(counted, len(self.rows), f"总览统计 {counted} 条，实际 {len(self.rows)} 条")


if __name__ == "__main__":
    unittest.main()
