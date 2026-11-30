"""把已实测跑通模型的选型档案 provenance 改成 tested_here。

规则与 tools/kb.py --audit 一致：
  registry 里 execution_status == runs_example  <=>  档案 provenance == tested_here

用法： python tools/fix_profile_provenance.py [--dry]
"""
from __future__ import annotations

import re
import sys
import pathlib

import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
REG = ROOT / "registry" / "models.yaml"
PROFILES = ROOT / "library" / "selection" / "profiles"

RE_MODEL = re.compile(r"^\s*-\s*model_id:\s*(?P<mid>[A-Za-z0-9_]+)\s*$")
RE_PROV = re.compile(r"^(?P<ind>\s*)provenance:\s*(?P<val>[a-z_]+)\s*$")


def runs_example_ids() -> set[str]:
    data = yaml.safe_load(REG.read_text(encoding="utf-8"))
    models = data.get("models") if isinstance(data, dict) else data
    out = set()
    for m in models:
        # execution_status 是顶层字段；execution 子块里没有这个键
        if m.get("execution_status") == "runs_example":
            out.add(m.get("model_id"))
    return out


def main(dry: bool) -> int:
    want = runs_example_ids()
    print(f"registry 里 runs_example 共 {len(want)} 个：{', '.join(sorted(want))}\n")
    changed_total = 0
    for path in sorted(PROFILES.glob("*.yaml")):
        lines = path.read_text(encoding="utf-8").split("\n")
        cur = None
        changed = []
        for i, ln in enumerate(lines):
            m = RE_MODEL.match(ln)
            if m:
                cur = m.group("mid")
                continue
            p = RE_PROV.match(ln)
            if p and cur in want and p.group("val") != "tested_here":
                changed.append(f"{cur}: {p.group('val')} -> tested_here (L{i + 1})")
                lines[i] = f"{p.group('ind')}provenance: tested_here"
        if changed:
            if not dry:
                path.write_text("\n".join(lines), encoding="utf-8")
            changed_total += len(changed)
            print(f"{path.name}:")
            for c in changed:
                print("   ", c)
    print(f"\n共 {changed_total} 处{'（dry-run 未写入）' if dry else '已写入'}")
    return 0


if __name__ == "__main__":
    sys.exit(main("--dry" in sys.argv))
