"""YAML 重复键守卫：同一 mapping 里出现两次的键必须硬失败。

为什么需要这个文件
------------------
2026-11-28 给 gadget3 写实测记录时，条目末尾原本就有一对通用字段，
我把带实测数字的 `notes` 与 `contains_methods` 写在了它们**前面**。
YAML 解析器的行为是「后者覆盖前者」，于是：

  - `registry/models.yaml` 里 gadget3 的 notes 变成了那句十四个字的通用描述；
  - `contains_methods` 变成 null；
  - `tools/check_registry.py` 通过（schema 只看类型，不看「这段文字是不是我以为的那段」）；
  - `tools/kb.py show gadget3` 状态那一行看着正常，只是**卡点整段消失了**。

也就是说，唯一能发现它的方式是「我碰巧记得自己写过这段」。这类缺陷和
`docs/v0.1-status.md` §5 里那些「不报错只出错」的坑是同一族：
**信息被静默丢弃，而下游每一层都认为自己在看全部内容。**

YAML 规范允许重复键（后值胜出），所以这不是格式错误，是语义陷阱。
`yaml.safe_load` 会照单全收，只有 `yaml.compose` 拿到节点树才能看见。

守卫范围：仓库内所有 YAML（registry、model.yaml、validation.yaml、选型档案、
licenses、catalog 等）。`runs/`、`library/cache/`、`.vendor/`、`.scratch/` 是
运行时产物或第三方副本，不属于本库纪律范围，跳过。
"""

from __future__ import annotations

import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[1]

# 运行时产物 / 第三方副本：不属本库纪律
SKIP_PARTS = {".scratch", ".vendor", "cache", "runs", "node_modules", ".git"}


def _iter_yaml() -> list[pathlib.Path]:
    out: list[pathlib.Path] = []
    for path in ROOT.rglob("*.yaml"):
        rel = path.relative_to(ROOT)
        if SKIP_PARTS & set(rel.parts):
            continue
        out.append(path)
    return sorted(out)


def find_duplicate_keys(path: pathlib.Path) -> list[tuple[str, str]]:
    """返回 [(键, 出错位置), ...]。位置形如 /models[70]/notes。"""
    text = path.read_text(encoding="utf-8")
    node = yaml.compose(text)
    if node is None:
        return []

    found: list[tuple[str, str]] = []

    def walk(n: yaml.Node, here: str) -> None:
        if isinstance(n, yaml.MappingNode):
            seen: set[str] = set()
            for k, v in n.value:
                key = str(k.value)
                if key in seen:
                    found.append((key, here or "/"))
                seen.add(key)
                walk(v, f"{here}/{key}")
        elif isinstance(n, yaml.SequenceNode):
            for i, item in enumerate(n.value):
                walk(item, f"{here}[{i}]")

    walk(node, "")
    return found


class YamlDuplicateKeyTest(unittest.TestCase):
    def test_no_duplicate_keys_anywhere(self):
        problems: list[str] = []
        for path in _iter_yaml():
            for key, where in find_duplicate_keys(path):
                problems.append(f"{path.relative_to(ROOT)}  {where}  重复键 {key!r}")
        self.assertEqual(
            problems, [],
            "以下 YAML 同一 mapping 里出现了重复键（后值会静默覆盖前值）：\n  "
            + "\n  ".join(problems),
        )

    def test_gadget3_notes_survive(self):
        """反证：这条守卫要能抓住它被造出来的那个案例。

        gadget3 的 notes 必须同时含「框架」与 hist_* 的那段实测记录。
        2026-12-01 卡点修掉后，记录从「全为 0」改成「全 0 + 根因」——
        守卫跟着结论走，但不能因为结论变了就把实测段落删掉。
        若哪天有人又把一段通用 notes 追加在后面，上面那条测试会报重复键；
        若有人把实测段落删了，这条会报内容缺失。两条各管一半。
        """
        data = yaml.safe_load((ROOT / "registry" / "models.yaml").read_text(encoding="utf-8"))
        g3 = next(m for m in data["models"] if m["model_id"] == "gadget3")
        notes = g3["notes"]
        for needle in ("hist_* 全 0", "g3a_report_history", "框架", "g3_to_r"):
            self.assertIn(needle, notes, f"gadget3 的实测记录缺了 {needle!r}")
        self.assertIsNotNone(g3.get("contains_methods"),
                             "contains_methods 不得为 null（曾被后面的 null 覆盖过）")

    def test_detector_actually_detects(self):
        """守卫本身必须可证伪：构造一份有重复键的文本，它要报出来。"""
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            p = pathlib.Path(td) / "dup.yaml"
            p.write_text("a: 1\nb:\n  c: 2\n  c: 3\n", encoding="utf-8")
            dups = find_duplicate_keys(p)
        self.assertEqual(len(dups), 1)
        self.assertEqual(dups[0][0], "c")


if __name__ == "__main__":
    unittest.main()
