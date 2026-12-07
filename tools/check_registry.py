#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""FishAssessHub 注册表与验证记录校验器（v0.2，Schema 驱动）。

为什么从「手写 if」改成「读 JSON Schema」：
v0.1 的检查规则硬编码在脚本里，字段一多就会和 schema 漂移——两处规则不一致时，
人只会相信通过的那个。现在唯一真相是 schemas/*.schema.json，脚本只负责跑它。

除 schema 之外还做三类跨文件检查（schema 表达不了）：
  1. schemas/model.schema.json 的 role/family 枚举必须与 models.yaml 的 vocabularies 一致；
  2. models/ 下每个 model.yaml 必须能在注册表里找到同 model_id 的条目，且 role 一致；
  3. validation.yaml 必须用 validation.schema.json 校验，且不许把 blocked 写成 pass。

v0.3 新增第四类：选型档案（library/selection/profiles/*.yaml）的跨文件检查。
选型档案是「谁能回答什么问题、需要什么数据」的唯一来源，它与注册表最容易漂：
  4. 43 条档案必须与注册表 model_id 集合完全相等（不多不少）；
  5. 每条档案必须对全部 13 个问题逐一表态，且 id 不重复；
  6. 词表漂移：schema 枚举 ↔ dimensions.yaml ↔ 档案里出现的 id，三方必须一致；
  7. 角色纪律：接口/数据源类不得声称能回答问题；决策支持类只许回答方法选择；
     估计模块/指数模型/MSE 工具/框架不得把「资源状态」标为直接回答。
     —— 这一条防的是「推荐一个后处理包去回答资源状态问题」这类越界。

依赖：pyyaml==6.0.3, jsonschema==4.26.0
运行：python tools/check_registry.py
退出码：0 全部通过；1 有违规。
"""

from __future__ import annotations

import glob
import io
import json
import re
import subprocess
import sys
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "registry" / "models.yaml"
MODEL_SCHEMA = ROOT / "schemas" / "model.schema.json"
VALIDATION_SCHEMA = ROOT / "schemas" / "validation.schema.json"
SELECTION_SCHEMA = ROOT / "schemas" / "selection_profile.schema.json"
MODELS_DIR = ROOT / "models"
SELECTION_DIR = ROOT / "library" / "selection"
PROFILE_GLOB = str(SELECTION_DIR / "profiles" / "*.yaml")
DIMENSIONS = SELECTION_DIR / "dimensions.yaml"


def load_json(path: Path) -> dict:
    with io.open(path, encoding="utf-8") as fh:
        return json.load(fh)


def load_yaml(path: Path) -> dict:
    with io.open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def make_validator(schema_path: Path) -> Draft202012Validator:
    schema = load_json(schema_path)
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def fmt(err) -> str:
    path = "/".join(str(p) for p in err.absolute_path) or "<root>"
    return f"{path}: {err.message}"


def check_registry(errors: list[str]) -> dict:
    doc = load_yaml(REGISTRY)

    for key in ("schema_version", "registry_schema", "models", "vocabularies"):
        if key not in doc:
            errors.append(f"[registry] 缺顶层字段: {key}")
    models = doc.get("models") or []
    if not models:
        return doc

    validator = make_validator(MODEL_SCHEMA)
    seen: list[str] = []
    for entry in models:
        tag = entry.get("model_id", "<no id>")
        for err in validator.iter_errors(entry):
            errors.append(f"[{tag}] {fmt(err)}")
        if entry.get("model_id") in seen:
            errors.append(f"[{tag}] model_id 重复")
        seen.append(entry.get("model_id"))

        # dropped 与 drop_reason 必须成对。schema 只能说「看见 dropped 就该有理由」，
        # 说不出「有理由就必须是 dropped」——反过来漏掉，就会出现一条带着完整
        # 放弃理由、状态却还是 not_tested 的条目：读起来像待办，实际已判死刑。
        # 这一对字段的全部价值就在于「不再被误读成待办」，所以必须双向卡。
        status = entry.get("execution_status")
        reason = entry.get("drop_reason")
        if status == "dropped" and not isinstance(reason, dict):
            errors.append(
                f"[{tag}] execution_status=dropped 但缺 drop_reason"
                " ——放弃必须写清理由与重启条件，否则半年后没人分得清是判断过还是漏了"
            )
        if isinstance(reason, dict) and status != "dropped":
            errors.append(
                f"[{tag}] 填了 drop_reason 但 execution_status={status!r}"
                " ——已放弃的模型不该还挂在其他状态上"
            )

    # 词表一致性：schema 枚举是硬约束，yaml 里的 vocabularies 是文档。两者漂移就会有一方在说谎。
    schema = load_json(MODEL_SCHEMA)
    schema_roles = set(schema["properties"]["role"]["enum"])
    schema_families = set(schema["properties"]["family"]["enum"])
    doc_roles = set((doc.get("vocabularies") or {}).get("role") or {})
    doc_families = set((doc.get("vocabularies") or {}).get("family") or [])
    if schema_roles != doc_roles:
        errors.append(f"[vocab] role 词表漂移: schema-only={sorted(schema_roles - doc_roles)} yaml-only={sorted(doc_roles - schema_roles)}")
    if schema_families != doc_families:
        errors.append(f"[vocab] family 词表漂移: schema-only={sorted(schema_families - doc_families)} yaml-only={sorted(doc_families - schema_families)}")

    return doc


def check_model_packages(errors: list[str], registry: dict) -> int:
    """models/<id>/model.yaml 与注册表交叉核对。"""
    by_id = {m.get("model_id"): m for m in (registry.get("models") or [])}
    validator = make_validator(MODEL_SCHEMA)
    checked = 0

    if not MODELS_DIR.is_dir():
        return 0

    for pkg in sorted(p for p in MODELS_DIR.iterdir() if p.is_dir()):
        model_yaml = pkg / "model.yaml"
        if not model_yaml.exists():
            continue
        checked += 1
        entry = load_yaml(model_yaml)
        tag = f"models/{pkg.name}/model.yaml"

        for err in validator.iter_errors(entry):
            errors.append(f"[{tag}] {fmt(err)}")

        if entry.get("model_id") != pkg.name:
            errors.append(f"[{tag}] model_id={entry.get('model_id')} 与目录名 {pkg.name} 不一致")
        reg = by_id.get(entry.get("model_id"))
        if reg is None:
            errors.append(f"[{tag}] 注册表中不存在该 model_id")
        else:
            if reg.get("role") != entry.get("role"):
                errors.append(f"[{tag}] role 与注册表不一致: {entry.get('role')} vs {reg.get('role')}")

            # 注册表与模型包是同一事实的两份拷贝。五个状态字段必须一致，
            # 否则「这个模型进行到哪一步」取决于你查的是哪份文件——
            # 对下游智能体来说，这种漂移比字段缺失更危险。
            # batch 也算在内：它语义含糊（不是接入时间，见 cmsy 批 3 早于 cmsypp 批 2），
            # 正因为含糊才更要一致——含糊的字段一旦两处不同，谁也说不清该信哪个。
            # engine 不查：它是自由文本，两份详略不同是正常的。
            for fld in (
                "batch",
                "source_status",
                "license_status",
                "documentation_status",
                "execution_status",
                "validation_status",
                "agent_ready",
            ):
                if fld in reg and fld in entry and reg[fld] != entry[fld]:
                    errors.append(
                        f"[{tag}] {fld} 与注册表不一致: 模型包={entry[fld]!r} 注册表={reg[fld]!r}"
                    )

        val_yaml = pkg / "validation.yaml"
        if val_yaml.exists():
            vdoc = load_yaml(val_yaml)
            v = make_validator(VALIDATION_SCHEMA)
            for err in v.iter_errors(vdoc):
                errors.append(f"[models/{pkg.name}/validation.yaml] {fmt(err)}")
            if vdoc.get("model_id") != entry.get("model_id"):
                errors.append(f"[models/{pkg.name}/validation.yaml] model_id 与 model.yaml 不一致")

            # validation.yaml 的结论与 model.yaml 的状态必须同源。分开写就会漂：
            # 「这个模型验证到哪一步」取决于你打开哪份文件，是下游最怕的那种不一致。
            # blocked 是个例外：它表达「环境/外部条件不允许」，对应 execution_status。
            overall = vdoc.get("overall_status")
            declared = entry.get("validation_status")
            if overall == "blocked":
                if entry.get("execution_status") != "blocked":
                    errors.append(
                        f"[models/{pkg.name}] validation.yaml 说 blocked，"
                        f"但 model.yaml 的 execution_status={entry.get('execution_status')!r}"
                    )
            elif overall != declared:
                errors.append(
                    f"[models/{pkg.name}] overall_status 与 validation_status 不一致: "
                    f"validation.yaml={overall!r} model.yaml={declared!r}"
                )

            # 纪律八的跨文件部分：l2_exemption 必须落在一条真实存在、gating、且已通过的
            # 检查上。schema 只看得见 model.yaml，看不见 validation.yaml，
            # 所以「豁免有没有依据」只能在这里判。
            # 不这么做的话，l2_exemption 就只是一句「我这个模型比较特别」。
            ex = entry.get("l2_exemption")
            if isinstance(ex, dict):
                anchor = ex.get("evidence") or ""
                m = re.search(r"#([A-Za-z0-9_]+)\s*$", anchor)
                if not m:
                    errors.append(
                        f"[{tag}] l2_exemption.evidence 必须以 #<check_id> 结尾，"
                        f"当前是 {anchor!r}——否则无法定位到具体检查"
                    )
                else:
                    cid = m.group(1)
                    checks = {c.get("check_id"): c for c in (vdoc.get("checks") or [])}
                    chk = checks.get(cid)
                    if chk is None:
                        errors.append(
                            f"[{tag}] l2_exemption 指向的检查 {cid!r} 在 validation.yaml 里不存在"
                        )
                    elif chk.get("gating") is not True:
                        errors.append(
                            f"[{tag}] l2_exemption 指向的检查 {cid!r} 不是 gating——"
                            "非 gating 的检查失败都不阻断 L2，用它来支撑豁免是自相矛盾"
                        )
                    elif chk.get("status") != "pass":
                        errors.append(
                            f"[{tag}] l2_exemption 指向的检查 {cid!r} 状态是 "
                            f"{chk.get('status')!r}，未通过不能作为豁免依据"
                        )

            # 两份拷贝对「是否豁免 L2」必须同答，否则「这个模型能不能做 L2」取决于查哪份文件
            #
            # reg 为 None 表示「模型包在、注册表里没有这条」。这种情况上面已经报过
            # 一次，这里再做「两份是否同答」没有意义——没有第二份可比。
            # 不加这个分支的后果是 AttributeError：一条本该读作「你忘了登记」
            # 的错误，变成整个自检崩在一段 traceback 上（2026-12-01 试脚手架时踩到）。
            if reg is not None:
                reg_ex = reg.get("l2_exemption")
                if isinstance(reg_ex, dict) != isinstance(ex, dict):
                    errors.append(
                        f"[{tag}] l2_exemption 与注册表不一致: "
                        f"模型包={'有' if isinstance(ex, dict) else 'null'} "
                        f"注册表={'有' if isinstance(reg_ex, dict) else 'null'}"
                    )
                elif isinstance(ex, dict) and isinstance(reg_ex, dict):
                    if (reg_ex.get("evidence") or "") != (ex.get("evidence") or ""):
                        errors.append(
                            f"[{tag}] l2_exemption.evidence 与注册表不一致——豁免依据必须是同一处"
                        )

            # 纪律九的跨文件部分：execution.status=tested 必须指向真实存在的脚本与产物。
            # schema 只保证 evidence 字段在场，看不见文件系统。不查存在性的话，
            # evidence 可以写成任意不存在的路径，tested 依然与 implemented 无异。
            # 这条检查本身要有意义，就必须能在一个「写了假路径」的条目上报错——
            # tests/test_license_audit.py 里的 LedgerGuardTest 用同样手法反证过台账。
            execu = entry.get("execution")
            if isinstance(execu, dict) and execu.get("status") == "tested":
                ev = execu.get("evidence")
                if not isinstance(ev, dict):
                    # schema 已经拦了，这里不重复报，只做文件存在性
                    pass
                else:
                    for field_name in ("script", "artifact"):
                        rel = ev.get(field_name)
                        if not rel:
                            continue
                        if not (ROOT / rel).exists():
                            errors.append(
                                f"[{tag}] execution.evidence.{field_name} 指向的文件不存在: "
                                f"{rel}——tested 必须有可复核的本机产物，"
                                "否则它与 implemented 没有区别"
                            )

            # 两份拷贝的 execution 必须同答。不查这个的话，
            # 「适配器到底跑通了没有」取决于打开的是哪份文件——
            # registry 说 implemented、model.yaml 说 tested，两边都「有据」，
            # 而下游读哪份就得到哪个结论。l2_exemption 已经防了这个坑，execution 同样需要。
            #
            # 同样要先判 reg 是否存在。同一处坑在这个函数里出现过两次：
            # 一个「模型包在、注册表没登记」的孤儿包会让整份自检崩掉，
            # 而它本该只报一句「你忘了登记」。tests/test_csv_plugins.py 里
            # RegistryRobustnessTest 就是为这两处写的。
            if reg is not None:
                reg_exec = reg.get("execution")
                if isinstance(execu, dict) and isinstance(reg_exec, dict):
                    if execu.get("status") != reg_exec.get("status"):
                        errors.append(
                            f"[{tag}] execution.status 与注册表不一致: "
                            f"模型包={execu.get('status')!r} 注册表={reg_exec.get('status')!r}"
                        )
                elif isinstance(execu, dict) != isinstance(reg_exec, dict):
                    errors.append(
                        f"[{tag}] execution 与注册表不一致: "
                        f"模型包={'有' if isinstance(execu, dict) else 'null'} "
                        f"注册表={'有' if isinstance(reg_exec, dict) else 'null'}"
                    )

    return checked


def check_package_coverage(errors: list[str], registry: dict) -> None:
    """注册表声明了「跑通了」，就必须有对应的模型包。这条以前没有。

    2026-11-29 发现的真实漏洞：`casal` 在注册表里是 runs_example / l1_software_repro，
    但 `models/casal2/`（当时叫这个名）下只有一个脚本，没有 model.yaml 也没有 validation.yaml。
    check_model_packages 是**正向遍历**（先有目录、再找 model.yaml，没有就 `continue`），
    所以「注册表说有、目录里没有」这类缺失它永远看不见——绿是假绿。

    这里反过来查：从注册表出发，凡 execution_status != not_tested 的条目，
    必须能找到 models/<model_id>/model.yaml；且 validation_status != not_tested 时，
    还必须有 validation.yaml。目录名必须与 model_id 完全一致（不许 casal2 对 casal），
    因为 model.yaml 内部也要求 model_id == 目录名，两套不同名只会让下游找错文件。
    """
    if not MODELS_DIR.is_dir():
        return
    dirs = {p.name for p in MODELS_DIR.iterdir() if p.is_dir()}

    for m in registry.get("models") or []:
        mid = m.get("model_id")
        if not mid:
            continue
        exec_status = m.get("execution_status")
        val_status = m.get("validation_status")
        # dropped 与 not_tested 在「要不要模型包」这件事上同类：都没跑过，都不该有包。
        # 区别只在语义（前者已判死刑，后者还没轮到），不影响这条检查的判据。
        if exec_status in ("not_tested", "dropped"):
            if val_status != "not_tested":
                errors.append(
                    f"[registry] {mid}: validation_status={val_status!r} 但 execution_status={exec_status}"
                    " ——没跑过的模型不可能有验证结论"
                )
            continue

        pkg = MODELS_DIR / mid
        if mid not in dirs:
            near = sorted(d for d in dirs if d.startswith(mid) or mid.startswith(d))
            hint = f"；相近目录: {near}" if near else ""
            errors.append(
                f"[registry] {mid}: execution_status={exec_status!r} 但没有 models/{mid}/ 目录"
                f"（目录名必须等于 model_id）{hint}"
            )
            continue

        if not (pkg / "model.yaml").exists():
            errors.append(
                f"[registry] {mid}: execution_status={exec_status!r} 但 models/{mid}/model.yaml 不存在"
                " ——状态写在注册表里、证据不在模型包里，下游无法复核"
            )
            continue

        if val_status != "not_tested" and not (pkg / "validation.yaml").exists():
            errors.append(
                f"[registry] {mid}: validation_status={val_status!r} 但 models/{mid}/validation.yaml 不存在"
                " ——验证等级必须有可复核的检查项，不能只在注册表里写一行"
            )


def check_selection_profiles(errors: list[str], registry: dict) -> int:
    """选型档案与注册表的交叉核对。这是「谁能回答什么」的唯一来源，漂移代价最高。"""
    files = sorted(glob.glob(PROFILE_GLOB))
    if not files:
        errors.append("[selection] 未找到任何选型档案（library/selection/profiles/*.yaml）")
        return 0

    schema = load_json(SELECTION_SCHEMA)
    validator = make_validator(SELECTION_SCHEMA)
    q_enum = set(schema["$defs"]["question"]["properties"]["id"]["enum"])
    d_enum_a = set(schema["$defs"]["data_requirement"]["properties"]["id"]["enum"])
    d_enum_b = set(schema["$defs"]["recommended_item"]["properties"]["id"]["enum"])
    if d_enum_a != d_enum_b:
        errors.append(
            f"[selection] schema 内两处 data_items 枚举不一致: only_in_required={sorted(d_enum_a - d_enum_b)} "
            f"only_in_recommended={sorted(d_enum_b - d_enum_a)}"
        )

    dims = load_yaml(DIMENSIONS) if DIMENSIONS.exists() else {}
    dim_q = {q.get("id") for q in (dims.get("questions") or [])}
    dim_d = {d.get("id") for d in (dims.get("data_items") or [])}
    if dim_q != q_enum:
        errors.append(f"[selection] 问题词表漂移: schema-only={sorted(q_enum - dim_q)} dimensions-only={sorted(dim_q - q_enum)}")
    if dim_d != d_enum_a:
        errors.append(f"[selection] 数据词表漂移: schema-only={sorted(d_enum_a - dim_d)} dimensions-only={sorted(dim_d - d_enum_a)}")

    by_id = {m.get("model_id"): m for m in (registry.get("models") or [])}
    seen: list[str] = []
    checked = 0

    for path in files:
        doc = load_yaml(Path(path))
        tag = f"selection/{Path(path).name}"
        for err in validator.iter_errors(doc):
            errors.append(f"[{tag}] {fmt(err)}")

        for prof in doc.get("profiles") or []:
            checked += 1
            mid = prof.get("model_id")
            if mid in seen:
                errors.append(f"[{tag}] 档案重复: {mid}")
            seen.append(mid)
            reg = by_id.get(mid)
            if reg is None:
                errors.append(f"[{tag}] {mid} 在注册表中不存在（选型档案不能凭空造模型）")
                continue

            qids = [q.get("id") for q in prof.get("questions") or []]
            if len(set(qids)) != len(qids):
                dups = sorted({q for q in qids if qids.count(q) > 1})
                errors.append(f"[{tag}] {mid} 问题 id 重复: {dups}")
            if set(qids) != q_enum:
                errors.append(
                    f"[{tag}] {mid} 未对全部问题表态: 缺={sorted(q_enum - set(qids))} 多={sorted(set(qids) - q_enum)}"
                )

            levels = {q.get("id"): q.get("level") for q in prof.get("questions") or []}
            role = reg.get("role")
            answered = [q for q, lv in levels.items() if lv != "not_supported"]
            primary = [q for q, lv in levels.items() if lv == "primary"]

            # 角色纪律：这一条防的是「把工具当模型推荐」
            if role == "interface" and answered:
                errors.append(f"[{tag}] {mid} role=interface 不应声称能回答任何问题，但标了: {answered}")
            if role == "data_source":
                extra = [q for q in answered if q != "life_history_params"]
                if extra:
                    errors.append(
                        f"[{tag}] {mid} role=data_source 只能提供 life_history_params（参数来源），多标了: {extra}"
                    )
            if role == "decision_support":
                extra = [q for q in answered if q != "method_selection"]
                if extra:
                    errors.append(f"[{tag}] {mid} role=decision_support 只应回答 method_selection，多标了: {extra}")
            if role in ("estimation_module", "index_model", "mse_toolkit", "framework") and "status_vs_reference" in primary:
                errors.append(
                    f"[{tag}] {mid} role={role} 不能把 status_vs_reference 标为 primary（它不是评估模型）"
                )

            # 证据等级纪律：tested_here 是本项目「实跑过」的硬声明，不能自称。
            # 必须有对应的 runs_example，且不能是 not_tested——否则档案比实际进度更乐观。
            prov = prof.get("provenance")
            if prov == "tested_here":
                if reg.get("execution_status") != "runs_example":
                    errors.append(
                        f"[{tag}] {mid} provenance=tested_here 但注册表 execution_status="
                        f"{reg.get('execution_status')}，必须是 runs_example"
                    )
                if reg.get("validation_status") == "not_tested":
                    errors.append(
                        f"[{tag}] {mid} provenance=tested_here 但 validation_status=not_tested"
                    )

            # 评估类条目必须说清「最少要什么数据」，否则无从判断可行性
            essential = (prof.get("data_requirements") or {}).get("essential") or []
            if role in ("assessment_model", "assessment_interface", "estimation_module",
                        "framework", "mse_toolkit", "index_model") and not essential:
                errors.append(f"[{tag}] {mid} role={role} 的 essential 数据项不能为空")

    reg_ids = set(by_id)
    missing = sorted(reg_ids - set(seen))
    orphan = sorted(set(seen) - reg_ids)
    if missing:
        errors.append(f"[selection] 注册表条目缺选型档案（{len(missing)} 个）: {missing}")
    if orphan:
        errors.append(f"[selection] 档案里有注册表没有的 model_id: {orphan}")

    return checked


# ---------------- 仓库资产：gitlink 与随包文档 ----------------
#
# 这两类问题的共同形态是「台账全绿，资产不在」：
#   models/cmsy/src 与 models/ss3/examples 以 gitlink（mode 160000）躺在索引里，
#   却一直没有 .gitmodules 映射。`git submodule status` 直接 fatal，新克隆拿到
#   两个空目录，而 cmsy 的函数副本与行号 evidence、ss3 的模板目录全都指过去。
#   空目录不会让任何既有检查变红——它们查的都是台账里的字符串。
#
# 所以这里查的是「字符串背后的东西还在不在」。

_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def _git(*args: str) -> str | None:
    """在仓库根跑一条 git 命令；不是 git 仓库或 git 不可用时返回 None。

    None 表示「这个问题在这里不成立」，调用方跳过而不是报错：
    校验器会被拷到没有 .git 的目录里单独跑（测试就这么用）。
    """
    try:
        out = subprocess.run(["git", "-C", str(ROOT), *args],
                             capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout if out.returncode == 0 else None


def gitlinks() -> dict[str, str]:
    """索引里的 gitlink：{path: commit}。"""
    out = _git("ls-files", "-s")
    if out is None:
        return {}
    found: dict[str, str] = {}
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 4 and parts[0] == "160000":
            found[parts[3]] = parts[1]
    return found


def submodule_paths() -> dict[str, str]:
    """.gitmodules 里登记的 {path: name}。"""
    out = _git("config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$")
    if not out:
        return {}
    mapping: dict[str, str] = {}
    for ln in out.splitlines():
        key, _, path = ln.partition(" ")
        mapping[path.strip()] = key[len("submodule."):-len(".path")]
    return mapping


def check_repo_assets(errors: list[str]) -> None:
    """gitlink 必须有 .gitmodules 映射且已检出；随包文档的相对路径必须落盘。"""
    links = gitlinks()
    mapped = submodule_paths()

    for path, commit in sorted(links.items()):
        if path not in mapped:
            errors.append(
                f"[git] {path} 是 gitlink（{commit[:12]}）但 .gitmodules 里没有映射："
                f'新克隆只会得到一个空目录，也无从知道该从哪恢复。补 [submodule "{path}"]。')
            continue
        target = ROOT / path
        if not target.is_dir() or not any(target.iterdir()):
            errors.append(f"[git] submodule {path} 未检出（目录为空）："
                          f"git submodule update --init {path}")

    if not MODELS_DIR.is_dir():
        return
    for pkg in sorted(p for p in MODELS_DIR.iterdir() if p.is_dir()):
        model_yaml = pkg / "model.yaml"
        if not model_yaml.exists():
            continue
        docs = (load_yaml(model_yaml).get("sources") or {}).get("docs")
        if not isinstance(docs, str) or _SCHEME_RE.match(docs):
            continue  # 网址无从查盘；null 由 schema 负责
        if (ROOT / docs).exists():
            continue
        owner = next((g for g in links if docs.startswith(g.rstrip("/") + "/")), None)
        hint = (f"它在 submodule {owner} 里，先 git submodule update --init {owner}"
                if owner else "台账说它有文档，盘上没有")
        errors.append(f"[models/{pkg.name}] sources.docs 指向 {docs}，文件不存在。{hint}")


def main() -> int:
    errors: list[str] = []

    for path in (MODEL_SCHEMA, VALIDATION_SCHEMA, SELECTION_SCHEMA):
        try:
            make_validator(path)
        except Exception as exc:  # schema 本身坏了，后续检查全部无意义
            print(f"Schema 加载失败 {path}: {exc}")
            return 1

    registry = check_registry(errors)
    models = registry.get("models") or []
    pkg_count = check_model_packages(errors, registry)
    check_package_coverage(errors, registry)
    prof_count = check_selection_profiles(errors, registry)
    check_repo_assets(errors)

    from collections import Counter

    print(f"schema_version: {registry.get('schema_version')}")
    print(f"注册表条目: {len(models)}")
    print(f"source_status: {dict(Counter(m.get('source_status') for m in models))}")
    print(f"license_status: {dict(Counter(m.get('license_status') for m in models))}")
    print(f"execution_status: {dict(Counter(m.get('execution_status') for m in models))}")
    print(f"validation_status: {dict(Counter(m.get('validation_status') for m in models))}")
    print(f"batch: {dict(sorted(Counter(m.get('batch') for m in models).items()))}")
    print(f"agent_ready=true: {sum(1 for m in models if m.get('agent_ready'))}")
    print(f"模型包（含 model.yaml）: {pkg_count}")
    print(f"选型档案: {prof_count}")

    if errors:
        print(f"\n发现 {len(errors)} 条违规:")
        for e in errors:
            print("  -", e)
        return 1

    print("\n通过：Schema、词表、链接纪律与模型包一致性均符合规范。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
