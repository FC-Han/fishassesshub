# -*- coding: utf-8 -*-
"""多智能体编排：五个角色，各管一段，谁也不越界。

为什么不是「一个大模型演五个角色」：
  演出来的分工是假的，出错时你分不清是哪一步想的。这里的每个角色都有
  **确定性实现**，LLM 只作为可选增强挂在两个位置（理解口语、组织措辞），
  且都不许产生数字。这样任何一条结论都能追到具体某一步的输入输出。

  角色        输入           输出          能做                    不能做
  ----------  -------------  ------------  ----------------------  ------------------
  接待        用户原话/文件   Ask          把口语转成参数          不能猜数据、不能选模型
  数据管家    Ask             DataReport   体检、列缺什么          不能替用户补值
  选型        DataReport     Choice       按数据挑、说清排除理由  不能因为想跑而放宽条件
  执行        Choice/Ask     Outcome      调模型、取报告          不能改模型输出
  汇报        Turn           HTML + 人话  组织、解释、标注限制    不能产生任何新数字

一条硬规矩：**任何角色都不许自己造数**。汇报角色写下的每个数都必须能在
Outcome 里找到出处，否则宁可不写。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from agent import critic
from agent import detail as detail_mod
from agent import llm, planner, preprocess, scout, shaper, tools
from agent.contracts import Ask, Choice, DataReport, Outcome, Turn

ROOT = Path(__file__).resolve().parents[1]

# 用户口中的「路径」。允许中文目录名（D:\项目\蓝鳕），但不吃中文标点——
# 否则「数据在 D:\项目\蓝鳕，你看看」会把逗号一起吃进去。
_DIR_PAT = re.compile(
    r'((?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|~[\\/])[^\s"\'，。；、）】」”’]*)'
)

# 问题 id → 人话。选型器要的是 id，用户说的是人话，中间这层不能省。
QUESTION_ALIASES = [
    (re.compile(r"状态|枯竭|资源怎么样|还行吗|B/B|生物量水平"), "status_vs_reference"),
    (re.compile(r"MSY|最大持续|能打多少|产量上限"), "msy"),
    (re.compile(r"过度|捕捞压力|F/F|捕得太狠"), "overfishing"),
    (re.compile(r"趋势|在变好|在变差|下降|恢复(?!力)|rebound"), "trend"),
    (re.compile(r"重建|恢复需要|多久能"), "rebuild"),
]

# 「参数名 + 数字」的口语写法。顺序有意义：mk 必须排在 m 前面，
# 否则「M/K = 1.5」会被 m 先吃掉，得到一个 M=1.5 的错误参数。
#
# 分隔符不只是等号：「把 M 设成 0.5」「K 调到 0.16」「Linf 定为 86.9」
# 都是用户真会说的话。以前只认「是/为/=」，这些话整句被当成闲聊——
# 用户以为自己已经给了参数，系统却告诉他还缺，这比不认更让人困惑。
# 分隔符必须存在（等号、动词或至少一个空格），否则 m50 会被读成 M=50。
_PARAM_SET = "设成|设置为|设为|改成|改为|调到|调整到|调成|固定为|定为|定在|等于"
# 这句是在**下指令**而不是在问「用了什么参数」。detail 的 params 主题
# 也含「设置」二字，不先拦下来，用户说「把 M 设成 0.5」会得到一句
# 「这一轮没有执行模型，没有参数」——明明想改，却被当成提问。
_SETTING_RE = re.compile(r"设成|设置为|设为|改成|改为|调到|调整到|调成|固定为|定在")

# ---- 敏感性扫描的自然语言解析 ----
# 只在话里出现「敏感/扫描/扫一遍」这类词时才当扫描请求。否则「M 从 0.2 到 0.6」
# 是一句参数描述，直接按区间跑一次就是用户要的，不该被拦成扫描。
_SWEEP_WORDS = re.compile(r"敏感|扫|sweep|网格", re.I)
# 「明显是在说扫描」的词。没有它，「扫一下看看」会落到 unclear 回一句「没听明白」，
# 而这句其实说得很清楚——只是没说扫哪个参数。
_SWEEP_STRONG = re.compile(r"敏感性|敏感度|扫描|扫一遍|扫一下|扫下|sweep", re.I)
# 「你自己试着选参数、看能不能定住」。与 sweep 分开认：sweep 是用户指一个参数
# 让系统扫范围，这里是「系统自己决定试哪些假设」。两者的答案也不同——
# 前者答「结论对这条假设有多敏感」，后者答「有没有一组设定能经受住回顾性检验」。
_HYP_WORDS = re.compile(
    r"自己试|试[^。，,]{0,4}假设|假设空间|假设搜索|换个假设|换(?:条|个)假设|"
    r"超参数|先验.*(?:试|选)|定不住|能不能定住|经得住检验|经受住检验|"
    r"超参|后评估", re.I)

_SWEEP_ALIAS = {
    "耗竭率": "depletion", "耗竭": "depletion", "dep": "depletion", "d": "depletion",
    "自然死亡": "m", "自然死亡系数": "m",
    "恢复力": "resilience", "成熟年龄": "agemat", "成熟年": "agemat",
}

# 「结论不对，是我们的问题还是模型的问题」。与假设搜索分开认：
#   · 假设搜索回答「有没有一组设定能经受住检验」——它试、它挑；
#   · 这里回答「这次差距该记在谁账上」——它不试、不挑，只分层取证。
# 两句话的重叠处是「定不住」，但那是搜索的入口；判责必须另认，
# 否则用户问「是不是模型本身不行」会得到一张「我们试了七组」的表，答非所问。
_ATTR_WORDS = re.compile(
    r"是我们的问题|我们的问题|模型(?:本身)?的问题|该怪|怪谁|归因|"
    r"谁的问题|是模型还是|还是模型|模型能不能|模型行不行", re.I)
_LEVELS = ("Very low", "Low", "Medium", "High")


# 「真值 0.127」这类说法只在模拟数据场景里出现。解析出来**只用于算差距有多大**，
# 绝不回灌进参数或搜索——真值参与选择是红线（见 agent/hypothesis.py）。
# 它答的是「差了多少」，不是「该调成多少」。
_TRUTH_RE = re.compile(r"真值[^\d\-]{0,8}([0-9]+(?:\.[0-9]+)?)")


def _parse_truth(text: str) -> dict[str, Any] | None:
    m = _TRUTH_RE.search(text or "")
    if not m:
        return None
    try:
        return {"dep": float(m.group(1))}
    except ValueError:
        return None


def _parse_sweep(text: str) -> list[str]:
    """从口语里认出「要把哪个参数扫一遍」。认不出就返回空，走正常流程。"""
    t = text or ""
    if not _SWEEP_WORDS.search(t):
        return []
    specs: list[str] = []

    # ① 显式写法：m=0.2:0.6 / dep=0.3-0.7
    for m in re.finditer(r"([A-Za-z_][\w\-]*)\s*=\s*([0-9.]+)\s*[:：~\-]\s*([0-9.]+)", t):
        spec = f"{m.group(1)}={m.group(2)}:{m.group(3)}"
        if spec not in specs:
            specs.append(spec)

    # ② 中文：「把 M 从 0.2 扫到 0.6」「耗竭率 0.3 到 0.7」
    for m in re.finditer(
            r"([A-Za-z_][\w\-]*|耗竭率|耗竭|恢复力|自然死亡系数|自然死亡|成熟年龄|成熟年)"
            r"\s*(?:从|在|由)?\s*([0-9.]+)\s*(?:[^\d\s到至~—\-]{0,2}\s*)?"
            r"(?:到|至|~|—|-)\s*([0-9.]+)", t):
        key = _SWEEP_ALIAS.get(m.group(1), _SWEEP_ALIAS.get(m.group(1).lower(), m.group(1)))
        spec = f"{key}={m.group(2)}:{m.group(3)}"
        if spec not in specs:
            specs.append(spec)

    # ③ 档位类：「恢复力 High 和 Low 各扫一遍」。数值区间表达不了这个，
    # 单独认一次——恢复力本来就是离散档位，不是连续参数。
    if re.search(r"恢复力|resilience", t, re.I):
        hits = [lv for lv in _LEVELS if re.search(rf"\b{lv}\b", t, re.I)]
        if len(hits) >= 2:
            specs.append("resilience=" + ",".join(hits))
    return specs
_PARAM_SEP = r"(?:\s*(?:是|为|=|＝|:|：|" + _PARAM_SET + r")\s*|\s+)"
PARAM_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("linf", re.compile(r"(?:linf|l∞|渐近体长|极限体长)\s*" + _PARAM_SEP + r"(\d+(?:\.\d+)?)", re.I)),
    ("t0", re.compile(r"(?:t0|t₀|理论零龄|零龄)\s*" + _PARAM_SEP + r"(-?\d*\.?\d+)", re.I)),
    ("mk", re.compile(r"(?:m\s*/\s*k|mk)\s*" + _PARAM_SEP + r"(\d*\.?\d+)", re.I)),
    ("l50", re.compile(r"\bl50\s*" + _PARAM_SEP + r"(\d+(?:\.\d+)?)", re.I)),
    ("l95", re.compile(r"\bl95\s*" + _PARAM_SEP + r"(\d+(?:\.\d+)?)", re.I)),
    ("lm50", re.compile(r"\blm50\s*" + _PARAM_SEP + r"(\d+(?:\.\d+)?)", re.I)),
    ("lc", re.compile(r"(?<![a-z])lc(?![a-z])" + _PARAM_SEP + r"(\d+(?:\.\d+)?)", re.I)),
    ("k", re.compile(r"(?:生长系数|生长参数)\s*k?" + _PARAM_SEP + r"(\d*\.?\d+)", re.I)),
    # 两侧都要挡住字母和斜杠：M/K 里的 K（前面是 /）、mk 里的 k（前面是字母）
    # 都不是 K；否则「M/K=1.5」会被同时读成 M/K 和 K，后者是错的。
    ("k", re.compile(r"(?<![a-z/])k" + _PARAM_SEP + r"(\d*\.?\d+)", re.I)),
    ("m", re.compile(r"自然死亡(?:系数)?\s*m?" + _PARAM_SEP + r"(\d*\.?\d+)", re.I)),
    # M/K 里的 M（后面是 /）、lm50 里的 m（前面是字母）都不是 M。
    ("m", re.compile(r"(?<![a-z/])m" + _PARAM_SEP + r"(\d*\.?\d+)", re.I)),
]

# 回显用的显示名。键是内部参数名，值是模型文档里的写法——
# 用户看到 "Linf=86.9" 才知道系统读的是渐近体长，看到 "linf=86.9" 只是觉得眼熟。
PARAM_ZH = {"linf": "Linf", "k": "K", "t0": "t0", "m": "M", "lc": "Lc",
            "l50": "L50", "l95": "L95", "lm50": "Lm50", "mk": "M/K",
            "unit": "单位", "lwb": "b"}


def _scan_digest(res: Any) -> dict[str, Any]:
    """把侦察结果压成可写入 steps 的摘要。steps 是要给人看的，不是给机器看的。"""
    if res is None:
        return {}
    return {
        "root": getattr(res, "root", None),
        "exists": getattr(res, "exists", None),
        "n_scanned": getattr(res, "n_scanned", 0),
        "candidates": [
            {"file": c.filename, "role": c.role, "score": c.score,
             "years": [c.year_min, c.year_max], "rows": c.n_rows}
            for c in (getattr(res, "candidates", None) or [])[:8]
        ],
        "n_skipped": len(getattr(res, "skipped", None) or []),
        "notes": getattr(res, "notes", None) or [],
    }


def _comp_from_extra(extra: list[str]) -> str | None:
    """在附加表里找年龄组成表。

    为什么要在接待这一步就找出来，而不是等选型时再说：**点名跑**的请求
    不经过选型（_pick_by_tables），走的是 run_one 直通。如果组成表只在那里
    分配，用户说「跑一下 rceattle」时那张表就会被丢在 extra_files 里没人拿——
    模型拿到的还是「没有组成」的那一路，报告标不可引用，而表明明在手上。

    放成模块级函数而不是 Intake 的方法：接待与选型是两个类，两边都要用；
    挂在其中一个上，另一个调它就会 AttributeError（实测踩过）。
    """
    from agent import needs as _needs
    for p in extra:
        try:
            if "age_composition" in _needs.classify(p)["items"]:
                return p
        except Exception:
            continue
    return None


def _assign_tables(ask: Ask, model_id: str, sv: dict[str, Any]) -> None:
    """按这个模型要的数据项，把用户给的几张表重新分配一遍。

    必须两条路都走：自动选型和点名。点名时用户把年龄矩阵放在附件里，主表位置
    却还是那份总渔获——脚本去总渔获里找 age 列，报「表里找不到年龄列」，而表
    就在他手上。同一份数据，自动选型能跑、点名跑不了，用户只会觉得系统在抽风。

    组成表单独一个字段：塞进 catch_path 会让模型把组成表当渔获喂进去
    （列名恰好都叫 catch 时还不报错，只是数全错）。
    """
    from agent import tools as _tools

    e = _tools.load_exec().get(model_id) or {}
    need = _tools.input_items(e)
    main = [i for i in need if i in sv and i not in (
        "abundance_index", "abundance_index_multi", "age_composition")]
    if main:
        ask.catch_path = sv[main[0]]["path"]
    for k in ("abundance_index", "abundance_index_multi"):
        if k in sv:
            ask.index_path = sv[k]["path"]
            break
    if "age_composition" in need and "age_composition" in sv:
        ask.comp_path = sv["age_composition"]["path"]


class Intake:
    """接待：只做一件事——把「人话 + 文件」变成可执行参数。"""

    name = "接待"

    # 自然语言里的专业参数。为什么值得做：CMSY 只缺一个「恢复力档位」就能跑，
    # 而用户不会说「请给我设置 resilience=Medium」——他会说「这鱼长得慢」。
    # 不做这层，就只能回一句「缺先验」，然后把一个能跑的模型判死。
    #
    # 顺序即优先级。这里的分寸：必须有程度副词才算「很低」——「恢复力低」是
    # Low，「恢复力很低」才是 Very low。把副词写成可选，会让所有「恢复力低」
    # 都被升格成 Very low，先验区间整体下移，r 被系统性压低。
    RESILIENCE_PAT = [
        (re.compile(r"恢复力\s*(?:很|极|非常|特别)\s*低|very\s*low|长寿命|几十年才", re.I), "Very low"),
        (re.compile(r"恢复力\s*低|低恢复|长得慢|成熟晚|low\b", re.I), "Low"),
        (re.compile(r"恢复力\s*(?:中|一般|普通)|中等|medium", re.I), "Medium"),
        (re.compile(r"恢复力\s*高|长得快|恢复快|成熟早|high\b", re.I), "High"),
    ]

    def interpret(self, text: str, files: dict[str, str] | None = None,
                  params: dict[str, Any] | None = None) -> Ask:
        files = files or {}
        p = dict(params or {})
        t = (text or "").strip()
        low = t.lower()

        spoken = self._extract_params(t)
        p.update(spoken)

        # 有文件 = 要做评估，这是最强的信号，优先于关键词。
        # 反过来（先看关键词）会出现「帮你评估这个数据：支持哪些模型」被当成目录查询。
        catch = files.get("catch") or files.get("csv")
        index = files.get("index")
        # 「有数据」不能只认渔获主表：体长表、年龄组成表也是数据，只是它们
        # 走的不是渔获体检那条路。以前这里写 bool(catch)，用户单给一张体长表
        # 会被判成「没给数据」，然后倒回去问他「渔获 CSV 在哪」。
        attach = list(files.get("attach") or [])
        # 内部约定（`_last_files` 与 _attribution_turn/_hypothesis_turn 都用它存
        # 年龄组成）与「按角色直接给」是同一条路的两头。以前这里只认 attach，
        # 于是按角色传的组成表在选型阶段看不见——报告会说「没有提供年龄组成，
        # 选择性只能固定」，而那张表明明就在手上。两条路必须都能走通。
        for _k in ("comp", "length"):
            _v = files.get(_k)
            if _v and _v not in attach:
                attach.append(_v)
        has_data = bool(catch or index or attach)
        # 除主表与指数之外的表。多表模型（xsa/sam 要年龄组成，rceattle 要年龄
        # 矩阵）只能靠它才选得到：只看主表的话，带了三张表的用户和只带一张的
        # 在系统眼里一模一样，选型永远落到「只要渔获」的那个模型上。
        extra = [p for p in attach if p not in (catch, index)]

        # 例外：明确说「整理/清洗/标准化」时，用户要的不是评估，是把数据弄干净。
        # 这条必须先于 has_data 判断——否则「帮我整理一下这份表」会直接跑起模型来。
        if has_data and re.search(r"整理|清洗|标准化|规整|预处理|转成\s*csv|格式", t):
            return Ask(kind="clean", catch_path=catch, index_path=index, params=p,
                       rationale="用户要求整理数据格式，不做评估", confidence=0.85)

        # 指定的模型名。判之前先把路径从这句话里抠掉：目录名里出现模型 id 是
        # 常事（D:\work\r4ss\out、D:\data\sam），那不是「点名要用它」。
        # 实测踩过：用户说「数据在 …\.rlib\r4ss\extdata\simple_small」，
        # 系统把 r4ss 当成点名结果，跳过了本该问的那句「读状态量还是做诊断」。
        mentioned = self._match_model(_DIR_PAT.sub(" ", t))
        # 点名了模型，就先看「那个模型吃的是什么形态」再决定走哪条路。
        # 以前这里只有一句 has_data → assess，于是体长表也被送进渔获体检，
        # 报「找不到 catch 列」——而那个模型根本不认 catch 列。更糟的是预处理：
        # 它会把 year,length_mm,count 改写成 year,catch，模型照常收敛，
        # 数是假的还看不出来（实测见 tools.catch_series_capable 的注释）。
        ex_named = tools.load_exec().get(mentioned or "") or {}
        form_named = tools.input_form(ex_named) if mentioned else None
        named_catch = bool(mentioned) and mentioned in tools.catch_series_capable()

        if has_data:
            q = self._question(t)
            if mentioned and not named_catch:
                # 点名的模型吃体长/原生格式：文件原样交给它，不做渔获体检。
                # 体检口径由模型自己定（驱动脚本里有各自的列名与单位校验）。
                needs_zh = (ex_named.get("data_entry") or {}).get("data_zh") or "模型原生格式"
                return Ask(
                    kind="run_one", question=q, catch_path=catch, index_path=index,
                    model_id=mentioned, params=p, extra_files=extra,
                    comp_path=_comp_from_extra(extra),
                    rationale=(f"你点名了 {mentioned}，它吃的是「{needs_zh}」，"
                               "不是渔获序列，所以不走渔获体检那条路"),
                    confidence=0.9,
                )
            return Ask(
                kind="assess", question=q, catch_path=catch, index_path=index,
                model_id=mentioned, params=p, extra_files=extra,
                comp_path=_comp_from_extra(extra),
                rationale="用户提供了数据文件，按评估处理"
                          + (f"；提到模型 {mentioned}，只在该模型可用时才采用" if mentioned else ""),
                confidence=0.85 if mentioned else 0.9,
            )

        # 只说了一个目录（没说哪个文件）：这就是「你自己进去看」——
        # 交给数据侦察角色，而不是追问他「渔获 CSV 在哪」。
        folder = self._find_dir(t, p.get("data_dir"))
        if folder:
            if mentioned and form_named == "directory":
                # 这类模型的输入本来就是「一整个目录」（SS3 输出、ICES .dat 集）。
                # 让侦察角色进去找渔获文件是错的方向：它在找一个不存在的 catch.csv，
                # 然后把「没找到渔获」报给用户，而用户给的就是模型要的东西。
                return Ask(
                    kind="run_one", question=self._question(t), data_dir=folder,
                    model_id=mentioned, params=p,
                    rationale=f"{mentioned} 的输入就是一整个目录，直接交给它，不先侦察渔获文件",
                    confidence=0.9,
                )
            return Ask(
                kind="scan", question=self._question(t), data_dir=folder,
                model_id=mentioned, params=p,
                rationale=f"用户给的是目录 {folder}，先侦察里面有哪些可用数据",
                confidence=0.8,
            )

        if mentioned and re.search(r"跑|运行|执行|试一下|run", low):
            return Ask(kind="run_one", model_id=mentioned, params=p,
                       rationale=f"用户点名要求运行 {mentioned}，且没有提供数据", confidence=0.8)

        if mentioned:
            return Ask(kind="explain", model_id=mentioned,
                       rationale=f"用户问的是 {mentioned} 本身", confidence=0.75)

        # 只口述了参数、没有数据也没点名模型：「用 M 为 0.5」「M=0.5」「把 M 设成 0.5」。
        # 判据是**这句话里真抽到了参数**，不是有没有「设成」这个动词——用户说
        # 「用 M 为 0.5」「M 0.5」时一样是在设参数。以前只认动词，这两句落到
        # unclear，答复是「没太听明白」，还硬拼一句「已按你说的 m=0.5 跑」，
        # 而实际上根本没跑——既不像人话，也是假话。
        if spoken:
            return Ask(kind="param_set", params=p,
                       rationale="用户口述了参数，先记住，等数据或上一轮的结果",
                       confidence=0.8)

        if re.search(r"支持|有哪些|多少个|能做什么|能做|目录|清单|list", t):
            return Ask(kind="catalog", rationale="用户在问能力范围", confidence=0.8)

        if re.search(r"评估|分析|估一下|跑一下|看看", t):
            return Ask(kind="assess", question=self._question(t),
                       rationale="用户想做评估，但没给数据文件", confidence=0.4,
                       missing=["渔获数据 CSV"])

        # 交给 LLM 再试一次（有就用，没有就算了）
        if llm.available():
            got = llm.json_chat([
                {"role": "system", "content":
                 "把用户这句话解析成 JSON：{kind, model_id, question}。"
                 "kind 取值 catalog/explain/assess/run_one/unclear。"
                 "只输出 JSON，不要解释。"},
                {"role": "user", "content": t},
            ])
            if got and got.get("kind") in {"catalog", "explain", "assess", "run_one"}:
                return Ask(kind=got["kind"], model_id=got.get("model_id"),
                           question=got.get("question") or "status_vs_reference",
                           rationale="规则未命中，由模型解析", confidence=0.5)

        # 参数要带上：用户单独说「把 M 设成 0.5」时这句话本身不构成任务，
        # 但他确实给了数。以前这里 new 一个空 Ask，参数当场蒸发——下一轮
        # 他给了数据，系统又问一遍 M，而用户明明说过。
        return Ask(kind="unclear", params=p, rationale="没听出要做什么", confidence=0.0,
                   missing=["一句话说明想做什么（评估 / 查支持范围 / 了解某个模型）"])

    def _extract_params(self, text: str) -> dict[str, Any]:
        """从口语里抽专业参数。抽不到就不填，绝不猜默认值。

        为什么不给默认值：给一个「默认恢复力=中等」，用户永远不会知道自己
        其实没提供这项信息，但结果会带上它——这是最隐蔽的一类编造。
        """
        out: dict[str, Any] = {}
        for pat, level in self.RESILIENCE_PAT:
            if pat.search(text):
                out["resilience"] = level
                break

        # 直接说档位名：「恢复力设成 Low」。上面的程度词规则只处理
        # 「恢复力很低」这类自然语言，挡不住用户照着界面上的档位念。
        m = re.search(r"恢复力\s*(?:设成|设置为|设为|是|为|=|＝)\s*(very\s*low|low|medium|high)\b",
                      text, re.I)
        if m:
            out["resilience"] = {
                "very low": "Very low", "low": "Low",
                "medium": "Medium", "high": "High",
            }[m.group(1).strip().lower()]

        m = re.search(r"成熟(?:年龄|年)[^0-9]{0,6}(\d{1,2})", text)
        if m:
            out["agemat"] = int(m.group(1))

        m = re.search(r"(?:耗竭|枯竭|B/?B0)[^0-9]{0,8}(0?\.\d+)\s*[~\-到至]\s*(0?\.\d+)", text)
        if m:
            out["depletion"] = f"{m.group(1)},{m.group(2)}"

        m = re.search(r"r\s*(?:区间|范围)?[^0-9]{0,6}(\d?\.\d+)\s*[~\-到至]\s*(\d?\.\d+)", text)
        if m:
            out["r_range"] = f"{m.group(1)},{m.group(2)}"

        # 生长/死亡这类「模型的输入数」。只在**名字贴着数字**时才取：
        # 「Linf 86.9」「生长系数 K 是 0.16」「t0=0」都认；「我有 30 年的数据」
        # 里那个 30 不算 —— 不贴着参数名的数字一律不碰。
        #
        # 为什么值得做：岔路口已经告诉用户「还差 Linf、K、t0」，用户的下一条
        # 消息往往就是这三个数。要求他再说一遍「跑一下 mlz」，等于为了迁就
        # 解析器而让多打半句话。
        for key, pat in PARAM_PATTERNS:
            if key in out:
                continue
            mm = pat.search(text)
            if not mm:
                continue
            raw = mm.group(1)
            try:
                out[key] = float(raw)
            except (TypeError, ValueError):
                continue
        mu = re.search(r"单位\s*(?:是|为|=|＝|:|：)?\s*(mm|cm|毫米|厘米)", text or "", re.I)
        if mu:
            out["unit"] = {"毫米": "mm", "厘米": "cm"}.get(mu.group(1), mu.group(1).lower())
        return out

    @staticmethod
    def _question(text: str) -> str:
        for pat, qid in QUESTION_ALIASES:
            if pat.search(text or ""):
                return qid
        return "status_vs_reference"

    @staticmethod
    def _match_model(text: str) -> str | None:
        low = (text or "").lower()
        reg = tools.load_registry()
        # 长名优先：避免 "sam" 命中 "samantha" 这类误判
        for mid in sorted(reg, key=len, reverse=True):
            if re.search(rf"(?<![a-z0-9_]){re.escape(mid)}(?![a-z0-9_])", low):
                return mid
        for mid, m in reg.items():
            for label in (m.get("name"), m.get("name_zh")):
                if label and str(label).lower() in low and len(str(label)) >= 3:
                    return mid
        return None

    @staticmethod
    def _find_dir(text: str, explicit: Any = None) -> str | None:
        """找出用户提到、且**真实存在**的目录。

        为什么要求存在：句子里出现一个像路径的串多半是举例（「比如 D:\\data 那种」）。
        如果看到就侦察，等于每次闲聊都去扫一遍盘。只认存在的路径，宁可漏也不要误扫。
        """
        if explicit:
            try:
                p = Path(str(explicit)).expanduser()
                if p.exists():
                    return str(p)
            except (ValueError, OSError):
                pass
        for m in _DIR_PAT.finditer(text or ""):
            raw = m.group(1).strip().rstrip(".,;:：")
            if not raw:
                continue
            try:
                p = Path(raw).expanduser()
            except (ValueError, OSError):
                continue
            if p.exists():
                return str(p)
        return None


class DataScout:
    """数据侦察：给一个目录，找出里面能用的数据。

    只读。不改名、不移动、不删除——用户把文件夹交出来，不是交出修改权。
    """

    name = "数据侦察"

    def explore(self, ask: Ask) -> Any:
        res = scout.scan(ask.data_dir or "")
        # 规则能确定的就不打扰模型（省一次往返）；拿不准的才复核，
        # 且模型只能在已扫出的文件名里选，不许新增。
        if res.candidates and llm.available():
            unsure = any(c.role in ("timeseries", "unknown") for c in res.candidates)
            if unsure:
                mapping = scout.llm_rank(res, ask.question)
                if mapping:
                    scout.apply_llm_rank(res, mapping)
        return res


class DataSteward:
    """数据管家：只报告看到了什么、缺什么。不替用户补任何值。"""

    name = "数据管家"

    def inspect(self, ask: Ask) -> DataReport:
        if ask.kind != "assess":
            return DataReport(summary="本轮不需要数据")
        if not ask.catch_path:
            return DataReport(ok=False, blocking=["没有渔获数据文件"],
                              summary="没有数据可查")
        return tools.probe(ask.catch_path, ask.index_path)


class Selector:
    """选型：按数据挑，说清为什么，也说清排除了谁。"""

    name = "选型"

    def choose(self, data: DataReport, ask: Ask) -> Choice:
        if not data.ok:
            return Choice(ok=False, why="数据不合格，不做选型")
        if ask.model_id:
            # 用户点名了就用它，但必须仍是「能吃这份数据」的模型
            if ask.model_id in tools.csv_capable():
                return Choice(ok=True, model_id=ask.model_id,
                              name=(tools.load_registry().get(ask.model_id) or {}).get("name"),
                              why=f"按用户指定使用 {ask.model_id}")
            return Choice(ok=False, model_id=ask.model_id,
                          why=(f"{ask.model_id} 不在能吃「渔获 CSV」的模型里。"
                               "它跑的是自带示例，用你的数据只能得到一份无关的报告。"))
        # 用户口头给的先验也算「手里有」。不做这个映射，会出现
        # 「用户刚说完恢复力中等，选型器仍说缺先验」——两边打架。
        have: dict[str, Any] = dict(data.items)
        try:
            p2i = tools._assess_module().PARAM_TO_ITEM
        except Exception:
            p2i = {}
        for arg, item in p2i.items():
            if ask.params.get(arg) not in (None, ""):
                have[item] = None
        choice = tools.select(have, [ask.question])

        # 回退：很多问题（「是否过度捕捞」「趋势如何」）在选型档案里被记为
        # 「模型不直接回答」，但资源状态（B/Bmsy、F/Fmsy）本来就是判这两件事的
        # 依据。直接判死等于告诉用户「没有模型能看过度捕捞」——那是错的。
        # 回退必须说清楚：换的是问题，不是换答案。
        if not choice.ok and not choice.fillable and ask.question != "status_vs_reference":
            alt = tools.select(have, ["status_vs_reference"])
            if alt.ok or alt.fillable:
                alt.why = (f"没有模型直接回答「{ask.question}」，改用它们能回答的"
                           f"「资源状态相对参考点」（B/Bmsy、F/Fmsy）——过度捕捞与否"
                           f"本来就是看这两个量的位置。{alt.why}")
                return alt
        return choice


class Runner:
    """执行：调模型，取报告。不解释、不修饰。"""

    name = "执行"

    def execute(self, choice: Choice, ask: Ask, data: DataReport,
                turn: Turn | None = None) -> Outcome:
        if not choice.ok or not choice.model_id:
            return Outcome(ok=False, error="没有可执行的模型")
        ex = tools.load_exec().get(choice.model_id) or {}
        # 目录只交给「输入就是目录」的模型。对渔获 CSV 模型传 data_dir，驱动脚本
        # 会改用目录里的文件、把用户给的那份 CSV 丢在一边——一份无关的评估，
        # 而报告上写的是用户的资源名。
        data_dir = ask.data_dir if tools.input_form(ex) == "directory" else None
        # 执行前最后一道「把对的表递给它」。自动选型那条路已经分配过一次，
        # 点名跑没有——用户说「跑一下 xsa」并把年龄矩阵放在附件里，主表位置
        # 还是那份总渔获，脚本就去总渔获里找 age 列，报「表里找不到年龄列」，
        # 而表就在他手上。分配是幂等的，两条路都做一遍最省事。
        self._align_tables(ask, choice.model_id)

        def _note_fix(kind: str, why: str, action: str, done: bool, note: str) -> None:
            """修复动作逐条入账。不写进 trace 的修复等于没发生过——
            用户看到的只是一个比预期慢了几分钟的结果。"""
            if turn is None:
                return
            turn.log("修复", kind, {"why": why, "action": action,
                                    "done": done, "note": note})

        from agent import repair as _repair
        # 参数名先纠一遍写法：`l_inf` / `L-inf` 这类拼法用户会写，入口只认 `linf`。
        # 只纠「拼写不同、指向同一个参数」，语义相近但不同的（m 与 m_prior）
        # 不在这里换——那是替用户改口径。
        params, spelling = _repair.normalize_params(choice.model_id, ask.params)
        if spelling and turn is not None:
            turn.log("修复", "param_spelling", spelling)
        # 缺的必填参数：先看能不能从用户自己的数据里推出来。推得出来就跑，
        # 推不出来才问——「能判断该用哪个模型，却卡在最后一步要用户填一个
        # 他手上没有的数」是自动选型最没意义的一种失败。
        from agent import defaults as _defaults
        # 物种学名不是模型参数：它只用来从 FishBase 取生物学参数（Linf/K/M），
        # 适配器的签名里没有这个名字，传进去会被当成非法参数。所以在补齐前
        # 摘出来，跑模型时不带它。
        species = str((params or {}).pop("species", "") or "").strip() or None
        filled = _defaults.fill(
            choice.model_id, ex, params,
            [ask.catch_path, ask.index_path, getattr(ask, "comp_path", None),
             *(ask.extra_files or []), ask.data_dir],
            species=species,
        )
        if filled.any:
            params = filled.params
            if turn is not None:
                turn.assumed = filled.to_dict()
                turn.log("推断", "param_defaults", filled.to_dict())
        # 体长单位可能已经被接待角色从列名里认出来了（_infer_units），那条不在
        # defaults 的推断清单里——但它恰恰是「错了就全错」的那一个参数，
        # 答复里不写，用户就以为模型用的是脚本默认的 cm。
        unit_note = (ask.shape or {}).get("unit") or {}
        if (turn is not None and unit_note.get("value")
                and not any(g.get("key") == "unit"
                            for g in (turn.assumed or {}).get("guessed") or [])):
            turn.assumed = turn.assumed or {"guessed": [], "unfilled": [], "notes": []}
            turn.assumed.setdefault("guessed", []).insert(0, {
                "key": "unit", "value": unit_note["value"], "low": None, "high": None,
                "basis": f"你的表头写了单位（{unit_note.get('why') or '列名'}）",
                "source": "列名/表头（你自己标注）", "confidence": "high",
                "unit": "", "matters": "单位错 10 倍，Linf、L50、Lc 全跟着错，而模型不会报错",
            })
            turn.log("推断", "unit_from_columns", unit_note)
        out = _repair.run(
            choice.model_id,
            catch=ask.catch_path, index=ask.index_path,
            comp=getattr(ask, "comp_path", None),
            data_dir=data_dir,
            params=params,
            outdir=ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S"),
            log=_note_fix,
        )
        if turn is not None and out.repairs:
            turn.log(self.name, "repaired", out.repairs)
        return out

    @staticmethod
    def _align_tables(ask: Ask, model_id: str) -> None:
        """按模型要的数据项，把手里几张表重新认一遍位置。"""
        from agent import needs as _needs

        paths = [p for p in ([ask.catch_path, ask.index_path] + list(ask.extra_files or [])) if p]
        if len(paths) < 2:
            return          # 只有一张表时没有「递错哪张」的余地，也省一次磁盘读
        try:
            sv = _needs.survey(paths)
        except Exception:
            return          # 认不出来就保持原样，别在这里把整轮弄挂
        _assign_tables(ask, model_id, sv)


class Reporter:
    """汇报：把结构化结果讲成人话，并生成可存档的 HTML。

    这里的每个数字都从 turn.outcome 取，没有一处是自己算的。
    该说「不能说」的时候必须说——比多说一句更重要的，是不说错一句。
    """

    name = "汇报"

    def compose(self, turn: Turn) -> str:
        ask, data, choice, out = turn.ask, turn.data, turn.choice, turn.outcome
        assert ask is not None

        if ask.kind == "unclear":
            # 有参数就没必要说「没太听明白」——用户明明给了一条有效信息。
            # 先收下，再顺手告诉他下一步能干嘛，一句话说完。
            if ask.params:
                return ("记下了：" + self._param_remembered(ask.params, prefix=False)
                        + "。把数据发我，或者说要跑哪个模型，我就按这个跑。")
            return ("没太听明白。你可以这样说：\n"
                    "  · 「支持哪些模型」——看能力范围\n"
                    "  · 「这是我的渔获数据，看看资源状态」+ 附 CSV——做评估\n"
                    "  · 「vast 是干什么的」——了解某个模型")

        if ask.kind == "param_set":
            return ("好，记下了：" + self._param_remembered(ask.params, prefix=False)
                    + "。把数据发我，我就按这个跑。")

        if ask.kind == "detail":
            d = turn.detail or {}
            return str(d.get("text") or "这一轮没有可回答的细节。")

        if ask.kind == "clean":
            return self._clean_reply(turn)

        # 岔路口：数据认出来了，能吃它的模型也在库里，但都差几个只有用户能给的数。
        # 这条路以前不存在——那样的情况会掉进「数据没过体检：找不到 catch 列」，
        # 把「我拿错了尺子」说成「你的数据不合格」。
        if ask.kind == "fork" or turn.fork:
            return self._fork_reply(turn)

        if ask.kind == "scan":
            return self._scan_reply(turn)

        if ask.kind == "catalog":
            d = tools.catalog_digest()
            # 只有「会产出资源结论」的角色进模型清单。框架、MSE 工具箱、数据源
            # 不是拿来跑你的渔获的：它们的产物是容器、模拟样本、或别人算好的数。
            # 混进清单的后果是「N 个模型」被读成「N 个都能吃我的数据」。
            rows = [r for r in tools.catalog() if r["conclusion"]]
            csv_set = tools.csv_capable()
            # ss3 走同一条 CSV 通道，但必须再给一份年龄组成；把它和在「两条 CSV
            # 就能跑」的模型并列，会让人拿着两个文件去跑 SS3 然后卡在缺 age-csv。
            # 与 rows 取交集：fishbase_fishlife 也有 data_input，但它不是模型
            # （是查先验的数据源），出现在「吃其他形态数据」里会和「已从清单移出」
            # 自相矛盾——同一句话里说它在、又说它不在。
            keep = {r["model_id"] for r in rows}
            plain = sorted(m for m in csv_set if m != "ss3" and m in keep)
            other = sorted(m for m in tools.other_data_capable() if m in keep)
            takes = [r for r in rows if r.get("takes_user_data")]
            notyet = [r for r in rows if not r.get("takes_user_data")]
            # 工具类不逐条解释「卡在哪」，因为它们不是「还没接」——是本来就不接。
            # 名单只有一份（tools.TOOLBOX_ZH）：这里再抄一遍，改一处漏一处之后
            # 前端悬停说的是「群落模型」、这儿说的是旧文案，两边就开始互相矛盾。
            TOOLBOX_ZH = tools.TOOLBOX_ZH
            lines = [
                f"本库登记 {d['total']} 件东西：{d['conclusion']} 个是模型，"
                f"其中 {len(takes)} 个现在能吃你的数据。",
                "",
                f"· 只要「渔获 CSV（+可选指数 CSV）」就能跑：{'、'.join(plain)} —— {len(plain)} 个",
                f"· 同通道但要额外一份年龄组成：ss3（--age-csv）" if "ss3" in csv_set else "",
                f"· 吃其他形态数据：{'、'.join(other)} —— {len(other)} 个",
                # 用户问「支持哪些模型」时，真正想知道的是「我手里这份东西能不能喂进去」。
                # 所以按**数据形态**再列一遍：同一份体长表能同时喂给 lbb 和 lbspr，
                # 但它们回答的问题不同（状态量 vs 捕捞压力），这层关系比模型清单有用。
                "    按你的数据长什么样分：",
                *[f"      · {shaper.SHAPE_ZH.get(k, k)} → "
                  + "、".join(r["model_id"] for r in rows_)
                  for k, rows_ in shaper.FIT_TABLE.items()],
                "    拿不准自己那份是哪种：直接把它发过来，我会先认形态再告诉你谁能吃。",
                # 剩下这几个是模型，只是缺「把你的文件装配成它需要的输入」那一层。
                # 必须与工具类分开说：混在一起，用户会以为再等等它们也能用；
                # 而工具类是永远不会吃渔获的。
                (f"· 另外 {len(notyet)} 个是模型、但还没接你的数据："
                 + "；".join(f"{r['model_id']}（{Reporter._clip(r.get('blocked') or '入口还没接', 40)}）"
                            for r in notyet)
                 if notyet else ""),
                f"· 以及 {len(d['toolbox'])} 件不属于「跑你的数据」的工具，已从模型清单移出："
                + "；".join(f"{m}（{TOOLBOX_ZH.get(m, '不产结论')}）" for m in d["toolbox"]),
                "  —— 想确认某个能不能跑，直接说「跑一下 <模型 id>」："
                "它会用包内示例真跑一遍，并标明「这不是你的数据」。",
                # 登记了但没跑过的条目必须单独说。混进上面任何一档都是承诺
                # 本库没有的能力——而用户要的恰恰是「你说能跑，就真能跑」。
                (f"· 另有 {len(d['pending'])} 个已登记但还没跑过："
                 f"{'、'.join(d['pending'])} —— 不进任何推荐，等实测证据" 
                 if d.get("pending") else ""),
            ]
            return "\n".join(x for x in lines if x)

        if ask.kind == "explain":
            return self._explain(ask.model_id)

        if ask.kind == "run_one":
            ex = tools.load_exec().get(ask.model_id or "")
            if not ex:
                return f"{ask.model_id} 没有可执行入口。"
            if out and out.ok:
                # 同一个 Outcome 不该因为从哪条分支进来就换一种展示。点名跑这条
                # 路上原先直接报「跑通了」+ 数字，哪怕诊断没通过——assess 分支
                # 守着的那道门，这里也得守。
                if not out.usable:
                    return self._unusable_reply(turn, out, ask.model_id)
                # 真跑过就报实况。只有「只跑示例」的结果才需要那句免责——
                # 对吃用户数据的入口说「这是包内示例」，等于把真结论也打了折。
                # 用户刚改过参数就重跑：第一句先确认他说的那件事办了，
                # 再摆结果。以前第一句是「spict 跑通了」，后面还跟一张
                # 「参数判定：已按你说的 m=0.5 跑」——说了两遍，像机器报表。
                spoken_zh = self._param_remembered(getattr(turn, "spoken_params", None),
                                                   prefix=False)
                lines = [(f"已经按你说的 {spoken_zh} 重跑了（{out.seconds:.1f} 秒）。"
                          if spoken_zh else
                          f"{ask.model_id} 跑通了（{out.seconds:.1f} 秒）。")]
                resumed = next((s.get("detail") for s in turn.steps
                                if s.get("act") == "resume_fork"), None)
                if resumed:
                    # 把「我读成了什么」原样摆出来：参数是从口语里抽的，
                    # 抽错一个数不会报错，只会让结论偏——必须让用户当场能看出。
                    lines.insert(0, f"接着上一轮的 {resumed.get('model_id')}，"
                                    f"用你刚给的 {resumed.get('given')}。")
                sh = ask.shape or {}
                if sh.get("kind") not in (None, "", "catch_series", "unknown"):
                    # 自动路由来的，必须自报家门：用户没点名模型，就得知道为什么是它。
                    lines.insert(0, f"这份数据我认成了「{sh.get('label_zh')}」"
                                    f"（{sh.get('evidence')}），所以按形态交给 {ask.model_id}。")
                    u = sh.get("unit") or {}
                    if u.get("value"):
                        lines.insert(1, f"体长单位按列名取 {u['value']}"
                                        f"（--unit={u['value']}），没有用模型默认值。")
                    elif u:
                        lines.insert(1, "列名没写体长单位，用的是模型自己的默认单位——"
                                        "两者差 10 倍，值得核一眼。")
                if out.result_kind == "software_repro":
                    lines.append("注意：这是**包内示例数据**上的结果，不是你数据的评估。"
                                 "它证明的是工程链路通，不是任何真实资源的状况。")
                if out.headline:
                    from agent.report_writer import fmt as fmt_num
                    # 只摆数字。示例报告里混着 model/script_md5 这类元信息，
                    # 当「产出的量」列出来会让人误以为它们是结果。
                    nums = [h for h in out.headline
                            if isinstance(h.get("value"), (int, float))
                            and not isinstance(h.get("value"), bool)]
                    if nums:
                        head = ("它产出的量：" if out.result_kind != "software_repro"
                                else "它产出的量（示例数据）：")
                        lines.append("\n" + head)

                        def _line(h: dict[str, Any]) -> str:
                            # 键名是 name / name_zh（不是 label）——写错时这里会
                            # 静默打印 "None: 0.437"，报表却正常，最难查。
                            label = h.get("name_zh") or h.get("name") or h.get("label") or "—"
                            val = fmt_num(h["value"])
                            unit = f" {h['unit']}" if h.get("unit") else ""
                            ci = ""
                            if isinstance(h.get("lo"), (int, float)) and isinstance(h.get("hi"), (int, float)):
                                ci = f"（{fmt_num(h['lo'])}–{fmt_num(h['hi'])}）"
                            return f"  · {label}: {val}{unit}{ci}"
                        lines += [_line(h) for h in nums[:6]]
                if turn.next_actions:
                    # 自动路由时用户没点名，得知道他还能换谁——否则「为什么是 lbb」
                    # 这个问题只能靠猜。
                    # 但只把**没有保留意见**的写进这句：并列摆出来等于说它们等价。
                    # 「同一份数据也能交给 rceattle」读起来是推荐，实际换过去还是
                    # 不可引用的结论——那不是选项，是同一个坑的另一个入口。
                    clean_alts = [a for a in turn.next_actions if not a.get("caveat")]
                    alts = "、".join(str(a.get("model") or "") for a in clean_alts[:2])
                    # 不写「要先补几个数」：有的入口零必填（vast 的 n_x 有默认），
                    # 有的要补，一刀切会让用户以为换过去一定要填东西。缺什么
                    # 在真正跑之前会逐项列出来。
                    if alts:
                        lines += ["", f"同一份数据也能交给 {alts}。想换直接说「跑一下 <模型>」，"
                                      "真缺输入会在开跑前列出来。"]
                    elif turn.next_actions:
                        lines += ["", "这几张表还能选的入口，实测里都过不了诊断"
                                      "（见下方按钮）：换过去拿到的仍然是不可引用的结论。"]
                return "\n".join(lines)
            if out and not out.ok and out.need:
                # 缺参数不是「模型跑挂了」：它一次都没启动。分开说，否则用户会去
                # 查环境、查数据，而真实原因只是参数栏没填。
                lines = [f"{ask.model_id} 还缺 {len(out.need)} 项输入，先补齐再跑（这次没有启动模型）：", ""]
                resumed = next((s.get("detail") for s in turn.steps
                                if s.get("act") == "resume_fork"), None)
                if resumed:
                    lines.insert(0, f"接着上一轮：我从这句话里取到 {resumed.get('given')}。")
                for it in out.need:
                    unit = f"，单位 {it['unit']}" if it.get("unit") else ""
                    eg = f"，例如 {it['example']}" if it.get("example") is not None else ""
                    lines.append(f"  · {it.get('zh') or it['arg']}（{it['arg']}{unit}{eg}）")
                de = (tools.load_exec().get(ask.model_id) or {}).get("data_entry") or {}
                if de.get("data_zh"):
                    lines += ["", f"数据它要的是：{de['data_zh']}。"]
                lines += ["", "这些是模型的**输入**而不是输出。能从你数据里推的我会推，"
                              "并且把依据和区间写在答复里；推不出来的才来问你——"
                              "因为拿一个「常见值」顶上，报告上的数就成了「用假设值堆出来的」，"
                              "而报告上看不出区别。"]
                return "\n".join(lines)
            if out and not out.ok:
                resumed = next((s.get("detail") for s in turn.steps
                                if s.get("act") == "resume_fork"), None)
                head = (f"接着上一轮的 {resumed.get('model_id')}，用你刚给的 "
                        f"{resumed.get('given')}。\n" if resumed else "")
                gloss = self._error_gloss(str(out.error or ""))
                msg = f"{head}{ask.model_id} 没跑起来：\n  {out.error}\n"
                if gloss:
                    msg += f"\n这句话的意思是：{gloss}\n"
                return msg + "\n失败原样返回，不包装成「环境问题」。"
            if out is None and self._is_dry_run(turn):
                return (f"只出计划：{ask.model_id} 的入口已确认（{ex.get('kind')}），"
                        "但按你的选择没有执行。去掉「只出计划」就会真跑。"
                        + self._advisory_caveat(ask.model_id, turn))
            if ex.get("repro_only") and not (ex.get("data_entry") or {}).get("script"):
                return (f"{ask.model_id} 只跑包内自带的示例数据（不是你的数据）。"
                        f"{ex.get('note') or ''}\n"
                        "要分析你自己的数据，请把渔获 CSV 一起给我。")
            de = ex.get("data_entry") or {}
            form = tools.input_form(ex)
            what = de.get("data_zh") or "渔获 CSV"
            if form == "directory":
                return (f"{ask.model_id} 要的是「{what}」。\n"
                        "在输入框下方的「数据目录」里填这个目录，再发一次"
                        f"（或在句子里直接给出路径，例如：跑一下 {ask.model_id} D:\\你的目录）。")
            if form == "query":
                return (f"{ask.model_id} 的输入不是一个文件，而是「{what}」。\n"
                        "在参数区的对应输入框里填上再发一次。")
            return (f"{ask.model_id} 要的是「{what}」。\n"
                    "把这份文件附上（或写上路径）再发一次。")

        # ---- assess 分支 ----
        # 「没给数据」不是「数据不合格」。这两件事混成一句，用户会去查自己的表，
        # 而问题只是他还没把文件给过来。
        if not ask.catch_path and not ask.data_dir and (data is None or not data.ok):
            turn.next_actions = turn.next_actions or [
                {"label": "看支持哪些模型", "text": "支持哪些模型"}]
            return ("还没拿到数据。三种给法，任选一种：\n"
                    "  · 把 CSV / Excel 直接拖进对话框（拖进来就发，不用另说一句）\n"
                    "  · 说一句「数据在 D:\\你的文件夹」，我自己进去看有哪些表能用\n"
                    "  · 命令行：python assess.py --catch 你的.csv\n"
                    "\n不确定该给什么，就先问「支持哪些模型」——渔获、体长频率、"
                    "逐年平均体长、SS3 输出目录，各有各的入口。")

        if data and not data.ok:
            return ("数据没过体检，先停在这里：\n"
                    + "\n".join(f"  · {b}" for b in data.blocking[:6])
                    + "\n\n体检不过不往下跑——补 0 还是跳过这几种选择会让结论差一个量级，"
                      "这个决定得你来做。")

        if not choice or not choice.ok:
            if choice and choice.fillable:
                # 能靠一句话补齐的，就别说成「做不了」。用户缺的往往不是一个数据集，
                # 而是一个只有他能给的专业判断（恢复力档、成熟年龄）。
                best = choice.fillable[0]
                lines = [f"数据本身够用，{best['model_id']} 就能跑，但缺一项只有你能定的输入："]
                lines += [f"  · {n['how']}" for n in best["needs"]]
                if len(choice.fillable) > 1:
                    other = "、".join(str(f["model_id"]) for f in choice.fillable[1:4])
                    lines.append(f"\n同样只差先验的还有：{other}。")
                lines.append("\n把这条信息告诉我（比如「恢复力中等」），我就直接跑；"
                             "我不会替你猜一个档位——猜出来的先验会一路传到结论里。")
                return "\n".join(lines)
            return ("数据够了，但没有模型能给出可靠结论。\n"
                    + (f"原因：{choice.why}" if choice else "")
                    + ("\n\n被排除的：" if choice and choice.rejected else "")
                    + "".join(f"\n  · {r['model_id']}：{tools.humanize(r['reason'])[:90]}"
                              for r in (choice.rejected if choice else [])[:4]))

        if not out or not out.ok:
            if out is None and self._is_dry_run(turn):
                # 「只出计划」不是失败：选型已经做完，只是没执行。
                target = (choice.model_id if choice else "—")
                extra = ""
                if choice is not None and choice.alternatives:
                    alts = [a["model_id"] for a in choice.alternatives if a["model_id"] != target]
                    if alts:
                        extra = f"\n同档位还能用：{'、'.join(alts[:3])}。"
                return (f"只出计划，没有执行。\n选中的是 {target}：{choice.why if choice else ''}"
                        f"{extra}\n去掉「只出计划」就会真跑。"
                        + self._advisory_caveat(target if choice else None, turn))
            return (f"选中的 {choice.model_id} 执行失败：\n  {out.error if out else '未知'}\n\n"
                    "失败就是失败，不会换一个模型糊一个能看的数出来。")

        # 跑通 ≠ 结论可用。诊断不合格时**不摆关键量**——把不可引用的数摆在最前面，
        # 等于暗示它们能用。判定与措辞都收在 _unusable_reply 里：点名跑（run_one）
        # 走的是另一条分支，原先那里没有这道守卫，同一个 Outcome 在两处得到两种
        # 展示——分支不该改变「这个数能不能引用」。
        if not out.usable:
            return self._unusable_reply(turn, out, choice.model_id, choice)

        spoken_zh = self._param_remembered(getattr(turn, "spoken_params", None),
                                           prefix=False)
        body = [(f"已经按你说的 {spoken_zh} 重跑了（{out.seconds:.1f} 秒）。"
                 if spoken_zh else
                 f"用 {choice.model_id} 跑完了（{out.seconds:.1f} 秒）。"), ""]
        if out.headline:
            from agent.report_writer import zh_label
            body.append("关键量：")
            for h in out.headline[:4]:
                from agent.report_writer import _unit, fmt as fmt_num
                # 顺序是 name_zh → name → label。脚本声明的 headline 用的是
                # label_zh，adapter 把它映射成 name_zh、name 留空；这里只读
                # name/label 时就打印成 "· : 0.6636"——数字对、名字没了。
                name = zh_label(h.get("name_zh") or h.get("name") or h.get("label"))
                val = fmt_num(h["value"])
                extra = ""
                if h.get("lo") is not None and h.get("hi") is not None:
                    extra = f"（{h['lo']:.3g}–{h['hi']:.3g}）"
                # extra 必须拼进去。上一个版本算完就扔了，于是屏幕上是
                # 「B/Bmsy: 0.66」而报告里是「0.66（0.36–0.92）」——点估计
                # 和区间被拆开摆，正是 critic 警告的那件事（把点估计当结论引用）。
                line = f"  · {name}: {val}"
                unit_txt = _unit(h.get("unit"))
                if unit_txt:
                    line += f" {unit_txt}"
                body.append((line + extra).rstrip())
            if len(out.headline) > 4:
                body.append(f"  ……另外 {len(out.headline) - 4} 个量在报表里")
        body += ["", self._limit_note(out, choice)]
        # 这次过了诊断，不代表那句保留意见失效：它描述的是入口的固有短板
        # （例如「结论由生物学假设而非渔获决定」），换一份数据照样成立。
        adv = turn.advisory or self._advisory_of(choice.model_id)
        if adv:
            body += ["", f"一句保留意见：{adv}。这次诊断过了，但这句提醒仍然成立。"]

        crit = turn.critique or {}
        if crit.get("findings"):
            body += ["", self._critique_reply(crit)]
        return "\n".join(body)

    @staticmethod
    def _param_remembered(params: dict, prefix: bool = True) -> str:
        """把抽到的参数回显成人话，让用户知道自己说的数被听见了。"""
        zh = dict(PARAM_ZH)
        zh.update({"resilience": "恢复力", "agemat": "成熟年龄", "depletion": "耗竭率",
                   "r_range": "r 区间", "unit": "单位"})
        parts = [f"{zh.get(k, k)}={v}" for k, v in (params or {}).items()
                 if k in zh or k in tools.ASSESS_FLAGS]
        if not parts:
            return ""
        return ("\n\n不过你给的参数我记住了：" if prefix else "") + "、".join(parts)

    @staticmethod
    def _critique_reply(crit: dict) -> str:
        """把核查结果压成几行。不排成表格——终端宽度不够时会折行，
        折完就分不清哪条是阻断项。"""
        icon = {"block": "✕", "warn": "!", "info": "·"}
        lines = [f"自查：{crit.get('summary')}"]
        fs = crit.get("findings") or []
        for f in fs[:5]:
            lines.append(f"  {icon.get(f['severity'], '·')} {f['title']}")
            if f.get("action"):
                lines.append(f"    → {f['action'][:120]}")
        if len(fs) > 5:
            lines.append(f"  …另有 {len(fs) - 5} 条在报表里")
        return "\n".join(lines)

    def _clean_reply(self, turn: Turn) -> str:
        """整理数据的答复：改了什么、产物在哪、原文件没动。

        不写「已优化」这种话——没改动时就说没改动，改动时逐条列出来。
        """
        pre = turn.preprocess or {}
        items = pre.get("items") or []
        if not items:
            return ("没有可整理的数据。把 CSV / xlsx / tsv 一起给我（或填数据文件夹），"
                    "我会先把格式问题处理掉，再做别的。")
        lines: list[str] = []
        for it in items:
            name = Path(str(it.get("source") or "")).name
            if not it.get("ok"):
                lines.append(f"{name}：没能整理 —— " + "；".join(it.get("blocking") or ["原因未知"]))
                continue
            yrs = it.get("years") or []
            span = f"{yrs[0]}–{yrs[1]}" if len(yrs) == 2 else "年份未识别"
            lines.append(f"{name} → {Path(str(it['path'])).name}（{it.get('n_rows')} 行，{span}）")
            changes = it.get("changes") or []
            lines += [f"  · {c}" for c in changes] or ["  · 不用改，本来就是标准格式"]
        lines.append("\n原文件一个字节都没动，产物在 agent/runs/…/normalized/ 下。")
        if any(i.get("ok") for i in items):
            lines.append("要接着评估，直接说「用这份数据看资源状态」。")
        turn.reply_brief = lines[0] if lines else ""
        return "\n".join(lines)

    def _fork_reply(self, turn: Turn) -> str:
        """形态认出来了，但没有一个入口能立刻跑：摆岔路口，而不是报「数据不合格」。

        这里要说清三件事，缺一件用户就得自己猜：
          1. 我把它认成了什么、凭什么（evidence 是列名或目录里的文件）；
          2. 谁能吃它、各自回答什么问题；
          3. 差的具体是哪几个数、单位、大概什么量级。

        最后一句必须是「这些数我不替你填」。这不是免责声明：Linf、K、M 是模型
        的**输入**，估算它们本身就是这些模型要做的事。填个编出来的值，报告上的
        F 仍然长得像个结论，而且看不出来是编的——这是最坏的一种错。
        """
        fork = turn.fork or {}
        sh = fork.get("shape") or {}
        cand = fork.get("fits") or []
        label = sh.get("label_zh") or sh.get("kind") or "这份数据"
        ev = str(sh.get("evidence") or "").strip()

        lines: list[str] = []
        lines.append(f"这份数据我认成了「{label}」" + (f"——{ev}" if ev else "") + "。")
        if sh.get("kind") not in (None, "catch_series"):
            lines.append("它不是渔获序列，硬按渔获口径（year + catch）去读只会得到一份"
                         "与它无关的结论——那是尺子不对，不是你的数据有问题。")

        usable = [f for f in cand if f.get("runnable")]
        hint = shaper.HINTS.get(str(sh.get("kind")))
        if not usable:
            lines.append("")
            if hint:
                lines.append(hint)
                return "\n".join(lines)
            lines.append("库里没有能吃这种形态的入口。这不是「做不了」，是「还没接上」——")
            lines.append("把这份数据的来源和用途说一下，我看看能不能接到已有模型上。")
            for f in cand:
                if f.get("why_not"):
                    lines.append(f"  · {f.get('model_id')}：{f.get('why_not')}")
            return "\n".join(lines)

        multi = len([f for f in usable if not f.get("missing")]) > 1
        lines.append("")
        if multi:
            lines.append("下面这些入口都能直接读它，但它们回答的不是同一个问题：")
        else:
            lines.append(f"能吃它的{'模型' if len(usable) == 1 else '模型'}：{len(usable)} 个")
        for f in usable:
            lines.append("")
            lines.append(f"  · {f.get('model_id')}｜{f.get('gives')}")
            miss = f.get("missing") or []
            if not miss:
                lines.append(f"      零补参数：{f.get('asks')}")
                continue
            also_n = len(f.get("also") or [])
            lines.append(f"      还差 {len(miss)} 项参数"
                         + (f"，另加 {also_n} 份文件" if also_n else "") + "：")
            for m in miss:
                unit = f"，{m['unit']}" if m.get("unit") else ""
                eg = (f"，例如 {m['example']}"
                      if m.get("example") not in (None, "") else "")
                lines.append(f"        · {m.get('zh') or m.get('arg')}"
                             f"（{m.get('arg')}{unit}{eg}）")
            for extra in (f.get("also") or []):
                lines.append(f"        · {extra}")

        if hint:
            lines += ["", hint]

        if multi:
            ids = "、".join(f.get("model_id") for f in usable[:3])
            lines.append("")
            lines.append(f"说一句「跑一下 {ids.split('、')[0]}」就行。替你选等于替你换问题，"
                         "这个我不做。")
        else:
            first = usable[0]
            if first.get("missing"):
                lines.append("")
                lines.append("补齐之后说一句「跑一下 " + str(first.get("model_id")) + "」，"
                             "或者在上方参数区填好再发（右边按钮会直接打开它的参数区）。")
                lines.append("")
                lines.append("这几个数我不会替你填：它们是模型的**输入**，不是它能估的量。"
                             "填了编出来的值，报告上照样会有一个好看的 F，"
                             "而且看不出来是编的。")
        return "\n".join(lines)

    def _scan_reply(self, turn: Turn) -> str:
        """侦察了目录但没能定下用哪个文件时，把看到的实况摆出来。

        这里的原则和别处一致：**没定下来就说没定下来**，不挑一个看起来顺眼的
        顶上去。用户指一个文件名的成本，远低于引用一份用错数据的报告。

        正文带逐条清单是给命令行的；网页用卡片渲染同样的内容，取 reply_brief，
        否则同一份清单会出现两遍。
        """
        ask, res = turn.ask, turn.scan
        root = (ask.data_dir if ask else None) or "(未指定)"
        if res is None:
            turn.reply_brief = f"没能检查 {root}。"
            return turn.reply_brief
        if not getattr(res, "exists", True):
            turn.reply_brief = (f"打不开这个目录：{root}\n"
                                "路径不存在或没有读取权限。检查一下路径，或者直接把 CSV 拖过来。")
            return turn.reply_brief

        cands = list(getattr(res, "candidates", None) or [])
        skipped = list(getattr(res, "skipped", None) or [])
        head = f"看了 {root}：扫了 {getattr(res, 'n_scanned', 0)} 个文件。"

        if not cands:
            need = ("需要一份至少含「年份 + 渔获量」两列的 CSV。"
                    "数据在 Excel 里的话，另存为 CSV 就行。")
            turn.reply_brief = f"{head}没找到能当渔获或指数的表。\n{need}"
            extra = ""
            if skipped:
                extra = "\n\n跳过的：\n" + "\n".join(
                    f"  · {Path(s['path']).name} —— {s['why']}" for s in skipped[:6])
            return turn.reply_brief + extra

        label = {"catch": "像渔获", "index": "像指数",
                 "timeseries": "像时间序列（列名看不出是什么）",
                 "length_comp": "像体长组成", "age_comp": "像年龄组成",
                 "unknown": "不确定"}
        rows: list[str] = []
        for c in cands[:6]:
            yrs = f"{c.year_min}–{c.year_max}" if c.year_min else "年份未识别"
            shown = c.rel or c.filename            # 相对路径才能区分同名文件
            rows.append(f"  · {shown}｜{label.get(c.role, c.role)}｜{yrs}，{c.n_rows} 行")
            rows.append(f"      {c.reason}")
            for issue in c.issues[:2]:
                rows.append(f"      ⚠ {issue}")
            if c.preview:
                rows.append(f"      表头：{', '.join(c.columns[:5])}"
                            f"　首行：{', '.join(str(x) for x in c.preview[0][:5])}")

        catches = [c for c in cands if c.role == "catch"]
        tail: list[str] = []
        if len(catches) > 1:
            names = "、".join((c.rel or c.filename) for c in catches[:4])
            tail.append(f"有 {len(catches)} 个文件都像渔获（{names}）。"
                        "我不替你挑——挑错会得到一份用错数据的报告。"
                        "回一句「用 <上面某个路径>」就行。")
        elif not catches:
            tail.append("没找到明确的渔获表。上面哪个其实是渔获，"
                        "把文件名和「哪一列是渔获量」告诉我，我直接用。")

        notes = [f"注：{n}" for n in (getattr(res, "notes", None) or [])[:3]]
        turn.reply_brief = "\n".join(
            [head + f"找到 {len(cands)} 个像数据的表。", ""] + tail)
        return "\n".join([head + f"找到 {len(cands)} 个像数据的表。", ""]
                         + rows + ([""] + tail if tail else [])
                         + ([""] + notes if notes else []))

    def _explain(self, model_id: str | None) -> str:
        if not model_id:
            return "要问哪个模型？"
        reg = tools.load_registry().get(model_id)
        if not reg:
            return f"registry 里没有 {model_id}。"
        ex = tools.load_exec().get(model_id) or {}
        parts = [f"{model_id}｜{reg.get('name_zh') or reg.get('name')}",
                 f"角色：{reg.get('role')}　引擎：{reg.get('engine')}",
                 f"状态：{reg.get('execution_status')}",
                 f"数据：{'吃用户数据（' + '、'.join(ex.get('data_input') or []) + '）' if ex.get('data_input') else '只跑自带示例，不接受用户数据'}"]
        if reg.get("notes"):
            parts += ["", self._clip(str(reg["notes"]), 360)]
        return "\n".join(parts)

    @staticmethod
    def _clip(text: str, limit: int) -> str:
        """按句号截断，不要切在半句上。

        直接 text[:360] 会切出「…check_fit() 返回「是否发现问题」，F」这种结尾，
        读起来像渲染坏了。宁可少说一句，也不要说半句。
        """
        if len(text) <= limit:
            return text
        cut = text[:limit]
        for sep in ("。", "；", "\n"):
            idx = cut.rfind(sep)
            if idx > limit * 0.5:
                return cut[: idx + 1] + "…"
        return cut + "…"

    @staticmethod
    def _advisory_of(model_id: str | None) -> str:
        """台账里给这个入口登记的保留意见。空串表示没有。"""
        if not model_id:
            return ""
        ex = tools.load_exec().get(model_id) or {}
        return str(((ex.get("data_entry") or {}).get("advisory")) or "").strip()

    def _advisory_caveat(self, model_id: str | None, turn: Turn) -> str:
        """开跑之前就该说的那句提醒。

        只有「还没执行」的回复需要它：已经跑完了的，保留意见由 _unusable_reply
        结合实测诊断一起说，不必先吓一遍。放在这里而不是查询接口里，是因为
        用户看到的最后一句话才是他决定要不要跑的依据。
        """
        adv = turn.advisory or self._advisory_of(model_id)
        if not adv:
            return ""
        return ("\n\n先说清楚：这个入口在实测里就是这样——" + adv
                + "。真跑仍会执行并给出诊断，但报表会照实标成不可引用。")

    def _failure_line(self, f: dict[str, Any]) -> str:
        """一条未通过的检查。

        检查名与判据之间**只在有判据时**才加冒号。自评通道（脚本自写的
        why_not）送来的是一整句中文、没有 criterion，照 `f"{check}：{crit}"`
        拼会在句末多出一个空冒号，恰好在「这个数不能用」这句最要紧的话里。
        """
        check = " ".join(str(f.get("check") or "").split())
        crit = self._clip(str(f.get("criterion") or "").strip(), 90)
        val = f.get("value")
        got = ""
        if isinstance(val, dict):
            got = "，实测 " + "、".join(f"{k}={v}" for k, v in list(val.items())[:3])
        elif val is not None:
            got = f"，实测 {val}"
        if crit:
            return f"  · {check}：{crit}{got}"
        return f"  · {check}{got}"

    def _unusable_reply(self, turn: Turn, out: Outcome, model_id: str,
                        choice: Any = None) -> str:
        """跑完了，但诊断没通过：说清哪一项没过，**不列关键量**。

        为什么不列：一个未通过诊断的点估计一旦摆在最前面，就会被当成结论引用。
        实测踩过——aspic 在示例数据上四项诊断全败（未收敛 code=31、R²=-0.066、
        contrast=0.0004、参数贴边），流程却报了「关键量 B/Bmsy=1.999」。

        这条判定放在独立方法里，是为了让**每一条产出路径都过它**：诊断合不合格
        是 Outcome 的属性，不该因为从哪条分支进来就变。
        """
        spoken_zh = self._param_remembered(getattr(turn, "spoken_params", None),
                                           prefix=False)
        first = (f"已经按你说的 {spoken_zh} 重跑了" if spoken_zh
                 else f"{model_id} 跑完了")
        head = [f"{first}（{out.seconds:.1f} 秒），"
                "但**诊断没通过，这些数不能用**。", ""]
        if out.failed_checks:
            head.append("没通过的检查：")
            head += [self._failure_line(f) for f in out.failed_checks]
            head.append("")
        head.append("所以这里不列关键量——一个未通过诊断的点估计会被当成结论引用，"
                    "比不给结果更糟。")

        # 台账里早就记着这个入口的保留意见。说出来，用户才知道这不是这批数据的
        # 偶然，而是「它在实测里就一直过不了」，也才知道该不该继续在它身上花时间。
        adv = turn.advisory or self._advisory_of(model_id)
        if adv:
            head.append(f"\n台账里这个入口本来就带着保留意见：{adv}。")

        # 光说「不能用」等于把问题原样丢回去。补上这份数据的实况，
        # 用户才知道下一步是加数据、换问题，还是这批数据本来就不适合定量评估。
        data = turn.data
        if data is not None and data.summary:
            items_zh = "、".join(tools.ITEM_ZH.get(k, k) for k in data.items) or "仅渔获"
            comp = getattr(turn.ask, "comp_path", None) if turn.ask else None
            if comp:
                # 体检（tools.probe）只认渔获与指数，组成表是另一条通路送的。
                # 照 data.items 数会说「识别到 2 项」，而用户明明给了三张表——
                # 他会以为自己那张被丢了，实际上模型正是靠它才估的选择性。
                head.append(f"\n这份数据：{data.summary}，另有你附的年龄组成"
                            f"（{Path(comp).name}），一共 {len(data.items) + 1} 项。")
            else:
                head.append(f"\n这份数据：{data.summary}，识别到 {len(data.items)} 项"
                            f"（{items_zh}）。")

        alts = [a["model_id"] for a in ((choice.alternatives if choice else None) or [])
                if a.get("model_id") and a["model_id"] != model_id]
        if not alts:
            alts = sorted(tools.csv_capable() - {model_id})
        # 没有保留意见的排前面：推荐一个「实测也过不了」的模型，等于把同一个坑
        # 再挖一遍。仍然列在后面，但标出来，不假装它是一条好路。
        alts.sort(key=lambda m: bool(self._advisory_of(m)))
        if alts:
            shown = "、".join(m + ("（实测过不了诊断）" if self._advisory_of(m) else "")
                             for m in alts[:3])
            # 用户多给了一张组成表，而这里推荐的通常只吃渔获+指数。不说清楚，
            # 他会以为换过去还能用上那些表——换过去恰恰是把给过的信息丢掉。
            loss = ""
            if getattr(turn.ask, "comp_path", None):
                loss = "（这几种只吃渔获+指数，你给的年龄组成对它们没用）"
            head.append(f"\n同一条通道上还能试：{shown}{loss}。"
                        "换模型不是为了让结果好看，是为了看结论稳不稳——"
                        "如果换了两三个都过不了诊断，问题多半在数据（序列太短、"
                        "捕捞强度几乎没变化、或指数不反映资源量），不在模型。")
            if not turn.next_actions:
                turn.next_actions = [{"label": f"改用 {m}", "text": f"跑一下 {m}", "model": m}
                                     for m in alts[:3]]
        return "\n".join(head)

    # 模型自己说的话常常是英文，而且「Data are unsuitable」这种既不像报错也不像
    # 数据问题。原样返回是对的（不包装），但多给一句人话不违背这条纪律——
    # 用户拿「unsuitable」去搜，搜到的是 LBB 的源码注释，不是下一步该干什么。
    _ERROR_ZH = (
        ("data are unsuitable",
         "这是模型自己的判断：它认为这份数据不适合它，不是程序坏了。"
         "LBB 的口径是体长组太少、或各年分布几乎没变化——那样它分不开生长与死亡。"
         "补更多体长组/年份，或换一个入口。"),
        ("no package called",
         "运行环境缺 R 包，不是数据问题。这句话里就写着缺哪个。"),
        ("expected scalar. got length=0",
         "某个必需输入没送进脚本。检查参数区是不是漏填了必填项。"),
        ("cannot open file",
         "脚本找不到它要的文件。多半是目录给错了，或目录里少了它要的那几个。"),
        ("参数与数据对不上",
         "这一次模型根本没启动——是启动前的核对把它拦下了。"
         "所以没有「跑了一半的结果」，改对参数再跑就行。"),
    )

    @classmethod
    def _error_gloss(cls, error: str) -> str:
        low = (error or "").lower()
        for key, zh in cls._ERROR_ZH:
            if key in low:
                return zh
        return ""

    @staticmethod
    def _limit_note(out: Outcome, choice: Choice) -> str:
        if out.result_kind == "software_repro":
            return ("注意：这是软件复现结果，不是对你数据的评估。"
                    "上面的量来自包内示例数据集，只能说明「本库跑得通这个模型」。")
        return ("这些数与它们的限制要一起看。没有诊断通过不等于结论成立；"
                "换一个模型可能给出方向不同的答案，那本身就是信息。")

    @staticmethod
    def _is_dry_run(turn: Turn) -> bool:
        """这一轮是不是「只出计划」。判据只看计划本身，不看别的状态——
        执行步被跳过且原因是用户选了只出计划，才算。"""
        return any(s.get("id") == "execute" and s.get("status") == planner.SKIPPED
                   and "只出计划" in str(s.get("note") or "")
                   for s in (turn.plan or []))


class Orchestrator:
    """把五个角色串起来。每步都记进 turn.steps，可回放。"""

    def __init__(self) -> None:
        self.intake = Intake()
        self.data_scout = DataScout()
        self.steward = DataSteward()
        self.selector = Selector()
        self.runner = Runner()
        self.reporter = Reporter()
        # 会话记忆只记「上一轮用的数据文件」，用于「换成 spict 再跑」这类追问。
        # 不记结论、不记模型——那些每轮都必须由工具重新算，记忆里的数字会过期。
        self._last_files: dict[str, str] = {}
        self._last_dir: str | None = None
        # 上一轮的侦察结果。用户看到候选清单后回一句「用 xxx」，要能接上，
        # 否则「我不替你挑」就成了一句无法回应的死话。
        self._last_scan: Any | None = None
        # 上一轮「真的跑过」的那一轮。细节追问（诊断/参数/中间结果）对着它回答；
        # 只存整轮，不存单独的数字——数字离开上下文就会过期。
        self._last_turn: Turn | None = None
        self._last_user_text: str = ""
        # 上一轮用过的评估参数（恢复力档、成熟年龄、耗竭先验…）。不记的话，
        # 用户说完「恢复力低」跑完一轮，再问「换成 spict 呢」会被重新问一遍档位——
        # 那不是谨慎，是失忆。
        self._last_params: dict[str, Any] = {}
        # 上一轮**实际传给模型**的参数（不过白名单）。只给「复现上一轮」这一种
        # 用途，比如归因要重跑一次带自洽闭环的同参数版本。
        self._last_run_params: dict[str, Any] = {}

    def _attribution_turn(self, turn: Turn) -> Turn:
        """把「是我们的问题还是模型的问题」跑成一次分层归因。

        为什么不复用假设搜索的答案：搜索回答「换一条假设会不会变」，那是
        **结构不确定性**；这里问的是「这次差距该记在谁账上」。前者全过也
        回答不了后者——每条假设都很稳、同时系统性地估偏，完全可能。
        归因要的是另一类证据：口径对不对、数据进没进去、模型能不能复原自己、
        这份数据的分辨率有多大。四层顺序不能换：前面两层不成立时，
        「模型不准」这句话本身没有意义（见 agent/attribution.py）。
        """
        from agent import attribution as _att

        ask = turn.ask
        assert ask is not None
        prev = getattr(self._last_turn, "outcome", None)
        model_id = ask.model_id or (getattr(prev, "model_id", None) or None)
        if not model_id:
            turn.reply = ("判责得先有一个模型和一次结果。先说「用 rceattle 跑一下这份数据」，"
                          "再说「这是我们的问题还是模型的问题」，我就按四层去查。")
            turn.log("归因", "no_model", "")
            return self._finish(turn, write_report=False)

        files = {
            "catch": ask.catch_path or (self._last_files or {}).get("catch"),
            "index": ask.index_path or (self._last_files or {}).get("index"),
            "comp": (getattr(ask, "comp_path", None)
                     or (self._last_files or {}).get("comp")),
        }
        ## 参数以「产出那份报告的那一轮」为准，不是当前轮。当前轮就算带了参数，
        ## 也是「想先改再判」，那属于重跑，不属于归因——用当前轮去判上一轮的
        ## 结果，等于把两份不同的运行放在一起比。`_last_params` 不能用：它按
        ## 白名单过滤过，实测漏掉 index_scale 后重跑退回 absolute，
        ## 末期耗竭率从 0.232 变成 0.0002，整套归因就此对错了对象。
        base = dict(getattr(self, "_last_run_params", None) or {})
        if not base:
            base = {k: v for k, v in (ask.params or {}).items()
                    if k not in ("data_dir", "question", "model_id", "model", "dry_run")}
        raw = getattr(prev, "raw", None) or {}
        if not isinstance(raw, dict):
            raw = {}
        ## 上一轮的报告若没有自洽闭环，就得重跑一次——这一层的证据只能从
        ## 模型那里拿，读旧报告读不出来。重跑与「再跑一次看结果」不同：
        ## 它跑的是同一个参数、同一份数据，唯一多出来的是 N 次 OM=EM 复原。
        rerun = not raw.get("selftest")
        ex = tools.load_exec().get(model_id) or {}
        supports = "selftest" in tools.allowed_params(ex)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        outdir = ROOT / "agent" / "runs" / stamp / "attribution"
        note = ""
        if rerun and supports and files.get("catch"):
            try:
                out = _att.run_with_selftest(
                    model_id, files=files, params=base, outdir=str(outdir), nsim=8)
            except Exception as exc:          # 归因跑挂不该连累整轮对话
                turn.reply = f"归因要的那次带自洽闭环的重跑没成功：{exc}"
                turn.log("归因", "rerun_failed", str(exc))
                return self._finish(turn, write_report=False)
            if getattr(out, "ok", False):
                raw = getattr(out, "raw", None) or raw
                note = "（为拿自洽闭环证据，按上一轮的参数重跑了一次，结果仍取自同一次运行）"
            else:
                note = f"（重跑失败，沿用上一轮的报告：{str(getattr(out, 'error', ''))[:120]}）"
        elif rerun and not supports:
            note = f"（{model_id} 没有自洽闭环能力，第三层只能说「测不了」）"
        elif rerun:
            note = "（没有可用的数据文件，只能读旧报告）"

        if not raw:
            turn.reply = "还没有这个模型的结果可查。先跑一次，再谈该怪谁。"
            turn.log("归因", "no_report", "")
            return self._finish(turn, write_report=False)

        truth = _parse_truth(getattr(turn, "user_text", "") or "")
        files_meta = {"n_index": (raw.get("data") or {}).get("n_index"),
                      "n_comp_rows": (raw.get("data") or {}).get("n_comp_rows"),
                      "params": list(base)}
        search = None
        prev_detail = getattr(self._last_turn, "detail", None)
        if isinstance(prev_detail, dict) and prev_detail.get("kind") == "hypothesis":
            search = prev_detail
        att = _att.assess(raw, truth=truth, files=files_meta, search=search)
        d = att.to_dict()

        blame_zh = {"ours": "我们的问题（先修这个，别谈模型）",
                    "model": "模型本身的问题",
                    "data": "数据的问题（不是 bug，也不是模型缺陷）",
                    "mixed": "没有归属：各层都干净，差距却超出分辨率",
                    "unknown": "归不出来"}[att.blame]
        state_zh = {"ok": "通过", "suspect": "有疑点", "bad": "未通过",
                    "unknown": "没测", "not_applicable": "不适用"}

        lines = [f"归因：{model_id}，四层从「我们」查到「模型」，最后到「数据」。" + note, ""]
        for i, L in enumerate(att.layers, 1):
            lines.append(f"{i}. {L.zh}　[{state_zh.get(L.state, L.state)}]")
            lines.append(f"   {L.evidence}")
            lines.append("")
        lines.append(f"判决：{blame_zh}")
        lines.append(f"　{att.verdict}")
        if att.gap is not None:
            st = raw.get("selftest") or {}
            sp = st.get("spread")
            tail = f"估计 {att.est_dep:.3f} vs 真值 {att.truth_dep:.3f}，差 {att.gap:+.0%}"
            if isinstance(sp, (int, float)) and sp > 0:
                tail += f"；这份数据自身的分辨率（重抽跨度）是 ±{sp:.0%}"
            lines.append(f"　{tail}。")
        turn.reply = "\n".join(lines)

        Path(outdir).mkdir(parents=True, exist_ok=True)
        (Path(outdir) / "attribution.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
        turn.detail = {"kind": "attribution", **d,
                       "json": str(Path(outdir) / "attribution.json")}
        turn.log("归因", "done", {"blame": att.blame, "gap": d.get("gap")})
        return self._finish(turn, write_report=False)

    def _sweep_turn(self, turn: Turn) -> Turn:
        """把「扫一遍这个参数」跑成一张表 + 一张图 + 一句话。

        三件事必须同时成立，否则这个功能是有害的：
          1. 不挑最优值（那是用结果反选输入）；
          2. 某一格跑挂了不中止（跑不出来本身是结论的一部分）；
          3. 说清「这是敏感度，不是推荐值」——不然十个点里总有一个好看的。
        """
        from agent import sweep as _sweep

        ask = turn.ask
        assert ask is not None
        if not ask.sweep:
            turn.reply = ("要扫哪个参数、扫多大范围？两种写法：\n"
                          "  · 「M 从 0.2 扫到 0.6」\n"
                          "  · 「恢复力 High 和 Low 各扫一遍」\n"
                          "也可以直接给：m=0.2:0.6 或 resilience=High,Low。")
            turn.log("扫描", "spec_missing", "")
            return self._finish(turn, write_report=False)
        try:
            specs = [_sweep.parse_spec(s) for s in ask.sweep]
            _sweep.plan(specs)                       # 先展开，超限当场拒
        except ValueError as exc:
            turn.reply = str(exc)
            turn.log("扫描", "spec_rejected", str(exc))
            return self._finish(turn, write_report=False)

        # 模型：点名优先，其次上一轮真跑过的那个。都没有就问——
        # 替用户挑一个模型去扫，扫出来的曲线和上一个结论没有可比性。
        model_id = ask.model_id
        if not model_id and self._last_turn is not None:
            prev = getattr(self._last_turn, "outcome", None)
            model_id = getattr(prev, "model_id", None) or None
        if not model_id:
            turn.reply = ("扫描要先定一个模型：同一个模型换参数重跑才有「敏感」可言。\n"
                          "说一句「用 cmsy 扫一下恢复力 High 和 Low」，我就开始。")
            turn.log("扫描", "no_model", "")
            return self._finish(turn, write_report=False)
        ask.model_id = model_id

        # 数据：这一轮给了就用这一轮的，没给就沿用上一轮的文件——
        # 「跑完再扫一下」是最自然的下一句，不该逼用户重贴路径。
        catch = ask.catch_path or (self._last_files or {}).get("catch")
        index = ask.index_path or (self._last_files or {}).get("index")
        if not (catch or index or ask.data_dir):
            turn.reply = (f"扫 {model_id} 需要数据。这一轮和上一轮都没有可用的输入文件——"
                          "把渔获表/体长表给我，或者先用它跑一次。")
            turn.log("扫描", "no_data", "")
            return self._finish(turn, write_report=False)

        base = {k: v for k, v in (ask.params or {}).items()
                if k not in ("data_dir", "question", "model_id", "model", "dry_run")}
        outdir = ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S") / "sweep"

        def _progress(i: int, n: int, combo: dict[str, Any], row: dict[str, Any]) -> None:
            turn.log("扫描", "cell", {"i": i, "n": n, "combo": combo,
                                      "ok": row["ok"], "usable": row["usable"],
                                      "seconds": row["seconds"]})

        try:
            res = _sweep.run(model_id, specs, base_params=base, catch=catch,
                             index=index, comp=getattr(ask, "comp_path", None),
                             data_dir=ask.data_dir, outdir=outdir, log=_progress)
        except Exception as exc:              # 扫描炸了不该连累整轮对话
            turn.reply = f"扫描没跑起来：{exc}"
            turn.log("扫描", "failed", str(exc))
            return self._finish(turn, write_report=False)

        keys = [s["key"] for s in specs]
        table: list[str] = ["  ".join(keys) + "  "
                            + "  ".join(_sweep._short(m) for m in res["metrics"])]
        for r in res["rows"]:
            cells = [str(r.get(k)) for k in keys]
            for m in res["metrics"]:
                v = (r.get("metrics") or {}).get(m)
                cells.append("—" if v is None else f"{v:.4g}")
            mark = "" if r["usable"] else ("（诊断未过）" if r["ok"] else "（没跑通）")
            table.append("  ".join(cells) + mark)

        turn.reply = (
            f"扫了 {res['n_runs']} 组（{model_id}），{res['n_ok']} 组跑通，"
            f"{res['n_usable']} 组诊断通过，共 {res['seconds']}s。\n\n"
            + "\n".join(table)
            + f"\n\n{res['verdict']}\n\n"
            "这是敏感度，不是推荐值——从里面挑一个让诊断最好看的取值报出去，"
            "等于用结果反选输入。要写进报告的是上面那句「结论在哪个区间翻转」。\n\n"
            f"表：{res['csv']}\n" + (f"图：{res['png']}\n" if res["png"] else "")
            + f"页：{res['html']}"
        )
        turn.report_path = res["html"]           # 这一轮的「报表」就是这份扫描页
        turn.log("扫描", "done", {"n_runs": res["n_runs"], "n_usable": res["n_usable"],
                                  "verdict": res["verdict"], "html": res["html"]})
        return self._finish(turn, write_report=False)

    def _hypothesis_turn(self, turn: Turn) -> Turn:
        """把「你自己试试参数、看能不能定住」跑成一次假设搜索。

        与 _sweep_turn 的区别是关键的，不是风格差异：
          · sweep 是**用户指定**扫哪一轴、扫多大范围，回答「结论有多敏感」；
          · 这里由系统按 registry 里声明的假设空间**自己**跑，回答
            「有没有一组设定能经受住检验」——而且检验用的是回顾性
            （砍掉末尾几年重估、看同一年估计漂移），不是「拟合得更好」。
        所以这里可以挑「最好的那个」，前提是它先过硬检验；挑不出来就
        如实说定不住，报区间。挑不出来时最差的做法是报「最接近期望值」的那档，
        那等于用结论反选输入。
        """
        from agent import hypothesis as _hyp

        ask = turn.ask
        assert ask is not None
        model_id = ask.model_id
        if not model_id and self._last_turn is not None:
            prev = getattr(self._last_turn, "outcome", None)
            model_id = getattr(prev, "model_id", None) or None
        if not model_id:
            turn.reply = ("要试假设得先定一个模型。说一句「用 rceattle 试一遍它的假设」，"
                          "我就按它声明的假设空间跑一轮。")
            turn.log("假设搜索", "no_model", "")
            return self._finish(turn, write_report=False)

        ex = tools.load_exec().get(model_id) or {}
        axes = _hyp.axes_from_spec(ex)
        if not any(a.searchable for a in axes):
            turn.reply = (f"{model_id} 没有声明可比较的结构假设，没有可试的组合。\n"
                          "可试的是「结构选择」——补充-亲鱼关系用哪种形式、序列开始前"
                          "捕没捕过这类；M、σR 这些是文献先验，搜它们等于用结论反选输入。")
            turn.log("假设搜索", "no_axes", [a.key for a in axes])
            return self._finish(turn, write_report=False)

        catch = ask.catch_path or (self._last_files or {}).get("catch")
        index = ask.index_path or (self._last_files or {}).get("index")
        comp = getattr(ask, "comp_path", None) or (self._last_files or {}).get("comp")
        if not (catch or ask.data_dir):
            turn.reply = (f"试 {model_id} 的假设需要数据。这一轮和上一轮都没有可用的输入。")
            turn.log("假设搜索", "no_data", "")
            return self._finish(turn, write_report=False)

        base = {k: v for k, v in (ask.params or {}).items()
                if k not in ("data_dir", "question", "model_id", "model", "dry_run")}
        outdir = ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S") / "hypothesis"

        def _progress(i: int, n: int, label: str, t: Any, retro: Any) -> None:
            turn.log("假设搜索", "trial", {
                "i": i, "n": n, "label": label, "ok": t.ok,
                "dep_end": t.dep_end, "rho": t.rho, "passes": t.passes})

        try:
            rep = _hyp.run(model_id, ex, files={"catch": catch, "index": index,
                                                "comp": comp},
                           base=base, outdir=outdir, log=_progress)
        except Exception as exc:              # 搜索炸了不该连累整轮对话
            turn.reply = f"假设搜索没跑起来：{exc}"
            turn.log("假设搜索", "failed", str(exc))
            return self._finish(turn, write_report=False)

        d = rep.to_dict()
        Path(outdir).mkdir(parents=True, exist_ok=True)
        (Path(outdir) / "hypothesis.json").write_text(
            json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")

        # 表：一行一个组合。dep 与 rho 是主干，rmse 和「过没过」是依据。
        lines = ["组合".ljust(30) + "末期耗竭率  rho    指数残差  硬检验"]
        for t in rep.trials:
            dep = "—" if t.dep_end is None else f"{t.dep_end:.3f}"
            rho = "—" if t.rho is None else f"{t.rho:+.3f}"
            rmse = "—" if t.index_rmse is None else f"{t.index_rmse:.2f}"
            mark = "通过" if t.passes else ("没跑通" if not t.ok else "未过")
            lines.append(f"{t.label[:28]:30s}{dep:>9}  {rho:>7} {rmse:>8}   {mark}")

        skipped = [f"  · {s['zh']}（{s['key']}）：{s['why']}" for s in d["skipped"]]
        turn.reply = (
            f"按 {model_id} 声明的假设空间跑了 {d['n_trials']} 组，"
            f"{d['n_passing']} 组过硬检验，共 {d['seconds']}s。\n\n"
            + "\n".join(lines)
            + f"\n\n{rep.verdict()}\n"
            + ("\n没有搜的轴（以及为什么）：\n" + "\n".join(skipped) + "\n"
               if skipped else "")
            + "\n「通过」的口径是回顾性检验：砍掉末尾 1/2/3 年重估，看同一年的"
              "估计漂移多少（Mohn's rho，|rho|≤0.15 可接受）。它衡量「结论依赖"
              "不依赖最后那两年数据」，**不衡量「估得准不准」**——两位都过"
              "不等于两个数都对。\n\n"
            f"明细：{Path(outdir) / 'hypothesis.json'}"
        )
        turn.detail = {"kind": "hypothesis", **d, "json": str(Path(outdir) / "hypothesis.json")}
        turn.log("假设搜索", "done", {"level": d["level"], "n_trials": d["n_trials"],
                                      "n_passing": d["n_passing"],
                                      "spread": d["spread"]})
        return self._finish(turn, write_report=False)

    @staticmethod
    def _pick_in(text: str, res: Any) -> Any | None:
        """在给定的侦察结果里，按用户说到的名字找候选。长名优先，
        避免 `catch.csv` 抢先命中 `ss3/catch.csv`。"""
        if res is None:
            return None
        low = (text or "").lower().replace("\\", "/")
        cands = list(getattr(res, "candidates", None) or [])
        for c in sorted(cands, key=lambda x: len(x.rel or x.filename), reverse=True):
            keys = [c.rel, c.filename, Path(c.rel or c.filename).stem]
            for k in keys:
                if k and k.lower().replace("\\", "/") in low:
                    return c
        return None

    def _pick_from_last_scan(self, text: str) -> Any | None:
        """上一轮扫出来的候选里，用户这一句点了谁。"""
        return self._pick_in(text, self._last_scan)

    def _pick_by_tables(self, ask: Ask, turn: Turn) -> bool:
        """按「用户给的这几张表」选模型，选到就改写 ask 并返回 True。

        为什么需要这一层：形态路由一次只认一张表，主表是渔获时它就把事情交给
        「渔获体检 → 选型」，而那条路只看得见渔获和指数。用户多带一张年龄组成
        表也一样落到「只要渔获」的模型上——他给的信息被系统扔掉了，报告却看着正常。

        只在附加表带来**主路径看不懂的东西**时才介入。catch + index 这种老组合
        继续走原路：那条路上有年份缺口、零值、指数覆盖的体检，绕过去会丢掉检查。
        """
        from agent import needs as _needs

        paths = [p for p in ([ask.catch_path, ask.index_path] + list(ask.extra_files)) if p]
        if len(paths) < 2:
            return False
        extra_items: set[str] = set()
        for p in ask.extra_files:
            extra_items |= set(_needs.classify(p)["items"])
        # 指数已经有专门槽位、主路径也认；只有别的数据项才算「新增信息」。
        if not (extra_items - {"abundance_index", "abundance_index_multi"}):
            return False

        sv = _needs.survey(paths)
        rows = _needs.match(sv)
        turn.log("多表清点", "survey", {
            "tables": {k: Path(v["path"]).name for k, v in sv.items()},
            "extra_items": sorted(extra_items),
        })

        # 用户已经点名了模型：选型不该改他的选择，但表还是要按这个模型归位。
        # 以前这里会照常排序选出一个模型覆盖掉点名的那个——用户说「跑一下
        # rceattle」，系统把他换成了 xsa，理由是「它更合适」，这不是他问的事。
        if ask.model_id:
            _assign_tables(ask, ask.model_id, sv)
            return False

        ready = [r for r in rows if r["ready"] and (set(r["need"]) & extra_items)]
        if not ready:
            # 没齐也要说清差什么：沉默地退回渔获路径，等于让用户以为附加表被用了。
            near = [r for r in rows if not r["ready"] and len(r["missing"]) == 1][:2]
            if near:
                ask.rationale += "；你多给了表，但没有模型能正好用齐：" + "；".join(
                    f"{r['model_id']} 还缺{_needs.missing_zh(r)}" for r in near)
            return False

        # 排序四件事，顺序不能换：
        #   ⓪ 有保留意见的排后面 —— 它跑得完，但这份数据下结论不可引用；
        #      用户手里只有这几张表时，先给他一个能用的答案。
        #   ① 用上了几张**附加表** —— 用户多给的那张年龄组成表，aspic 根本不吃，
        #      xsa 吃。按总 need 排会让 aspic 赢，等于把用户给的信息扔掉；
        #   ② 需要的项多（信息用得充分）；③ 名字稳定，便于复现。
        ready.sort(key=lambda r: (bool(r.get("advisory")),
                                  -len(extra_items & set(r["need"])),
                                  -len(r["need"]), r["model_id"]))
        pick = ready[0]
        # 选中带保留意见的，必须当场说出来。否则用户花七秒等一个「不能用」，
        # 而这句警告本来就在台账里躺着——知道却不说，比不知道更糟。
        turn.advisory = pick.get("advisory") or ""
        if turn.advisory:
            clean_near = [r for r in rows if not r["ready"] and not r.get("advisory")
                          and len(r["missing"]) == 1]
            if clean_near:
                # 有出路就给出路：补一张表，换一个实测能过诊断的模型。这比
                # 「暂时没有可用模型」有用得多——它把结论从「不行」变成「差哪一步」。
                give = "；".join(f"补{_needs.missing_zh(r)} 就能换 {r['model_id']}"
                                 for r in clean_near[:2])
                turn.advisory += f"（这几张表只有{'、'.join(r['model_id'] for r in ready)}能齐；{give}）"
        ask.kind = "run_one"
        ask.model_id = pick["model_id"]
        _assign_tables(ask, pick["model_id"], sv)
        # 把「刚才因为还没定模型而暂存」的参数放回这个模型认得的那几个。
        # 不放回的话，界面上的 M=0.2 会在选型之后凭空消失，然后报「缺 M」。
        allowed = tools.allowed_params(tools.load_exec().get(pick["model_id"]) or {})
        for k, v in list((getattr(turn, "dropped_params", None) or {}).items()):
            if k in allowed and v not in (None, ""):
                ask.params[k] = v
                # 已经恢复执行了，就不能再留在 dropped 里让参数判定
                # 误报「你说的 M 没照办」——那是最冤枉的一种错。
                getattr(turn, "dropped_params", {}).pop(k, None)
        used = "、".join(tools.ITEM_ZH.get(i, i) for i in pick["need"])
        ask.rationale += f"；你给的 {len(paths)} 张表正好齐「{used}」，交给 {pick['model_id']}"
        turn.next_actions = [
            {"label": (f"改用 {r['model_id']}" if not r.get("advisory")
                       else f"改用 {r['model_id']}（实测过不了诊断）"),
             "text": f"跑一下 {r['model_id']}", "model": r["model_id"],
             # 是不是「实测过不了诊断」那条路。答复据此决定要不要把它写进
             # 「也能交给 X」——并列摆出来等于说它们等价，那是在推荐一个坑。
             "caveat": bool(r.get("advisory"))}
            for r in sorted(ready[1:3], key=lambda r: bool(r.get("advisory")))
        ]
        turn.log("多表清点", "route", {"model_id": pick["model_id"], "need": pick["need"]})
        return True

    def _route_by_shape(self, turn: Turn, shape: Any = None) -> None:
        """没点名模型时，先认这份数据是什么形态，再决定交给谁。

        这一层存在的理由只有一条：**数据形态决定模型，不是反过来。**
        此前整条链路默认「用户给的一定是渔获序列」，于是体长频率表在体检那一步
        就被判死（找不到 catch 列），而吃这张表的 lbb/lbspr 就在库里躺着。
        用户拿到的结论是「你的数据不合格」——错在系统，账却算在他头上。

        两条不走这里的路，都是刻意的：
          · 渔获序列：既有主路径（体检 → 选型），新逻辑一律不碰，避免回归。
          · 认不出来：交给体检去报「表头是 X、首行是 Y」，那比这里的推断贴近事实。
        """
        ask = turn.ask
        target = ask.catch_path or ask.data_dir
        assert ask is not None and target
        try:
            shape = shape or shaper.detect(target)
        except Exception as exc:            # 认形态不该把整轮弄挂
            turn.log("形态路由", "error", {"error": str(exc)})
            return
        ask.shape = shape.to_dict()
        turn.log("形态路由", "detect", shape.to_dict())

        # 多张表：先按「谁要的表齐了」选，而不是只看主表是什么形态。
        # 只在附加表提供了主路径看不懂的东西时才介入（年龄组成、体长组成、
        # 带坐标的逐条记录）；catch+index 这种老组合继续走原路，避免回归。
        if ask.extra_files and self._pick_by_tables(ask, turn):
            return

        if shape.kind in (shaper.CATCH_SERIES, shaper.UNKNOWN):
            return

        label = shaper.SHAPE_ZH.get(shape.kind, shape.kind)
        ask.rationale += f"；数据形态：{label}"
        self._infer_units(ask, shape)
        model_id, cand = shaper.route(shape, ask.params, path=target)

        if model_id:
            ask.kind = "run_one"
            ask.model_id = model_id
            ask.rationale += (f"；按形态路由到 {model_id}"
                              "（同形态里唯一一个不用补参数就能跑的入口）")
            others = [f for f in cand if f.model_id != model_id and f.runnable]
            turn.next_actions = [
                {"label": f"改用 {f.model_id}（{Reporter._clip(f.gives, 18)}）",
                 "text": f"跑一下 {f.model_id}", "model": f.model_id}
                for f in others[:2]
            ]
            turn.log("形态路由", "route", {
                "shape": shape.kind, "model_id": model_id,
                "why": "同形态候选里唯一零必填的", "others": [f.model_id for f in others],
            })
            return

        # 没有能立刻跑的：不是「做不了」，是「差几个只有你能给的数」。
        # 把岔路口摆出来，比回一句「数据不合格」有用得多。
        ready_ = shaper.ready(cand)
        turn.fork = {
            "shape": shape.to_dict(),
            "fits": [f.to_dict() for f in cand],
            "reason": ("两个入口都能跑，但它们回答的不是同一个问题"
                       if len(ready_) > 1 else "这些入口都要先补几个数才能跑"),
        }
        ask.kind = "fork"
        turn.next_actions = [
            {"label": f"用 {f.model_id}", "text": f"跑一下 {f.model_id}", "model": f.model_id}
            for f in cand if f.runnable
        ][:3]
        turn.log("形态路由", "fork", {
            "shape": shape.kind,
            "candidates": [{"model_id": f.model_id,
                            "missing": [m.get("arg") for m in f.missing],
                            "runnable": f.runnable} for f in cand],
        })

    def _ensure_unit(self, ask: Ask) -> None:
        """给「点名跑体长类模型」的那一轮补上单位。

        `_infer_units` 只挂在形态路由上，覆盖的是「没点名模型」那条路。
        但用户看完 lbb 的结果说一句「跑一下 lbspr」时，这一轮既没有形态路由，
        也不会重新认表——单位就退回 lbspr 自己的默认值（cm）。同一份 mm 数据，
        lbb 那一轮 Linf 是 40.6 cm，lbspr 这一轮按 cm 读成 405，两个结论对不上，
        而报告上一切正常。
        """
        ex = tools.load_exec().get(ask.model_id or "") or {}
        need = set((ex.get("data_entry") or {}).get("data_input") or [])
        if not ({"length_composition", "mean_length"} & need):
            return
        if ask.params.get("unit") or not ask.catch_path:
            return
        shape = shaper.Shape(kind=str((ask.shape or {}).get("kind") or ""),
                             columns=list((ask.shape or {}).get("columns") or []))
        if not shape.columns:
            try:
                shape = shaper.detect_file(ask.catch_path)
            except Exception:
                return
        self._infer_units(ask, shape)

    def _infer_units(self, ask: Ask, shape: Any) -> None:
        """列名自己写了单位，就别让模型用默认值。

        实测踩过的：一份表头写着 `length_mm` 的体长表交给 lbb，lbb 默认按 cm 读，
        把 120–405 mm 当成 120–405 cm 再 ×10 写成 mm，Linf 估成 407（cm）——
        全程没有任何报错，报告长得完全正常，只有内行看得出大了 10 倍。

        这里的判据是**数据自己声明的**（列名里的 mm/cm），不是猜的：
          · 列名写了单位 → 按它传 --unit，并写明「因为你的列叫 xxx」；
          · 列名没写 → 不动参数，但记一条提醒，让结论页把这件事说出来。
        绝不替用户选一个「常见」的默认值——单位错 10 倍是可复现的错数。
        """
        if shape.kind not in (shaper.LENGTH_COMP, shaper.MEAN_LENGTH):
            return
        if ask.params.get("unit"):
            return
        cols = " ".join(shape.columns or []).lower()
        found = "mm" if re.search(r"(?<![a-z])(mm|毫米)", cols) else (
            "cm" if re.search(r"(?<![a-z])(cm|厘米)", cols) else "")
        # 不能写 `(ask.shape or {})[...] = ...`：shape 为 None 时那是个临时字面量，
        # 赋值直接丢掉，于是「单位来自列名」这条事实连 trace 里都查不到。
        if ask.shape is None:
            ask.shape = {}
        if found:
            ask.params["unit"] = found
            ask.rationale += f"；体长单位取自列名（{found}）"
            hit = next((c for c in (shape.columns or [])
                        if re.search(rf"(?<![a-z])({found})", str(c).lower())), "")
            ask.shape["unit"] = {"value": found,
                                 "why": f"列名「{hit}」里写了单位" if hit else "列名里写了单位"}
            return
        ask.shape["unit"] = {"value": None, "why": "列名没写单位"}

    def _resume_fork(self, turn: Turn) -> None:
        """岔路口之后，用户直接说了那几个数：接着上一轮的模型跑。

        这一层解决的是多一轮废话的问题。上一轮已经说过「mlz 还差 Linf、K、t0」，
        用户回「Linf 86.9，K 0.16，t0 0」——这时候还要他补一句「跑一下 mlz」，
        只是为了让解析器好过一点，对用户没有任何好处。

        边界：只认能对上「上一轮那个模型缺的参数」的键，其它数一概不碰。
        补不全也照跑——缺什么由执行层列出来，比在这里猜要准。
        """
        ask = turn.ask
        assert ask is not None
        prev = self._last_turn
        if prev is None or prev.ask is None:
            return
        cands = [f for f in ((prev.fork or {}).get("fits") or []) if f.get("runnable")]
        best: dict[str, Any] | None = None
        got: dict[str, Any] = {}
        for f in cands:
            want = {str(m.get("arg") or "").lstrip("-").replace("-", "_")
                    for m in (f.get("missing") or [])}
            hit = {k: v for k, v in ask.params.items() if k in want}
            if len(hit) > len(got):
                best, got = f, hit
        if best is None or not got:
            return
        ask.model_id = str(best.get("model_id") or "")
        ask.kind = "run_one"
        # 数据沿用上一轮：岔路口那轮的路径，用户不会愿意再贴一遍。
        ask.catch_path = ask.catch_path or prev.ask.catch_path
        ask.data_dir = ask.data_dir or prev.ask.data_dir
        given = "、".join(f"{PARAM_ZH.get(k, k)}={v}" for k, v in got.items())
        ask.rationale += (f"；接着上一轮补齐的参数（{given}），"
                          f"继续用 {ask.model_id}")
        turn.log(self.intake.name, "resume_fork", {
            "model_id": ask.model_id, "given": given,
            "still_missing": [m.get("arg") for m in (best.get("missing") or [])
                              if str(m.get("arg") or "").lstrip("-").replace("-", "_")
                              not in got],
        })

    def _bind_scan(self, turn: Turn) -> bool:
        """把侦察结果落成 catch/index 路径。成功返回 True，此时 ask.kind 已改为 assess。

        多个同样可信的渔获文件时**不自动挑**：挑错会得到一份「看着合理但用错数据」
        的报告，那比不做更糟。这里宁可停下来问一句。
        """
        res = turn.scan
        if res is None or not getattr(res, "exists", False):
            return False
        catches = [c for c in res.candidates if c.role == "catch"]
        if not catches:
            return False
        # 用户在同一句里点名了某个文件（「数据在 D:\x，用 catch_ices.csv」）→ 以他为准，
        # 不必先让他看一遍清单再回一句。点名的分量高于分数排序。
        named = self._pick_in(turn.user_text, res)
        if named is not None and named.role in ("catch", "timeseries"):
            top, rival = named, None
            turn.log(self.data_scout.name, "named", {"file": named.rel or named.filename})
        else:
            if named is not None and named.role == "index":
                turn.log(self.data_scout.name, "named_rejected", {
                    "file": named.rel or named.filename,
                    "why": "用户点名的是指数文件，不能当渔获用",
                })
            top = catches[0]
            rival = next((c for c in catches[1:] if c.score >= top.score - 0.05), None)
            if rival is not None:
                return False
        ask = turn.ask
        assert ask is not None
        ask.catch_path = top.path
        idxs = [c for c in res.candidates if c.role == "index"]
        ask.index_path = idxs[0].path if idxs else None
        ask.kind = "assess"
        ask.rationale += f"；在目录里侦察到渔获 {Path(top.path).name}"
        if ask.index_path:
            ask.rationale += f"、指数 {Path(ask.index_path).name}"
        # 存进会话记忆：下一轮「换个模型再跑」就不必再扫一次目录
        self._last_files = {k: v for k, v in
                            (("catch", ask.catch_path), ("index", ask.index_path)) if v}
        return True

    def _detail_turn(self, turn: Turn, topic: str, write_report: bool) -> Turn:
        """追问细节：只读上一轮的记录，不重新跑模型。"""
        turn.ask = Ask(kind="detail", rationale=f"追问上一轮运行细节：{topic}", confidence=0.85)
        turn.log(self.intake.name, "detail", {"topic": topic, "on": self._last_user_text})
        turn.plan = planner.build(turn.ask)
        planner.mark(turn.plan, "understand", planner.DONE, f"识别为「{topic}」类追问")
        if self._last_turn is not None:
            planner.mark(turn.plan, "recall", planner.DONE, "找到上一轮的运行记录")
        else:
            planner.mark(turn.plan, "recall", planner.SKIPPED, "还没有跑过任何一轮")
        turn.detail = detail_mod.answer(topic, self._last_turn)
        planner.mark(turn.plan, "answer", planner.DONE,
                     f"取自 {'上一轮运行记录' if self._last_turn else '空'}")
        planner.finish(turn.plan)
        # 追问也要留痕：用户事后问「我当时问的是什么」，答案同样要能查。
        turn.reply = self.reporter.compose(turn)
        return self._finish(turn, write_report=False)

    def _finish(self, turn: Turn, write_report: bool = True) -> Turn:
        """收尾：报表 + 留痕 + 计划收口。三条都不许把异常吞掉。"""
        turn.reply = turn.reply or self.reporter.compose(turn)

        # fork 不写报表：那一轮没有跑任何模型，写出来的「报表」里只有一段解释，
        # 存档反而让人以为跑过一次。
        if write_report and turn.ask is not None and turn.ask.kind not in (
                "detail", "catalog", "explain", "unclear", "fork", "param_set"):
            try:
                from agent.report_writer import write_html
                turn.report_path = str(write_html(turn))
                turn.log(self.reporter.name, "write_report", {"path": turn.report_path})
            except Exception as exc:  # 报表生成失败不该把答复也弄丢
                turn.log(self.reporter.name, "write_report_failed", str(exc))

        # 留痕：每轮都写，不只是真跑了模型的那轮——「为什么没跑」同样是结论的一部分。
        try:
            from agent import trace
            turn.trace_path = trace.write(turn) or None
        except Exception as exc:
            turn.log("留痕", "trace_failed", str(exc))

        planner.finish(turn.plan, "前面的步骤已经停下，没有走到这一步")
        # 细节追问要对着「有结果的那一轮」，而不是对着追问本身。只出计划/没跑成
        # 也算「一轮」——用户问「为什么没跑」时要能答，不能答成「还没跑过」。
        substantive = (turn.outcome is not None
                       or (turn.ask is not None and turn.ask.kind in ("assess", "run_one", "clean", "fork")
                           and (turn.choice is not None or turn.data is not None
                                or turn.preprocess is not None or turn.fork is not None)))
        if substantive:
            self._last_turn = turn
            self._last_user_text = turn.user_text
            # 归因要「严格照上一轮的参数复现一次」，而 `_last_params` 会按白名单
            # 过滤——那对「下一轮继承」是对的，对「复现上一轮」是错的。
            # 实测漏掉 index_scale 之后，重跑退回默认 absolute，把相对 CPUE
            # 当成绝对丰量，末期耗竭率从 0.232 变成 0.0002，于是归因对着一个
            # 完全不同的模型判责，四层证据全都对不上。
            if turn.outcome is not None and turn.ask is not None:
                self._last_run_params = {
                    k: v for k, v in (turn.ask.params or {}).items()
                    if k not in ("data_dir", "question", "model_id", "model", "dry_run")}
        # 只口述参数的轮次也要把参数记下来，但不覆盖上一轮的结果——
        # 用户在给下一轮备料，不是产生了一个新结论。
        if (turn.ask is not None and turn.ask.params
                and (substantive or turn.ask.kind == "param_set")):
            # 口述过的参数也要记：它们未必在 ASSESS_FLAGS（m / linf / k 都不在），
            # 但用户既然说了，下一轮就不该再问一遍。
            spoken = self.intake._extract_params(turn.user_text or "")
            # 口述参数在没定模型时会被收口挪进 dropped_params，光看 ask.params
            # 会漏掉它们——「说了 M=0.5，下一轮又问一遍」的根因就在这。
            pool = dict(turn.ask.params or {})
            pool.update({k: v for k, v in (getattr(turn, "dropped_params", None) or {}).items()
                         if v is not None})
            keep = {k: v for k, v in pool.items()
                    if k in tools.ASSESS_FLAGS or k in spoken}
            if keep:
                self._last_params = keep
        return turn

    @staticmethod
    def _file_ok(path: str, role: str) -> bool:
        """这份文件单看能不能过体检。用来决定「要不要预处理」——
        能过的文件不该被重写一遍，否则用户拿到一份内容相同但 mtime 变了的副本。"""
        from core import data_probe as dp

        try:
            if role == "catch":
                return dp.probe(path, None).ok()
            b = dp.probe(None, path)
            return not [f for f in b.blocking() if f.code != "E_NO_CATCH"]
        except Exception:
            return False

    def _normalize_inputs(self, turn: Turn, *, force: bool = False) -> list[dict[str, Any]]:
        """把格式不规整的输入整理成标准 CSV。原文件不动，产物另存。

        触发条件是「这份文件自己过不了体检」或「根本不是 CSV」——不是「看起来脏」。
        没有触发就不做：多做一步会多一份产物，用户会分不清该用哪份。
        """
        ask = turn.ask
        assert ask is not None
        outdir = ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S") / "normalized"
        items: list[dict[str, Any]] = []
        for role in ("catch", "index"):
            src = getattr(ask, f"{role}_path", None)
            if not src:
                continue
            p = Path(src)
            if not force and p.suffix.lower() == ".csv" and self._file_ok(src, role):
                continue
            res = preprocess.normalize_with_retry(src, outdir, role_hint=role, name=f"{role}.csv")
            items.append(res.to_dict())
            turn.log("数据预处理", "normalize", res.to_dict())
            if res.ok:
                setattr(ask, f"{role}_path", res.path)
        if items:
            turn.preprocess = {
                "changed": any(i["ok"] for i in items),
                "items": items,
                "ok": all(i["ok"] for i in items),
            }
        return items

    def _build_plan(self, turn: Turn, *, dry_run: bool) -> list[dict[str, Any]]:
        """铺计划并回填已经做完的步骤。计划里只写「做了什么」，不写结论数字。"""
        ask = turn.ask
        assert ask is not None
        plan = planner.build(ask, scan=turn.scan is not None,
                             preprocess=bool(turn.preprocess), dry_run=dry_run)
        planner.mark(plan, "understand", planner.DONE, f"意图：{ask.kind}")
        if turn.scan is not None:
            n = len(getattr(turn.scan, "candidates", None) or [])
            planner.mark(plan, "scout", planner.DONE,
                         f"扫了 {getattr(turn.scan, 'n_scanned', 0)} 个文件，{n} 个候选")
        if turn.preprocess:
            items = turn.preprocess.get("items") or []
            note = "；".join(f"{Path(i['source']).name}：{len(i['changes'])} 处调整"
                             for i in items) or "无需调整"
            planner.mark(plan, "preprocess",
                         planner.DONE if turn.preprocess.get("ok") else planner.FAILED, note)
        if turn.data is not None and ask.kind == "assess":
            if turn.data.ok:
                planner.mark(plan, "inspect", planner.DONE, turn.data.summary)
            else:
                planner.mark(plan, "inspect", planner.FAILED,
                             "；".join(turn.data.blocking[:2]) or "体检未通过")
        elif ask.kind == "run_one":
            # 点名跑模型：要么是跑包内示例（本来不需要数据），要么用户给了数据但
            # 形态不是渔获序列（体长表、SS3 目录、Ecopath 规格）——后者的校验
            # 口径写在各自的驱动脚本里（列名、单位、目录结构），不是通用体检。
            if ask.catch_path or ask.data_dir:
                planner.mark(plan, "inspect", planner.SKIPPED,
                             "这份输入按模型自己的约定校验（列名/单位见驱动脚本），不做渔获体检")
            else:
                planner.mark(plan, "inspect", planner.SKIPPED, "点名跑包内示例，不需要用户数据")
        return plan

    def handle(self, text: str, files: dict[str, str] | None = None,
               params: dict[str, Any] | None = None,
               write_report: bool = True) -> Turn:
        turn = Turn(user_text=text)

        raw_files = {k: v for k, v in (files or {}).items() if v}
        # 评估参数跨轮记忆：用户说过一次「恢复力低」，后面每轮都算数。
        # 只继承白名单里的评估参数，控制类参数（dry_run/model/question）每轮重来。
        # _last_params 里既有评估档位，也有用户口述过的参数（Linf/K/M 等）。
        # 以前这里只继承 ASSESS_FLAGS，口述的那批当场丢——用户说过一次 M，
        # 下一轮「看看状态」又问一遍，等于白说。
        p = dict(self._last_params)
        p.update(params or {})
        # 这三个是编排层参数，不能混进 ask.params 透传给 assess.py
        dry_run = bool(p.pop("dry_run", False))
        # 前端参数抽屉把模型写在 params["model"]，URL/内部通道写的是
        # params["model_id"]。以前只认后者，前端选的模型静默失效——
        # 用户看着抽屉里选了 cmsy，系统却自己选了别的。
        forced_model = p.pop("model_id", None) or p.pop("model", None)
        forced_q = p.pop("question", None)

        # 细节追问：没给新数据、没给新目录，才走这条。先判这个再判意图，
        # 否则「诊断是什么」会被「关键词里有评估」规则接走，变成又跑一遍模型。
        # 「用 M 为 0.5」「M=0.5」也是设参数，不只有「设成」两个字才算。
        spoken = self.intake._extract_params(text or "")
        turn.spoken_params = spoken
        is_setting = bool(spoken) or bool(_SETTING_RE.search(text or ""))
        if not raw_files and not p.get("data_dir"):
            topic = detail_mod.classify(text)
            # 「把 M 设成 0.5」会命中 detail 的 params 主题（里面含「设置」），
            # 但用户是在改参数，不是在问「这次用了什么参数」。
            # 不拦掉的话他会得到一句「这一轮没有参数」，而数据就在上一轮。
            if topic and not (is_setting and topic == "params"):
                # 没跑过也走这条：答案会是「还没有跑过，先跑一次」，
                # 比回一句「没太听明白」有用——用户问的是细节，不是不会表达。
                return self._detail_turn(turn, topic, write_report)

        inherited = False
        files = raw_files
        if not files and self._last_files:
            files = dict(self._last_files)
            inherited = True
        elif files:
            self._last_files = dict(files)

        turn.ask = self.intake.interpret(text, files, p)
        # 组成表如果是从 attach 里认出来的，也收进会话记忆：下一轮「再跑一次」
        # 或归因要复现时，缺它就等于换了一个模型（选择性从「估」变「固定」）。
        if getattr(turn.ask, "comp_path", None):
            self._last_files["comp"] = turn.ask.comp_path
        # 扫描请求单独挂上去：它不是「再跑一次」，是「把一组值挨个跑」。
        # 关键词命中但没说扫哪个参数时也要进来——让扫描分支去问一句
        # 「扫哪个、范围多少」，比回一句「没太听明白」有用。
        sweeps = _parse_sweep(text)
        if sweeps or _SWEEP_STRONG.search(text or ""):
            turn.ask.sweep = sweeps
        # 「你自己试试参数」既可能说得像扫参（「试参数」不含扫/敏感），也可能
        # 一句话里两种都提。同时命中时先走假设搜索：它自己会包含「哪条轴在动」
        # 的信息，而 sweep 需要用户指轴——用户没指轴时 sweep 只能反问一句。
        if _HYP_WORDS.search(text or "") and not _ATTR_WORDS.search(text or ""):
            turn.ask.hypothesis = True
            turn.ask.sweep = []
        # 判责优先于「试假设」：用户问「是不是模型本身不行」时，他要的是归因，
        # 不是又一张「我们试了七组」的表。两句话都命中时按判责走，
        # 因为「定不住」在归因里只是一个待解释的现象，不是要执行的搜索。
        if _ATTR_WORDS.search(text or ""):
            turn.ask.attribution = True
            turn.ask.hypothesis = False
            turn.ask.sweep = []
        if forced_model:
            turn.ask.model_id = forced_model
            turn.ask.rationale += f"；指定模型 {forced_model}"
        if forced_q:
            turn.ask.question = forced_q
            turn.ask.rationale += f"；指定问题 {forced_q}"
        # 敏感性扫描：走到这里就分叉，不占正常执行那条路。
        # 分叉点放在「模型已确定」之后，因为扫描必须先有模型才谈得上比。
        if turn.ask.attribution:
            return self._attribution_turn(turn)
        if turn.ask.hypothesis:
            return self._hypothesis_turn(turn)
        if turn.ask.sweep:
            return self._sweep_turn(turn)
        if inherited and turn.ask.kind in ("assess", "run_one"):
            turn.ask.rationale += "；沿用上一轮的数据文件"
            # 只把「本来在跑渔获 CSV」的轮次改回 assess。点名的若是体长/原生格式
            # 模型，改成 assess 等于把它又推回渔获体检那条路——同一份数据，
            # 上一轮能跑、这一轮报「找不到 catch 列」，用户只会觉得系统在抽风。
            # model_id 为空是「还没选型」，不是「选了一个非渔获模型」。
            # 老写法把 None 当成后者，于是「改个参数再看看」被改成 run_one，
            # 随后报「None 没有可执行入口」——明明上一轮还是自动选型跑通的。
            if (turn.ask.model_id
                    and turn.ask.model_id not in tools.catch_series_capable()):
                turn.ask.kind = "run_one"
            else:
                turn.ask.kind = "assess"
        # 没给新目录时，沿用上一轮的目录，让「换成 spict 再跑」这类追问也成立
        if turn.ask.kind == "scan":
            self._last_dir = turn.ask.data_dir
        elif turn.ask.data_dir:
            self._last_dir = turn.ask.data_dir
        # 「换成 wham 再跑」：这一类模型的输入是目录，用户不会再贴一遍路径。
        # form_named 以前写在这里，但它是 interpret() 的局部变量——只要上一轮
        # 留下目录、这一轮点名的是目录型模型，这里就 NameError（实测踩到）。
        # 按这一轮真正选中的模型重新判一次，不能用上一轮的结论。
        if (turn.ask.kind == "run_one" and not turn.ask.data_dir and self._last_dir):
            ex_dir = tools.load_exec().get(turn.ask.model_id or "") or {}
            if tools.input_form(ex_dir) == "directory":
                turn.ask.data_dir = self._last_dir
                turn.ask.rationale += f"；沿用上一轮的目录 {self._last_dir}"
        turn.log(self.intake.name, "interpret", turn.ask.__dict__)

        # 上一轮是岔路口、这一轮只补了那几个数 → 接着上一轮的模型跑。
        # 判据不是「上一轮是岔路口」，而是「这句话里解析出了那个模型缺的参数」：
        # 用户岔路口之后完全可以聊别的，不能把他硬拽回那个模型。
        if (not turn.ask.model_id and self._last_turn is not None
                and getattr(self._last_turn, "fork", None)):
            self._resume_fork(turn)

        # 参数收口：白名单必须按**这个模型的契约**取，不能拿 assess.py 的
        # argparse 名单去套所有模型。之前就是这么写的，后果是 lbspr 的
        # --linf/--mk/--l50/--l95 在这一步被全部丢掉——前端参数区明明填了，
        # 到模型那儿一个都没有，然后脚本报「缺必需参数」。命令行能跑、前端
        # 不能跑，差的就是这一行。
        ex_named = tools.load_exec().get(turn.ask.model_id or "") or {}
        # 档位写错、数字填成文字的值，在开跑前就剔掉。跑完再说「没照办」
        # 就晚了——用户手里已经有一份用错值算出来的报告。
        try:
            from agent import param_gate as _gate
            bad = _gate.invalid_values(turn.ask.params, ex_named)
            if bad:
                for k in bad:
                    turn.ask.params.pop(k, None)
                turn.dropped_params = {**(getattr(turn, "dropped_params", None) or {}), **bad}
        except Exception:
            pass
        allowed = tools.allowed_params(ex_named) if turn.ask.model_id else set(tools.ASSESS_FLAGS)
        # data_dir 是编排层参数：它已经在 ask.data_dir 里，留在 params 会被
        # 当 CLI 参数透传（argparse 不认识 → 退出码 2，看着像模型挂了）。
        extra = sorted(k for k in turn.ask.params if k not in allowed and k != "data_dir")
        if extra:
            dropped = {k: turn.ask.params.pop(k, None) for k in extra}
            # 还没定模型时先别扔干净：紧接着的多表/形态路由可能正好要这个参数。
            # 实测踩过：用户填了 M=0.2，选型落到 xsa，可 M 在这一步已被当成
            # 「不属于任何模型」删掉，于是报「缺 M」——参数明明填了。
            # 不管有没有定模型都留一份：参数判定要据此告诉用户「没照办的理由」。
            turn.dropped_params = dropped
            if not turn.ask.model_id:
                # 没定模型时这不是「拒绝」，只是「还没轮到它」。留在 ask.params
                # 里，答复才能回显「记住了 M=0.5」、_finish 才能带到下一轮。
                # 真跑之前 tools.run 会再按选中模型的白名单过滤一次，不会误传。
                turn.ask.params.update(dropped)
            turn.log(self.intake.name, "drop_params", {
                "dropped": extra,
                "why": (f"不属于 {turn.ask.model_id} 声明的参数" if turn.ask.model_id
                        else "没指定模型，只认通用评估参数")})

        # 上一轮侦察过、这一轮用户点名了某个候选 → 直接接上，不重扫。
        picked = self._pick_from_last_scan(text)
        if picked is not None and turn.ask.kind in ("scan", "unclear", "assess"):
            prev = self._last_scan
            idxs = [c for c in (getattr(prev, "candidates", None) or []) if c.role == "index"]
            turn.ask.catch_path = picked.path
            turn.ask.index_path = idxs[0].path if idxs else None
            turn.ask.kind = "assess"
            turn.ask.rationale += f"；按用户点名改用 {picked.rel or picked.filename}"
            self._last_files = {k: v for k, v in
                                (("catch", turn.ask.catch_path),
                                 ("index", turn.ask.index_path)) if v}
            turn.log(self.intake.name, "pick", {
                "file": picked.rel or picked.filename, "path": picked.path,
            })

        # 给了目录：先看这个目录本身是不是某个模型的「原生输入」。
        # SS3 输出目录里通常也躺着一份 catch.csv——如果直接进侦察，会拿它去做一份
        # 跟 SS3 评估无关的资源评估，而用户给的明明是跑完的 SS3 结果。
        # 所以目录也过一遍形态：认得出是 SS3/ICES/ASAP/Ecopath 就直接交给对应模型，
        # 认不出才进侦察。
        if turn.ask.kind == "scan" and turn.ask.data_dir:
            try:
                dir_shape = shaper.detect_dir(turn.ask.data_dir)
            except Exception as exc:
                dir_shape = None
                turn.log("形态路由", "dir_error", {"error": str(exc)})
            if dir_shape is not None and dir_shape.kind in shaper.DIR_SHAPES:
                self._route_by_shape(turn, shape=dir_shape)
            else:
                turn.log("形态路由", "dir_skip", {
                    "dir": turn.ask.data_dir,
                    "why": (dir_shape.evidence if dir_shape is not None else "认不出目录形态"),
                })

        # 「数据在 <某个文件>」：用户给的是一个文件，但被当成「目录」放进来了。
        # 单文件同样有形态，而且往往不是渔获序列：带经纬度的取样记录、体长频率、
        # 逐龄渔获。落进侦察会被问「哪一列是渔获量」——而它压根不是渔获表，
        # 用户只能回答「都不是」，然后这一轮就废了。
        if (turn.ask.kind == "scan" and turn.ask.data_dir
                and Path(turn.ask.data_dir).is_file()):
            try:
                fshape = shaper.detect_file(turn.ask.data_dir)
            except Exception as exc:
                fshape = None
                turn.log("形态路由", "file_error", {"error": str(exc)})
            if fshape is not None and fshape.kind not in (
                    shaper.CATCH_SERIES, shaper.INDEX_ONLY, shaper.UNKNOWN):
                # 当成主输入：后面 _exec 靠 catch_path 找得到它。
                turn.ask.catch_path = turn.ask.data_dir
                self._route_by_shape(turn, shape=fshape)

        # 给了目录：先侦察，再把结果落成文件路径；落成则转成 assess 继续往下走。
        if turn.ask.kind == "scan":
            turn.scan = self.data_scout.explore(turn.ask)
            self._last_scan = turn.scan
            turn.log(self.data_scout.name, "explore", _scan_digest(turn.scan))
            if self._bind_scan(turn):
                turn.log(self.data_scout.name, "bind", {
                    "catch": turn.ask.catch_path, "index": turn.ask.index_path,
                    "why": "目录里只有一个明确的渔获文件，直接采用",
                })

        # 只整理、不评估：用户说「帮我整理一下这份表」时走这条。
        if turn.ask.kind == "clean":
            self._normalize_inputs(turn, force=True)
            items = (turn.preprocess or {}).get("items") or []
            turn.plan = planner.build(turn.ask, preprocess=True)
            planner.mark(turn.plan, "understand", planner.DONE, "意图：只整理数据，不评估")
            planner.mark(turn.plan, "preprocess",
                         planner.DONE if items and all(i.get("ok") for i in items) else planner.FAILED,
                         f"{len(items)} 份文件")
            turn.reply = self.reporter.compose(turn)
            planner.mark(turn.plan, "answer", planner.DONE)
            return self._finish(turn, write_report=False)

        # ---- 形态路由：先认这份数据是什么，再决定交给谁 ----
        # 必须放在预处理和体检**之前**。理由有两个，都是实测踩出来的：
        #   1) 预处理会把任何「不像渔获」的表重写成 year,catch。体长频率表被这么
        #      改写后，模型照常收敛，报告上看不出任何异常——静默的错数。
        #   2) 体检只认渔获口径，体长表会得到「找不到 catch 列」，而 lbb 就是吃
        #      这张表的。用户看到的是「你的数据不合格」，事实是「我拿错了尺子」。
        if turn.ask.kind == "assess" and not turn.ask.model_id and turn.ask.catch_path:
            self._route_by_shape(turn)

        # 点名跑体长类模型时也要补单位：形态路由只覆盖「没点名」那条路，
        # 而「先跑 lbb，再换 lbspr」是常见追问——那一轮不会重走路由，
        # 单位就退回模型默认值，Linf 直接差 10 倍。
        if turn.ask.kind == "run_one" and turn.ask.model_id and turn.ask.catch_path:
            self._ensure_unit(turn.ask)

        # 格式层面的问题先在这里解决：编码乱、表头前有说明、千分位、倒序、xlsx。
        #
        # 但预处理只对「渔获 / 指数」这两类表有意义：它做的核心动作是
        # 「认不出列就按 role 补成 year,catch」。对体长频率表做同一件事，产出的
        # year,catch 里装的是体长档计数——模型照常收敛，报告上看不出任何异常。
        # 判据不能用 catch_path 有没有：点名的模型吃体长时，那个路径也在 catch_path 里。
        wants_catch = (turn.ask.model_id in tools.catch_series_capable()
                       if turn.ask.model_id else turn.ask.kind == "assess")
        if wants_catch and turn.ask.catch_path:
            self._normalize_inputs(turn)
        elif turn.ask.catch_path:
            turn.log("数据预处理", "skip", {
                "file": turn.ask.catch_path,
                "why": (f"{turn.ask.model_id} 吃的是"
                        f"「{(tools.load_exec().get(turn.ask.model_id) or {}).get('data_entry', {}).get('data_zh') or '原生格式'}」，"
                        "不按渔获列改写"),
            })

        if turn.ask.kind in ("assess", "run_one") and not turn.fork:
            turn.data = self.steward.inspect(turn.ask)
            turn.log(self.steward.name, "inspect", {
                "ok": turn.data.ok, "items": turn.data.items,
                "blocking": turn.data.blocking, "summary": turn.data.summary,
            })

        turn.plan = self._build_plan(turn, dry_run=dry_run)

        # 点名要跑某个模型：用户说「跑一下 rceattle」就该真的跑起来，
        # 只回一句「它只跑示例数据」等于把话说了却没做事。
        if turn.ask.kind == "run_one" and turn.ask.model_id:
            ex = tools.load_exec().get(turn.ask.model_id) or {}
            schedulable = (ex.get("pool") or "auto") == "auto" and ex.get("kind") != "none"
            if schedulable:
                turn.choice = Choice(
                    ok=True, model_id=turn.ask.model_id,
                    name=(tools.load_registry().get(turn.ask.model_id) or {}).get("name"),
                    why="按用户点名运行（不是选型结果）",
                )
                turn.log(self.selector.name, "bypass", {"model_id": turn.ask.model_id,
                                                        "reason": "用户点名"})
                planner.mark(turn.plan, "choose", planner.DONE, "按你点名的模型，不走自动选型")
                if dry_run:
                    planner.mark(turn.plan, "execute", planner.SKIPPED,
                                 "你选了只出计划，没有执行")
                else:
                    turn.outcome = self.runner.execute(turn.choice, turn.ask, turn.data, turn)
                    planner.mark(turn.plan, "execute",
                                 planner.DONE if turn.outcome.ok else planner.FAILED,
                                 f"{turn.outcome.seconds}s" if turn.outcome.ok
                                 else str(turn.outcome.error)[:160])
                    turn.log(self.runner.name, "execute", {
                        "ok": turn.outcome.ok, "seconds": turn.outcome.seconds,
                        "error": turn.outcome.error, "result_kind": turn.outcome.result_kind,
                    })
            else:
                planner.mark(turn.plan, "choose", planner.FAILED,
                             f"{turn.ask.model_id} 没有可执行入口")

        if turn.ask.kind == "assess" and turn.data and turn.data.ok:
            turn.choice = self.selector.choose(turn.data, turn.ask)
            planner.mark(turn.plan, "choose",
                         planner.DONE if turn.choice.ok else planner.SKIPPED,
                         turn.choice.why or "没有满足条件的模型")
            turn.log(self.selector.name, "choose", {
                "model_id": turn.choice.model_id, "ok": turn.choice.ok, "why": turn.choice.why,
            })
            if turn.choice.ok and dry_run:
                planner.mark(turn.plan, "execute", planner.SKIPPED, "你选了只出计划，没有执行")
            elif turn.choice.ok:
                turn.outcome = self.runner.execute(turn.choice, turn.ask, turn.data, turn)
                planner.mark(turn.plan, "execute",
                             planner.DONE if turn.outcome.ok else planner.FAILED,
                             f"{turn.outcome.seconds}s" if turn.outcome.ok
                             else str(turn.outcome.error)[:160])
                turn.log(self.runner.name, "execute", {
                    "ok": turn.outcome.ok, "seconds": turn.outcome.seconds,
                    "error": turn.outcome.error, "trace_id": turn.outcome.trace_id,
                })
            else:
                planner.mark(turn.plan, "execute", planner.SKIPPED, "没有可执行的模型")

        # 纠错：交到用户手上之前先按确定性规则核一遍。放在 compose 之前，
        # 是因为答复、报表、网页右栏读到的必须是同一份核查结果——
        # 三处各算一遍的话，迟早出现「网页说能用、报告说不能用」。
        try:
            turn.critique = critic.critique(turn, prev=self._last_turn)
            planner.mark(turn.plan, "critique", planner.DONE,
                         turn.critique.get("summary") or "")
            turn.log("纠错", "critique", turn.critique.get("counts"))
        except Exception as exc:            # 核查本身出错，不该把结论一起弄丢
            turn.log("纠错", "critique_failed", str(exc))
            planner.mark(turn.plan, "critique", planner.FAILED, str(exc)[:160])

        turn.reply = self.reporter.compose(turn)
        # 修过就要说修过。放在参数判定之前：先讲「我为你做了什么」，
        # 再讲「你说的参数用没用上」，顺序反了读起来像在找借口。
        try:
            reps = list(getattr(turn.outcome, "repairs", None) or [])
            if reps:
                ok_ones = [r for r in reps if r.get("done")]
                bad_ones = [r for r in reps if not r.get("done")]
                bits: list[str] = []
                if ok_ones:
                    bits.append("这次跑之前先修了一步：" + "；".join(
                        f"{r.get('why')}，{r.get('action')}，{r.get('note')}（{r.get('seconds')}s）"
                        for r in ok_ones))
                if bad_ones:
                    bits.append("有个问题试着修了但没修成：" + "；".join(
                        f"{r.get('why')} → {r.get('note')}" for r in bad_ones))
                if bits:
                    turn.reply += "\n\n" + "\n".join(bits)
        except Exception as exc:
            turn.log("汇报", "repair_note_failed", str(exc))
        # 参数判定：用户说了要设什么，收下就回显、拒掉就给理由。
        # 判定放在 compose 之后统一追加，所有分支（点名跑/自动选型/没跑成）
        # 都覆盖到——任何一个分支静默丢参数，用户都会以为系统听懂了。
        try:
            from agent import param_gate
            kept = {k: v for k, v in (turn.ask.params or {}).items()
                    if k not in ("data_dir", "question", "model_id", "model")}
            decisions = param_gate.judge(
                turn.ask.model_id, kept,
                dropped=getattr(turn, "dropped_params", None) or {})
            # 只回显**这一轮用户口述**的参数。跨轮继承的那几个每轮都打字，
            # 三句话之后满屏都是「已按你说的 M=0.2 跑」，反而看不清答复。
            spoken = turn.spoken_params
            # param_set 轮压根没跑，Reporter 已经说了「记住了」。再写一句
            # 「已按你说的跑」就是撒谎——用户会以为那组数已经重算过。
            if turn.ask.kind != "param_set":
                for k, v in kept.items():
                    # 没定模型时的 dropped 只是「暂存」，不是「拒绝」，照常回显。
                    if (k in spoken and k in (turn.ask.params or {})
                            and (not turn.ask.model_id
                                 or k not in (getattr(turn, "dropped_params", None) or {}))):
                        decisions.insert(0, {"key": k, "value": v, "status": "accepted"})
            turn.param_decisions = decisions
            note = param_gate.reply_lines(decisions)
            if note:
                turn.reply += "\n\n" + note
        except Exception as exc:
            turn.log("汇报", "param_gate_failed", str(exc))
        # 推断值：用户没给、系统替他推的那些。必须跟答复一起出去，且要显得
        # 比参数判定更「重」——用户口述的参数是他自己的，推断值是我的猜测，
        # 两者的可信度不一样，混在一段里等于把猜测包装成他的设定。
        if turn.assumed:
            try:
                from agent import defaults as _defaults
                g = turn.assumed.get("guessed") or []
                if g:
                    fake = _defaults.Fill()
                    fake.guessed = [_defaults.Guess(**{k: v for k, v in d.items()
                                                       if k in _defaults.Guess.__dataclass_fields__})
                                    for d in g]
                    block = _defaults.reply_lines(fake)
                    if block:
                        turn.reply += "\n\n" + block
            except Exception as exc:
                turn.log("汇报", "assumed_failed", str(exc))
        planner.mark(turn.plan, "report", planner.DONE if turn.reply else planner.FAILED)
        # 问答类意图只有「回答」这一步；mark 找不到步骤时不会新增，所以这里可以无脑打。
        planner.mark(turn.plan, "answer", planner.DONE)
        return self._finish(turn, write_report=write_report)


_DEFAULT: Orchestrator | None = None


def get() -> Orchestrator:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Orchestrator()
    return _DEFAULT
