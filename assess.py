#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""一条命令走完：数据 → 体检 → 选型 → 跑模型 → 出报告。

    python assess.py --catch data/catch.csv --index data/index.csv --agemat 4 --out out/

它是什么：一条**确定性流水线**，不是 Agent。同样的输入永远走同样的分支，
没有自主决策、没有循环试探。理由很简单——评估结果的每一步都需要可追溯，
一个会「自己想办法」的流水线，出错时你没法复现它当时怎么想的。

它刻意不做的事：
  · 不猜缺失值。缺年份就停下让你决定补 0 还是跳过，因为这两种选择会让结论差出一个量级；
  · 不自动换模型重试。spict 跑不动就报告跑不动，不会偷偷换成 dbsra 给你一个能看的数；
  · 不出没有限制的数字。所有数值都来自适配器，且带着 limitation 一起返回。

退出码：
  0 成功产出评估结果
  2 环境未就绪（缺 R / 缺包）
  3 数据不合格（体检有阻断项）
  4 没有可执行的模型（选型无 ready 或都不可跑）
  5 模型执行失败
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from core import csv_api, csv_registry, data_probe, explain, report  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

# 能直接吃「渔获 CSV (+ 指数 CSV)」的模型，由 models/<id>/csv_model.py 自己声明。
# 这里只是把注册表读出来，**不再手写模型名**：以前这行是个字面集合，改模型
# 要同步改集合、改 execute() 的分支、再加 _run_* 函数，漏一处就静默不一致。
#
# sam / wham 不在里面——它们要的是一个装着 11 个 .dat 或 ASAP3 .dat 的目录，
# 那是另一条输入路径，硬塞进来只会让人以为能跑。
CSV_MODELS = csv_registry.ids()

# 兼容旧名：测试与外部工具曾经直接调这些私有函数。搬进 core/csv_api.py 后
# 保留同义别名，避免「重构一次就有一批调用方静默失效」。
_workdir = csv_api.workdir
_do_run = csv_api.do_run
_split_pair = csv_api.split_pair
_read_age_csv = csv_api.read_age_csv

# 每个模型额外需要什么参数（CLI 层强制检查，提前失败好过跑一半报错）
EXTRA_REQUIRED = {
    "dbsra": [
        ("agemat", "成熟年龄（DB-SRA 产量函数的滞后项，必填）"),
        ("depletion", "末端耗竭率先验区间，如 0.2,0.7"),
        ("m_prior", "自然死亡系数的对数正态先验，如 0.055,0.4（中位数,对数标准差）"),
    ],
}

# CLI 参数 → 选型器数据项。给了参数就等于提供了这项数据，选型时才能算数。
# 不这么做的话，用户明明给了先验、选型器却说「缺先验」，两边打架。
PARAM_TO_ITEM = {
    "agemat": "maturity_selectivity",
    "depletion": "depletion_prior",
    "m_prior": "natural_mortality",
    # CMSY 的 r 先验就是「恢复力定性先验」这一项在档案里的名字。
    # 不给映射的话，用户明明给了 --resilience，选型器仍会判「缺先验」，
    # 于是推荐一个不需要先验的模型——两边打架，最后吃亏的是用户。
    "resilience": "stock_recruit_prior",
    "r_range": "stock_recruit_prior",
}


def setup_stdout() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def log(msg: str = "") -> None:
    print(msg, flush=True)


def load_selector():
    """把选型器当模块加载。

    tools/ 不是包（没有 __init__.py），直接 import 会失败；但把选型逻辑
    复制一份到 assess.py 里更糟——两套判定标准迟早会漂移，而且漂移时
    两边都不会报错。这里显式按文件路径加载，保证只有一个真相源。
    """
    path = ROOT / "tools" / "select_model.py"
    spec = importlib.util.spec_from_file_location("_selector", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载选型器: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- #
# 选型
# --------------------------------------------------------------------------- #
def run_selection(questions: list[str], have: dict[str, int | None]) -> dict[str, Any]:
    sel = load_selector()
    dims, reg_by_id, profiles = sel.load_all()

    args = SimpleNamespace(
        questions=questions,
        taxa=[],
        structure=[],
        spatial="",
        runnable=True,          # 只保留实跑通过的模型：本工具要真的执行，不是给建议
        min_confidence="",
    )
    results = [sel.evaluate(p, reg_by_id.get(p["model_id"], {}), args, have) for p in profiles]

    buckets: dict[str, list[dict]] = {"ready": [], "conditional": [], "infeasible": []}
    for r in results:
        buckets[r["tier"]].append(r)
    for key in buckets:
        buckets[key].sort(
            key=lambda r: (-r["sort"][0], -r["sort"][1], -r["sort"][2], r["sort"][3], r["model_id"])
        )
    for key in buckets:
        for item in buckets[key]:
            item.pop("sort", None)
            item["name"] = (reg_by_id.get(item["model_id"], {}) or {}).get("name")

    decorate_fixes(buckets)
    return buckets


# 缺哪项数据 → (类别, 内容)。类别二选一：
#   "arg"   这条能靠命令行参数补上，内容就是参数名；
#   "file"  这是要用户再交一份数据（或指个目录），参数补不出来。
#
# 为什么必须分开：早先把「体长组成」和「生长参数」一律写成 unsupported，
# 结果 lbspr 明明就是吃体长频率的模型，只因缺 Linf 就被判成「本入口无法运行：
# 需体长组成」——用户读完会以为体长数据在这套工具里没有出路，其实补四个
# 参数就能跑。反过来，渔获序列缺失早先根本没登记，于是 cmsy 的「补法」
# 只剩 --resilience，写着「补齐 --resilience 即可运行」，而它还缺 20 年渔获。
# 提示写错比不写更坏：用户会照着做，然后疑惑为什么还是不行。
ITEM_FIX = {
    # —— 要用户再交一份数据 ——
    "catch_series": ("file", "渔获序列 CSV（年份 + 渔获）"),
    "abundance_index": ("file", "资源指数 CSV（用 --index 给）"),
    "length_composition": ("file", "体长频率 CSV（year/length/count）"),
    "mean_length": ("file", "年均体长 CSV（year/mean_length）"),
    "age_composition": ("file", "年龄组成表（year/age/n）"),
    "catch_at_age": ("file", "渔获年龄矩阵（year/age/catch）"),
    "diet_composition": ("file", "食谱组成数据"),
    "geo_records": ("file", "带经纬度的记录（year/lon/lat）"),
    "tagging_data": ("file", "标记重捕数据"),
    # —— 这些本来就要用户给个数，给了就能跑 ——
    "stock_recruit_prior": ("arg", "恢复力先验"),
    "natural_mortality": ("arg", "自然死亡系数 M"),
    "depletion_prior": ("arg", "耗竭率先验"),
    "maturity_selectivity": ("arg", "成熟/选择性参数"),
    "growth_params": ("arg", "生长参数"),
}

# 「缺的这个参数，各模型入口管它叫什么」。不写死成某一个旗标，是因为同一件事
# 在不同入口里名字不一样：Linf 在 lbspr/mlz 是 --linf，LBB 也是 --linf，
# 而 M 在 lbspr 里根本没有（它要的是 M/K = --mk），在 mlz 里是 --m。
# 早先全局表把 growth_params 写成「--linf/--k/--t0」，lbspr 的用户照着敲
# --k 会得到「不认识这个参数」——提示反而制造了新的失败。
ITEM_ARG_KEYS = {
    "stock_recruit_prior": ("resilience", "r_prior"),
    "natural_mortality": ("m_prior", "m", "mk"),
    "depletion_prior": ("depletion",),
    "maturity_selectivity": ("agemat", "a50_mat", "l50", "l95"),
    "growth_params": ("linf", "k", "t0"),
}

_EXEC_FLAGS: dict[str, set[str]] | None = None

# 没有独立入口脚本的模型（cmsy / dbsra / aspic / spict）走本文件自己的命令行，
# 它们的参数不在 executables.yaml 的 data_entry 里。以本文件的 argparse 为准，
# 才能把「缺恢复力先验」翻译成「加 --resilience」，而不是含糊地说「要你给个参数」。
ASSESS_ARG_FLAGS = {
    "resilience", "m_prior", "depletion", "agemat", "index", "r_range",
    "startbio", "endbio", "nsims", "npoints", "age_csv", "seed", "question",
}


def _model_flags() -> dict[str, set[str]]:
    """各模型入口自己声明过的参数名（去掉 -- 前缀、连字符换下划线）。

    直接读台账，不经过 agent 层：assess.py 是被 agent 调用的那一层，
    反向 import 会成环。没有 data_entry 的走本文件 argparse 的参数集。
    """
    global _EXEC_FLAGS
    if _EXEC_FLAGS is not None:
        return _EXEC_FLAGS
    table: dict[str, set[str]] = {}
    try:
        import yaml  # noqa: PLC0415 - 只有这条提示路径需要，延迟导入

        data = yaml.safe_load((ROOT / "registry" / "executables.yaml")
                              .read_text(encoding="utf-8")) or {}
        for e in data.get("models") or []:
            de = e.get("data_entry") or {}
            flags: set[str] = set()
            for key in ("optional_args", "required_args"):
                for a in (de.get(key) or []):
                    flags.add(str(a).lstrip("-").replace("-", "_"))
            table[str(e.get("model_id"))] = flags or set(ASSESS_ARG_FLAGS)
    except Exception:  # noqa: BLE001 - 台账读不到就退回笼统说法，不阻断选型
        table = {}
    _EXEC_FLAGS = table
    return table


def decorate_fixes(buckets: dict[str, Any]) -> None:
    """给「不可行」的每条理由补一句「怎么才能变可行」。

    只报「缺 natural_mortality」等于把问题原样丢回给用户——他知道缺，但不知道
    这个东西在这个工具里对应哪个参数。补一句之后，「不可行」才变成可操作的清单。

    三类缺口分开说：
      · 要再交一份数据 —— 不是模型不行，是输入还没给；
      · 要补一个参数，且这个入口确实收它 —— 直接写旗标，照着敲就能跑；
      · 要补参数但这个入口不收 —— 不硬编一个旗标，只说清还差什么，
        免得用户敲了一个不存在的参数，得到另一个错。
    只有一条缺口都不剩时，才敢说「补齐即可」。
    """
    flags_by_model = _model_flags()
    for item in buckets.get("infeasible") or []:
        files: list[str] = []
        args: list[str] = []
        soft: list[str] = []
        for reason in item.get("reasons") or []:
            if not str(reason).startswith("缺必需数据"):
                continue
            body = str(reason).split("：", 1)[-1]
            for token in body.replace("，", "、").split("、"):
                token = re.sub(r"[（(].*?[)）]", "", token).strip()
                if not token:
                    continue
                kind, value = ITEM_FIX.get(token, ("file", token))
                if kind == "file":
                    if value not in files:
                        files.append(value)
                    continue
                keys = ITEM_ARG_KEYS.get(token) or ()
                mine = flags_by_model.get(item.get("model_id")) or set()
                hits = [k for k in keys if k in mine]
                if hits:
                    for k in hits:
                        # 旗标后面带上中文名：只写 --resilience，用户还得去查
                        # 这是什么意思；写成「--resilience（恢复力先验）」就不用。
                        label = "--" + k.replace("_", "-") + f"（{value}）"
                        if label not in args:
                            args.append(label)
                elif value not in soft:
                    soft.append(value)

        parts: list[str] = []
        if files:
            parts.append("还要交：" + "；".join(files[:3]))
        if args:
            parts.append(("再补 " if files else "补齐 ") + "、".join(args) + " 即可运行")
        if soft:
            parts.append("另有参数要你给：" + "、".join(soft[:3]))
        item["fixes"] = parts


def fix_hint(buckets: dict[str, Any], limit: int = 3) -> list[str]:
    """选型无 ready 时，把「补什么就能跑」摆出来。

    只报一句「没有可执行的模型」等于把问题原样丢回用户：他知道跑不了，
    但不知道在这个工具里该加哪个参数。decorate_fixes 已经逐条算好了补法
    （不可行列表本身按「离可行有多近」排序），这里取最靠前的几条显示。

    跳过 fixes 里带「本入口无法运行」的条目——那些是补参数也解决不了的，
    摆出来只会让人白试一遍。也跳过本入口吃不了 CSV 的模型：cmsypp 这类
    补了 --resilience 也进不了 pick_target，提示它等于指错路。
    """
    hints: list[str] = []
    seen: set[str] = set()
    for item in buckets.get("infeasible") or []:
        if item["model_id"] not in CSV_MODELS:
            continue
        fixes = item.get("fixes") or []
        if not fixes or any("无法运行" in f for f in fixes):
            continue
        # 同一条补法只显示一次：aspic 与 spict 都要 --index，列两遍除了占地方
        # 没有任何信息量，还会把 cmsy 那条真正不同的提示挤出去。
        if fixes[0] in seen:
            continue
        seen.add(fixes[0])
        hints.append(f"{item['model_id']:<10} {fixes[0]}")
        if len(hints) >= limit:
            break
    return hints


def pick_target(buckets: dict[str, Any]) -> tuple[dict | None, str]:
    """从 ready 里挑第一个本入口能跑的模型。挑不到就返回原因。"""
    ready = buckets.get("ready") or []
    if not ready:
        cond = buckets.get("conditional") or []
        if cond:
            return None, (
                "没有模型能无条件回答这个问题；"
                + "；".join(f"{c['model_id']}：{'、'.join(c.get('reasons') or c.get('shortfalls') or ['有条件'])}"
                           for c in cond[:2])
            )
        return None, "没有模型能同时满足当前数据条件和所问问题"

    for item in ready:
        if item["model_id"] in CSV_MODELS:
            return item, ""
    names = "、".join(i["model_id"] for i in ready)
    return None, (
        f"选型给出的可回答模型是 {names}，但它们都不吃「渔获 CSV + 指数 CSV」这种输入。"
        "SAM / WHAM 需要年龄组成目录（11 个 ICES .dat 或 ASAP3 .dat），"
        "本入口暂不支持，请用 models/*/reference/ 下的脚本直接调用"
    )


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #


def _forced_target(model_id: str, have: dict[str, Any], log) -> dict[str, Any] | None:
    """用户显式指定了一个选型器没推荐的模型时，判断能不能跑、并说清代价。

    为什么允许旁路而不是一律拒绝：选型器按「数据项齐不齐」判，而 SS3 这类模型
    的生物学参数（生长、M、成熟）可以由模板默认值顶替——这不是「缺数据」，
    是「用了假设」。把假设说清楚就能跑；一律拒绝等于把「有假设」当成「不能做」，
    反而逼用户去用更不合适的模型。

    但代价必须写在返回里，让它进报告：这些参数不是用户的。
    """
    if model_id == "ss3" and "age_composition" in have:
        # have 里「有」是用值为 None 表示的（年限未知），所以必须判键存在，
        # 不能判真值——写成 have.get(...) 会永远为假，旁路静默失效。
        missing = [k for k in ("growth_params", "natural_mortality", "maturity_selectivity")
                   if k not in have]
        log(f"\n      注意：{model_id} 未进入推荐列表，但已显式指定且年龄组成就位。")
        log(f"      缺的 {len(missing)} 项生物学参数（{', '.join(missing)}）将由官方模板默认值提供——")
        log("      这会让 B/Bmsy 的**位置**带上模板印记，报告里会标明。")
        return {
            "model_id": model_id,
            "confidence": "forced",
            "forced": True,
            "assumed_inputs": missing,
            "shortfalls": [
                f"{k} 由模板默认值提供" for k in missing
            ],
        }
    return None


# 缺项的内部 id → 用户看得懂的叫法。上一条提示只写 `stock_recruit_prior`
# 等于把术语原样丢回去：他知道少了点什么，但不知道那是什么，也不知道该给谁。
ITEM_ZH = {
    "catch_series": "渔获序列",
    "abundance_index": "资源指数",
    "length_composition": "体长频率",
    "mean_length": "年均体长",
    "age_composition": "年龄组成",
    "catch_at_age": "渔获年龄矩阵",
    "diet_composition": "食谱组成",
    "geo_records": "带经纬度的记录",
    "tagging_data": "标记重捕数据",
    "stock_recruit_prior": "恢复力先验",
    "natural_mortality": "自然死亡系数 M",
    "depletion_prior": "耗竭率先验",
    "maturity_selectivity": "成熟/选择性",
    "growth_params": "生长参数",
}


def _explain_miss(model_id: str, buckets: dict[str, Any], log) -> str:
    """点名了一个这次跑不了的模型：说清缺什么、怎么补。

    早先这里只打印「不在候选里」，读起来像「这个模型不能用」。而实际绝大多数
    是少给了一份数据或一个先验——补上就能跑。选型器早就算出了每条排除理由和
    补法（ITEM_FIX），只是那句话没被带出来，等于让人自己去猜。

    返回一句可写进 assessment.json 的结论，调用方据此给退出码。
    """
    hit = next((r for r in buckets.get("infeasible") or []
                if r.get("model_id") == model_id), None)
    if hit is None:
        log(f"\n指定的模型 {model_id} 这次没有进入候选，也不在「不可行」名单里。")
        log("      可能是台账里没这个名字（拼错了？），或者它不吃用户数据、只跑自带示例。")
        log("      先用 --dry-run 看这次到底有哪些候选。")
        return f"{model_id} 不在本次候选列表中（可能未登记，或只跑自带示例）"

    tokens: list[str] = []
    for reason in hit.get("reasons") or []:
        if not str(reason).startswith("缺必需数据"):
            continue
        body = str(reason).split("：", 1)[-1]
        for token in body.replace("，", "、").split("、"):
            token = re.sub(r"[（(].*?[)）]", "", token).strip()
            if token and ITEM_ZH.get(token, token) not in tokens:
                tokens.append(ITEM_ZH.get(token, token))

    log(f"\n指定的模型 {model_id} 现在还跑不了。")
    if tokens:
        log("      它缺：" + "、".join(tokens))
    for line in hit.get("fixes") or []:
        log("      " + line)
    others = [r["model_id"] for r in buckets.get("ready") or []][:4]
    if others:
        log("      手上的数据现在能直接跑的：" + "、".join(others))
    log("      （加 --dry-run 可看全部候选与每一条排除理由）")
    return ("；".join(tokens) + " 未提供") if tokens else f"{model_id} 不满足本次输入要求"


def execute(model_id: str, bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    """查插件表并调用。这里刻意不认识任何一个具体模型。"""
    spec = csv_registry.get(model_id)
    if spec is None:
        # 两种「没有」要分开说：模型压根不在台账里，vs 在台账里但它的
        # csv_model.py 坏掉了。后者会被 csv_registry.problems() 记下来，
        # 报成「不支持」会让人去翻台账，而问题其实在插件代码。
        broke = [p for p in csv_registry.problems()
                 if Path(p["path"]).parent.name == model_id]
        reason = (f"{model_id} 的 CSV 入口加载失败（{broke[0]['error']}）。"
                  "这不是数据问题，是 models/{m}/csv_model.py 的问题。".format(m=model_id)
                  if broke else
                  f"{model_id} 不在本入口的支持范围内。"
                  f"本入口能直接吃用户 CSV 的模型：{', '.join(sorted(CSV_MODELS))}。")
        return {"status": "skipped", "model_id": model_id, "reason": reason}
    try:
        return spec.handler(bundle, opts)
    except AdapterError:
        raise
    except Exception as exc:  # noqa: BLE001 — 入口内部的意外错误要变成一句话，不是堆栈
        # 实测踩过：dbsra 的 --depletion 只给一个数时 float("") 抛 ValueError，
        # 用户看到的是十几行 traceback，既不知道是哪个参数，也不知道该找谁。
        # 这不是数据问题，是入口代码没校验——必须这么说不让用户去改数据。
        traceback.print_exc()
        return {
            "status": "skipped",
            "model_id": model_id,
            "reason": (f"{model_id} 的入口在处理参数时出错了（{type(exc).__name__}: {exc}）。"
                       "这不是你数据的问题，是 models/{m}/csv_model.py 少了一层校验；"
                       "完整堆栈已打印在上方。").format(m=model_id),
        }


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    """命令行定义单独抽出来，供两处用：这里解析，`agent/tools.py` 按类型校验。

    为什么要共用一份：`--agemat` 是 int，而成熟年龄 4.5 龄是常见值
    （rceattle 的 `a50_mat` 就写 4.5）。走命令行的模型没有 `param_ui`，
    参数智能体不知道这条约束，只能把 4.5 传进来撞 argparse，用户拿到的是
    「退出码 2」。类型在这里写一遍、那边再抄一遍，迟早两处说法不同。
    """
    ap = argparse.ArgumentParser(
        description="渔获(+指数) CSV → 体检 → 选型 → 跑模型 → 报告",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "CSV 格式（列名认英文与中文，年份必须能解析成 4 位数字）：\n"
            "  catch.csv : year,catch      （必需，如 2010,1234.5）\n"
            "  index.csv : year,index      （可选，如 2010,0.87）\n\n"
            "示例：\n"
            "  python assess.py --catch data/catch.csv --index data/index.csv --out out/\n"
            "  python assess.py --catch data/catch.csv --out out/ --dry-run\n"
        ),
    )
    ap.add_argument("--catch", help="渔获序列 CSV（--list 时可不给）")
    ap.add_argument("--index", help="丰度指数 CSV（可选；有它才能用 spict / aspic 这类剩余产量模型）")
    ap.add_argument("--agemat", type=int, help="成熟年龄，DB-SRA 必填")
    ap.add_argument("--depletion", help="末端耗竭率先验区间，如 0.2,0.7（DB-SRA）")
    ap.add_argument("--m-prior", dest="m_prior",
                    help="自然死亡系数先验，格式「中位数,对数标准差」，如 0.055,0.4（DB-SRA）")
    ap.add_argument("--nsims", type=int, default=2000, help="DB-SRA 模拟次数，默认 2000")
    ap.add_argument("--age-csv", dest="age_csv",
                    help="年龄组成长表 CSV，列：year, age, count[, nsamp]。SS3 必需")
    # 生物学参数：SS3 这类年龄结构模型的「输入」不只是数据，还有生长与自然死亡。
    # 不给就走模板鱼的参数（报告里会标明），给了就换成用户的鱼。
    ap.add_argument("--linf", type=float, help="渐近体长 L∞（与数据同一长度单位）")
    ap.add_argument("--k", type=float, help="von Bertalanffy 生长系数 K（/年）")
    ap.add_argument("--m", type=float, help="自然死亡系数 M（/年）")
    ap.add_argument("--l50", type=float, help="50%% 成熟体长（与数据同一长度单位）")
    ap.add_argument("--lw-a", dest="lw_a", type=float, help="体长-体重系数 a，W=a·L^b")
    ap.add_argument("--lw-b", dest="lw_b", type=float, help="体长-体重指数 b，W=a·L^b")
    ap.add_argument("--t0", type=float, help="理论初始年龄 t0（年，通常为负；缺省 0）")
    ap.add_argument("--resilience", choices=["High", "Medium", "Low", "Very low"],
                    help="恢复力档位（CMSY 的 r 先验，四档取官方区间）")
    ap.add_argument("--r-range", dest="r_range",
                    help="专家 r 区间，如 0.2,0.8（CMSY；与 --resilience 二选一，此处优先）")
    ap.add_argument("--startbio", help="起始生物量窗口 B/K，如 0.4,0.8（CMSY，可选）")
    ap.add_argument("--endbio", help="末端生物量窗口 B/K，如 0.2,0.6（CMSY，可选）")
    ap.add_argument("--npoints", type=int, default=5000,
                    help="CMSY 初始 r-k 采样点数，默认 5000（越大可行解越多、越慢）")
    ap.add_argument("--seed", type=int, default=20260101, help="随机种子，默认固定以保证可复现")
    ap.add_argument("--question", default="status_vs_reference",
                    help="要回答的问题 id，默认 status_vs_reference（用 --list 查全部）")
    ap.add_argument("--out", default="out", help="输出目录，默认 out/")
    ap.add_argument("--model", help="强制指定模型（跳过自动选型）")
    ap.add_argument("--dry-run", action="store_true", help="只做体检与选型，不跑模型")
    ap.add_argument("--timeout", type=float, default=900.0, help="模型墙钟上限（秒）")
    ap.add_argument("--reuse", action="store_true", help="复用同一输入的历史运行")
    ap.add_argument("--list", choices=["questions", "data"], help="列出问题/数据项词表")
    return ap


def main() -> int:
    setup_stdout()
    ap = build_parser()
    args = ap.parse_args()

    if args.list:
        sel = load_selector()
        dims = sel.load_yaml(sel.DIMENSIONS)
        key = "questions" if args.list == "questions" else "data_items"
        for item in dims[key]:
            log(f"  {item['id']:<26} {item['label']}")
        return 0

    # --catch 从 argparse 的 required 改成这里判：词表查询不需要数据，
    # 但真要评估时必须给。两种失败都退 2、都打 usage，与原来一致。
    if not args.catch:
        ap.error("the following arguments are required: --catch")

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    # ---- 1. 体检 ----
    log("[1/4] 数据体检 …")
    bundle = data_probe.probe(args.catch, args.index)
    b = bundle.to_dict()
    for f in bundle.findings:
        log(f"      {f}")
    if not bundle.ok():
        reason = "；".join(str(f) for f in bundle.blocking()) or "未识别到可用渔获序列"
        log(f"\n数据不合格，已停止：{reason}")
        _write(out_dir, b, {}, {"status": "skipped", "model_id": None,
                                "reason": "数据体检未通过：" + reason}, None, args)
        return 3
    log(f"      渔获 {b['catch']['n_years']} 年（{b['catch']['year_min']}–{b['catch']['year_max']}）"
        + (f"；指数 {b['index']['n_years']} 年" if b.get("index") else "；无指数"))

    # ---- 2. 选型 ----
    log("\n[2/4] 模型选型 …")
    have = bundle.data_items()
    # 用户通过参数提供的先验，也算「手里有」。这些是参数不是序列，年限无意义，
    # 给 None 让选型器只判「有没有」，不去比 min_years。
    for arg_name, item_id in PARAM_TO_ITEM.items():
        if getattr(args, arg_name, None) not in (None, ""):
            have[item_id] = None
    if getattr(args, "age_csv", None):
        # 年龄组成由 --age-csv 提供。年限不在这里数——CSV 的列名与年份要先过
        # 体检，猜错会给出一个假年数。有没有这件事是确定的，先只判有无。
        have["age_composition"] = None
    log("      --have " + ",".join(
        f"{k}:{v}" if v is not None else k for k, v in have.items()))
    questions = [q.strip() for q in args.question.split(",") if q.strip()]
    buckets = run_selection(questions, have)
    log(f"      可以回答 {len(buckets['ready'])} · 有条件 {len(buckets['conditional'])} "
        f"· 不可行 {len(buckets['infeasible'])}")
    for r in buckets["ready"]:
        log(f"        ✓ {r['model_id']:<10} {r['confidence']:<6} {r.get('name') or ''}")
    for r in buckets["conditional"][:3]:
        log(f"        ~ {r['model_id']:<10} {'；'.join(r.get('shortfalls') or r.get('reasons') or [])}")

    target, why = (None, "")
    if args.model:
        target = next((r for r in buckets["ready"] + buckets["conditional"]
                       if r["model_id"] == args.model), None)
        if target is None:
            target = _forced_target(args.model, have, log)
        if target is None:
            reason = _explain_miss(args.model, buckets, log)
            _write(out_dir, b, buckets, {"status": "skipped", "model_id": args.model,
                                         "reason": reason}, None, args)
            return 4
    else:
        target, why = pick_target(buckets)

    if target is None:
        log(f"\n没有可执行的模型：{why}")
        hints = fix_hint(buckets)
        if hints:
            log("      补齐下面任一条件就能跑：")
            for h in hints:
                log(f"        · {h}")
            log("      （先加 --dry-run 看完整候选与每条排除理由）")
        _write(out_dir, b, buckets, {"status": "skipped", "model_id": None, "reason": why}, None, args)
        return 4

    model_id = target["model_id"]

    # 解释放在参数检查**之前**：用户此刻最想知道的是「为什么是它」。
    # 如果先报「还缺 --agemat」，读起来像「选了个跑不了的」，而实际上
    # 选型是对的、只差一个参数。
    # dry-run 也要打印——dry-run 的唯一用途就是看这个。
    sel_note = explain.selection_note(model_id, have, buckets, target)
    log("\n" + explain.format_selection(sel_note))

    for key, desc in EXTRA_REQUIRED.get(model_id, []):
        if getattr(args, key, None) is None:
            msg = f"{model_id} 需要 --{key}：{desc}"
            log(f"\n{msg}")
            _write(out_dir, b, buckets, {"status": "skipped", "model_id": model_id, "reason": msg},
                   None, args, {"selection": sel_note})
            return 4

    # ---- 3. 执行 ----
    if args.dry_run:
        log("\n[dry-run] 未执行模型。上面是选它的理由；确认无误后去掉 --dry-run 重跑。")
        _write(out_dir, b, buckets,
               {"status": "skipped", "model_id": model_id, "reason": "dry-run：未执行模型"},
               None, args, {"selection": sel_note})
        return 0

    log(f"\n[3/4] 执行 {model_id} …")
    exec_block = execute(model_id, bundle, args)
    if exec_block.get("status") != "ok":
        log(f"      未产出结果：{exec_block.get('reason') or exec_block.get('error')}")
        _write(out_dir, b, buckets, exec_block, exec_block.get("environment"), args,
               {"selection": sel_note})
        status = exec_block.get("status")
        if status == "environment":
            return 2
        return 5 if status == "failed" else 4
    log(f"      完成，用时 {exec_block['artifact']['duration_s']}s，"
        f"追踪号 {exec_block['artifact']['trace_id']}"
        + ("（复用历史运行）" if exec_block["artifact"].get("reused") else ""))

    # ---- 4. 报告 ----
    log("\n[4/4] 生成报告 …")
    res_notes = explain.result_note(model_id, exec_block.get("results") or {})
    paths = _write(out_dir, b, buckets, exec_block, exec_block.get("environment"), args,
                   {"selection": sel_note, "result": res_notes})
    log(f"      {paths['html']}")
    log(f"      {paths['json']}")

    # 终端也给一眼核心数字。按产物遍历，不预设模型有哪些字段——
    # 预设清单在换模型时不会报错，只会安静地少打几个数。
    quantities = (exec_block.get("results") or {}).get("quantities") or {}

    def leaves(node: Any, path: str = "") -> list[tuple[str, dict]]:
        out: list[tuple[str, dict]] = []
        if isinstance(node, dict):
            if "value" in node and "name" in node:
                return [(path, node)]
            for k, v in node.items():
                out.extend(leaves(v, f"{path}/{k}"))
        return out

    cells = leaves(quantities)
    shown = [c for c in cells if c[1].get("value") is not None]
    if shown:
        log("\n核心结果（引用时必须连同限制一起说）：")
        for _, node in shown:
            iv = node.get("interval") or {}
            lo = iv.get("lower", iv.get("p025"))
            hi = iv.get("upper", iv.get("p975"))
            rng = f"  [{report.fmt_num(lo)} – {report.fmt_num(hi)}]" if lo is not None and hi is not None else ""
            log(f"      {node.get('name'):<18} = {report.fmt_num(node.get('value'))} "
                f"{node.get('unit') or ''}{rng}")
        run_scope = ((exec_block.get("results") or {}).get("limitations") or {}).get("run_scope") or []
        for lim in run_scope:
            stmt = str(lim.get("statement") or "")
            log(f"      ! {stmt[:110]}{'…' if len(stmt) > 110 else ''}")
        log("\n      完整限制说明见报告，共 "
            f"{len(run_scope)} 条本次数据触发的 + "
            f"{len(((exec_block.get('results') or {}).get('limitations') or {}).get('model_scope') or [])} 条模型固有。")

    # 「所以呢」这一步。只给数不给读法，用户会拿 B/B0 去和 B/Bmsy 比。
    if res_notes:
        log("\n这些数怎么读：")
        log(explain.format_result(res_notes))
    return 0


def _write(out_dir: Path, bundle: dict, buckets: dict, exec_block: dict,
           env: dict | None, args: argparse.Namespace,
           notes: dict | None = None) -> dict[str, str]:
    payload: dict[str, Any] = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "question": args.question,
        "question_label": "资源状态相对参考点",
        "input": bundle,
        "selection": buckets,
        "explained": notes or {},
        "executed": exec_block,
        "environment": env,
    }
    json_path = out_dir / "assessment.json"
    html_path = out_dir / "assessment.html"
    json_path.write_text(report.render_json(payload), encoding="utf-8")
    html_path.write_text(report.render(payload), encoding="utf-8")
    return {"json": str(json_path), "html": str(html_path)}


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("\n已中断。")
        sys.exit(130)
    except Exception:  # 未预期异常不能吞掉，否则用户拿到的是「没反应」
        traceback.print_exc()
        sys.exit(1)
