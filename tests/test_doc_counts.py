"""文档里的数字必须等于台账里的数字。

为什么值得单独立一个测试文件：`docs/TODO.md` 与 `docs/ROADMAP.md` 里写着的
「228 项检查 = 176 通过 / 31 待办 / 21 未通过」，是任何读这份仓库的人对
「这个项目到底缺多少」的唯一入口。它一旦过期，读者拿到的印象就是错的——
2026-12-01 记的是 `224 / 174 / 32 / 18`，一周后实测已经是 `228 / 176 / 31 / 21`。
没人改它，因为没有任何东西会因为「文档里的数字」而报错。

这个文件补上那个「会因为数字而报错」的东西。它不检查文风，只检查三件事：

1. 两份活文档里的三元组与总数，等于 `models/*/validation.yaml` 重算的结果；
2. `A1` 里点名的那 15 项单模型专属待办，恰好等于「待办减去三类按检查名可归类的」；
3. `A2` 里点名的那 17 项欠账，恰好等于「全部 fail 减去 4 项结论型」，
   并且「结论型」的名单本身也由台账判定（`external_truth_recovery` 恰好 4 条 fail）。

第 3 条的实际用处：以后任何一个模型的 `external_truth_recovery` 新变成 fail，
或者哪条待办被做掉了，这个测试立刻红，红的信息直接说「文档该改了」。
红线比人的记性好。

刻意不做的：不检查 `docs/v0.1-status.md` 与 `docs/2026-*-*.md`。那些是按日期
定格的历史快照，里面的数字是「当时是什么样」的证据，回溯改掉就看不出变化了。
活文档与历史快照的分工写在 `docs/TODO.md` 文末。

运行：python -m unittest tests.test_doc_counts -v
"""

from __future__ import annotations

import glob
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

# 这 4 条 fail 是已经做完的科学结论，不是欠账：剩产量假设与年龄结构真值之间的
# 结构性错配。`docs/ROADMAP.md` 第 0 节写明「不要动它们，也不要试图修好」。
CONCLUSION_MODELS = {"cmsy", "dbsra", "jabba", "spict"}
CONCLUSION_CHECK = "external_truth_recovery"


def ledger() -> dict[tuple[str, str], str]:
    """把全库检查项读成 {(model_id, check_id): status}。"""
    out: dict[tuple[str, str], str] = {}
    for path in glob.glob(str(ROOT / "models" / "*" / "validation.yaml")):
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        model_id = data.get("model_id") or Path(path).parent.name
        for check in data.get("checks") or []:
            status = check.get("status") or check.get("verdict")
            out[(model_id, check.get("check_id"))] = status
    return out


def section(path: Path, name: str) -> str:
    """取 `### <name>.` 到下一个 `### ` 之间的正文。"""
    text = path.read_text(encoding="utf-8")
    start = re.search(rf"^### {re.escape(name)}\.", text, re.M)
    if not start:
        raise AssertionError(f"{path.name} 里找不到 {name} 小节")
    rest = text[start.end():]
    end = re.search(r"^### ", rest, re.M)
    return rest[: end.start()] if end else rest


def mentioned_checks(block: str, known: set[str]) -> set[str]:
    """把正文里出现的 `model.check` 全捞出来，只留真实存在于台账的。

    只按「形如 a.b 的标识符」匹配，再与台账取交集——这样正文里的
    `validation.yaml`、`RECOVERY_PROTOCOL.md` 之类不会误判成检查项。
    """
    hits = set(re.findall(r"\b([a-z0-9_]+\.[a-z0-9_]+)\b", block))
    return hits & known


class DocCountsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ledger = ledger()
        cls.known = {f"{m}.{c}" for (m, c) in cls.ledger}
        cls.by_status: dict[str, set[str]] = {}
        for (model, check), status in cls.ledger.items():
            cls.by_status.setdefault(status, set()).add(f"{model}.{check}")

        # 属性名不能叫 `fail`：那会覆盖 `TestCase.fail`，于是任何断言不相等
        # 都会在内部调 `self.fail(msg)` 时炸成 "'set' object is not callable"，
        # 把「集合不匹配」伪装成一个看不懂的类型错误。
        cls.pass_n = len(cls.by_status.get("pass", ()))
        cls.pending_set = cls.by_status.get("pending", set())
        cls.fail_set = cls.by_status.get("fail", set())
        cls.total = len(cls.ledger)

    def test_ledger_is_readable(self) -> None:
        """先确认台账真的被读到了。读成空的话后面每条都会「通过」。"""
        self.assertGreater(self.total, 100, "检查项总数异常，可能是 glob 没匹配到")
        self.assertTrue(self.pending_set, "一条待办都没读到，台账解析多半坏了")
        self.assertTrue(self.fail_set, "一条 fail 都没读到，台账解析多半坏了")

    def test_living_docs_state_the_real_triple(self) -> None:
        """两份活文档里的「通过/待办/未通过」必须等于重算结果。

        两种写法都认：TODO.md 用「通过 176 / 待办 31 / 未通过 21」，
        ROADMAP.md 的表格用「176 通过 / 31 待办 / 21 未通过」。数字是同一个。
        """
        patterns = (
            re.compile(r"通过\s*(\d+)\s*/\s*待办\s*(\d+)\s*/\s*未通过\s*(\d+)"),
            re.compile(r"(\d+)\s*通过\s*/\s*(\d+)\s*待办\s*/\s*(\d+)\s*未通过"),
        )
        for name in ("TODO.md", "ROADMAP.md"):
            with self.subTest(doc=name):
                text = (ROOT / "docs" / name).read_text(encoding="utf-8")
                found = [hit for pat in patterns for hit in pat.findall(text)]
                self.assertTrue(found, f"{name} 里没找到「通过 X / 待办 Y / 未通过 Z」")
                for got in found:
                    self.assertEqual(
                        tuple(int(x) for x in got),
                        (self.pass_n, len(self.pending_set), len(self.fail_set)),
                        f"{name} 里的三元组与台账不符（台账重算："
                        f"{self.pass_n} / {len(self.pending_set)} / {len(self.fail_set)}）",
                    )

    def test_living_docs_state_the_real_total(self) -> None:
        """总数也要对：改了三元组却漏改总数是最容易发生的一种过期。"""
        for name in ("TODO.md", "ROADMAP.md"):
            with self.subTest(doc=name):
                text = (ROOT / "docs" / name).read_text(encoding="utf-8")
                totals = re.findall(r"全库\s*(\d+)\s*项检查|(\d+)\s*项检查\s*=", text)
                flat = [int(a or b) for a, b in totals]
                self.assertTrue(flat, f"{name} 里没找到检查项总数")
                for got in flat:
                    self.assertEqual(got, self.total, f"{name} 里的总数 {got} 与台账 {self.total} 不符")

    def test_a1_explicit_list_is_exactly_the_unclassified_pending(self) -> None:
        """A1 里点名的单模型待办 = 待办减去可按检查名归类的三类。

        A1 的表格按类别列了「真值回收 / 区间校准 / 回顾一致性」，其余零散项
        用点名的方式列出。这个测试保证那份点名没有漏、也没有多——删掉一条
        测试就红，而不是让人以为「少写一条不重要」。
        """
        classified = {x for x in self.pending_set
                      if x.split(".", 1)[1] == "truth_recovery"
                      or x.split(".", 1)[1].endswith("interval_calibration")
                      or "retrospective" in x.split(".", 1)[1]}
        expected = self.pending_set - classified
        doc = section(ROOT / "docs" / "TODO.md", "A1")
        self.assertEqual(mentioned_checks(doc, self.known), expected)

    def test_a2_list_is_exactly_the_non_conclusion_fails(self) -> None:
        """A2 里点名的欠账 = 全部 fail 减去结论型那 4 条。"""
        conclusion = {f"{m}.{CONCLUSION_CHECK}" for m in CONCLUSION_MODELS}
        expected = self.fail_set - conclusion
        doc = section(ROOT / "docs" / "TODO.md", "A2")
        self.assertEqual(mentioned_checks(doc, self.known), expected)

    def test_conclusion_fails_are_exactly_the_named_four(self) -> None:
        """「4 项是结论」这句话本身也要被台账支撑。

        只要有第 5 个模型的 `external_truth_recovery` 变成 fail，这句话就错了：
        那是一条新欠账，不是又一条结论。
        """
        truth_fails = {f"{m}.{c}" for (m, c), s in self.ledger.items()
                       if c == CONCLUSION_CHECK and s == "fail"}
        self.assertEqual(truth_fails, {f"{m}.{CONCLUSION_CHECK}" for m in CONCLUSION_MODELS})

    def test_a3_ratio_matches_registry(self) -> None:
        """「31 条 L1 / 1 条 L2」要与 `registry/models.yaml` 的 `validation_status` 对齐。"""
        reg = yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))
        counts: dict[str, int] = {}
        for model in reg["models"]:
            status = model.get("validation_status") or ""
            counts[status] = counts.get(status, 0) + 1
        l1 = counts.get("l1_software_repro", 0)
        l2 = counts.get("l2_statistical_validated", 0)
        doc = section(ROOT / "docs" / "TODO.md", "A3")
        self.assertIn(f"{l1} 条是 L1", doc)
        self.assertIn(f"{l2} 条是 L2", doc)


if __name__ == "__main__":
    unittest.main()
