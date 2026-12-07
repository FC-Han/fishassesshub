#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""新增模型的脚手架：一条命令把「登记 + 档案 + 入口」全部铺好。

用法
----
    # 只复现官方示例的模型
    python tools/new_model.py mymodel --name "My Model" --name-zh "我的模型" \
        --family surplus_production --engine "R + TMB" --kind repro

    # 能吃用户渔获 CSV 的模型
    python tools/new_model.py mymodel --kind csv --needs catch_series,abundance_index

它铺哪六样（都写在下面 print 的「生成」里，路径可逐条核对）
--------------------------------------------------------------
  1. models/<id>/model.yaml                深描层档案
  2. models/<id>/validation.yaml           验证计划（一条 pending 的官方示例检查）
  3. models/<id>/reference/run_<id>_example.py   （--kind repro）复现脚本骨架
     models/<id>/csv_model.py                     （--kind csv）CSV 插件骨架
  4. registry/models.yaml                  追加登记项
  5. library/selection/profiles/<family>.yaml  追加选型档案
  6. registry/executables.yaml             追加执行契约（--kind csv）

最后跑一遍 tools/check_registry.py，把还差什么直接列出来，而不是让你自己去猜。

两条刻意的设计
--------------
**占位一律写「没跑过」，不写「能跑」。** 新条目的 execution_status 是
`not_tested`、license 是 `unknown`、source 是 `unverified`、选型档案 13 个
问题全是 `not_supported`。这看起来"消极"，但它保证了下游任何一处都不会
把「刚建好还没验证的空壳」当成「可用的模型」——后者会让报告写着 B/Bmsy
而实际跑的是别人家的模板。

**csv 插件骨架 `ready=False`。** 骨架的 handler 只会返回一句
`尚未实现（脚手架占位）`。如果它进 CSV_MODELS，选型器会把它当成「能吃这份
数据」的候选，用户拿到的是一句「不支持」——那看起来像模型坏了，而不是
「还没接完」。所以注册表把它标成占位，`ids()` 不收录，`get()` 仍能查到
（用于给出准确答复）。
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "registry" / "models.yaml"
EXECUTABLES = ROOT / "registry" / "executables.yaml"
PROFILE_DIR = ROOT / "library" / "selection" / "profiles"
DIMENSIONS = ROOT / "library" / "selection" / "dimensions.yaml"
MODEL_SCHEMA = ROOT / "schemas" / "model.schema.json"

ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,30}$")

# family → 选型档案文件。档案文件按「方法族」分册，不按 role 分；
# 族与文件的对应关系是人为约定的，所以写死在这里而不是猜。
FAMILY_PROFILE = {
    "surplus_production": "surplus_production.yaml",
    "length_based": "length_based.yaml",
    "age_structured_integrated": "age_structured.yaml",
    "age_structured_vpa": "age_structured.yaml",
    "delay_difference": "age_structured.yaml",
    "mse": "mse_advisory_tooling.yaml",
    "advisory": "mse_advisory_tooling.yaml",
    "ecosystem": "framework_index.yaml",
    "framework": "framework_index.yaml",
    "tooling": "framework_index.yaml",
    "data": "framework_index.yaml",
}


def _rel(path: Path) -> str:
    """仓库内的路径显示成相对路径，仓库外（测试的临时目录）原样显示。

    第一版直接 `path.relative_to(ROOT)`：在临时目录上跑就抛 ValueError，
    把一条「你要修的错」变成「你的工具崩了」。
    """
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def q(text: str) -> str:
    """YAML 双引号标量。用 JSON 转义：合法 YAML，且不会被冒号/引号坑到。"""
    return json.dumps(text, ensure_ascii=False)


def enums(field: str, schema_path: Path = MODEL_SCHEMA) -> list[str]:
    """枚举从 schema 读，不在这里复述——否则 schema 加一个值，脚手架先漂。"""
    doc = json.loads(schema_path.read_text(encoding="utf-8"))
    return list(doc["properties"][field].get("enum") or [])


def question_ids() -> list[str]:
    import yaml

    doc = yaml.safe_load(DIMENSIONS.read_text(encoding="utf-8"))
    return [q_["id"] for q_ in (doc.get("questions") or [])]


def existing_ids() -> set[str]:
    import yaml

    doc = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    return {m["model_id"] for m in (doc.get("models") or [])}


def insert_in_list(path: Path, top_key: str, block: str) -> None:
    """把一段 YAML 插进 `top_key:` 这个列表的**末尾**，而不是文件末尾。

    为什么不能直接往文件末尾追加：registry/models.yaml 里 `models:` 之后还有
    `candidate_watchlist:`。追加到 EOF 会把新条目塞进后一个列表，
    YAML 仍然"合法"，但注册表里根本找不到这个模型——自检时报的是
    「模型包存在、注册表里没有」，指不到真正的原因。（这一版的第一个实现
    就踩了这个坑，自检把它抓出来了。）

    为什么不用 pyyaml 重写整个文件：台账里有大量注释记着「为什么这么判」，
    dump 一次全没。插入是唯一既保住注释、又不碰已有条目的写法。
    """
    raw = path.read_text(encoding="utf-8")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines(keepends=True)

    start = None
    for i, line in enumerate(lines):
        if line.rstrip("\r\n") == f"{top_key}:":
            start = i
            break
    if start is None:
        raise SystemExit(f"{path} 里找不到顶层键 {top_key}:，拒绝猜位置")

    end = len(lines)
    for i in range(start + 1, len(lines)):
        s = lines[i].rstrip("\r\n")
        if s and not s[0].isspace() and not s.startswith("#"):
            end = i
            break
    # 列表尾部常跟着空行与注释（下一个小节的标题），插在它们之前
    ins = end
    while ins > start + 1 and (not lines[ins - 1].strip()
                               or lines[ins - 1].lstrip().startswith("#")):
        ins -= 1

    body = block.strip("\n").replace("\n", nl) + nl
    if body.strip() in raw:
        print(f"  跳过（已存在）: {_rel(path)}#{top_key}")
        return
    lines.insert(ins, body)
    new = "".join(lines)

    # 写完先自己解析一遍。台账是纯文本拼接的，"看起来对"和"解析得出来"
    # 是两件事——缩进差一格就会让整份 YAML 崩掉，而错误位置指向文件开头
    # 附近，根本指不到新加的那几行。解析不过就原样回滚，不做半途状态。
    try:
        yaml.safe_load(new)
    except yaml.YAMLError as exc:
        path.write_text(raw, encoding="utf-8")
        raise SystemExit(
            f"插入 {top_key} 后 {_rel(path)} 解析失败，已回滚。\n"
            f"原因：{exc}\n"
            "这通常是缩进与新条目不一致。看一眼同列表里已有条目的缩进再重试。"
        )

    path.write_text(new, encoding="utf-8")
    print(f"  插入: {_rel(path)}#{top_key}（第 {ins + 1} 行）")


def docs_read_line(a: argparse.Namespace, indent: str) -> str:
    """给过 --docs 但没声明读过时，落一行 docs_read: false。

    默认「没读」是这个脚手架的一贯取向：source_status 默认 unverified、
    license_status 默认 unknown——新条目一律从「还没核」起步，谁核过谁改。
    给个网址就说「读过」，那和凭印象填 source_status 是同一个毛病。
    """
    if a.docs and not a.docs_read:
        return f"{indent}docs_read: false\n"
    return ""


def model_yaml(a: argparse.Namespace) -> str:
    """models/<id>/model.yaml —— 独立文档，从第 0 列开始。

    注意它和 registry 里的登记项**形状不同**：台账里每个条目是列表的一行
    （`  - model_id:`），模型包里是独立文档（`model_id:`）。把两者混用会让
    YAML 直接解析失败，而且报错指向第一行，很难看出是缩进来源错了。
    """
    needs = [x.strip() for x in (a.needs or "").split(",") if x.strip()]
    return f"""model_id: {a.id}
name: {q(a.name)}
name_zh: {q(a.name_zh) if a.name_zh else 'null'}
role: {a.role}
family: {a.family}
engine: {q(a.engine)}
batch: {a.batch}
# 下面四个状态是脚手架能诚实给出的全部：源码没核过、许可没读到、文档没写、
# 一次没跑过。逐项改它们的过程本身就是「接入一个模型」的进度条。
# 例外只有一个：给了 --docs 并声明 --docs-verified，说明入口是实测到的，
# 此时记 verified 与 accessed_on（纪律二、三要求这两样同时到位）。
source_status: {'verified' if a.docs_verified else 'unverified'}
license_status: unknown
documentation_status: not_started
execution_status: not_tested
validation_status: not_tested
agent_ready: false

sources:
  repo: null
  docs: {q(a.docs) if a.docs else 'null'}
{docs_read_line(a, '  ')}  website: null
  license_evidence: null

version_pin:
  package_version: null
  commit: null
  accessed_on: {q(a.today) if a.docs_verified else 'null'}

data_requirements:
  required: {json.dumps(needs, ensure_ascii=False)}
  optional: []

notes: >
  由 tools/new_model.py 于 {a.today} 生成，尚未实测。下一步见 docs/extend.md：
  ① 把 sources 与 version_pin 换成实际核到的地址与版本；
  ② 写 reference/ 下的复现脚本并真跑一次官方示例（跑不动就记 failure_modes，
  不要改判据）；③ 把 execution_status 与 validation_status 一起推进，
  两者必须同步，否则「这个模型到哪一步了」取决于你打开哪份文件。
"""


def validation_yaml(a: argparse.Namespace) -> str:
    rel = f"models/{a.id}/reference/run_{a.id}_example.py"
    return f"""model_id: {a.id}
plan_version: "0.1.0"

# 参考示例暂时留空：脚手架不知道官方示例是哪一个，编一个出来就是造假。
# 填的时候只接受官方发布的示例数据，不接受自造数据。
reference_example: null

environment:
  os: "Windows-10-10.0.19045-SP0"
  r_version: null
  package_version: null
  commit: null
  locked_at: "{a.now}"
  lockfile: "requirements.txt"

checks:
  - check_id: official_example
    benchmark: software_repro
    category: official_example
    description: "按官方文档跑通官方示例，取到至少一个可解析的结论量"
    method: "python {rel}"
    pass_criteria: "脚本退出码 0，且产物里能解析到至少一个参考点量"
    status: pending
    gating: true
    evidence: null

overall_status: not_tested
"""


def repro_stub(a: argparse.Namespace) -> str:
    return f'''#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""{a.name} 官方示例的复现脚本（脚手架，未实现）。

写这个脚本的规矩（和库里其它模型一致）：
  · 只用官方发布的示例数据，不造数据；
  · 有随机性的必须固定种子，且把种子写进参数而不是藏在代码里；
  · 产物落盘成 JSON，字段名就是报告里要引用的名字，不给下游猜的机会；
  · 跑不通就让它跑不通——不要 catch 掉异常换个「差不多」的数交差。

跑通之后：
  1. 把产物路径填进 models/{a.id}/model.yaml 的 execution.evidence.artifact；
  2. 把 reference_example.expected 填上实测值（这才能证明「一致」是什么意思）；
  3. execution_status: runs_example、validation_status: l1_software_repro 一起改，
     validation.yaml 的 overall_status 同步改，三处不一致会被 check_registry 拦。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    raise SystemExit(
        "尚未实现。见 docs/extend.md 的「接入一个只有官方示例的模型」。"
    )


if __name__ == "__main__":
    raise SystemExit(main())
'''


def csv_stub(a: argparse.Namespace) -> str:
    needs = [x.strip() for x in (a.needs or "").split(",") if x.strip()]
    return f'''#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""{a.name} 的 CSV 入口（脚手架，ready=False）。

这个文件的位置就是「加一个能吃用户数据的模型」要动的唯一一处代码：
放在 models/*/csv_model.py，import 时自注册，assess.py 不需要认识它。

要做完的三步：
  1. 在 adapters/ 下写适配器（preflight / validate_input / run / extract_results），
     契约见 adapters/script_adapter.py 的父类；
  2. 把下面 run() 里的占位换掉：先判数据够不够（不够就返回 skipped + 说清缺什么），
     再构造适配器输入，最后交给 csv_api.do_run；
  3. 把 ready=False 改成 True——改这一行之前，它不会进 CSV_MODELS，
     选型器也不会把它推荐给用户。这是有意的：一个只会返回「尚未实现」的
     入口如果能被选中，用户看到的是「模型坏了」，而不是「还没接完」。
"""

from __future__ import annotations

import argparse
from typing import Any

from core import data_probe
from core.csv_registry import CsvModel, register


def run(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    # 契约：不许抛异常，只许返回。输入不满足就 skipped 并说清缺什么，
    # 一个模型吃不下这份数据，不该把整批评估拖断。
    return {{
        "status": "skipped",
        "model_id": {q(a.id)},
        "reason": "尚未实现（脚手架占位）。本入口还没接适配器，不会给你任何数字。",
    }}


register(CsvModel(
    model_id={q(a.id)},
    title={q(a.name)},
    handler=run,
    required_items={tuple(needs)!r},
    params=(),
    note="脚手架占位，未实现。",
    ready=False,
    source=__file__,
))
'''


def registry_block(a: argparse.Namespace) -> str:
    return f"""
  # ---- 以下由 tools/new_model.py 于 {a.today} 追加（脚手架，未实测）----
  - model_id: {a.id}
    name: {q(a.name)}
    name_zh: {q(a.name_zh) if a.name_zh else 'null'}
    role: {a.role}
    family: {a.family}
    engine: {q(a.engine)}
    batch: {a.batch}
    source_status: {'verified' if a.docs_verified else 'unverified'}
    license_status: unknown
    documentation_status: not_started
    execution_status: not_tested
    validation_status: not_tested
    agent_ready: false
    sources:
      repo: null
      docs: {q(a.docs) if a.docs else 'null'}
{docs_read_line(a, '      ')}      website: null
      license_evidence: null
    version_pin:
      package_version: null
      commit: null
      accessed_on: {q(a.today) if a.docs_verified else 'null'}
    data_requirements:
      required: {json.dumps([x.strip() for x in (a.needs or '').split(',') if x.strip()], ensure_ascii=False)}
      optional: []
    notes: "由 tools/new_model.py 于 {a.today} 生成，尚未实测。"
"""


def profile_block(a: argparse.Namespace) -> str:
    """选型档案占位块。

    13 个问题一律 `not_supported`——不是"懒"，是唯一不会骗人的写法：
    schema 只有 primary/conditional/not_supported 三档，没有「未知」。
    写 primary 等于替一个没读过的模型吹能力，选型器会立刻拿它去推荐。
    写 not_supported 的代价是「暂时不会被推荐」，这恰好是我们要的：
    没有实测证据的模型就不该出现在推荐里。

    scope / data_requirements 的字段是 schema 强制非空的，所以填的是
    「待填」而不是编一套看起来合理的值——编出来的值会被人当真。
    """
    needs = [x.strip() for x in (a.needs or "").split(",") if x.strip()]
    essential = "\n".join(
        f'        - {{id: {n}, min_years: null, '
        f'quality: "尚未评估：占位档案不对数据质量下判断"}}'
        for n in needs
    ) or '        []'
    lines = [f"  # ---- {a.id}：由 tools/new_model.py 于 {a.today} 追加的占位档案 ----",
             f"  - model_id: {a.id}", "    questions:"]
    for qid in question_ids():
        lines.append(f"      - {{id: {qid}, level: not_supported, outputs: []}}")
    lines += [
        "    scope:",
        f"      statement: {q(a.name + '：能力档案尚未评估，13 个问题一律按「不做」占位。')}",
        "      stock_structure: [single]",
        "      taxa: [finfish]",
        "      spatial: implicit",
        "      time_step: [annual]",
        "      equilibrium: not_required",
        '      typical_use: ["待填：典型用在什么场景（机构、资源类型、数据档位）"]',
        '      not_suitable_for: ["待填：什么情况下不该用它"]',
        "    data_requirements:",
        "      essential:",
        essential if needs else "        []",
        "      recommended: []",
        '      sufficiency: "尚未评估：占位档案，什么算「够」还没判断"',
        "    assumptions:",
        '      - "占位档案：未读过该模型文档，13 个问题一律 not_supported。"',
        "    caveats:",
        '      - "填这份档案时不要凭印象：每一条 primary/conditional 都要能在 evidence 里指到原文。"',
        "    provenance: inferred",
        f'    evidence: "models/{a.id}/model.yaml（脚手架，未实测）"',
        "    confidence: low",
    ]
    return "\n".join(lines) + "\n"


def executables_block(a: argparse.Namespace) -> str:
    """执行契约。缩进必须和 `models:` 下已有条目一致（2 空格）。

    第一版写成顶格 `- model_id:`，YAML 直接把整份文件解析崩了——因为
    `models:` 的条目是缩进的，顶格 `-` 会被读成「上一个映射还没结束」。
    这类错误靠肉眼看很难发现（文件看起来挺整齐），所以下面的 insert_in_list
    在写完会重新解析一遍，解析不过就回滚。
    """
    needs = [x.strip() for x in (a.needs or "").split(",") if x.strip()]
    return f"""
  # ---- {a.id}：由 tools/new_model.py 于 {a.today} 追加（pool=manual 直到真跑通）----
  - model_id: {a.id}
    kind: adapter
    entry: "models/{a.id}/csv_model.py"
    data_input: {json.dumps(needs, ensure_ascii=False)}
    repro_only: false
    pool: manual
"""


def main() -> int:
    ap = argparse.ArgumentParser(
        description="新增模型的脚手架：生成模型包 + 登记项 + 选型档案，并自检。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("id", help="model_id（小写字母开头，允许数字和下划线）")
    ap.add_argument("--name", help="英文名，默认同 model_id")
    ap.add_argument("--name-zh", default=None, help="中文名")
    ap.add_argument("--role", default="assessment_model", choices=enums("role"))
    ap.add_argument("--family", default="surplus_production", choices=enums("family"))
    ap.add_argument("--engine", default="待填", help="引擎描述，例如 'R + TMB'")
    ap.add_argument("--batch", type=int, default=1,
                    help="接入批次。schema 最小值是 1，脚手架默认当前批次")
    ap.add_argument("--kind", default="repro", choices=["repro", "csv"],
                    help="repro = 只跑官方示例；csv = 能吃用户渔获 CSV")
    ap.add_argument("--needs", default="", help="逗号分隔的数据项 id（选型词表里的）")
    ap.add_argument("--docs", default=None,
                    help="官方文档入口：URL 或仓库内相对路径（随包 PDF 就写相对路径）")
    ap.add_argument("--docs-verified", action="store_true",
                    help="声明该入口已实测可达：会写 source_status: verified 与 accessed_on")
    ap.add_argument("--docs-read", action="store_true",
                    help="声明文档正文已读。默认视为没读，会写 docs_read: false")
    ap.add_argument("--profile-file", default=None,
                    help="选型档案文件名，默认按 family 推断")
    ap.add_argument("--dry-run", action="store_true", help="只打印将要写什么，不落盘")
    a = ap.parse_args()

    # 纪律一：source_status=unverified 的条目不许携带任何仓库/文档 URL。
    # 所以「写个网址」和「实测过这个网址」必须是同一次声明——否则脚手架
    # 就成了猜地址的地方，而猜的地址会被下游照着 clone。
    if a.docs and not a.docs_verified:
        ap.error("--docs 还必须给 --docs-verified：纪律一规定 source_status=unverified "
                 "的条目不许携带文档 URL。若你确实打开过这个入口，加上 --docs-verified"
                 "（会同时写 source_status: verified 与 version_pin.accessed_on）。")
    if a.docs_verified and not a.docs:
        ap.error("--docs-verified 需要同时给 --docs：没有入口，核实的是什么？")
    if a.docs_read and not a.docs:
        ap.error("--docs-read 需要同时给 --docs：没有入口就谈不上「读过」。")

    import datetime

    a.today = datetime.date.today().isoformat()
    a.now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    a.name = a.name or a.id
    if not ID_RE.match(a.id):
        print(f"model_id 不合法: {a.id!r}（要求 ^[a-z][a-z0-9_]{{2,30}}$）")
        return 2
    if a.id in existing_ids():
        print(f"{a.id} 已在 registry/models.yaml 里。脚手架不覆盖已有条目——"
              "要改状态请直接改台账，那是有意的阻力：状态变更该被看见。")
        return 2

    pkg = ROOT / "models" / a.id
    if pkg.exists():
        print(f"models/{a.id}/ 已存在。请先确认它是不是另一个模型的旧残留。")
        return 2

    profile = PROFILE_DIR / (a.profile_file or FAMILY_PROFILE.get(a.family, "surplus_production.yaml"))
    if not profile.exists():
        print(f"选型档案不存在: {profile.relative_to(ROOT)}")
        return 2

    plan: list[tuple[Path, str]] = [
        (pkg / "model.yaml", model_yaml(a)),
        (pkg / "validation.yaml", validation_yaml(a)),
    ]
    if a.kind == "csv":
        plan.append((pkg / "csv_model.py", csv_stub(a)))
    else:
        plan.append((pkg / "reference" / f"run_{a.id}_example.py", repro_stub(a)))

    print(f"将生成 {a.id}（{a.kind}）:")
    for path, _ in plan:
        print(f"  文件: {_rel(path)}")
    print(f"  追加: registry/models.yaml")
    print(f"  追加: {profile.relative_to(ROOT)}")

    if a.dry_run:
        print("\n--dry-run：没有写任何文件。")
        return 0

    for path, text in plan:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    insert_in_list(REGISTRY, "models", registry_block(a))
    insert_in_list(profile, "profiles", profile_block(a))

    # 刻意不写 registry/executables.yaml：执行契约回答的是「这东西怎么跑」。
    # 脚手架阶段还没有适配器，写一条就等于声称它能跑，而 catalog 会把它
    # 算进「吃其他形态数据」。等适配器真跑通再加——那时写的是事实，不是意图。

    print("\n自检：")
    rc = subprocess.call([sys.executable, str(ROOT / "tools" / "check_registry.py")],
                         cwd=str(ROOT))
    if rc != 0:
        print("\n自检没全过。上面每一条违规都对着一处该改的地方；"
              "按 docs/extend.md 的清单走，不要为了让检查闭嘴而改判据。")
        return rc

    if a.docs_verified:
        step1 = (f"  1. 补齐来源：source_status 已按 --docs-verified 记成 verified，\n"
                 f"     version_pin.accessed_on 记的是 {a.today}（实际核验更早就改掉）。\n"
                 f"     repo/website 还是 null：核到再填，核不到留 null。\n"
                 f"     docs 已落 docs_read: false——真把正文读完、能引用了，再删那一行。")
    else:
        step1 = (f"  1. 核来源：把 models/{a.id}/model.yaml 的 sources 填成真实地址，\n"
                 f"     source_status 从 unverified 改成 verified（核不到就写 null，别猜）。\n"
                 f"     填 docs 的同一次也要补 docs_read: false（纪律一要求 URL 与\n"
                 f"     verified 同时到位），读完再删那一行——删它才算「读过」。")

    print(f"""
下一步（按顺序，每一步都能单独交付）:
{step1}
  2. 核许可：在 library/licenses.yaml 加一条，license_status 才有依据可挂。
  3. {'写适配器: adapters/' + a.id + '_adapter.py，再把 csv_model.py 的 ready 改成 True，\n     然后在 registry/executables.yaml 里加执行契约（kind: adapter / data_input / pool: auto）' if a.kind == 'csv' else '写复现脚本: models/' + a.id + '/reference/run_' + a.id + '_example.py'}
  4. 真跑一次，把实测值填进 validation.yaml 的 reference_example.expected。
  5. 三处状态一起推进（model.yaml / registry / validation.yaml 的 overall_status）。
     不一致会被 check_registry 拦——这是设计，不是麻烦。

新增的模型**现在不会出现在任何推荐里**：选型档案 13 个问题全是 not_supported，
csv 插件 ready=False。想让它被推荐，得先有实测证据。""")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
