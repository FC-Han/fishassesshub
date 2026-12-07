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
import os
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

# 子进程「起不来」时重试一次。
#
# 实测到的形态：同一份渔获、同一条命令、同一个解释器，在服务进程的请求线程里
# 0.02 秒就以退出码 5 结束、stdout/stderr 全空；把那条命令原样贴进终端，80 秒
# 正常出结果。能在 0.02 秒里结束，说明它连 Python 都没加载完——这是一次瞬时的
# 进程创建受阻（刚写过的 .py 正被安全软件扫描、文件被独占、进程/句柄配额占满，
# 都会这样），通常几十毫秒后就过去了。
#
# 对这类失败，重试的价值远大于报错：用户在网页上点一下，不该因为一次几十毫秒的
# 拦截就被建议「换个模型」。
_SPAWN_FAST_FAIL_S = 2.0   # 快到这个程度，不可能已经跑过模型
_SPAWN_RETRY = 1
_SPAWN_RETRY_DELAY = 0.8


# 「能吃用户数据」的口径，以 assess.py 的白名单为真相源，不在这里另写一份。
#
# 为什么不用手写常量：本轮就踩过。一开始把 jabba / cmsypp 也写进来（它们确实
# 有吃 CSV 的脚本），但这两个的主入口是硬编码输出目录的示例脚本，agent 走
# run() 会直接拒绝——于是「目录说有 7 个能吃 CSV」和「实际只能跑 5 个」对不上。
def input_items(e: dict[str, Any]) -> list[str]:
    """这个模型吃用户数据的清单。data_entry 优先。

    顶层 data_input 记的是「示例入口要什么」，对双入口模型通常是空的；
    真正吃用户数据的清单写在 data_entry 里。两处取一处，否则新接的入口
    在台账上永远是「什么都不吃」。
    """
    de = e.get("data_entry") or {}
    return [x for x in (de.get("data_input") or e.get("data_input") or []) if x]


def has_user_entry(e: dict[str, Any]) -> bool:
    """有没有接「吃用户数据」的入口。

    两种形态：manifest 里另开 data_entry（脚本类），或者根本不再是 repro_only
    且声明了 data_input（adapter 类）。只有 data_input 没有入口的不算——
    那等于承诺了一件跑不到的事。
    """
    if (e.get("data_entry") or {}).get("script"):
        return True
    return bool(e.get("data_input")) and not e.get("repro_only")


def csv_capable() -> set[str]:
    """能吃「渔获(+指数) CSV」的模型。

    python 插件（assess.py 的 5 个）加上「有用户入口且吃渔获序列」的脚本模型——
    jebba 这类接好 CSV 驱动的脚本模型，如果只认插件表，会一直被判成
    「不能吃用户数据」，然后被选型器过滤掉，用户永远看不到它。
    """
    out: set[str] = set()
    try:
        out |= set(_assess_module().CSV_MODELS)
    except Exception:
        pass
    for mid, e in load_exec().items():
        # 只补 script 类。adapter 类若不在 CSV_MODELS 里，说明它没接进
        # assess.py 的 CSV 入口，这时把它算成「能吃渔获」就是假阳性——
        # 用户照这个去跑会得到一句 skipped。宁可少报，不可虚报。
        if (e.get("kind") == "script" and has_user_entry(e)
                and "catch_series" in input_items(e)):
            out.add(mid)
    return out


def other_data_capable() -> set[str]:
    """要吃「非渔获序列」形态数据的模型：体长组成、SS3 目录、生态模型配置。

    只算**真跑通过**的条目。执行契约里有 data_input 不等于它现在能吃——
    脚手架会给新模型登记 data_input，但一次都没跑过；把它算进来，
    「吃其他形态数据：…、zz_selftest」就是一句凭空的承诺。
    """
    reg = load_registry()
    return {
        mid for mid, e in load_exec().items()
        if has_user_entry(e) and mid not in csv_capable()
        # 只有 script 类能靠 data_entry 调起；adapter 类若既不在 CSV_MODELS
        # 又没有 data_entry，说明它的入口还没接进统一调度——算进来就是
        # 「说能吃、真跑返回 skipped」，这比少报更坏。
        and (e.get("kind") == "script" or (e.get("data_entry") or {}).get("script"))
        and (reg.get(mid) or {}).get("execution_status") == "runs_example"
    }


def catch_series_capable() -> set[str]:
    """吃「渔获序列（+指数）」的模型——决定要不要做 catch/index 预处理。

    为什么单独拎出来：预处理会把任何「看起来不像渔获」的表重写成 `year,catch`。
    对体长频率表做这件事，等于把 `year,length_mm,count` 压成一张只有年份和
    「渔获」两列的表——补出来的那个 catch 数没有任何物理含义，模型还会照常
    收敛。实测过：`跑一下 lbspr` 给了体长表，落到 run_dir 里的是
    `year,catch / 2005,900`，而 900 是体长档的计数。

    口径直接复用 csv_capable()，不另写一份：这两个集合本来就该是同一批模型，
    分开维护迟早出现「预处理认为它吃渔获、执行层认为它不吃」的分裂。
    """
    return csv_capable()


def adapter_not_wired() -> list[str]:
    """有手写适配器、能吃用户数据，但入口还没接进统一调度的模型。

    单独列出来，而不是混进「能吃其他形态数据」：前者是「本库有能力但没接通」，
    后者是「现在就能用」。两件事混着说，用户会照前者去跑，然后拿到 skipped。
    """
    csv_ok = csv_capable()
    other = other_data_capable()
    return sorted(
        mid for mid, e in load_exec().items()
        if e.get("kind") == "adapter" and e.get("data_input")
        and not e.get("repro_only")
        and mid not in csv_ok and mid not in other
    )


# --------------------------------------------------------------------------- #
# 读台账
# --------------------------------------------------------------------------- #
# 台账按 mtime 缓存：`/api/models` 一次要把 registry + executables 读两遍
# （catalog 一遍、各 capability 判定各一遍），实测冷启动后仍要 2 秒以上，
# 网页一进来就卡在左栏。缓存键带 (mtime_ns, size)——改了文件立刻失效，
# 不会出现「改了台账但界面还是旧的」这种更难查的问题。
_YAML_CACHE: dict[Path, tuple[tuple[int, int], Any]] = {}


def _load_yaml_cached(path: Path) -> Any:
    try:
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return None
    hit = _YAML_CACHE.get(path)
    if hit is not None and hit[0] == key:
        return hit[1]
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    _YAML_CACHE[path] = (key, data)
    return data


def load_registry() -> dict[str, dict[str, Any]]:
    d = _load_yaml_cached(REGISTRY) or {}
    return {m["model_id"]: m for m in d.get("models") or []}


def load_exec() -> dict[str, dict[str, Any]]:
    if not EXECUTABLES.exists():
        return {}
    d = _load_yaml_cached(EXECUTABLES) or {}
    return {m["model_id"]: m for m in d.get("models") or []}


def _tail_hint(lines: list[str], limit: int = 400) -> str:
    """从脚本末尾的输出里挑出「它到底说了什么」。

    为什么不直接取最后两行：驱动脚本失败时的末尾几行常常是 R 的包版本提醒，
    实测过一次——

        E_RUN: lbb 以退出码 1 结束 —— Warning message: | package 'Hmisc' was built under R version 4.6.2

    用户拿着这句话去查 Hmisc，而真实原因是更上面一行的 `Data are unsuitable`
    （体长组太少，LBB 判这份数据不适合）。把注释当病因，比不说更费时间。

    取舍：先挑「像错误」的行；一条都没有才退回末行（那时它多半是唯一信息）。
    """
    clean = [str(x).strip() for x in lines if str(x).strip()]
    if not clean:
        return ""
    errish = [ln for ln in clean if any(k in ln.lower() for k in _ERR_WORDS)]
    picked = errish[-2:] if errish else [ln for ln in clean if not any(
        k in ln.lower() for k in _NOISE_WORDS)][-2:]
    return " | ".join(picked or clean[-2:])[:limit]


# 脚本失败时会被误当成原因的噪声行（R / Python 的加载与版本提醒）
_NOISE_WORDS = (
    "warning message", "was built under r version", "attaching package",
    "the following object", "masked from", "loading required package",
    "type 'license'", "type 'citation'", "null device",
)
# 「像错误」的行
_ERR_WORDS = (
    "error", "错误", "失败", "cannot", "can not", "can't", "unable", "not found",
    "no such file", "unsuitable", "invalid", "missing", "缺少", "无法", "不收敛",
)


def humanize(text: Any) -> str:
    """把内部 id 换成人话。选型器的理由文本里混着 `abundance_index(≥10年)`
    这种写法，原样摆给用户等于让他在报告里查表。只替换已知 id，不猜别的。
    """
    s = str(text or "")
    for k in sorted(ITEM_ZH, key=len, reverse=True):
        s = s.replace(k, ITEM_ZH[k])
    return s


_BLOCKED_CACHE: dict[str, str] = {}


def blocked_reason(model_id: str) -> str:
    """这个模型「现在还吃不了你的数据」的**具体**原因。

    模型包里每份 validation.yaml 都写着一行 `# 为什么 agent_ready=false：…`，
    那是核验时下的结论，比这里另写一份更可信——所以直接读它，不重写。
    读不到就返回空串，让调用方退回一句中性的说明，而不是编一个理由。
    """
    if model_id in _BLOCKED_CACHE:
        return _BLOCKED_CACHE[model_id]
    txt = ""
    p = ROOT / "models" / model_id / "validation.yaml"
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            if "agent_ready=false" in line and "：" in line:
                txt = line.split("：", 1)[1].strip()
                break
    except OSError:
        txt = ""
    # 「repro_only，只能证明本库跑得通 X」是内部说法，对用户是循环定义：
    # 它把症状（只跑过示例）当成了原因。缺的其实是装配层，就直接这么说。
    if txt.startswith("repro_only") or "只能证明" in txt:
        txt = "缺「把你的文件装配成它需要的输入」那一步（算法本身跑得通）"
    _BLOCKED_CACHE[model_id] = txt
    return txt


# 会产出「你这份资源现在怎么样」的角色。台账里还有另外四类，它们不该出现在
# 模型清单里：framework（承载别人的容器）、mse_toolkit（要运行模型才能模拟）、
# data_source（下载别人的评估结果）、decision_support（问卷，不数值）。
# 混在一张表里的后果是「32 个模型」被读成「32 个都能跑我的渔获」，
# 而 FLR 的结论其实在 xsa 那条、ramlegacy 取的是别人算好的 B/Bmsy。
CONCLUSION_ROLES = frozenset({
    "assessment_model", "index_model", "estimation_module",
    "assessment_interface", "interface",
})

# 工具箱里每件东西「它是干什么的」一句话。必须给：把它们从模型清单里移出去
# 之后，前端下拉里就只剩模型，mizer 这类会变成「搜不到＝跑不了」——
# 用户看到的不是「按角色分档」，而是「昨天还在，今天没了」。
TOOLBOX_ZH = {
    "flr": "容器框架，结论在 xsa 那条",
    "mizer": "大小谱群落模型，要捕食核与种间作用",
    "ramlegacy": "取别人算好的评估结果，不分析你的数据",
    "ss3sim": "模拟器，产物是模拟样本",
    "ssmse": "MSE 工具，要一个运行模型 + 策略表",
    "openmse": "MSE 框架，同上",
    "fishbase_fishlife": "查 Linf/K/M 先验（按物种名，不按文件）",
}


def toolbox_rows(rows: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    """模型清单之外、但仍然**真跑得起来**的那些东西。

    为什么单独出一份而不是从清单里删干净：删掉之后前端没有任何入口，
    用户只能说「跑一下 mizer」；而它一次跑只要 4 秒、结果也是真的。
    这一档要表达的是「能跑，但产物不是对你资源的结论」，不是「不可用」。
    """
    ex = load_exec()
    out: list[dict[str, Any]] = []
    for r in (rows if rows is not None else catalog()):
        if r["conclusion"]:
            continue
        mid = r["model_id"]
        e = ex.get(mid) or {}
        out.append({
            "model_id": mid,
            "name": r["name"],
            "role": r["role"],
            "why": TOOLBOX_ZH.get(mid, "产物不是对你资源的结论"),
            "runs": r["runs"],
            # 跑得起来才有「跑一下」这个动作；跑不起来的写清卡在哪。
            "can_run": bool(r["schedulable"]),
            "blocked": r["blocked"],
            "data_zh": "只跑包内示例",
            "entry": (e.get("entry") or ""),
        })
    return out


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
        data_input = input_items(e)
        user_entry = has_user_entry(e)
        runs = status == "runs_example"
        rows.append({
            "model_id": mid,
            "name": m.get("name_zh") or m.get("name"),
            "role": m.get("role"),
            # 不是「能不能跑」，而是「它产出的东西能不能当成对你数据的结论」。
            # 这个区分比 user_entry 更根本：有些模型即使给了入口，结论也不是你的。
            "conclusion": (m.get("role") in CONCLUSION_ROLES),
            "execution_status": status,
            "runs": runs,
            # 登记了但一次没跑过。它既不进推荐，也不该出现在「能吃你的数据」里：
            # 声称能力的唯一依据是本项目真跑过，而不是台账里有一行字。
            "pending": not runs,
            "schedulable": pool == "auto" and runs,
            "takes_user_data": user_entry and runs,
            "data_input": data_input,
            # repro_only 的判据是「有没有用户入口」，不是 manifest 里那个布尔值。
            # LBB 的 repro_only 仍是 true（默认入口确实跑示例），但它同时有
            # data_entry，所以它不属于「只能跑示例」。
            "repro_only": not user_entry,
            "user_entry": bool(user_entry),
            "agent_ready": bool(m.get("agent_ready")),
            # 吃不了用户数据，卡在哪一步——一句话，来自核验档案本身
            "blocked": ("" if (user_entry and runs) else blocked_reason(mid)),
            "pool": pool,
        })
    return sorted(rows, key=lambda r: (not r["runs"], r["model_id"]))


def catalog_digest() -> dict[str, Any]:
    rows = catalog()
    concl = [r for r in rows if r["conclusion"]]
    return {
        "total": len(rows),
        "conclusion": len(concl),
        "toolbox": [r["model_id"] for r in rows if not r["conclusion"]],
        "run_example": sum(1 for r in rows if r["runs"]),
        "schedulable": sum(1 for r in rows if r["schedulable"]),
        # 只数「会产出资源结论」的那些：fishbase_fishlife 也吃一个查询串，
        # 但它是数据源不是模型，算进来会让「22 个能吃你的数据」变成 23。
        "takes_user_data": sum(1 for r in concl if r["takes_user_data"]),
        "repro_only": sum(1 for r in concl if r["runs"] and r["repro_only"]),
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
    "mean_length": "逐年平均体长",
    "age_composition": "年龄组成",
    "catch_at_age": "渔获年龄矩阵",
    "growth_params": "生长参数",
    "natural_mortality": "自然死亡系数",
    "maturity_selectivity": "成熟与选择性",
    "depletion_prior": "耗竭率先验",
    "stock_recruit_prior": "恢复力先验",
    "tagging_data": "标记重捕",
    "diet_composition": "食性组成",
    # 空间模型的输入：不是「多一列」，是「在哪」这层信息本身。
    "geo_records": "带经纬度的逐条记录",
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
    # 生物学参数（SS3 等年龄结构模型的输入）。漏在这里就是静默丢参数：
    # 用户在对话里给了 L∞=71，模型收不到，用模板鱼的 73 照常跑完。
    "linf", "k", "m", "l50", "lw_a", "lw_b", "t0",
}


# 这些是**文件路径**，不是模型参数。它们在 optional_args 里出现，是为了让编排层
# 知道「这个模型吃这个文件」；但用户口语里的「指数是相对 CPUE」会被参数智能体
# 塞进 params["index"]，于是拼成 `--index=相对CPUE`，把真正的路径**覆盖**掉。
# 症状是一条读起来像文件系统故障的错：
#     E_RUN: sporc 以退出码 1 结束 —— cannot open file '相对CPUE'
# 已复现（params={"index": "相对CPUE"} 直接让模型崩）。路径只从 run() 的
# 形参进来，params 里的一律不认。
PATH_KEYS = frozenset({"catch", "index", "comp", "csv", "data_dir", "file",
                       "input", "attach", "out", "outdir"})


def allowed_params(ex: dict[str, Any]) -> set[str]:
    """这个模型认哪些参数名。

    ASSESS_FLAGS 是 assess.py 的 argparse 白名单，只对 5 个 CSV 插件有效。
    脚本类模型的参数是自己脚本里解析的（lbb 认 --linf / --years，lbspr 认
    --mk / --l50），拿 ASSESS_FLAGS 去过滤它们，后果是**静默丢参数**：
    用户给了 --linf=23，脚本收不到，改用自己估的 Linf 照常跑完，
    产出一份「看着正常、其实是另一组参数」的报告。

    所以脚本类的白名单以 manifest 自己声明的 data_entry.optional_args 为准
    ——那是模型自己的契约，写在登记表里，改脚本时改登记表就行，
    不需要回来改这里一份看不见的常量。

    路径类（PATH_KEYS）例外：它们能出现在 optional_args 里，但不接受来自
    params 的值——否则一句「指数是相对 CPUE」就能顶掉真正的文件路径。
    """
    out = set(ASSESS_FLAGS) - PATH_KEYS
    for a in (ex.get("data_entry") or {}).get("optional_args") or []:
        name = str(a).strip().lstrip("-").replace("-", "_")
        if name and name not in PATH_KEYS:
            out.add(name)
    for item in param_ui(ex):
        name = _arg_key(item.get("arg"))
        if name and name not in PATH_KEYS:
            out.add(name)
    return out


def _arg_key(arg: Any) -> str:
    """`--bin-width` → `bin_width`。命令行与字典 key 之间的唯一换算点。"""
    return str(arg or "").strip().lstrip("-").replace("-", "_")


def param_ui(ex: dict[str, Any]) -> list[dict[str, Any]]:
    """这个模型的参数表单：一份声明，前端渲染与后端校验共用。

    为什么不用 `optional_args` 兼做这件事：那只是一个名字列表，不知道单位、
    类型、示例值，也不知道哪个是**必填**。前端拿它只能画一排没标签的输入框，
    用户不知道该填 cm 还是 mm；后端也只能等脚本自己报错——而脚本报错时
    已经花掉几十秒，还把失败混进「模型跑挂了」的统计里。
    """
    # 参数表单有两个合法位置：脚本入口写在 data_entry.param_ui（跟着入口走），
    # 适配器写在顶层 param_ui。dbsra 是纯适配器（没有脚本），它要的三个先验
    # 只能放顶层——塞进 data_entry 会连带要求 arg_style/script，那是脚本才有的东西。
    de = ex.get("data_entry") or {}
    items = de.get("param_ui") or ex.get("param_ui") or []
    return [x for x in items if isinstance(x, dict) and x.get("arg")]


def input_form(ex: dict[str, Any]) -> str:
    """这个模型的用户输入是什么形态：directory / query / file。

    决定三件事：前端该给「选文件」还是「填目录」，编排层要不要做渔获预处理，
    以及 tools.run 该把路径放进 catch 还是 data_dir。三处口径不一致时的症状
    很像「模型不支持」——实际是把一个目录塞进了 --input-csv。
    """
    de = ex.get("data_entry") or {}
    kind = de.get("input_kind") or ex.get("input_kind")
    # path = 单文件或目录都行（asap 的 .dat，或装着它的运行目录）。
    # 归到 directory 一支，是因为「给目录」这条路必须把 data_dir 透传下去；
    # 单文件走 catch，两条都不丢。
    if kind in ("directory", "path"):
        return "directory"
    if de.get("query_args"):
        return "query"
    return "file"


def required_params(ex: dict[str, Any]) -> list[dict[str, Any]]:
    """必填参数（含中文名、单位、示例值），用于「先说要什么」而不是「跑了才报错」。"""
    return [x for x in param_ui(ex) if x.get("required")]


def missing_params(ex: dict[str, Any], params: dict[str, Any] | None) -> list[dict[str, Any]]:
    """用户还没给、但模型缺了就一定跑不对的参数。

    只认 manifest 声明过的：脚本内部还有别的可选开关，那些不该拦住用户。
    """
    p = params or {}
    out: list[dict[str, Any]] = []
    for item in required_params(ex):
        key = _arg_key(item.get("arg"))
        val = p.get(key)
        # 0 是合法值（vB 生长方程的 t0 常取 0），不能用真值判断。
        if val is None or (isinstance(val, str) and not val.strip()):
            out.append(item)
    return out


def _as_float(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and abs(f) != float("inf") else None


def _linf_declared_cm(ex: dict[str, Any]) -> bool:
    """入口声明的 Linf 单位是不是「恒为 cm」。

    判据写在台账的 `data_entry.param_ui[].unit` 里，这是模型自己的契约：
    `lbb` 写 `cm`，`lbspr`/`mlz` 写「同体长单位」。没写或写成「同…」一律按
    「与表同单位」处理——那是不折算的一侧，也是脚本里 `scale` 的真实行为。
    """
    for item in param_ui(ex):
        if _arg_key(item.get("arg")) == "linf":
            u = str(item.get("unit") or "").strip().lower()
            return u in ("cm", "厘米")
    return False


def _length_guard(ex: dict[str, Any], path: str | None, params: dict[str, Any]) -> str:
    """Linf 与数据里的最大体长对不上时，拒绝启动。

    实测踩过的一次：体长表是 120–405 mm，`--linf=42`（本意是 42 cm）传进去，
    LBSPR 照常收敛，报出 SPR=0、F/M=361.6——两个数都荒谬，但模型一句抱怨都没有。
    这类错的共同点：**跑得通、有数、看不出来**。所以必须在启动前拦。

    判据只用一条硬事实：渐近体长是鱼能长到的上限，不该显著小于观测到的最大个体。
    小于 0.9 倍最大体长按「单位或量级对不上」处理；大于 50 倍也拦（mm/cm 反着填）。

    比较前要不要折算，**按入口自己声明的 Linf 单位**决定，不能一刀切：
      · `lbb` 的台账写 `--linf` 单位是 `cm`，脚本里 `Linf.user` 直接收 cm 值，
        所以 unit=mm 的表要先把 Linf×10 再比（官方示例就是 Linf=23 cm 配 235 mm 的表）；
      · `lbspr` / `mlz` 的台账写「同体长单位」，脚本里 `scale = 10 if unit=="cm" else 1`
        只把 cm 折到 mm，所以 Linf 与表同单位，比之前不折算。
    此前守卫把「Linf 一律 cm」写死，lbspr 那条路于是把 mm 的 Linf 又乘了 10，
    「表是 mm、Linf 按 cm 填」这个最常见的错反而不拦——恰好是它该拦的那一个。
    """
    if not path:
        return ""
    need = set((ex.get("data_entry") or {}).get("data_input") or [])
    need |= set(ex.get("data_input") or [])
    if not ({"length_composition", "mean_length"} & need):
        return ""
    linf = _as_float(params.get("linf"))
    if linf is None or linf <= 0:
        return ""
    unit = str(params.get("unit") or "").strip().lower()
    linf_in_table_unit = linf * 10.0 if (_linf_declared_cm(ex) and unit == "mm") else linf
    try:
        from core.data_probe import _read_rows
        from agent import shaper
        headers, rows = _read_rows(Path(path))
        idx = next((i for i, h in enumerate(headers)
                    if any(shaper._norm(h) == shaper._norm(a)
                           for a in (shaper.LENGTH_ALIASES | shaper.MEAN_LEN_ALIASES))), None)
        if idx is None:
            return ""
        vals = [v for v in (_as_float(r[idx]) for r in rows[:5000] if len(r) > idx)
                if v is not None and v > 0]
    except Exception:                      # 读不动就不拦，交给模型自己报
        return ""
    if not vals:
        return ""
    top = max(vals)
    folded = (f"（表中单位 {unit}，折算为 {linf_in_table_unit:g} "
              f"{unit or '表单位'}）" if unit == "mm" and linf_in_table_unit != linf else "")
    if linf_in_table_unit < top * 0.9:
        return (f"参数与数据对不上：Linf={linf:g} 小于数据里最大的体长 {top:g}"
                f"{folded}。"
                "渐近体长是鱼能长到的上限，不该比观测到的最大个体还小——"
                "多半是单位错了（cm / mm 差 10 倍），或者把「最大体长」当成了 Linf。"
                "这一组数算出来的 SPR 会贴近 0、F/M 会大得离谱，而模型不会报错。")
    if linf_in_table_unit > top * 50:
        return (f"参数与数据对不上：Linf={linf:g} 是数据里最大体长 {top:g} 的 "
                f"{linf_in_table_unit / top:.0f} 倍{folded}。"
                "单位很可能填反了（cm / mm）。")
    return ""


def _contract_guard(model_id: str, *, catch: str | None, index: str | None,
                    comp: str | None, data_dir: str | None,
                    params: dict[str, Any]) -> str:
    """按 registry/input_contracts.yaml 查这一轮的表能不能交给这个模型。

    只拦「阻断项」：给错了必然得出错结论的（缺必需列、年份重复、单位不在
    允许集里）。年数偏少、对比度偏低只警告，不在这里变成拒绝——那是模型
    诊断的活儿，契约层替它下结论会把「能跑但结论要打折」误伤成「跑不起来」。
    """
    try:
        from agent import input_contract as contract
    except Exception:                      # 契约层不可用不该拖垮执行
        return ""
    if not contract.known(model_id):
        return ""
    files = contract.files_from_run(model_id, catch=catch, index=index,
                                    comp=comp, data_dir=data_dir)
    if not any(files.values()):
        return ""                          # 没给数据（跑示例或走别的路），不查
    issues = contract.check(model_id, files, params)
    blocks = contract.blocking(issues)
    if not blocks:
        return ""
    first = blocks[0]["message"]
    extra = f"（另有 {len(blocks) - 1} 处同类问题）" if len(blocks) > 1 else ""
    return f"输入不符合 {model_id} 的要求：{first}{extra}"


def run(model_id: str, *, catch: str | None = None, index: str | None = None,
        comp: str | None = None,
        data_dir: str | None = None,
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

    # 必填参数先看一眼：缺了就立刻返回「少什么」，不启动脚本。
    # 为什么要前置：驱动脚本自己也会校验，但那是几十秒之后的事，而且失败会
    # 混进「模型跑挂了」的统计里——用户看到的是「lbspr 没跑起来」，而不是
    # 「你少填了 Linf」。同一件事，越早说越像提示，越晚说越像故障。
    miss = missing_params(ex, params)
    if miss:
        names = "、".join(f"{x.get('zh') or _arg_key(x['arg'])}（{x['arg']}）" for x in miss)
        # usable 显式关掉：模型一次都没启动，没有数可言，「能用」默认 True 会在
        # 网页上渲染成「诊断通过 · 0s」，和同一条消息里的「还缺 1 项输入」打架。
        return Outcome(
            ok=False, usable=False, model_id=model_id,
            error=f"{model_id} 还缺 {len(miss)} 项必填参数：{names}",
            need=miss,
        )

    bad = _length_guard(ex, catch, params)
    if bad:
        return Outcome(ok=False, usable=False, model_id=model_id, error=bad)

    # 输入契约：列、年份、单位。放在启动前，理由与必填参数那条一致——
    # 单位错不会让脚本失败，只会让它**跑出一份看起来很正常的错结果**
    # （sporc 按 kg 送 → singular convergence；rceattle 按 kg 送 → F 全顶界）。
    # 这类错事后从报告上分辨不出来，只能在这里拦。
    bad = _contract_guard(model_id, catch=catch, index=index, comp=comp,
                          data_dir=data_dir, params=params)
    if bad:
        return Outcome(ok=False, usable=False, model_id=model_id, error=bad)

    # 两条执行路径，区分依据是「有没有手写 adapter」：
    #   adapter 类吃结构化 CSV，参数多，走 assess.py 的既有组装逻辑；
    #   script 类只跑脚本，走 ScriptAdapter。
    # 不让一条路径兼顾两者——assess.py 有 4 步体检/选型的副作用，对脚本类模型不适用。
    #
    # 但 adapter 类里有一批（lbspr / rpath / sam / wham）自己声明了
    # data_entry：它们的适配器早就写好，只是 assess.py 的 CSV 入口不认识它们的
    # 输入形态。这类模型**一律**走脚本入口——包括「这一轮没给数据」的情况，
    # 因为走 CLI 只会得到一句「需要渔获 CSV，但没给」，而它要的明明是
    # 体长频率表或一整个目录：拒绝话术与模型的真实输入对不上，用户照着改也改不对。
    de = ex.get("data_entry") or {}
    if ex.get("kind") == "adapter" and not de.get("script"):
        return _run_via_cli(model_id, catch, index, params, outdir, timeout_s, reuse, comp)
    return _run_via_script(model_id, catch, index, outdir, timeout_s, started,
                           params, data_dir, comp)


def _diag_items(run_dir: str | Path | None) -> dict[str, dict[str, Any]]:
    """读脚本自己写的 diagnostics.json 里的 items。

    这是模型自报的诊断原文（pass / value / criterion / reason），比上层
    整理的摘要权威。读不到就返回空——不编一条判据出来。
    """
    if not run_dir:
        return {}
    try:
        root = Path(run_dir)
        p = root / "diagnostics.json"
        if not p.is_file():
            # ScriptAdapter 的产物目录会再套一层 runs/<id>，诊断写在里层。
            # 只认顶层就等于读不到脚本的诊断原文——而这层嵌套是实现细节，
            # 不该让「能不能解释清楚」依赖于知道它。
            found = sorted(root.rglob("diagnostics.json"),
                           key=lambda x: x.stat().st_mtime) if root.is_dir() else []
            if not found:
                return {}
            p = found[-1]
        d = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    items = d.get("items") if isinstance(d, dict) else None
    if not isinstance(items, dict):
        return {}
    return {str(k): v for k, v in items.items() if isinstance(v, dict)}


# 这几个模型的生物学参数缺失时，脚本会用内置的模板鱼照跑，不报错、不提示。
# 名单要短：只有「模板值与真实值差得足以改变结论」的模型才进来。
VITAL_FROM_TEMPLATE = frozenset({"rceattle", "sporc", "ss3"})


def _biology_prior_missing(model_id: str, params: dict[str, Any]) -> str:
    """模型该有本物种的生物学参数，却只能拿到模板默认值时，返回一句实测值。

    返回空串表示没问题。这里不判断数值大小是否合理（那是 _length_guard 的事），
    只判断「来源」：是用户/物种给的，还是脚本自带的。

    逐项判，不是「给了任意一项就算齐全」——只给 M 而 L∞/K 仍是模板值时，
    生长曲线照样是另一条鱼，而那正是改变结论的那一项。
    """
    if model_id not in VITAL_FROM_TEMPLATE:
        return ""
    zh = {"linf": "L∞", "k": "K", "m": "M"}
    gone = [zh[k] for k in ("linf", "k", "m") if params.get(k) in (None, "")]
    if not gone:
        return ""
    return (f"没拿到本物种的 {'、'.join(gone)}，脚本在这些项上用模板鱼默认值"
            if len(gone) < 3 else "全是模板鱼默认值（L∞=60 cm、K=0.25、M=0.2）")


def _run_via_script(model_id: str, catch: str | None, index: str | None,
                    outdir: str | Path | None, timeout_s: float, started: float,
                    params: dict[str, Any] | None = None,
                    data_dir: str | None = None,
                    comp: str | None = None) -> Outcome:
    from adapters.script_adapter import ScriptAdapter
    from core.assessment_adapter import AdapterError

    ex = load_exec().get(model_id) or {}
    de = ex.get("data_entry") or {}
    # 输入项以 data_entry 优先：顶层 data_input 是「示例入口要什么」（通常是空），
    # 真正吃用户数据的清单写在 data_entry 里。
    needs = [x for x in (de.get("data_input") or ex.get("data_input") or []) if x]
    # 有些模型的「用户输入」既不是文件也不是目录，而是一个查询串
    # （fishbase 要物种名、ramlegacy 要 stock id）。这类在 data_entry 里声明
    # query_args，走 params 传——不为它们发明假文件。
    query_args = de.get("query_args") or []
    query_given = {k: (params or {}).get(k) for k in query_args if (params or {}).get(k)}
    # 「能吃用户数据」看两条：声明了 data_input（或查询串），且要么不再是
    # repro_only，要么另给了 data_entry（示例入口保留、用户入口另开）。
    # 只写 data_input 不给驱动脚本，等于承诺了跑不了的事。
    takes_data = (bool(needs or query_args)
                  and (not ex.get("repro_only") or bool(de.get("script"))))

    given = bool(catch or index or data_dir or query_given)
    if given and not takes_data:
        return Outcome(
            ok=False, model_id=model_id,
            error=(f"{model_id} 没有接用户数据的入口：它只跑包内自带示例。"
                   "把用户数据喂进去只会产出一份与用户无关的报告——所以这里直接拒绝，"
                   "不静默忽略。"),
        )
    if takes_data and not given:
        # 用模型自己声明的说法，而不是内部 id：写「体长组成」用户不知道要拿什么，
        # 写「体长频率 CSV（year/length/count）」他能直接去翻报表。
        what = de.get("data_zh") or ("、".join(ITEM_ZH.get(k, k) for k in needs)
                                     or "、".join(query_args))
        form = input_form(ex)
        where = ("（用 --data-dir 或网页的「数据文件夹」给目录）"
                 if form == "directory" else "")
        return Outcome(
            ok=False, model_id=model_id,
            error=f"{model_id} 需要用户输入：{what}{where}。这一轮没给。",
        )

    config: dict[str, Any] = {}
    data: dict[str, Any] = {}
    if given:
        # 路径一律先转绝对：驱动脚本的 cwd 是本次 run_dir，相对路径在那儿
        # 指向的是 run_dir 下的同名文件——报错会变成「文件不存在」，
        # 而用户明明给了路径。
        extra: list[str] = []
        index_abs = str(Path(index).resolve()) if index else None
        # 一律用 --key=value 传：驱动脚本里的解析器都是按 "^--key=" 匹配的，
        # 传成 "--key value" 会被静默忽略（脚本拿不到值，然后在内部报「缺指数」，
        # 看起来像数据问题，实际是参数没送到）。
        if index_abs and "abundance_index" in needs:
            extra.append(f"--index={index_abs}")
        # 组成表：模型声明了 age_composition 才给。路径转绝对，理由同 index。
        # 不给也不算错——入口会退回「选择性固定」并在报告里标 not_usable，
        # 那比拿一张不相干的表充数强。
        if comp and "age_composition" in needs:
            extra.append(f"--comp={Path(comp).resolve()}")
        # 「原生输入」类模型（asap / gmacs / amak / casal）：用户交的不是某种
        # 中间 CSV，而是模型自己的输入文件——.dat、.ctl、.csl2。这类不需要
        # 装配，只需要把路径原样指过去，由驱动脚本决定怎么摆。
        # 用清单里的 input_arg 声明参数名，是因为各脚本的旗标不一样
        # （asap 是 --dat，casal 是 --model-dir），在这里写死一个就只对一家。
        in_arg = str(de.get("input_arg") or "").strip()
        if in_arg:
            src = data_dir or catch
            if src:
                extra.append(f"{in_arg}={Path(src).resolve()}")
        usable_keys = allowed_params(ex)
        for key, val in (params or {}).items():
            if key not in usable_keys:
                continue
            # 判空必须写成 `is None / == ""`，不能写 `in (None, "", False)`：
            # Python 里 0 == False 成立，写成后者会把 **数值 0 的参数整体丢掉**。
            # 实测症状：--t0=0（von Bertalanffy 的 t0 常取 0）被静默丢弃，
            # 驱动脚本报「缺必需参数 --t0」，而用户明明给了。
            if val is None or val == "" or val is False:
                continue
            extra.append(f"--{key.replace('_', '-')}={val}")
        if catch:
            config["input_csv"] = str(Path(catch).resolve())
            # input_kind: path 表示「一个文件或一个目录都行」（wham 的 ASAP3 .dat）。
            # 这类模型的 arg_style 多半是 prefix_outdir，只认 config["input_dir"]；
            # 早先只写 input_csv，于是用户给了文件却被报「需要一个输入目录」——
            # 而脚本自己的用法里明明写着「一个 .dat 文件也接」。
            if (de.get("input_kind") or "") == "path":
                config.setdefault("input_dir", str(Path(catch).resolve()))
        if data_dir:
            # 年龄结构类模型（sam/wham）吃的是一个装着 .dat 的目录，
            # 不是某一张 CSV。给目录就走 input_dir，让驱动脚本按自己的
            # 文件命名约定去找——替它猜文件名只会猜错。
            config["input_dir"] = str(Path(data_dir).resolve())
        if extra:
            config["extra_args"] = extra
        data = {"catch": int(bool(catch)), "index": int(bool(index)),
                "dir": int(bool(data_dir))}

    # 基类自己会拼 workdir/"runs"/<key>，这里再传 agent/runs 就成了
    # agent/runs/runs/<key>——产物确实在，但报表里的路径和用户去翻的地方
    # 差一层。传 agent，让层级只出现一次。
    work = Path(outdir or (ROOT / "agent"))
    try:
        a = ScriptAdapter(work, model_id)
        art = a.run(data, config, timeout_s=timeout_s, reuse=False)
        res = a.extract_results(art)
        dg = a.diagnose(art)
        # 脚本的自评与通用诊断取与：通用检查只能看「跑没跑完、参数超没超范围」，
        # 而「这个数是不是顶在边界上」只有脚本知道。实测踩过：rceattle 收敛了、
        # 参数在界内，但 36/39 年的 F 贴在下界，报告里 usable=false ——
        # 只看通用诊断就会把它当「结论可用」端上去。
        sv = res.get("self_verdict") or {}
        # 自评字段名不统一：有的入口写 self_verdict.usable（rceattle），有的写在
        # 报告体的 diagnostics.usable（lbspr 就在 report["diagnostics"] 里）。
        # 只认前一个的后果很具体——脚本明明判了 usable=false，上层仍当可用，
        # 于是一个「SPR 贴在 0」的结果被端成「诊断通过」。
        # 三个位置都读，任何一个说不可用就不可用。
        rep = res.get("report") or {}
        self_diag = res.get("diagnostics") or (rep.get("diagnostics") if isinstance(rep, dict) else None) or {}
        self_usable = sv.get("usable")
        if self_usable is None:
            self_usable = self_diag.get("usable")
        why_not = list(sv.get("why_not") or [])
        if not why_not:
            chk = self_diag.get("checks") or {}
            # checks 有两种形状：字典（{名字: {pass: …}}，lbsp 这样写）和
            # 列表（[{check: …, pass: …}]，rpath 这样写）。只按字典处理会
            # 直接 AttributeError，把一条本可以跑通的链路变成崩溃。
            if isinstance(chk, dict):
                why_not = [k for k, v in chk.items()
                           if isinstance(v, dict) and v.get("pass") is False]
            elif isinstance(chk, (list, tuple)):
                why_not = [str(x.get("check") or x.get("name") or x)
                           for x in chk
                           if isinstance(x, dict) and x.get("pass") is False]
        # 把脚本自己的 checks 合并进诊断，且把每项的实测值与判据带上来。
        # 原来只留 why_not 的名字（boundary），于是「为什么不能用」只能答
        # 「脚本只报了未通过，没给实测值」——而实测值就在同一份报告里写着
        # （boundary: value 0.611）。结论有、依据没有，追问就成了念结论。
        self_checks = self_diag.get("checks") or {}
        detail_by_check: dict[str, dict] = {}
        if isinstance(self_checks, dict):
            detail_by_check = {str(k): v for k, v in self_checks.items()
                               if isinstance(v, dict)}
        elif isinstance(self_checks, (list, tuple)):
            detail_by_check = {str(x.get("check") or x.get("name") or ""): x
                               for x in self_checks if isinstance(x, dict)}
        # 报告体里的自评是精简版（只有 pass / value）。判据原文在脚本写的
        # diagnostics.json 里（items.<名>.criterion），通用 diagnose 只查
        # 进程与 JSON 合法性，拿不到它。不补这一步，「为什么不能用」只能
        # 说「实测 0.611」，说不出「0.01 < SPR < 0.999」——而后者才是用户
        # 拿去判断「这标准合不合理」的东西。
        for name, item in _diag_items(art.run_dir).items():
            row = detail_by_check.setdefault(name, {})
            for k, v in item.items():
                if v is not None and row.get(k) is None:
                    row[k] = v
        # 两路来源都要：报告体里的自评（pass / value，判定口径）和适配器
        # 整理过的 diagnose（criterion / reason，判据原文）。前者的更新，
        # 后者的更全——同名项合并，非空字段互相补。
        base_checks: dict[str, dict] = {}
        if isinstance(dg.get("checks"), dict):
            base_checks = {str(k): v for k, v in dg["checks"].items()
                           if isinstance(v, dict)}
        merged_checks: dict[str, dict] = {}
        for name in list(detail_by_check) + [k for k in base_checks if k not in detail_by_check]:
            row = dict(detail_by_check.get(name) or {})
            for k, v in (base_checks.get(name) or {}).items():
                if v is not None:
                    row[k] = v
            if row:
                merged_checks[name] = row
        # 脚本判了「不可用」，却可能没在报告体里列清是哪几项没过。spict 就是
        # 这样：报告体的 diagnostics 只有 usable=false，逐项明细在它自己写的
        # diagnostics.json 里。于是 why_not 为空、failed_checks 也跟着空，
        # RS02 那条阻断项只能写成「模型的诊断判定为不合格」，用户追问
        # 「到底哪一项没过」时拿不出任何东西——结论有、依据没有。
        # merged_checks 已经把两路合并好且带 pass，用它兜底。
        if not why_not:
            why_not = [k for k, v in merged_checks.items() if v.get("pass") is False]
        self_fail = [{"check": w, "passed": False,
                      "criterion": merged_checks.get(w, {}).get("criterion"),
                      "value": merged_checks.get(w, {}).get("value")}
                     for w in why_not]
        # 生物学参数是不是「本物种」的。这几个模型的脚本在没有 L∞/K/M 时会用
        # 内置的模板鱼（L∞=60 cm）照跑不误，报告里不写、诊断里不查，最后端出去
        # 的数看着合理、其实建立在另一条鱼上。实测差别不是小数点：阿拉斯加鳕
        # 给模板参数判「可用」，给本物种参数（L∞=71.1/K=0.14）判「不可用」——
        # 同一份数据，结论被一条生长曲线翻过来。
        # 所以它必须是一条诊断，不能是沉默：跑了、出数了，但数不能引用。
        bio_bad = _biology_prior_missing(model_id, params or {})
        if bio_bad:
            self_fail.append({"check": "biology_prior", "passed": False,
                              "criterion": "生物学参数须来自本物种（给物种名由 FishBase 推，或直接给 L∞/K/M）",
                              "value": bio_bad})
        if merged_checks:
            merged = dict(dg)
            merged["checks"] = merged_checks
            dg = merged
        return Outcome(
            ok=True, model_id=model_id,
            # 吃了用户数据的脚本，结果能不能引用，取决于它自己的诊断；
            # 只跑示例的那批天生到不了这一层，由 result_kind 再拦一道。
            usable=bool(dg.get("all_passed")) and self_usable is not False and not bio_bad,
            seconds=round(time.monotonic() - started, 1),
            result_kind=res["result_kind"],
            headline=res["headline"], raw=res["report"],
            diagnostics=dg, failed_checks=self_fail,
            notes=list(sv.get("notes") or []),
            trace_id=art.trace_id,
            run_dir=str(work),
        )
    except AdapterError as exc:
        # 把脚本的最后一句话带出来。驱动脚本失败时会把原因写进报告和 stdout，
        # 只报「以退出码 1 结束」等于让用户去翻 run_dir 才知道缺什么——
        # 而他要的信息（缺参数、目录里有多个 .dat）就在那一行里。
        detail = exc.detail or {}
        # 校验类是 issues（「缺 cn.dat」这种一条一条的），执行类是 tail。
        # 早先只看 tail，于是 SAM 只报「共 1 项阻断问题」——用户知道有 1 项，
        # 但不知道是哪一项，等于没说。
        items = [str(x) for x in (detail.get("issues") or [])][:4]
        items += [str(x) for x in (detail.get("tail") or [])]
        hint = _tail_hint(items)
        return Outcome(ok=False, usable=False, model_id=model_id,
                       seconds=round(time.monotonic() - started, 1),
                       error=f"{exc.code}: {exc.message}" + (f" —— {hint}" if hint else ""))


def form_compatible(model_id: str, paths: list[str] | None) -> bool:
    """这个模型的用户输入形态，能不能由这些路径满足。

    ss3 / sam / wham 这类要的是「一个装着模型输入的目录」（`.dat`、`.ctl`、
    `starter.ss`）。用户递三份 CSV 时它们根本吃不下，但检索是按 data_input
    匹配的——ss3 要 age_composition，用户正好有一张，于是它照样出现在候选里，
    还可能被选中，最后跑到一半才失败（实测：卡在 forecast.ss 的 Bmark_years）。

    形态是硬条件，不是检索命中就能过。检索负责「可能相关」，这一层负责
    「真的能吃」。
    """
    ex = load_exec().get(model_id) or {}
    if input_form(ex) != "directory":
        return True
    return any(Path(p).is_dir() for p in (paths or []) if isinstance(p, str) and p)


def _cli_type_guard(model_id: str, params: dict[str, Any]) -> str | None:
    """走命令行的模型：按 assess.py 自己声明的类型，先把明显错的参数挡下。

    `--agemat` 是 int，而成熟年龄 4.5 龄是常见值（rceattle 的 `a50_mat` 就写 4.5）。
    这类模型没有 `param_ui`，参数智能体不知道这条约束，于是把 4.5 传进来撞
    argparse：用户看到「退出码 2」加一段 usage，既不知道哪一项错，也不知道
    4.5 其实是个合理的生物值、只是这里的槽位要年龄组索引。

    类型从 `assess.build_parser()` 读，不在这里另抄一份——两处各写一遍，
    迟早一边改了另一边没改，然后守门守的是不存在的约束。
    """
    try:
        from assess import build_parser
        actions = build_parser()._option_string_actions
    except Exception:                     # 读不到类型就不拦，宁可让 argparse 拒
        return None
    for key, val in (params or {}).items():
        flag = "--" + key.replace("_", "-")
        act = actions.get(flag)
        if act is None or act.type is not int or isinstance(val, bool) or isinstance(val, int):
            continue
        try:
            num = float(val)
        except (TypeError, ValueError):
            return f"{model_id} 的 {flag} 要整数，你给的是「{val}」。"
        if num == int(num):
            continue                      # 4.0 这种能无损转成 4，不算错
        lo, hi = int(num // 1), int(num // 1) + 1
        return (f"{model_id} 的 {flag} 要整数，你给了 {num:g}。这个参数在模型里是"
                f"年龄组索引，不是成熟年龄——两者差 0.5 龄会让整组选择性问题错位一格。"
                f"如果 {num:g} 确实是成熟年龄，按年龄组取整用 {lo} 或 {hi}，"
                f"并在报告里注明用的是哪个口径。")
    return None


def _child_env() -> dict[str, str]:
    """给子进程一份干净环境。

    服务进程会从宿主那里继承 `PYTHONPATH`，里面往往挂着一个 `sitecustomize.py`
    （IDE、沙箱、各类运行时垫片都爱用这招），它会在解释器启动时 monkeypatch
    掉 `os.remove` / `shutil.rmtree` 之类。跑用户的数据和用户的模型，不该被
    宿主的钩子改变行为，所以显式剥掉这几个变量。PATH 必须留着：Rscript 靠它找。

    注意：这一条**没有**解决「网页路径上 cmsy 以退出码 5、零输出、0.03 秒结束」
    那个问题（剥掉 PYTHONPATH 后仍复现，见 docs/TODO.md）。剥掉它是因为它本就不该
    传下去，不是因为它是那个问题的原因。
    """
    env = dict(os.environ)
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE"):
        env.pop(key, None)
    return env


def _looks_like_spawn_block(rc: int, out: str, err: str, elapsed: float,
                            has_artifact: bool) -> bool:
    """这次失败是「进程没起来」还是「模型跑挂了」。

    判据用**耗时**，不用退出码：跑挂了要几十秒，而起不来是 0.0x 秒——比一次空跑
    `python -c print(1)`（本机 0.2 秒）还快，说明它连解释器都没加载完。再配上
    零输出、没有 assessment.json，这三条同时成立才认。

    为什么不看退出码：实测到的退出码是 5，但 assess.py 自己在「模型执行失败」时
    也返回 5（`return 5 if status == "failed"`）。同一个数字对应两种完全不同的
    事故，拿它当判据会把「真跑了但失败」误当成「没起来」而去重试，让用户白等。
    """
    if has_artifact or rc == 0:
        return False
    if (out or "").strip() or (err or "").strip():
        return False
    return elapsed < _SPAWN_FAST_FAIL_S


def _run_via_cli(model_id: str, catch: str | None, index: str | None,
                 params: dict[str, Any], outdir: str | Path | None,
                 timeout_s: float, reuse: bool, comp: str | None = None) -> Outcome:
    if not catch:
        return Outcome(ok=False, model_id=model_id, error=f"{model_id} 需要渔获 CSV，但没给")
    bad = _cli_type_guard(model_id, params)
    if bad:
        return Outcome(ok=False, usable=False, model_id=model_id, error=bad)
    out = Path(outdir or (ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S")))
    out.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, str(ROOT / "assess.py"), "--catch", str(catch),
            "--model", model_id, "--out", str(out), "--timeout", str(timeout_s)]
    if index:
        argv += ["--index", str(index)]
    # 组成表走 assess.py 的 --age-csv（它同时负责把 have["age_composition"]
    # 置上，选型器才知道这份数据能撑年龄结构模型）。这条路径以前一个文件
    # 参数都不带，于是 ss3 明明拿到了整理好的组成表，入口照样报「缺年龄组成」
    # —— 用户看到的是「我给了，你说没给」。
    if comp:
        argv += ["--age-csv", str(comp)]
    for key, val in params.items():
        if key not in ASSESS_FLAGS:
            continue                       # 白名单外的一律不透传，理由见 ASSESS_FLAGS
        if key == "age_csv" and comp:
            continue                       # 上面已经用 --age-csv 传过，别拼两次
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

    # 把实际跑的命令留下来。子进程一个字都不吐的时候（实测过：网页上传跑
    # cmsy 三轮，每轮都是「退出码 5: 」后面空白，stdout.log 也是空的），
    # 用户手上什么都没有：不知道跑的是哪条命令，也就无法自己复现一次。
    (out / "cli_argv.txt").write_text(" ".join(argv), encoding="utf-8", errors="replace")

    # 起不来就再试一次。判据见 _looks_like_spawn_block：0 秒级、零输出、无产物
    # 才是「没起来」，跑了几十秒才失败的一律不重试（那才叫让用户白等）。
    retries = 0
    while True:
        started = time.monotonic()
        try:
            proc = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout_s + 60, env=_child_env())
        except subprocess.TimeoutExpired:
            return Outcome(ok=False, model_id=model_id, error=f"超过 {timeout_s:.0f} 秒未结束")
        elapsed = time.monotonic() - started
        aj = out / "assessment.json"
        blocked = _looks_like_spawn_block(proc.returncode, proc.stdout, proc.stderr,
                                          elapsed, aj.exists())
        if blocked and retries < _SPAWN_RETRY:
            retries += 1
            time.sleep(_SPAWN_RETRY_DELAY)
            continue
        break

    (out / "agent_stdout.log").write_text((proc.stdout or "") + "\n" + (proc.stderr or ""),
                                          encoding="utf-8", errors="replace")
    if proc.returncode != 0 or not aj.exists():
        # 两个流都要看。argparse 的参数错误（比如把 int 型 --agemat 传成 4.5）
        # 只写 stderr，只读 stdout 的话用户拿到的是「退出码 2: 」后面一片空白
        # —— 一次真实的参数写错，被呈现成一次不明原因的崩溃。
        # 再优先挑出真正报错的那一行：argparse 的错误信息在很长一段 usage 之后，
        # 取末尾 6 行只会把 usage 的尾巴给用户看。
        tail = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip().splitlines()
        bad = [ln for ln in tail
               if re.search(r"error:|invalid|unrecognized|not recognized", ln, re.I)]
        picked = (bad or tail)[-6:]
        if not picked:
            # 空错误最没用：用户没法判断是启动失败还是跑挂了，执行智能体拿着
            # 这句话也只能说「我判断不了」。至少把「什么都没输出」说出来，
            # 再指出命令记在哪，并把调用时的现场快照留下——同样的命令在终端
            # 里能跑 80 秒，在服务进程里 0 秒就退出码 5，这种事只能靠现场比对。
            if blocked:
                # 认得出是「进程没起来」时，要说清方向。光说「没有输出」，用户
                # 会去怀疑数据；而真正的原因在进程创建那一刻，与数据无关。
                picked = [f"子进程没有任何输出（退出码 {proc.returncode}，耗时 {elapsed:.2f}s），"
                          f"是在启动阶段就被终止"
                          + (f"，重试 {retries} 次后仍未起来" if retries else "")
                          + f"；它执行的命令记在 {out / 'cli_argv.txt'}"
                          + ("" if aj.exists() else "，且没有产出 assessment.json")
                          + "。能在这么短的时间里结束，说明它连解释器都没加载完——同一条"
                            "命令在终端里通常能正常跑；这种形状多见于安全软件正在扫描刚写过的"
                            "文件、文件被独占，或进程/句柄配额占满，换个时间点重跑往往就好了"]
            else:
                picked = [f"子进程没有任何输出（退出码 {proc.returncode}）；"
                          f"它执行的命令记在 {out / 'cli_argv.txt'}"
                          + ("" if aj.exists() else "，且没有产出 assessment.json")]
            try:
                import os
                import threading
                snap = [
                    f"executable={sys.executable}",
                    f"cwd={os.getcwd()}",
                    f"pid={os.getpid()}",
                    f"thread={threading.current_thread().name}"
                    f" daemon={threading.current_thread().daemon}",
                    f"argv={' '.join(argv)}",
                    f"returncode={proc.returncode}",
                    f"elapsed={round(time.monotonic() - started, 2)}s",
                ]
                for k in ("PATH", "PYTHONPATH", "PYTHONHOME", "PYTHONIOENCODING",
                          "R_HOME", "R_LIBS", "FAH_ROOT"):
                    if os.environ.get(k):
                        snap.append(f"{k}={os.environ[k][:400]}")
                # 只记白名单几项，回答不了「当时跟终端差在哪」——上一轮排查就是
                # 卡在这里：知道失败，但拿不出可比对的全貌。键名能看出多/少了
                # 什么，指纹能在不落凭据的前提下判断两次调用是不是同一套环境。
                import hashlib
                keys = sorted(os.environ)
                snap.append(f"env_keys={len(keys)}:" + ",".join(keys))
                snap.append("env_fingerprint=" + hashlib.sha1(
                    "\n".join(f"{k}={os.environ[k]}" for k in keys)
                    .encode("utf-8", "replace")).hexdigest()[:16])
                (out / "cli_env.txt").write_text("\n".join(snap), encoding="utf-8",
                                                 errors="replace")
            except Exception:              # 快照本身不能把错误路径搞崩
                pass
        return Outcome(ok=False, model_id=model_id,
                       seconds=round(time.monotonic() - started, 1),
                       error=f"退出码 {proc.returncode}: " + " | ".join(picked))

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
