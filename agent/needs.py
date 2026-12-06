# -*- coding: utf-8 -*-
"""按「每个模型自己要哪些数据项」清点用户给的这些表。

此前的输入假设只有一种：一份渔获主表 + 一份指数附件。由此产生两个后果：

1. **第 3 张表进不来**。前端能把多个附件都传上来，但传输层只有
   catch / index / file 三个槽位，多出来的全挤进 file，后端按字典赋值互相覆盖，
   最后只留下一张。用户以为给了三张，模型只见到一张。
2. **要别的表的模型永远轮不到**。候选只在「能吃渔获 CSV」的模型里挑，
   rceattle / sporc / vast 这种要年龄组成、渔获年龄矩阵的，哪怕用户手里
   正好有它们要的东西，也不会被推荐一次。

这不是缺陷，是模型的定义：不同模型本来就要不同的表。所以这里不做
「把表统一成一种格式」的事——那等于替模型改问题——而是把每张表登记成
它**实际能充当的数据项**，再逐个模型清点「齐了 / 还缺哪几项」。

一条纪律：**能识别就识别，识别不了就说认不出**。不按文件名猜语义，
也不把一张表同时算成好几个数据项去凑「齐了」。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent import shaper

# 哪些 data_input 是「一张表就能提供」的。
# growth_params / natural_mortality / depletion_prior 这些是**参数**，
# 不是表：它们该在参数区填，算进「缺一张表」里会让人去找一张不存在的文件。
TABLE_ITEMS = frozenset({
    "catch_series", "catch_at_age", "age_composition",
    "abundance_index", "abundance_index_multi",
    "length_composition", "mean_length",
    # 带坐标的逐条记录：它不是「另一列渔获」，列齐了才叫齐——少经纬度就只能
    # 当时间序列用，那等于把「在哪」这层信息扔掉，而 sdmtmb/vast 答的正是它。
    "geo_records",
    # Ecopath 规格（功能群 B/PB/QB + 食物矩阵）。漏了这一项时 rpath 在任何
    # 情况下都显示「缺数据」，于是用户明明递了规格 JSON，选型也永远轮不到它。
    "diet_composition",
})

# 形态 → 它能充当的数据项。一张表可以同时是「渔获年龄矩阵」和「年龄组成」，
# 这不是模糊，是同一份数据的两种用途（总量 vs 结构）。
SHAPE_ITEMS: dict[str, tuple[str, ...]] = {
    shaper.CATCH_SERIES: ("catch_series",),
    shaper.INDEX_ONLY: ("abundance_index",),
    shaper.LENGTH_COMP: ("length_composition",),
    shaper.MEAN_LENGTH: ("mean_length",),
    shaper.CATCH_AT_AGE: ("catch_at_age", "age_composition"),
    # 带坐标的逐条记录**不**算 catch_series：它确实有值列，但还有「在哪」。
    # 把它当普通渔获序列送去 cmsy 这类模型，坐标会被丢掉，等于把分层取样
    # 当成同一资源的时间序列——文档里警告过的那个错。宁可让它只匹配时空模型。
    shaper.GEO_RECORDS: ("geo_records",),
    # 单文件形态的 Ecopath 规格。整个目录形态下面另走 DIR_ITEMS（目录本身就是
    # 一种交付方式，不按「缺哪张表」算），所以这里只覆盖 .json 这一路。
    shaper.ECOPATH: ("diet_composition",),
}

# 目录形态的模型：整个目录就是它的输入，不拆成表。
DIR_ITEMS = frozenset({shaper.SS3_OUTPUT, shaper.ICES_DAT, shaper.ASAP_DAT,
                       shaper.ECOPATH, shaper.NATIVE_DIR})


def _age_items(path: str | Path) -> tuple[str, ...]:
    """一张 `year,age,<值>` 表能充当什么，取决于**值列叫什么**。

    `year,age,catch` —— 值列叫 catch，这是渔获按年龄分解，xsa 要的正是它。
    `year,age,n`     —— n 是采样计数，是「组成」，不是渔获量。把它当年龄别渔获
                        递进 VPA，绝对量级会差几个数量级，而且**不会报错**：
                        模型照样收敛，只是一份与用户数据无关的评估。

    按「这批里有没有总量渔获」去判会错得更隐蔽：`year,age,catch` 遇上总量表时
    被降级成组成，xsa 明明吃得了却被判「缺 catch_at_age」。
    """
    try:
        from agent import shaper
        head, _row = shaper._read_head(Path(path))
    except Exception:
        return ("catch_at_age", "age_composition")
    if shaper._hit(head, shaper.CATCH_ALIASES):
        return ("catch_at_age", "age_composition")
    if shaper._hit(head, shaper.COUNT_ALIASES):
        return ("age_composition",)
    return ("catch_at_age", "age_composition")


def classify(path: str | Path) -> dict[str, Any]:
    """一份文件能充当哪些数据项。返回 {path, shape, items, why}。"""
    p = Path(path)
    try:
        if p.is_dir():
            sh = shaper.detect_dir(p)
            if sh is not None and sh.kind in DIR_ITEMS:
                # 目录形态：它自己就是一个模型的完整输入（SS3 输出、ICES .dat 集…）。
                # 这时不列「缺哪张表」——它不缺表，它是另一种交付方式。
                return {"path": str(p), "shape": sh.kind, "items": [], "dir": True,
                        "why": sh.evidence or "整个目录就是它的输入"}
            return {"path": str(p), "shape": shaper.UNKNOWN, "items": [], "dir": True,
                    "why": (sh.evidence if sh is not None else "认不出这个目录")}
        sh = shaper.detect_file(p)
    except Exception as exc:  # 读不了的文件不该让整轮崩掉
        return {"path": str(p), "shape": shaper.UNKNOWN, "items": [],
                "why": f"打不开：{exc}"}
    items = (_age_items(p) if sh.kind == shaper.CATCH_AT_AGE
             else SHAPE_ITEMS.get(sh.kind, ()))
    return {"path": str(p), "shape": sh.kind, "items": list(items), "dir": False,
            "why": sh.evidence or ""}


def survey(paths: list[str] | None) -> dict[str, dict[str, Any]]:
    """把一组文件清点成 {数据项: 由哪份文件提供}。

    同一数据项有两个来源时保留第一份：后面的只作为备选记录在 `also` 里，
    不让「多给了一张表」变成「模型随机吃一张」。

    「一张表能不能同时算两项」由 `classify` 按值列名字决定（见 `_age_items`），
    这里不再按「这批里有没有总量」二次判断——那个判据会把
    `year,age,catch` 错误降级成组成。
    """
    out: dict[str, dict[str, Any]] = {}
    for path in (paths or []):
        if not path:
            continue
        c = classify(path)
        for item in c["items"]:
            if item in out:
                out[item].setdefault("also", []).append(c["path"])
            else:
                out[item] = {"path": c["path"], "shape": c["shape"], "why": c["why"]}
    return out


def match(sv: dict[str, dict[str, Any]], execs: dict[str, dict[str, Any]] | None = None
          ) -> list[dict[str, Any]]:
    """逐个模型清点：要哪些数据项、哪些齐了、还缺什么。

    只看**表类**数据项：参数类（Linf、M…）不在文件里，报成「缺一张表」
    会让人去找一个根本不该存在的文件。
    """
    from agent import tools

    execs = execs if execs is not None else tools.load_exec()
    rows: list[dict[str, Any]] = []
    for mid, e in execs.items():
        # 没有用户入口的模型不进这张表：它对任何文件都只能跑示例，说「表齐了」
        # 等于承诺一件跑不到的事。它缺的是入口，不是数据，那句话该由 blocked 讲。
        if not tools.has_user_entry(e):
            continue
        # 只统计「能吃 CSV 表」的入口。asap/sam/gmacs 那一族的 data_input 虽然也
        # 写着渔获年龄矩阵，实际入口要的是自己的 .dat / 运行目录——拿三张 CSV
        # 判它「齐了」，跑到一半才发现它要 .dat，比不接更糟。它们走原生目录那条路。
        if tools.input_form(e) != "file":
            continue
        # 必须走 input_items：脚本类模型把「吃用户数据的清单」写在 data_entry 里，
        # 顶层 data_input 记的是示例入口要什么，对双入口模型通常是空的。
        # 直接读顶层会让 22 个有入口的模型里 13 个显示「不要任何数据」。
        items = [i for i in tools.input_items(e) if i in TABLE_ITEMS]
        if not items:
            continue
        # 去重但保序：abundance_index 与 abundance_index_multi 对一张表来说是
        # 同一件事，重复计成「缺两项」会虚增门槛。
        uniq: list[str] = []
        for i in items:
            j = "abundance_index" if i == "abundance_index_multi" else i
            if j not in uniq:
                uniq.append(j)
        have = [i for i in uniq if i in sv]
        miss = [i for i in uniq if i not in sv]
        rows.append({
            "model_id": mid,
            "need": uniq,
            "have": have,
            "missing": miss,
            "ready": not miss,
            "coverage": (len(have) / len(uniq)) if uniq else 0.0,
            "zh": (e.get("data_entry") or {}).get("data_zh") or "",
            # 入口自己声明的保留意见（例如「能跑，但这份数据下诊断不通过」）。
            # 有保留的模型在同等条件下不该抢在没有保留的前面：用户手里只有
            # 这几张表时，先给他一个能引用的答案，除非他点名要那个有保留的。
            "advisory": (e.get("data_entry") or {}).get("advisory") or "",
        })
    # 齐了的排前面；同样齐了按需要的项少排前（少要东西的先跑，能更快出结果）。
    rows.sort(key=lambda r: (not r["ready"], len(r["missing"]), len(r["need"]), r["model_id"]))
    return rows


def missing_zh(row: dict[str, Any]) -> str:
    """「缺哪几项」的人话，带上每项要什么列——只说「缺年龄组成」等于没说。

    列要求从 `registry/input_contracts.yaml` 读，不是在这里另写一份：那两处一旦
    各有说法，用户就会拿到一句和实际检查不一致的提示，然后按那句去改表。
    """
    from agent import input_contract as ic, tools

    if not row["missing"]:
        return ""
    parts = []
    for item in row["missing"]:
        zh = tools.ITEM_ZH.get(item, item)
        keys = (ic.role_def(item).get("keys") or []) if ic.known(row["model_id"]) else []
        cols = "、".join(ic._KEY_ZH.get(k, k) for k in keys)
        parts.append(f"{zh}（需 {cols} 列）" if cols else zh)
    return "、".join(parts)


def coverage_zh(rows: list[dict[str, Any]], limit: int = 6) -> str:
    """能跑 / 缺一两项 的一段摘要，给答复用。"""
    ready = [r for r in rows if r["ready"]]
    near = [r for r in rows if not r["ready"] and len(r["missing"]) == 1]
    if not rows:
        return "这些表还认不出能对应哪个模型的数据项。"
    parts = []
    if ready:
        parts.append(f"表齐了、能直接跑：{'、'.join(r['model_id'] for r in ready[:limit])}")
    if near:
        parts.append("只差一项：" + "；".join(
            f"{r['model_id']} 缺{missing_zh(r)}" for r in near[:limit]))
    if not parts:
        r = rows[0]
        parts.append(f"最接近的是 {r['model_id']}，还缺{missing_zh(r)}")
    return "；".join(parts)
