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

from core import data_probe, explain, report  # noqa: E402
from core.assessment_adapter import AdapterError  # noqa: E402

# 本版能直接吃「渔获 CSV (+ 指数 CSV)」的模型。
# sam / wham 不吃 CSV——它们要的是一个装着 11 个 .dat 或 ASAP3 .dat 的目录，
# 那是另一条输入路径，不在这个入口的能力范围内，硬塞进来只会让人以为能跑。
CSV_MODELS = {"spict", "dbsra", "cmsy", "ss3", "aspic"}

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
#   "arg"          这条能靠命令行参数补上，内容就是参数名；
#   "unsupported"  本入口补不了，内容是缺的东西本身。
# 不分这两类的话，`sam` 会同时显示「本入口不支持（需年龄组成目录）」和
# 「用 --index 提供指数 CSV」，读起来像「加了 --index 就能跑 SAM」——而它不能。
# 提示写错比不写更坏：用户会照着做，然后疑惑为什么还是不行。
ITEM_FIX = {
    "abundance_index": ("arg", "--index"),
    "natural_mortality": ("arg", "--m-prior"),
    "depletion_prior": ("arg", "--depletion"),
    "maturity_selectivity": ("arg", "--agemat"),
    "length_composition": ("unsupported", "需体长组成，走 models/lbspr"),
    "growth_params": ("unsupported", "需生长参数"),
    "stock_recruit_prior": ("arg", "--resilience"),
    "age_composition": ("unsupported", "需年龄组成目录，走 models/sam 或 models/wham"),
    "catch_at_age": ("unsupported", "需渔获年龄矩阵"),
    "tagging_data": ("unsupported", "需标记重捕数据"),
}


def decorate_fixes(buckets: dict[str, Any]) -> None:
    """给「不可行」的每条理由补一句「怎么才能变可行」。

    只报「缺 natural_mortality」等于把问题原样丢回给用户——他知道缺，但不知道
    这个东西在这个工具里对应哪个参数。补一句之后，「不可行」才变成可操作的清单。

    但只在「所有缺口都能补」时才说「补齐即可」：有一个补不了就说补不了，
    不能让人以为照着做就能跑。
    """
    for item in buckets.get("infeasible") or []:
        args: list[str] = []
        gaps: list[str] = []
        for reason in item.get("reasons") or []:
            if not str(reason).startswith("缺必需数据"):
                continue
            body = str(reason).split("：", 1)[-1]
            for token in body.replace("，", "、").split("、"):
                token = re.sub(r"[（(].*?[)）]", "", token).strip()
                kind, value = ITEM_FIX.get(token, (None, None))
                if kind == "arg" and value not in args:
                    args.append(value)
                elif kind == "unsupported" and value not in gaps:
                    gaps.append(value)

        if gaps:
            item["fixes"] = ["本入口无法运行：" + "；".join(gaps[:2])]
        elif args:
            item["fixes"] = ["补齐 " + "、".join(args) + " 即可运行"]
        else:
            item["fixes"] = []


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
def _workdir(opts: argparse.Namespace) -> Path:
    """适配器的运行目录放在 --out 下面，而不是仓库根的 runs/。

    理由：报告是交付物，产物是它的证据。证据留在交付物旁边，用户拷贝/删除
    整个目录时两者一起走；留在仓库根会出现「报告删了、runs 里还堆着几百兆
    半成品」的情况，而且无法判断哪个 run 对应哪份报告。

    必须 resolve() 成绝对路径：适配器把 run_dir 同时作为子进程的 cwd 和
    命令行参数传下去，相对路径会在 cwd 里再拼一次，变成
    `out/x/runs/k/out/x/runs/k/input/catch.csv`。这个错的表现是
    「cannot open the connection」——错误信息完全指不到路径拼接。
    """
    return Path(opts.out).resolve()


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


def execute(model_id: str, bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    if model_id == "spict":
        return _run_spict(bundle, opts)
    if model_id == "aspic":
        return _run_aspic(bundle, opts)
    if model_id == "dbsra":
        return _run_dbsra(bundle, opts)
    if model_id == "cmsy":
        return _run_cmsy(bundle, opts)
    if model_id == "ss3":
        return _run_ss3(bundle, opts)
    return {"status": "skipped", "model_id": model_id, "reason": f"{model_id} 不在本入口的支持范围内"}


def _split_pair(text: str | None) -> list[float] | None:
    """解析 "0.2,0.8" 这类二元参数。返回 None 表示用户没给。

    故意不做「只给一个数就自动补另一个」：CMSY 的窗口与 r 区间都是闭区间，
    半截默认值会让另一个端由内置规则决定，而用户看不到自己实际上给了什么。
    """
    if not text:
        return None
    parts = [p.strip() for p in text.split(",") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"需要两个用逗号分隔的数值，收到 {text!r}")
    return [float(parts[0]), float(parts[1])]


def _run_cmsy(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.cmsy_adapter import CmsyAdapter, CmsyInput

    # r 先验二选一。缺它不是「跑得糙」，是跑不了：只凭渔获 (r,k) 是一条等值线
    if not opts.resilience and not opts.r_range:
        return {
            "status": "skipped",
            "model_id": "cmsy",
            "reason": "CMSY 需要 r 先验：给 --resilience（High/Medium/Low/Very low 四档）"
                      "或 --r-range（专家区间，如 0.2,0.8）。只凭渔获序列，"
                      "(r,k) 在 log 平面上是等值线而非一点，缺先验得到的是「没有结果」，"
                      "不是「结果更宽」。",
        }

    catch = bundle.catch
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "cmsy",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。CMSY 逐年递推，"
                      "缺一年不能被当成 0 渔获——补 0 恰好等于告诉模型「那年没捕捞」，"
                      "而低渔获年正是它推断生物量回升的证据。",
        }

    try:
        data = CmsyInput(
            year=[int(y) for y, _ in catch.present()],
            catch=[float(v) for _, v in catch.present()],
            resilience=opts.resilience,
            r_range=_split_pair(opts.r_range),
            startbio=_split_pair(opts.startbio),
            endbio=_split_pair(opts.endbio),
            n_points=int(opts.npoints),
            seed=int(opts.seed),
        )
    except ValueError as exc:
        return {"status": "failed", "model_id": "cmsy", "error": f"参数格式：{exc}"}

    adapter = CmsyAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


def _read_age_csv(path: str) -> tuple[tuple[tuple[int, int, float], ...], tuple[tuple[int, float], ...]]:
    """读年龄组成长表：year, age, count[, nsamp]。

    刻意要求长表而不是宽表：宽表的列是年龄，列名一改（比如 1+ 写成 1plus）
    就会静默丢箱；长表每行都自带年龄，丢不了。
    """
    import csv

    age_obs: list[tuple[int, int, float]] = []
    nsamp: dict[int, float] = {}
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip().lower(): c for c in (reader.fieldnames or [])}
        need = ("year", "age", "count")
        miss = [c for c in need if c not in cols]
        if miss:
            raise ValueError(f"年龄 CSV 缺列 {miss}，实际列：{list(cols)}")
        nsamp_col = cols.get("nsamp")
        for row in reader:
            y = int(float(row[cols["year"]]))
            a = int(float(row[cols["age"]]))
            c = float(row[cols["count"]])
            age_obs.append((y, a, c))
            if nsamp_col and row[nsamp_col] not in (None, ""):
                nsamp[y] = float(row[nsamp_col])
    return tuple(age_obs), tuple(sorted(nsamp.items()))


def _run_ss3(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.ss3_adapter import SS3Adapter, SS3Input

    if not getattr(opts, "age_csv", None):
        return {
            "status": "skipped",
            "model_id": "ss3",
            "reason": "SS3 是年龄结构模型，需要年龄组成：用 --age-csv 提供长表"
                      "（year, age, count[, nsamp]）。没有组成数据时它的优势不存在，"
                      "应改用 spict（渔获+指数）或 dbsra（仅渔获）。",
        }

    catch = bundle.catch
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "ss3",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。SS3 要求逐年渔获，"
                      "缺年会让 F 序列出现自由段——那段 F 由平滑先验决定，不是数据决定。",
        }

    try:
        age_obs, age_nsamp = _read_age_csv(opts.age_csv)
    except (OSError, ValueError) as exc:
        return {"status": "failed", "model_id": "ss3", "error": f"年龄 CSV：{exc}"}

    idx = bundle.index
    index_year: tuple[int, ...] = ()
    index_value: tuple[float, ...] = ()
    if idx and idx.present():
        pairs = [(int(y), float(v)) for y, v in idx.present() if v is not None]
        index_year = tuple(y for y, _ in pairs)
        index_value = tuple(v for _, v in pairs)

    data = SS3Input(
        year=tuple(int(y) for y, _ in catch.present()),
        catch=tuple(float(v) for _, v in catch.present()),
        index_year=index_year,
        index_value=index_value,
        age_obs=age_obs,
        age_nsamp=age_nsamp,
    )
    adapter = SS3Adapter(_workdir(opts))
    return _do_run(adapter, data, opts)


def _run_spict(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.spict_adapter import SpictAdapter, SpictInput

    if not bundle.index or not bundle.index.present():
        return {
            "status": "skipped",
            "model_id": "spict",
            "reason": "SPiCT 需要一条丰度指数：只有渔获时它无法分开 q 与资源趋势。"
                      "用 --index 提供指数，或改用 dbsra（纯渔获）。",
        }

    catch = bundle.catch
    index = bundle.index

    # SPiCT 的渔获是区间观测 [t, t+dtc)，时间轴必须连续等步长（适配器 R01 会拦）。
    # 在这里先判一次，是为了给出「断在哪年」这种能直接动手改的信息，
    # 而不是让用户拿到一句 R01 再自己回去数年份。
    years = [y for y, _ in catch.present()]
    gaps = [(a, b) for a, b in zip(years, years[1:]) if b - a != 1]
    if gaps:
        head = "；".join(f"{a}→{b}" for a, b in gaps[:3])
        return {
            "status": "skipped",
            "model_id": "spict",
            "reason": f"渔获序列有断档（{head}）。SPiCT 的时间轴必须连续等步长，"
                      "断档不能自动补齐——补 0 等于宣布那年没捕捞。请在数据里补齐或改用支持断档的方法。",
        }

    # 缺失值同样是阻断：适配器的 flag=-1 表示缺失，但「缺失」和「0 渔获」是两件事，
    # 交给人决定比替人决定安全。
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "spict",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。"
                      "先决定是补 0 还是按缺失处理（flag=-1），本工具不替你选。",
        }

    data = SpictInput(
        catch_time=[float(y) for y, _ in catch.present()],
        catch=[float(v) for _, v in catch.present()],
        catch_flag=[0] * len(catch.present()),
        index_time=[float(y) for y, _ in index.present()],
        index=[float(v) for _, v in index.present()],
        index_flag=[0] * len(index.present()),
        dtc=1.0,
        dti=1.0,
    )
    adapter = SpictAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


def _run_aspic(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    """ASPIC 与 spict 吃同样的东西（渔获 + 一条相对丰度指数），但时间语义相反：

    spict 用连续时间、渔获是区间观测；ASPIC 用整年、渔获是那一年一个数。
    所以这里不做 dtc/dti 的构造，只要求「年份是整数、两表都对得上」。
    """
    from adapters.aspic_adapter import AspicAdapter, AspicInput, IndexSeries

    if not bundle.index or not bundle.index.present():
        return {
            "status": "skipped",
            "model_id": "aspic",
            "reason": "ASPIC 需要一条相对丰度指数来定位尺度：只有渔获时 MSY 与 q 不可分。"
                      "用 --index 提供指数，或改用 dbsra（纯渔获）。",
        }

    catch_map = {int(y): float(v) for y, v in bundle.catch.present()}
    index_map = {int(y): float(v) for y, v in bundle.index.present()}
    years = sorted(set(catch_map) & set(index_map))

    if len(years) < 8:
        return {
            "status": "skipped",
            "model_id": "aspic",
            "reason": f"两表共同年份只有 {len(years)} 个。ASPIC 的参考点要靠足够长的"
                      "生物量轨迹来约束；实测截到 8 年时 B/Bmsy 会偏 +28%（见 model.yaml#L04）。"
                      "至少给 15 年，少于 8 年不建议跑。",
        }

    gaps = [(a, b) for a, b in zip(years, years[1:]) if b != a + 1]
    if gaps:
        head = "；".join(f"{a}→{b}" for a, b in gaps[:3])
        return {
            "status": "skipped",
            "model_id": "aspic",
            "reason": f"年份有缺口（{head}）。ASPIC 要求年份连续：缺口会被当成「那年渔获为 0」，"
                      "看起来像休渔，实际是缺数据。请补齐或改用支持断档的方法。",
        }

    data = AspicInput(
        years=years,
        catch=[catch_map[y] for y in years],
        indices=[IndexSeries(name="index", values=[index_map[y] for y in years])],
    )
    adapter = AspicAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


def _run_dbsra(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
    from adapters.dbsra_adapter import DbsraAdapter, DbsraInput

    if opts.agemat is None:
        return {
            "status": "skipped",
            "model_id": "dbsra",
            "reason": "DB-SRA 必须给成熟年龄（--agemat）。它在实现里是产量函数的滞后项，"
                      "不传不会报错、但会静默去掉滞后项，实测 OFL 偏 8%。",
        }

    catch = bundle.catch
    missing = [y for y, v in zip(catch.year, catch.value) if v is None]
    if missing:
        return {
            "status": "skipped",
            "model_id": "dbsra",
            "reason": f"渔获在 {missing[:5]} 等 {len(missing)} 个年份缺值。DB-SRA 按年递推，"
                      "缺一年不能被当成 0 渔获，也不能被静默跳过。",
        }

    data = DbsraInput(
        year=[int(y) for y, _ in catch.present()],
        catch=[float(v) for _, v in catch.present()],
        agemat=int(opts.agemat),
        nsims=int(opts.nsims),
        # 种子必须固定：dbsra 自己不设种子，不设就没有任何可复现性
        seed=int(opts.seed),
    )
    if opts.depletion:
        lo, _, hi = opts.depletion.partition(",")
        data.depletion_prior = {"dist": "unif", "low": float(lo), "up": float(hi)}

    if opts.m_prior:
        med, _, sdlog = opts.m_prior.partition(",")
        # DB-SRA 的 M 以 lnorm 给出，参数是**对数尺度**的 mean/sd。
        # 用户给的是生物学习惯的中位数（0.055/yr 这种），这里换成 meanlog。
        # 直接让用户填 meanlog=-2.90 会算错——负号容易被 argparse 当成选项。
        data.natural_mortality = {
            "dist": "lnorm",
            "mean": math.log(float(med)),
            "sd": float(sdlog),
        }

    adapter = DbsraAdapter(_workdir(opts))
    return _do_run(adapter, data, opts)


def _do_run(adapter, data, opts: argparse.Namespace) -> dict[str, Any]:
    try:
        env = adapter.preflight()
    except AdapterError as exc:
        # 环境没就绪（E_ENV_*）和模型跑挂是两件事：前者让人去装东西，后者让人去查模型。
        # 原来都记 failed、退出码一律 5，脚本里分不出来该往哪个方向修。
        status = "environment" if str(exc.code).startswith("E_ENV") else "failed"
        return {"status": status, "model_id": adapter.model_id,
                "error": f"[{exc.code}] {exc.message}", "detail": exc.detail}

    # 输入校验的问题全部收下：有阻断就不再往下跑，但把 warn 也带进报告
    issues = adapter.validate_input(data)
    blocking = [i for i in issues if i.severity == "block"]
    if blocking:
        return {
            "status": "failed",
            "model_id": adapter.model_id,
            "error": "输入未通过校验：" + "；".join(str(i) for i in blocking),
            "environment": env,
            "issues": [{"rule": i.rule_id, "level": i.severity, "message": i.message} for i in issues],
        }

    try:
        artifact = adapter.run(data, timeout_s=opts.timeout, reuse=opts.reuse)
    except AdapterError as exc:
        return {"status": "failed", "model_id": adapter.model_id,
                "error": f"[{exc.code}] {exc.message}", "detail": exc.detail, "environment": env}

    try:
        results = adapter.extract_results(artifact)
        diagnostics = adapter.diagnose(artifact)
    except AdapterError as exc:
        return {
            "status": "failed",
            "model_id": adapter.model_id,
            "error": f"拟合完成但产物读取失败：[{exc.code}] {exc.message}",
            "artifact": artifact.to_dict(),
            "environment": env,
        }

    return {
        "status": "ok",
        "model_id": adapter.model_id,
        "artifact": artifact.to_dict(),
        "environment": env,
        "results": results,
        "diagnostics": diagnostics,
        "warnings_from_validation": [
            {"rule": i.rule_id, "message": i.message}
            for i in issues if i.severity != "block"
        ],
    }


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main() -> int:
    setup_stdout()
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
    ap.add_argument("--catch", required=True, help="渔获序列 CSV")
    ap.add_argument("--index", help="丰度指数 CSV（可选；有它才能用 spict / aspic 这类剩余产量模型）")
    ap.add_argument("--agemat", type=int, help="成熟年龄，DB-SRA 必填")
    ap.add_argument("--depletion", help="末端耗竭率先验区间，如 0.2,0.7（DB-SRA）")
    ap.add_argument("--m-prior", dest="m_prior",
                    help="自然死亡系数先验，格式「中位数,对数标准差」，如 0.055,0.4（DB-SRA）")
    ap.add_argument("--nsims", type=int, default=2000, help="DB-SRA 模拟次数，默认 2000")
    ap.add_argument("--age-csv", dest="age_csv",
                    help="年龄组成长表 CSV，列：year, age, count[, nsamp]。SS3 必需")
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
    args = ap.parse_args()

    if args.list:
        sel = load_selector()
        dims = sel.load_yaml(sel.DIMENSIONS)
        key = "questions" if args.list == "questions" else "data_items"
        for item in dims[key]:
            log(f"  {item['id']:<26} {item['label']}")
        return 0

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
            log(f"\n指定的模型 {args.model} 不在候选里。不强行执行——先用 --dry-run 看候选。")
            _write(out_dir, b, buckets, {"status": "skipped", "model_id": args.model,
                                         "reason": f"{args.model} 不在本次候选列表中"}, None, args)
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
