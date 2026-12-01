# -*- coding: utf-8 -*-
"""工具层：多智能体能做的「确定的事」。

设计原则只有一条——**每个工具的输出都必须能被独立复核**。
角色（intake/selector/reporter）可以说错话，但它们不能编数字；所有数字从
这里出，而这里只做三件事：读文件、调已有模块、跑已有脚本。

为什么工具不交给 LLM 自己「决定调用什么」：
  这个领域的错误代价太高。选错模型不是「答案差一点」，是给出一个语义不同的
  数然后被当成结论引用。所以这里用固定的工具集合，角色只能在这几个里选，
  参数也只能是工具能校验的形状。
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from agent.contracts import Choice, DataReport, Outcome

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import data_probe  # noqa: E402

REGISTRY = ROOT / "registry" / "models.yaml"
EXECUTABLES = ROOT / "registry" / "executables.yaml"

# 「能吃用户数据」的口径，以 assess.py 的白名单为真相源，不在这里另写一份。
#
# 为什么不用手写常量：本轮就踩过。一开始把 jabba / cmsypp 也写进来（它们确实
# 有吃 CSV 的脚本），但这两个的主入口是硬编码输出目录的示例脚本，agent 走
# run() 会直接拒绝——于是「目录说有 7 个能吃 CSV」和「实际只能跑 5 个」对不上。
def csv_capable() -> set[str]:
    """能吃「渔获 CSV」且本进程能真正调起的模型。"""
    try:
        return set(_assess_module().CSV_MODELS)
    except Exception:
        return {
            mid for mid, e in load_exec().items()
            if e.get("kind") == "adapter" and "catch_series" in (e.get("data_input") or [])
        }


def other_data_capable() -> set[str]:
    """要吃「非渔获序列」形态数据的模型：体长组成、SS3 目录、生态模型配置。

    只算**真跑通过**的条目。执行契约里有 data_input 不等于它现在能吃——
    脚手架会给新模型登记 data_input，但一次都没跑过；把它算进来，
    「吃其他形态数据：…、zz_selftest」就是一句凭空的承诺。
    """
    reg = load_registry()
    return {
        mid for mid, e in load_exec().items()
        if e.get("kind") == "adapter" and e.get("data_input")
        and mid not in csv_capable()
        and (reg.get(mid) or {}).get("execution_status") == "runs_example"
    }


# --------------------------------------------------------------------------- #
# 读台账
# --------------------------------------------------------------------------- #
def load_registry() -> dict[str, dict[str, Any]]:
    d = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    return {m["model_id"]: m for m in d.get("models") or []}


def load_exec() -> dict[str, dict[str, Any]]:
    if not EXECUTABLES.exists():
        return {}
    d = yaml.safe_load(EXECUTABLES.read_text(encoding="utf-8"))
    return {m["model_id"]: m for m in d.get("models") or []}


def humanize(text: Any) -> str:
    """把内部 id 换成人话。选型器的理由文本里混着 `abundance_index(≥10年)`
    这种写法，原样摆给用户等于让他在报告里查表。只替换已知 id，不猜别的。
    """
    s = str(text or "")
    for k in sorted(ITEM_ZH, key=len, reverse=True):
        s = s.replace(k, ITEM_ZH[k])
    return s


def catalog() -> list[dict[str, Any]]:
    """模型清单：能不能跑、吃什么数据、能不能自动调度。

    这三个维度必须分开报。把「跑通过」直接说成「支持分析你的数据」，
    是本库最容易犯也最伤人的一个错。
    """
    reg, ex = load_registry(), load_exec()
    rows: list[dict[str, Any]] = []
    for mid, m in reg.items():
        e = ex.get(mid) or {}
        status = m.get("execution_status")
        pool = e.get("pool") or ("auto" if e else "none")
        data_input = e.get("data_input") or []
        runs = status == "runs_example"
        rows.append({
            "model_id": mid,
            "name": m.get("name_zh") or m.get("name"),
            "role": m.get("role"),
            "execution_status": status,
            "runs": runs,
            # 登记了但一次没跑过。它既不进推荐，也不该出现在「能吃你的数据」里：
            # 声称能力的唯一依据是本项目真跑过，而不是台账里有一行字。
            "pending": not runs,
            "schedulable": pool == "auto" and runs,
            "takes_user_data": bool(data_input) and runs,
            "data_input": data_input,
            "repro_only": bool(e.get("repro_only")) or not data_input,
            "agent_ready": bool(m.get("agent_ready")),
            "pool": pool,
        })
    return sorted(rows, key=lambda r: (not r["runs"], r["model_id"]))


def catalog_digest() -> dict[str, Any]:
    rows = catalog()
    return {
        "total": len(rows),
        "run_example": sum(1 for r in rows if r["runs"]),
        "schedulable": sum(1 for r in rows if r["schedulable"]),
        "takes_user_data": sum(1 for r in rows if r["takes_user_data"]),
        "repro_only": sum(1 for r in rows if r["runs"] and r["repro_only"]),
        "not_running": [r["model_id"] for r in rows if not r["runs"]],
        "pending": [r["model_id"] for r in rows if r["pending"]],
    }


# --------------------------------------------------------------------------- #
# 数据体检
# --------------------------------------------------------------------------- #
def probe(catch_path: str | None, index_path: str | None = None) -> DataReport:
    if not catch_path:
        return DataReport(ok=False, blocking=["没有提供渔获数据文件"], summary="没有可检查的数据")

    try:
        bundle = data_probe.probe(catch_path, index_path)
    except Exception as exc:
        return DataReport(ok=False, blocking=[f"读取失败：{exc}"], summary="数据读不进来")

    b = bundle.to_dict()
    items = bundle.data_items()
    catch = b.get("catch") or {}
    index = b.get("index") or {}

    return DataReport(
        ok=bundle.ok(),
        catch_years=list(range(catch.get("year_min") or 0, (catch.get("year_max") or 0) + 1)),
        index_years=list(range(index.get("year_min") or 0, (index.get("year_max") or 0) + 1)) if index else [],
        catch_span=catch.get("span") or 0,
        index_span=index.get("span") or 0,
        blocking=[str(f) for f in bundle.blocking()],
        warnings=[str(f) for f in bundle.findings if f.level == "warn"],
        items=items,
        summary=(
            f"渔获 {catch.get('n_years')} 年（{catch.get('year_min')}–{catch.get('year_max')}）"
            + (f"，指数 {index.get('n_years')} 年" if index else "，无指数")
        ),
    )


# --------------------------------------------------------------------------- #
# 选型（复用 assess.py 的判定，不另写一套）
# --------------------------------------------------------------------------- #
def _assess_module():
    spec = importlib.util.spec_from_file_location("_assess_cli", ROOT / "assess.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# 数据项 id → 人话。这些 id 是选型器的内部词汇，直接摆给用户等于让他去查表。
ITEM_ZH = {
    "catch_series": "逐年渔获",
    "abundance_index": "丰度指数",
    "abundance_index_multi": "多条指数",
    "length_composition": "体长组成",
    "age_composition": "年龄组成",
    "catch_at_age": "渔获年龄矩阵",
    "growth_params": "生长参数",
    "natural_mortality": "自然死亡系数",
    "maturity_selectivity": "成熟与选择性",
    "depletion_prior": "耗竭率先验",
    "stock_recruit_prior": "恢复力先验",
    "tagging_data": "标记重捕",
    "diet_composition": "食性组成",
}


# 「缺这一项，用户一句话就能补」的映射：数据项 → (参数名, 怎么给)
FILLABLE = {
    "stock_recruit_prior": ("resilience", "恢复力档位：高 / 中 / 低 / 很低（或用 r 区间，如 0.2,0.8）"),
    "depletion_prior": ("depletion", "末端耗竭率区间，如 0.2,0.7"),
    "natural_mortality": ("m_prior", "自然死亡系数先验：「中位数,对数标准差」，如 0.055,0.4"),
    "maturity_selectivity": ("agemat", "成熟年龄，如 4"),
}


def select(have: dict[str, int | None], questions: list[str] | None = None) -> Choice:
    """按「手里有什么数据」+「想回答什么问题」挑模型。

    这里刻意复用 assess.py 的 run_selection，而不是写一份更聪明的版本：
    两套判定标准迟早会漂移，而漂移时两边都不报错——用户会看到「网页说能跑、
    agent 说不能跑」。一个真相源比「更懂用户」重要。
    """
    qs = questions or ["status_vs_reference"]
    try:
        buckets = _assess_module().run_selection(qs, have)
    except Exception as exc:
        return Choice(ok=False, why=f"选型器调用失败：{exc}")

    csv_ok = csv_capable()
    ready = [r for r in (buckets.get("ready") or []) if r["model_id"] in csv_ok]
    conditional = [r for r in (buckets.get("conditional") or []) if r["model_id"] in csv_ok]
    infeasible = [r for r in (buckets.get("infeasible") or []) if r["model_id"] in csv_ok]

    choice = Choice(
        alternatives=[{"model_id": r["model_id"], "name": r.get("name"),
                       "confidence": r.get("confidence")} for r in (ready + conditional)[:5]],
    )

    # 把「缺什么」拆成两类：补得上的（用户给个数）与补不上的（没有就是没有）。
    # 不拆的话，cmsy 会因为「缺恢复力先验」和 spict 的「缺十年指数」并排出现，
    # 而前者一句话就能解决、后者要去做一次调查——两者的可行动性差一个量级。
    for r in conditional + infeasible:
        gaps = []
        for reason in r.get("reasons") or r.get("shortfalls") or []:
            s = str(reason)
            # 只看「缺数据」这一种原因。「不回答所问问题」不是数据缺口——
            # 把它算进来，cmsy 会因为「档案里它不直接答 overfishing」被判成
            # 「补不了」，而它真正缺的只有一个恢复力先验。两件事混算的代价
            # 是把一个能跑的模型判死。
            if not s.startswith("缺必需数据"):
                continue
            body = s.split("：", 1)[-1]
            for token in body.replace("，", "、").split("、"):
                token = re.sub(r"[（(].*?[)）]", "", token).strip()
                if token:
                    gaps.append(token)
        fixable = [g for g in gaps if g in FILLABLE]
        unfixable = [g for g in gaps if g not in FILLABLE]
        if fixable and not unfixable:
            choice.fillable.append({
                "model_id": r["model_id"],
                "name": r.get("name"),
                "confidence": r.get("confidence"),
                "needs": [{"item": g, "param": FILLABLE[g][0], "how": FILLABLE[g][1]} for g in fixable],
            })
        else:
            choice.rejected.append({
                "model_id": r["model_id"],
                "reason": "、".join(str(x) for x in (r.get("reasons") or [])[:2]),
                "unfixable": unfixable,
            })

    if ready:
        top = ready[0]
        choice.ok = True
        choice.model_id = top["model_id"]
        choice.name = top.get("name")
        choice.why = (
            f"{top['model_id']} 直接满足条件（推荐档位 {top.get('confidence')}），"
            f"且吃你手里的数据（{'、'.join(ITEM_ZH.get(k, k) for k in sorted(have)) or '渔获'}）。"
        )
        return choice

    # 没有直接可用的：如果有「补一句就能跑」的，不要判死，交给上层去问
    # 排序：先按「要几个输入」（少的最省事），再按推荐档位。
    # 只按 confidence 排会把 dbsra（要 M 先验 + 耗竭先验 + 成熟年龄）排在
    # cmsy（只要一个恢复力档）前面——用户被问三个数，多半就放弃了。
    order = {"high": 0, "medium": 1, "low": 2}
    choice.fillable.sort(key=lambda x: (len(x["needs"]), order.get(str(x.get("confidence") or "low"), 2)))

    if choice.fillable:
        best = choice.fillable[0]
        needs = "；".join(f"{n['how']}（参数 --{n['param'].replace('_', '-')}）" for n in best["needs"])
        choice.ok = False
        choice.model_id = best["model_id"]
        choice.why = (f"{best['model_id']} 只差一项可补的先验就能跑：{needs}。"
                      "这不是数据不够，是缺一个只有你能给的专业判断。")
        return choice

    choice.ok = False
    choice.why = (
        "现有数据不足以跑能给出资源状态结论的模型。"
        + ("这些数据缺口补不了（要再做一次调查或整理）："
           + "；".join(f"{r['model_id']}（{'、'.join(r['unfixable'][:3])}）" for r in choice.rejected[:3])
           if choice.rejected else "")
    )
    return choice


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #
# assess.py 真正接受的「模型参数」。params 里混进来的其它键必须在这里挡掉：
# 不挡的话 argparse 会以退出码 2 退出、stdout 为空，上层只能看到「退出码 2:」，
# 看起来像模型跑失败，实际是参数没被认识。实测踩过：data_dir 是给侦察角色用的，
# 被一起透传后 aspic「失败」了一次。
ASSESS_FLAGS = {
    "agemat", "depletion", "m_prior", "nsims", "age_csv", "resilience",
    "r_range", "startbio", "endbio", "npoints", "seed", "question",
}


def run(model_id: str, *, catch: str | None = None, index: str | None = None,
        params: dict[str, Any] | None = None, outdir: str | Path | None = None,
        timeout_s: float = 900.0, reuse: bool = False) -> Outcome:
    reg = load_registry().get(model_id)
    ex = load_exec().get(model_id)
    if reg is None:
        return Outcome(ok=False, model_id=model_id, error=f"{model_id} 不在 registry 里")
    if ex is None:
        return Outcome(ok=False, model_id=model_id, error=f"{model_id} 没有可执行入口（executables.yaml 未登记）")

    params = params or {}
    started = time.monotonic()

    # 两条执行路径，区分依据是「有没有手写 adapter」：
    #   adapter 类吃结构化 CSV，参数多，走 assess.py 的既有组装逻辑；
    #   script 类只跑脚本，走 ScriptAdapter。
    # 不让一条路径兼顾两者——assess.py 有 4 步体检/选型的副作用，对脚本类模型不适用。
    if ex.get("kind") == "adapter":
        return _run_via_cli(model_id, catch, index, params, outdir, timeout_s, reuse)
    return _run_via_script(model_id, catch, index, outdir, timeout_s, started)


def _run_via_script(model_id: str, catch: str | None, index: str | None,
                    outdir: str | Path | None, timeout_s: float, started: float) -> Outcome:
    from adapters.script_adapter import ScriptAdapter
    from core.assessment_adapter import AdapterError

    if catch:
        return Outcome(
            ok=False, model_id=model_id,
            error=(f"{model_id} 没有接用户数据的入口：它只跑包内自带示例。"
                   "把用户数据喂进去只会产出一份与用户无关的报告——所以这里直接拒绝，"
                   "不静默忽略。"),
        )
    work = Path(outdir or (ROOT / "agent" / "runs"))
    try:
        a = ScriptAdapter(work, model_id)
        art = a.run({}, {}, timeout_s=timeout_s, reuse=False)
        res = a.extract_results(art)
        dg = a.diagnose(art)
        return Outcome(
            ok=True, model_id=model_id,
            # 脚本类模型的诊断只是「产物写出来了、JSON 合法」，本来就到不了
            # 「结论可用」这一层，故 usable 跟着 all_passed，且在报告里由
            # result_kind=software_repro 再拦一道
            usable=bool(dg.get("all_passed")),
            seconds=round(time.monotonic() - started, 1),
            result_kind=res["result_kind"],
            headline=res["headline"], raw=res["report"],
            diagnostics=dg, trace_id=art.trace_id,
            run_dir=str(work),
        )
    except AdapterError as exc:
        return Outcome(ok=False, model_id=model_id,
                       seconds=round(time.monotonic() - started, 1),
                       error=f"{exc.code}: {exc.message}")


def _run_via_cli(model_id: str, catch: str | None, index: str | None,
                 params: dict[str, Any], outdir: str | Path | None,
                 timeout_s: float, reuse: bool) -> Outcome:
    if not catch:
        return Outcome(ok=False, model_id=model_id, error=f"{model_id} 需要渔获 CSV，但没给")
    out = Path(outdir or (ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S")))
    out.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, str(ROOT / "assess.py"), "--catch", str(catch),
            "--model", model_id, "--out", str(out), "--timeout", str(timeout_s)]
    if index:
        argv += ["--index", str(index)]
    for key, val in params.items():
        if key not in ASSESS_FLAGS:
            continue                       # 白名单外的一律不透传，理由见 ASSESS_FLAGS
        if val is None or val == "":
            continue
        flag = "--" + key.replace("_", "-")
        if isinstance(val, bool):
            if val:
                argv.append(flag)
        else:
            argv += [flag, str(val)]
    if reuse:
        argv.append("--reuse")

    started = time.monotonic()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout_s + 60)
    except subprocess.TimeoutExpired:
        return Outcome(ok=False, model_id=model_id, error=f"超过 {timeout_s:.0f} 秒未结束")

    (out / "agent_stdout.log").write_text((proc.stdout or "") + "\n" + (proc.stderr or ""),
                                          encoding="utf-8", errors="replace")
    aj = out / "assessment.json"
    if proc.returncode != 0 or not aj.exists():
        tail = (proc.stdout or "").strip().splitlines()[-6:]
        return Outcome(ok=False, model_id=model_id,
                       seconds=round(time.monotonic() - started, 1),
                       error=f"退出码 {proc.returncode}: " + " | ".join(tail))

    payload = json.loads(aj.read_text(encoding="utf-8"))
    ex = (payload.get("executed") or {})
    results = ex.get("results") or {}
    diag = ex.get("diagnostics") or {}
    # usable 由适配器判定（收敛、贴边、拟合质量、contrast…）。缺这个字段
    # 就按「不可用」处理：宁可让用户多看一眼诊断，也不能让一个没判过的数
    # 直接进结论区。
    usable = diag.get("usable")
    usable = True if usable is None and not diag else bool(usable)
    failed = [
        {"check": k, "criterion": v.get("criterion"), "value": v.get("value")}
        for k, v in (diag.get("items") or {}).items()
        if isinstance(v, dict) and v.get("pass") is False
    ]
    return Outcome(
        ok=ex.get("status") == "ok",
        usable=usable,
        model_id=model_id,
        seconds=round(time.monotonic() - started, 1),
        result_kind="stock_assessment",
        headline=_headline_from_quantities(results),
        raw=results,
        diagnostics=diag,
        failed_checks=failed,
        error="" if ex.get("status") == "ok" else str(ex.get("reason") or "执行未产出结果"),
        trace_id=str(ex.get("trace_id") or ""),
        run_dir=str((ex.get("artifact") or {}).get("run_dir") or out),
    )


def _headline_from_quantities(results: dict[str, Any]) -> list[dict[str, Any]]:
    """把 adapter 的 quantities 摊成可展示的行。带区间的一起带上，不取中点。"""
    out: list[dict[str, Any]] = []
    for group, node in (results.get("quantities") or {}).items():
        if not isinstance(node, dict):
            continue
        for key, q in node.items():
            if not isinstance(q, dict):
                continue
            val = q.get("value")
            if val is None:
                continue
            row = {"label": f"{group}.{key}", "value": val, "name": q.get("name") or key}
            for k in ("lo", "hi", "unit"):
                if q.get(k) is not None:
                    row[k] = q[k]
            out.append(row)
    return out[:20]
