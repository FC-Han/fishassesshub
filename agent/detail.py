# -*- coding: utf-8 -*-
"""细节追问：跑完之后，用户接着问「诊断是什么」「参数多少」「中间结果在哪」。

为什么单列一个模块：
  这类问题最容易被 LLM 用「看起来很专业」的话糊过去——它记得住 B/Bmsy 这个词，
  记不住这次跑出来的区间。所以这里全部走**取数**：从上一轮的 Turn 与运行目录里
  取，取不到就说取不到，绝不用通用知识补一段。

能回答的只有七类，多一类都要先在 classify 里显式登记。范围窄是有意的：
窄才能保证每条回答都能指到出处。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

# 主题 → (正则, 中文名)。顺序即优先级：越具体的越靠前。
TOPICS: list[tuple[str, re.Pattern[str], str]] = [
    ("error", re.compile(r"报错|错误|失败原因|为什么没跑|没跑起来|err\b|异常"), "失败原因"),
    # 「为什么不能用」比「诊断」具体：它默认这一轮已经判了不可用，要的是逐条差在哪。
    # 排在 diagnostics 前面，否则「诊断为什么没过」会被通用诊断话题接走，
    # 答成「3/4 项通过」——那正是他已经知道的事。
    ("why_unusable", re.compile(
        r"为什么不能(?:用|引用|写)|为什么不可用|不可用|不能引用的原因|"
        r"差在哪|哪一项没过|哪条没过|诊断(?:为什么|为什么没)过"), "为什么不能用"),
    ("diagnostics", re.compile(r"诊断|检查项|合格|usable|收敛|通过没有|过没过"), "诊断"),
    ("params", re.compile(r"参数|估计值|先验|设置|用了什么|配置"), "参数"),
    ("series", re.compile(r"中间结果|时间序列|轨迹|逐年|序列|逐年值|过程"), "中间结果"),
    ("files", re.compile(r"产物|输出文件|生成了|文件在哪|目录里|存哪|artifact"), "产物清单"),
    # 「为什么 B/Bmsy 这么低」问的是**这个数的来历**，不是选型理由。
    # 以前它不命中任何主题，落回 unclear 答「没太听明白」——用户刚看完结果，
    # 最自然的一句追问反而被当成不会说话。必须排在 why 前面，否则
    # 「为什么是」这种宽泛写法会把它接走。
    ("why_value", re.compile(
        r"为什么.{0,16}(?:这么|这么低|这么高|偏低|偏高|B\s*/|F\s*/|Bmsy|结果|这个数|数值)"
        r"|这个数.{0,10}(?:怎么|哪来|依据|怎么算|凭什么)"
        r"|怎么算出来的|数字怎么来的|依据是什么|数是怎么来的"), "数字的来历"),
    ("why", re.compile(r"为什么选|为什么是|凭什么|选型理由|别的模型|换一个|落选"), "选型理由"),
    ("limits", re.compile(r"限制|局限|注意什么|能引用|靠谱吗|可信"), "限制说明"),
    ("reading", re.compile(r"怎么读|怎么解释|什么意思|区间|这两个数|结论"), "结论怎么读"),
    ("data", re.compile(r"这份数据|数据情况|体检结果|缺什么|多少年"), "数据体检"),
    ("timing", re.compile(r"跑了多久|耗时|多长时间|几秒"), "耗时"),
]

# 只问一个词的短句（「诊断」「参数」）也算追问；但含这些词说明是在下新指令。
# 「这份数据」本身不是追问信号——「用这份数据看看状态」是命令。所以动作词优先：
# 见到动作词就不当追问，宁可让它去跑模型，也不要拦下来答一段「数据体检」。
_NEW_TASK = re.compile(
    r"跑一下|运行|评估|帮我跑|换数据|上传|看看|看一下|查一下|分析|估一下|"
    r"状态|换成|用这份|用这个|重新跑|再来一次|整理")


def classify(text: str) -> str | None:
    """判断这句话是不是在追问上一轮细节。返回主题 id 或 None。

    判据刻意保守：宁可不认（走正常流程），也不要把「跑一下 spict」误判成
    「问参数」——后者会让用户点了运行却得到一段解释。
    """
    t = (text or "").strip()
    if not t or _NEW_TASK.search(t):
        return None
    for tid, pat, _ in TOPICS:
        if pat.search(t):
            return tid
    return None


def _fmt(v: Any) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int,)):
        return str(v)
    if isinstance(v, float):
        if v != 0 and abs(v) < 1e-3:
            return f"{v:.3e}"
        return f"{v:.4g}"
    return str(v)


def _files(run_dir: str | None) -> list[dict[str, Any]]:
    """列运行目录里的产物。只列，不读内容——读内容容易把大 JSON 塞进对话。"""
    if not run_dir:
        return []
    root = Path(run_dir)
    if not root.exists():
        return []
    out: list[dict[str, Any]] = []
    for dirpath, _dirs, names in os.walk(root):
        for n in names:
            p = Path(dirpath) / n
            try:
                size = p.stat().st_size
            except OSError:
                continue
            out.append({"path": str(p.relative_to(root)).replace("\\", "/"),
                        "size": size, "abs": str(p)})
    out.sort(key=lambda r: (-r["size"], r["path"]))
    return out[:40]


FILE_ZH = {
    "assessment.json": "结构化结果（数值、参数、诊断、限制）",
    "assessment.html": "可双击打开的完整报告",
    "agent_stdout.log": "命令行原始输出（排错用）",
}


def _diag_rows(out: Any) -> list[dict[str, Any]]:
    """把「诊断项」收成一张表，不管它是从哪条执行路径来的。

    三种来源各写各的形状，这是历史：
      · CLI 路径：`diagnostics.items` = {名字: {pass, criterion, value}}
      · 脚本路径：`diagnostics.checks` 可能是 dict，也可能是 list（rpath 是 list）
      · 脚本自己的结论：`failed_checks` = [{check, criterion?, value?}]
    只读第一种的后果很具体：lbsp/ss3/rceattle 这些「跑通但判不可用」的模型
    追问诊断时会答「这一轮没有诊断项」——而它明明刚说完「诊断未通过」。

    合并规则：同名项以信息更全的为准（带 criterion/value 的优先）。
    """
    merged: dict[str, dict[str, Any]] = {}

    def _put(name: str, rec: dict[str, Any]) -> None:
        cur = merged.get(name)
        if cur is None or (not cur.get("criterion") and rec.get("criterion")):
            merged[name] = {**cur, **rec} if cur else rec

    diag = getattr(out, "diagnostics", None) or {}
    if isinstance(diag, dict):
        for k, v in (diag.get("items") or {}).items():
            if isinstance(v, dict):
                _put(str(k), {"check": str(k), "pass": v.get("pass"),
                              "criterion": v.get("criterion"), "value": v.get("value"),
                              "reason": v.get("reason")})
        chk = diag.get("checks")
        if isinstance(chk, dict):
            for k, v in chk.items():
                if isinstance(v, dict):
                    _put(str(k), {"check": str(k), "pass": v.get("pass", v.get("ok")),
                                  "criterion": v.get("criterion"), "value": v.get("value"),
                                  "reason": v.get("reason")})
        elif isinstance(chk, (list, tuple)):
            for v in chk:
                if isinstance(v, dict):
                    name = str(v.get("check") or v.get("name") or v)
                    _put(name, {"check": name, "pass": v.get("pass", v.get("ok")),
                                "criterion": v.get("criterion"), "value": v.get("value"),
                                "reason": v.get("reason")})

    for f in (getattr(out, "failed_checks", None) or []):
        if isinstance(f, dict):
            name = str(f.get("check") or f.get("name") or "未命名检查")
            _put(name, {"check": name, "pass": False,
                        "criterion": f.get("criterion"), "value": f.get("value"),
                        "reason": f.get("reason")})

    return list(merged.values())


def _fail_line(row: dict[str, Any]) -> str:
    """一条未通过的诊断，说成「差在哪」：实测值 vs 判据。"""
    name = str(row.get("check") or "未命名检查")
    val = row.get("value")
    crit = row.get("criterion")
    why = row.get("reason")
    bits = [name]
    if val is not None:
        # 贴界诊断的实测值是参数名列表（['B1/K', 'q(1)']）。原样 str 出来是
        # Python 的表示法，人读着别扭、也不像报告里的话。
        if isinstance(val, (list, tuple)):
            val = "、".join(str(x) for x in val) if val else "（空）"
        bits.append(f"实测 {val if not isinstance(val, float) else f'{val:.4g}'}")
    if crit:
        bits.append(f"判据 {crit}")
    # 触发项：有模型会给一句「是哪条子条件没过」。boundary 的 value 是
    # 最大 SPR，而它 fail 的原因可能是 FM 顶到上界——不写出来，用户会
    # 拿着一个 0.61 去对「SPR 该在 0.01~0.999 之间」这条判据，然后困惑。
    if isinstance(why, str) and why.strip():
        bits.append(f"触发项 {why.strip()}")
    if val is None and not crit:
        bits.append("脚本只报了「未通过」，没给实测值——原始数字在产物的日志里")
    return "：".join([bits[0], "，".join(bits[1:])]) if len(bits) > 1 else bits[0]


# 「过不了」之后最有用的那句话是「补什么能过」。下面这几条只在诊断文字里
# 确实出现了对应信号时才给，不是一张见谁都贴的清单——贴错了比不给更糟。
# 顺序即优先级：前面的更「强」，先命中先给。
#
# 收敛那一条的匹配写得很窄，是踩过的：rceattle 的诊断文字里本来就带一句
# 「改用组成 + 2 参数 logistic 后消失并收敛」，用「收敛」两个字当关键词
# 会把这条建议贴到一个根本不是收敛问题的模型上。
_NEXT_STEPS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("biology_prior", "模板鱼"),
     "这条不是数据不够，是模型还不知道自己在算哪种鱼。给出物种名（由本地 FishBase "
     "表推 L∞/K/M），或直接填这三个参数，再跑一次——同一份数据只换生长曲线，结论"
     "就可能翻过来。"),
    (("contrast",),
     "ASPIC 的 contrast index 量的是「生物量轨迹有没有跨过 Bmsy」。低于 0.2 说明"
     "这段序列太平，绝对尺度只能由起点决定。补更长的、含明显下降段的序列"
     "（压低过再回升），这个数才会自己冒出来。"),
    (("数字-at-age", "地板"),
     "组成里有大量 0，模型被截断在 0.001。补更细的年龄箱，或让组成按多项式"
     "而不是截断分布拟合。"),
    (("at a configured bound", "parameters_at_bound", "贴在", "贴界"),
     "贴界的那几个参数不是估出来的，是边界在起作用。常见成因是序列没有下降段"
     "（K 与 F 互相补偿），或者观测点太少。"),
    (("singular convergence", "convergence=1", "未正常收敛", "converged"),
     "「收敛码 1」不等于没拟合上，先看目标函数从起点降了多少。降幅很大（九成以上）"
     "说明它只是**末期 Hessian 秩亏**——参数之间强相关（F 序列与补充量偏差、"
     "选择性两个参数之间最常见），点估计照样能用，不能用的是标准误。"
     "只有降幅很小、参数还停在初值，才是数据真的定不住。"),
)


def _next_steps(fails: list[dict[str, Any]], limit: int = 2) -> list[str]:
    """按失败项的类型，给最多两条「接下来该动什么」。没匹配上就不给。"""
    blob = " ".join(f"{r.get('check') or ''} {r.get('reason') or ''}"
                    for r in fails).lower()
    out: list[str] = []
    for keys, tip in _NEXT_STEPS:
        if any(k.lower() in blob for k in keys) and tip not in out:
            out.append(tip)
    return out[:limit]


def _limit_lines(lim: Any) -> list[str]:
    """把 limitations 里的「人话」捞出来。

    这个字段是嵌套结构（interval_semantics / must_not_say / run_scope），
    直接 str() 打印会得到一段带引号的字典，用户看不懂——等于把限制藏起来。
    只取带文字说明的键，取不到就返回空，不硬凑。
    """
    out: list[str] = []
    if not lim:
        return out
    if isinstance(lim, str):
        return [lim[:300]]

    def walk(node: Any, depth: int = 0) -> None:
        if depth > 4 or len(out) >= 6:
            return
        if isinstance(node, dict):
            for key in ("statement", "label", "text", "note", "reason", "description"):
                v = node.get(key)
                if isinstance(v, str) and len(v) > 8:
                    out.append(v if len(v) <= 300 else v[:300] + "…")
            # 不 return：interval_semantics 与 run_scope 是并列的两类限制，
            # 取到第一个就返回，等于把后面那几条更具体的限制藏起来。
            for v in node.values():
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node:
                walk(v, depth + 1)
        elif isinstance(node, str) and len(node) > 8:
            out.append(node[:300])

    walk(lim)
    seen: set[str] = set()
    uniq = []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def answer(topic: str | None, turn: Any) -> dict[str, Any]:
    """按主题取数。返回 {topic, title, text, rows?}；turn 为空时明确说没得答。"""
    if turn is None:
        return {
            "topic": topic, "title": "没有可追问的运行",
            "text": ("还没有跑过任何一轮，所以没有可查的细节。\n"
                     "先给我数据（文件夹或 CSV）跑一次评估，之后问「诊断」「参数」"
                     "「中间结果」「为什么选它」都能对上那一轮。"),
            "rows": [],
        }
    out = getattr(turn, "outcome", None)
    title = dict((t[0], t[2]) for t in TOPICS).get(topic or "", "运行细节")

    if topic == "error":
        if out is None:
            return {"topic": topic, "title": "失败原因", "text": "这一轮没有执行模型。", "rows": []}
        if out.ok:
            text = f"这一轮没失败：{out.model_id} 跑完了，用时 {out.seconds}s。"
            if not out.usable:
                text += "\n但诊断没过，数不能引用——问「诊断」可以看到具体哪几项。"
            return {"topic": topic, "title": title, "text": text, "rows": []}
        return {"topic": topic, "title": title,
                "text": f"{out.model_id} 没跑起来：\n{out.error}\n\n"
                        "失败原样返回，没有换模型重试——换一个模型糊出来的数比失败更糟。",
                "rows": []}

    if topic == "timing":
        if out is None:
            return {"topic": topic, "title": title, "text": "这一轮没有执行模型，没有耗时。", "rows": []}
        return {"topic": topic, "title": title,
                "text": f"{out.model_id} 用了 {out.seconds}s（模型墙钟，不含体检与报告）。",
                "rows": []}

    if topic == "why_unusable":
        if out is None:
            return {"topic": topic, "title": title,
                    "text": "这一轮没有执行模型，没有可讨论的结论。", "rows": []}
        if not out.ok:
            return {"topic": topic, "title": title,
                    "text": f"这一轮压根没跑起来（{out.error or '没有说明'}），"
                            "所以问题不是「数能不能用」，而是「还没跑到那一步」。",
                    "rows": []}
        rows = _diag_rows(out)
        fails = [r for r in rows if r.get("pass") is False]
        if out.usable and not fails:
            return {"topic": topic, "title": title,
                    "text": f"{out.model_id} 这一轮诊断是过的（{len(rows)} 项），数可以引用。"
                            "如果你怀疑某个具体数字，问「这个数怎么来的」更准。",
                    "rows": rows}
        if not fails:
            return {"topic": topic, "title": title,
                    "text": (f"{out.model_id} 被判为不可引用，但没留下逐条诊断——"
                             "这种情况我会照实说「不知道为什么」，不编一个理由。"
                             "原始产物里有它的日志，可以顺着产物清单去看。"),
                    "rows": []}
        lines = ["逐条差在这里："] + ["  · " + _fail_line(r) for r in fails]
        lines.append(f"共 {len(rows)} 项诊断，{len(fails)} 项没过。"
                     "只要有一项没过，这一轮的数就不该写进结论——"
                     "不是「大致还行」，是「不能用」。")
        # 「不能用」说的是这一轮的数，不是这个模型。这两件事必须分开说：
        # 同一套程序在结构相同、信息更全的数据上是通过的（本机做过已知真值回收，
        # aspic 的 MSY 偏差 −0.56%）。所以没过的原因是「这份输入定不住这些参数」，
        # 不是「这个包不行」。用户按后一种理解去换模型，会一直换不到能用的。
        lines.append("这不等于这个模型不行：过不了的原因是**这份输入**定不住这些参数，"
                     "换一份信息更全的数据（更长的下降段、真实年龄组成、同一海区的"
                     "生物学参数）它就能过。三条路是补输入、换先验、或改用这份数据"
                     "能支撑的模型——把边界放宽、把初值试到过，那个「过」是买来的。")
        steps = _next_steps(fails)
        if steps:
            lines.append("真要往下走，先看这一条：")
            lines.extend("  · " + s for s in steps)
        return {"topic": topic, "title": title, "text": "\n".join(lines), "rows": rows}

    if topic == "diagnostics":
        if out is None:
            return {"topic": topic, "title": title, "text": "这一轮没有执行模型，没有诊断。", "rows": []}
        rows = _diag_rows(out)
        if not rows:
            return {"topic": topic, "title": title,
                    "text": ("这一轮没有诊断项。脚本类模型（只跑包内示例）只校验"
                             "「产物写出来了、JSON 合法」，不做拟合质量诊断。"),
                    "rows": []}
        n_pass = sum(1 for r in rows if r.get("pass") is True)
        verdict = ("全部通过，数可以引用" if out.usable
                   else "有未通过项，这些数不能引用")
        text = f"{out.model_id} 的诊断：{n_pass}/{len(rows)} 项通过。{verdict}"
        bad = [r for r in rows if r.get("pass") is False]
        if bad:
            text += "\n没过的这几项：\n" + "\n".join("  · " + _fail_line(r) for r in bad)
        return {"topic": topic, "title": title, "text": text, "rows": rows}

    if topic == "params":
        if out is None:
            return {"topic": topic, "title": title, "text": "这一轮没有执行模型，没有参数。", "rows": []}
        params = (out.raw or {}).get("parameters") if isinstance(out.raw, dict) else None
        if not params:
            return {"topic": topic, "title": title,
                    "text": (f"{out.model_id} 这一轮的结果里没有参数估计表。"
                             "两种可能：模型本身不估单点参数（如 cmsy 只搜可行解域），"
                             "或者它的产物只给了量、没给参数。"
                             "assess.json 的 results.parameters 里没有，我就不编一份。"),
                    "rows": []}
        rows = []
        for name, v in (params.items() if isinstance(params, dict) else []):
            if isinstance(v, dict):
                rows.append({"name": name, "value": v.get("value"),
                             "unit": v.get("unit"), "note": v.get("note") or v.get("sd_source")})
            else:
                rows.append({"name": name, "value": v})
        return {"topic": topic, "title": title,
                "text": f"{out.model_id} 估计出的参数（共 {len(rows)} 项）：",
                "rows": rows}

    if topic == "series":
        if out is None:
            return {"topic": topic, "title": title, "text": "这一轮没有执行模型，没有中间结果。", "rows": []}
        series = (out.raw or {}).get("series") if isinstance(out.raw, dict) else None
        rows = []
        if isinstance(series, dict):
            for name, node in series.items():
                if isinstance(node, dict) and isinstance(node.get("values"), list):
                    vals = node["values"]
                    rows.append({"name": name, "n": len(vals),
                                 "first": vals[0], "last": vals[-1],
                                 "years": node.get("years") or node.get("year")})
                elif isinstance(node, list):
                    rows.append({"name": name, "n": len(node),
                                 "first": node[0] if node else None,
                                 "last": node[-1] if node else None})
        files = [f for f in _files(out.run_dir) if re.search(r"\.csv$|\.json$", f["path"])]
        if rows:
            text = f"{out.model_id} 的逐年序列：{len(rows)} 条。"
        else:
            names = "、".join(f["path"] for f in files[:6])
            text = (f"{out.model_id} 没有把序列放进结果 JSON。"
                    + (f"产物里这些文件可能装着逐年结果：{names}。" if names
                       else "运行目录里也没有 csv/json 产物。")
                    + "问「产物文件」可以看完整清单与大小。")
        return {"topic": topic, "title": title, "text": text,
                "rows": rows, "files": files[:8]}

    if topic == "files":
        if out is None:
            return {"topic": topic, "title": title, "text": "这一轮没有执行模型，没有产物。", "rows": []}
        files = _files(out.run_dir)
        if not files:
            return {"topic": topic, "title": title,
                    "text": "这一轮没有落盘产物（或运行目录已被清理）。", "rows": []}
        rows = [{"path": f["path"], "size": f["size"],
                 "what": FILE_ZH.get(Path(f["path"]).name, "")} for f in files]
        names = "、".join(r["path"] for r in rows[:5])
        more = f" 等 {len(rows)} 个" if len(rows) > 5 else ""
        return {"topic": topic, "title": title,
                "text": f"运行目录：{out.run_dir}\n{names}{more}（完整清单在下方）",
                "rows": rows}

    if topic == "why_value":
        if out is None or not out.ok:
            return {"topic": topic, "title": title,
                    "text": "这一轮没有跑出数字，谈不上解释它的来历。", "rows": []}
        if not out.usable:
            return {"topic": topic, "title": title,
                    "text": ("这一轮的诊断没过，这些数不能引用，所以我不会替它编一套"
                             "「为什么是这个值」的说法——那会把一个不可用的数讲得像结论。"
                             "问「诊断」可以看是哪几项没过。"),
                    "rows": []}
        lines: list[str] = []
        raw = out.raw if isinstance(out.raw, dict) else {}
        notes: list[dict[str, str]] = []
        # 分模型的读法早就在 core/explain.py 里写好了，只是以前只有 assess.py
        # 命令行用得到，对话里答不上来。这里直接取同一份解释，不让 LLM 另编一套。
        if "quantities" in raw:
            try:
                from core.explain import result_note
                notes = result_note(out.model_id, raw) or []
            except Exception:
                notes = []
        for n in notes[:6]:
            kind = n.get("kind") or "读法"
            lines.append(f"  · [{kind}] {n.get('text') or ''}")
        if not lines:
            # 脚本类模型的结果里没有 quantities 那一套结构，只能用这一轮
            # 真正落盘的 headline + 模型自己的 limitations 说话，不越界推断。
            for h in out.headline[:5]:
                name = h.get("name_zh") or h.get("name") or h.get("label") or "指标"
                lines.append(f"  · {name} = {_fmt(h.get('value'))}")
            got = _limit_lines((raw or {}).get("limitations"))
            if got:
                lines.append("\n模型给的读法：")
                lines += ["  · " + x for x in got[:3]]
            lines.append("\n这个模型没有输出更细的分解量，所以到此为止——"
                         "再往下说就是我猜的，不是它算的。")
        crit = getattr(turn, "critique", None) or {}
        findings = [f for f in (crit.get("findings") or [])
                    if f.get("severity") in ("warn", "info")]
        if findings:
            lines.append("\n自查补一句：")
            lines += ["  · " + str(f.get("detail") or f.get("title"))[:160]
                      for f in findings[:2]]
        return {"topic": topic, "title": title,
                "text": f"{out.model_id} 这个数怎么来的、怎么读：\n" + "\n".join(lines),
                "rows": []}

    if topic == "why":
        ch = getattr(turn, "choice", None)
        if ch is None:
            return {"topic": topic, "title": title,
                    "text": "这一轮没有做选型（目录侦察/能力查询/用户点名都不走选型）。",
                    "rows": []}
        alts = [a.get("model_id") for a in (ch.alternatives or []) if a.get("model_id") != ch.model_id]
        rej = [f"{r.get('model_id')}：{str(r.get('reason') or '')[:80]}"
               for r in (ch.rejected or [])[:5]]
        text = ch.why or "本轮没有记录选型理由。"
        if alts:
            text += f"\n同档位还能用：{'、'.join(alts[:4])}。"
        if rej:
            text += "\n被排除的：\n" + "\n".join("  · " + r for r in rej)
        return {"topic": topic, "title": title, "text": text, "rows": []}

    if topic in ("limits", "reading"):
        if out is None:
            return {"topic": topic, "title": title, "text": "这一轮没有执行模型，没有可读的结论。", "rows": []}
        if not out.ok:
            return {"topic": topic, "title": title,
                    "text": "这一轮没跑出结果，没有结论可读。", "rows": []}
        if not out.usable:
            return {"topic": topic, "title": title,
                    "text": ("这一轮的诊断没过，所以不列关键量——"
                             "一个不可引用的点估计摆出来就会被当成结论。"
                             "问「诊断」可以看具体哪几项没过。"),
                    "rows": []}
        lines = []
        for h in out.headline[:6]:
            name = h.get("name") or h.get("label")
            val = _fmt(h.get("value"))
            lo, hi = h.get("lo"), h.get("hi")
            seg = f"  · {name} = {val}"
            if lo is not None and hi is not None:
                seg += f"，区间 [{_fmt(lo)}, {_fmt(hi)}]"
                if lo <= 1 <= hi:
                    seg += "，区间跨过 1，方向不确定"
            lines.append(seg)
        lim = (out.raw or {}).get("limitations") if isinstance(out.raw, dict) else None
        got = _limit_lines(lim)
        if got:
            lines.append("\n限制（模型自己给的，随数一起看）：")
            lines += ["  · " + x for x in got[:3]]
        # 「靠谱吗」问的就是自查结论。首轮答复里有一段 critic 摘要，追问却
        # 只读 headline/limitations——同一个问题，首轮答得细、追问答得粗。
        # 这里把同一份 findings 接上，两处口径一致。
        crit = getattr(turn, "critique", None) or {}
        findings = [f for f in (crit.get("findings") or [])
                    if f.get("severity") in ("block", "warn")]
        if findings:
            lines.append("\n自查发现的注意点：")
            for f in findings[:3]:
                seg = f"  · {f.get('title') or ''}"
                if f.get("detail"):
                    seg += f"：{str(f['detail'])[:120]}"
                if f.get("action"):
                    seg += f"（建议：{str(f['action'])[:80]}）"
                lines.append(seg)
        return {"topic": topic, "title": title,
                "text": "关键量与读法：\n" + "\n".join(lines), "rows": []}

    if topic == "data":
        d = getattr(turn, "data", None)
        if d is None:
            return {"topic": topic, "title": title, "text": "这一轮没有体检数据。", "rows": []}
        rows = [{"name": k, "value": v} for k, v in (d.items or {}).items()]
        text = d.summary or "数据体检没有给出摘要。"
        if d.blocking:
            text += "\n阻断项：\n" + "\n".join("  · " + b for b in d.blocking[:5])
        if d.warnings:
            text += "\n提醒：\n" + "\n".join("  · " + w for w in d.warnings[:5])
        return {"topic": topic, "title": title, "text": text, "rows": rows}

    return {
        "topic": topic, "title": "能查的细节",
        "text": ("我能按上一轮的实际记录回答这些：诊断 / 参数 / 中间结果 / 产物文件 / "
                 "为什么选它 / 限制 / 怎么读结论 / 数据体检 / 耗时 / 失败原因。\n"
                 "每一条都从运行目录与追溯文件里取，不重新编。"),
        "rows": [],
    }
