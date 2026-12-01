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

import re
import time
from pathlib import Path
from typing import Any

from agent import critic
from agent import detail as detail_mod
from agent import llm, planner, preprocess, scout, tools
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

        p.update(self._extract_params(t))

        # 有文件 = 要做评估，这是最强的信号，优先于关键词。
        # 反过来（先看关键词）会出现「帮你评估这个数据：支持哪些模型」被当成目录查询。
        catch = files.get("catch") or files.get("csv")
        index = files.get("index")
        has_data = bool(catch)

        # 例外：明确说「整理/清洗/标准化」时，用户要的不是评估，是把数据弄干净。
        # 这条必须先于 has_data 判断——否则「帮我整理一下这份表」会直接跑起模型来。
        if has_data and re.search(r"整理|清洗|标准化|规整|预处理|转成\s*csv|格式", t):
            return Ask(kind="clean", catch_path=catch, index_path=index, params=p,
                       rationale="用户要求整理数据格式，不做评估", confidence=0.85)

        # 指定的模型名
        mentioned = self._match_model(t)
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
                    model_id=mentioned, params=p,
                    rationale=(f"你点名了 {mentioned}，它吃的是「{needs_zh}」，"
                               "不是渔获序列，所以不走渔获体检那条路"),
                    confidence=0.9,
                )
            return Ask(
                kind="assess", question=q, catch_path=catch, index_path=index,
                model_id=mentioned, params=p,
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

        return Ask(kind="unclear", rationale="没听出要做什么", confidence=0.0,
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

        m = re.search(r"成熟(?:年龄|年)[^0-9]{0,6}(\d{1,2})", text)
        if m:
            out["agemat"] = int(m.group(1))

        m = re.search(r"(?:耗竭|枯竭|B/?B0)[^0-9]{0,8}(0?\.\d+)\s*[~\-到至]\s*(0?\.\d+)", text)
        if m:
            out["depletion"] = f"{m.group(1)},{m.group(2)}"

        m = re.search(r"r\s*(?:区间|范围)?[^0-9]{0,6}(\d?\.\d+)\s*[~\-到至]\s*(\d?\.\d+)", text)
        if m:
            out["r_range"] = f"{m.group(1)},{m.group(2)}"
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

    def execute(self, choice: Choice, ask: Ask, data: DataReport) -> Outcome:
        if not choice.ok or not choice.model_id:
            return Outcome(ok=False, error="没有可执行的模型")
        ex = tools.load_exec().get(choice.model_id) or {}
        # 目录只交给「输入就是目录」的模型。对渔获 CSV 模型传 data_dir，驱动脚本
        # 会改用目录里的文件、把用户给的那份 CSV 丢在一边——一份无关的评估，
        # 而报告上写的是用户的资源名。
        data_dir = ask.data_dir if tools.input_form(ex) == "directory" else None
        return tools.run(
            choice.model_id,
            catch=ask.catch_path, index=ask.index_path,
            data_dir=data_dir,
            params=ask.params,
            outdir=ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S"),
        )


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
            return ("没太听明白。你可以这样说：\n"
                    "  · 「支持哪些模型」——看能力范围\n"
                    "  · 「这是我的渔获数据，看看资源状态」+ 附 CSV——做评估\n"
                    "  · 「vast 是干什么的」——了解某个模型")

        if ask.kind == "detail":
            d = turn.detail or {}
            return str(d.get("text") or "这一轮没有可回答的细节。")

        if ask.kind == "clean":
            return self._clean_reply(turn)

        if ask.kind == "scan":
            return self._scan_reply(turn)

        if ask.kind == "catalog":
            d = tools.catalog_digest()
            rows = tools.catalog()
            csv_set = tools.csv_capable()
            # ss3 走同一条 CSV 通道，但必须再给一份年龄组成；把它和在「两条 CSV
            # 就能跑」的模型并列，会让人拿着两个文件去跑 SS3 然后卡在缺 age-csv。
            plain = sorted(m for m in csv_set if m != "ss3")
            other = sorted(tools.other_data_capable())
            lines = [
                f"本库登记 {d['total']} 个模型：{d['run_example']} 个实跑通过，"
                f"其中 {d['schedulable']} 个已接入自动调度。",
                "",
                f"· 只要「渔获 CSV（+可选指数 CSV）」就能跑：{'、'.join(plain)} —— {len(plain)} 个",
                f"· 同通道但要额外一份年龄组成：ss3（--age-csv）" if "ss3" in csv_set else "",
                f"· 吃其他形态数据：{'、'.join(other)} —— {len(other)} 个"
                "（体长组成 / SS3 模型目录 / 生态模型配置）",
                f"· 其余 {d['repro_only']} 个是「软件复现」：能证明本库跑得通，"
                "但报告反映的是包内示例数据，不是你的资源",
                # 「只接了 5 个」不是前端偷懒，是数据形态决定的：其余模型要么只发脚本，
                # 要么要目录格式。这句话必须写出来，否则用户会以为网页端是残废版。
                "  —— 想确认某个能不能跑，直接说「跑一下 <模型 id>」，"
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
                # 真跑过就报实况。只有「只跑示例」的结果才需要那句免责——
                # 对吃用户数据的入口说「这是包内示例」，等于把真结论也打了折。
                lines = [f"{ask.model_id} 跑通了（{out.seconds:.1f} 秒）。"]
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
                return "\n".join(lines)
            if out and not out.ok and out.need:
                # 缺参数不是「模型跑挂了」：它一次都没启动。分开说，否则用户会去
                # 查环境、查数据，而真实原因只是参数栏没填。
                lines = [f"{ask.model_id} 还缺 {len(out.need)} 项输入，先补齐再跑（这次没有启动模型）：", ""]
                for it in out.need:
                    unit = f"，单位 {it['unit']}" if it.get("unit") else ""
                    eg = f"，例如 {it['example']}" if it.get("example") is not None else ""
                    lines.append(f"  · {it.get('zh') or it['arg']}（{it['arg']}{unit}{eg}）")
                de = (tools.load_exec().get(ask.model_id) or {}).get("data_entry") or {}
                if de.get("data_zh"):
                    lines += ["", f"数据它要的是：{de['data_zh']}。"]
                lines += ["", "这些是模型的**输入**而不是输出——本系统不会替你填默认值，"
                              "填了之后报告上的数就是「用假设值堆出来的」，而且看不出来。"]
                return "\n".join(lines)
            if out and not out.ok:
                return f"{ask.model_id} 没跑起来：\n  {out.error}\n\n失败原样返回，不包装成「环境问题」。"
            if out is None and self._is_dry_run(turn):
                return (f"只出计划：{ask.model_id} 的入口已确认（{ex.get('kind')}），"
                        "但按你的选择没有执行。去掉「只出计划」就会真跑。")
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
                        f"{extra}\n去掉「只出计划」就会真跑。")
            return (f"选中的 {choice.model_id} 执行失败：\n  {out.error if out else '未知'}\n\n"
                    "失败就是失败，不会换一个模型糊一个能看的数出来。")

        # 跑通 ≠ 结论可用。诊断不合格时**不摆关键量**——把不可引用的数摆在最前面，
        # 等于暗示它们能用。这是这一轮实测踩到的：aspic 在示例数据上四项诊断全败
        # （未收敛 error code=31、R²=-0.066、contrast=0.0004、参数贴边），
        # 流程却报了「关键量 B/Bmsy=1.999」。那个数没有意义。
        if not out.usable:
            head = [
                f"{choice.model_id} 跑完了（{out.seconds:.1f} 秒），但**诊断没通过，这些数不能用**。",
                "",
            ]
            if out.failed_checks:
                head.append("没通过的检查：")
                for f in out.failed_checks:
                    crit = self._clip(str(f.get("criterion") or ""), 90)
                    val = f.get("value")
                    got = ""
                    if isinstance(val, dict):
                        got = "，实测 " + "、".join(f"{k}={v}" for k, v in list(val.items())[:3])
                    elif val is not None:
                        got = f"，实测 {val}"
                    head.append(f"  · {f.get('check')}：{crit}{got}")
                head.append("")
            head.append(
                "所以这里不列关键量——一个未通过诊断的点估计会被当成结论引用，"
                "比不给结果更糟。"
            )
            # 光说「不能用」等于把问题原样丢回去。补上这份数据的实况，
            # 用户才知道下一步是加数据、换问题，还是这批数据本来就不适合定量评估。
            if data is not None and data.summary:
                items_zh = "、".join(tools.ITEM_ZH.get(k, k) for k in data.items) or "仅渔获"
                head.append(f"\n这份数据：{data.summary}，识别到 {len(data.items)} 项"
                            f"（{items_zh}）。")
            alts = [a["model_id"] for a in (choice.alternatives or [])
                    if a["model_id"] != choice.model_id]
            if not alts:
                alts = sorted(tools.csv_capable() - {choice.model_id})
            if alts:
                head.append(f"\n同一条通道上还能试：{'、'.join(alts[:3])}。"
                            "换模型不是为了让结果好看，是为了看结论稳不稳——"
                            "如果换了两三个都过不了诊断，问题多半在数据（序列太短、"
                            "捕捞强度几乎没变化、或指数不反映资源量），不在模型。")
            return "\n".join(head)

        body = [f"用 {choice.model_id} 跑完了（{out.seconds:.1f} 秒）。", ""]
        if out.headline:
            from agent.report_writer import zh_label
            body.append("关键量：")
            for h in out.headline[:4]:
                from agent.report_writer import _unit, fmt as fmt_num
                name = zh_label(h.get("name") or h.get("label"))
                val = fmt_num(h["value"])
                extra = ""
                if h.get("lo") is not None and h.get("hi") is not None:
                    extra = f"（{h['lo']:.3g}–{h['hi']:.3g}）"
                body.append(f"  · {name}: {val} {_unit(h.get('unit'))}".rstrip())
            if len(out.headline) > 4:
                body.append(f"  ……另外 {len(out.headline) - 4} 个量在报表里")
        body += ["", self._limit_note(out, choice)]
        crit = turn.critique or {}
        if crit.get("findings"):
            body += ["", self._critique_reply(crit)]
        return "\n".join(body)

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

        if write_report and turn.ask is not None and turn.ask.kind not in ("detail", "catalog", "explain", "unclear"):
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
                       or (turn.ask is not None and turn.ask.kind in ("assess", "run_one", "clean")
                           and (turn.choice is not None or turn.data is not None
                                or turn.preprocess is not None)))
        if substantive:
            self._last_turn = turn
            self._last_user_text = turn.user_text
            if turn.ask is not None and turn.ask.params:
                keep = {k: v for k, v in turn.ask.params.items() if k in tools.ASSESS_FLAGS}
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
            res = preprocess.normalize(src, outdir, role_hint=role, name=f"{role}.csv")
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
        p = {k: v for k, v in self._last_params.items() if k in tools.ASSESS_FLAGS}
        p.update(params or {})
        # 这三个是编排层参数，不能混进 ask.params 透传给 assess.py
        dry_run = bool(p.pop("dry_run", False))
        forced_model = p.pop("model_id", None)
        forced_q = p.pop("question", None)

        # 细节追问：没给新数据、没给新目录，才走这条。先判这个再判意图，
        # 否则「诊断是什么」会被「关键词里有评估」规则接走，变成又跑一遍模型。
        if not raw_files and not p.get("data_dir"):
            topic = detail_mod.classify(text)
            if topic:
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
        if forced_model:
            turn.ask.model_id = forced_model
            turn.ask.rationale += f"；指定模型 {forced_model}"
        if forced_q:
            turn.ask.question = forced_q
            turn.ask.rationale += f"；指定问题 {forced_q}"
        if inherited and turn.ask.kind in ("assess", "run_one"):
            turn.ask.rationale += "；沿用上一轮的数据文件"
            # 只把「本来在跑渔获 CSV」的轮次改回 assess。点名的若是体长/原生格式
            # 模型，改成 assess 等于把它又推回渔获体检那条路——同一份数据，
            # 上一轮能跑、这一轮报「找不到 catch 列」，用户只会觉得系统在抽风。
            if turn.ask.model_id not in tools.catch_series_capable():
                turn.ask.kind = "run_one"
            else:
                turn.ask.kind = "assess"
        # 没给新目录时，沿用上一轮的目录，让「换成 spict 再跑」这类追问也成立
        if turn.ask.kind == "scan":
            self._last_dir = turn.ask.data_dir
        elif turn.ask.data_dir:
            self._last_dir = turn.ask.data_dir
        # 「换成 wham 再跑」：这一类模型的输入是目录，用户不会再贴一遍路径。
        if (turn.ask.kind == "run_one" and not turn.ask.data_dir
                and self._last_dir and form_named == "directory"):
            turn.ask.data_dir = self._last_dir
            turn.ask.rationale += f"；沿用上一轮的目录 {self._last_dir}"
        turn.log(self.intake.name, "interpret", turn.ask.__dict__)

        # 参数收口：白名单必须按**这个模型的契约**取，不能拿 assess.py 的
        # argparse 名单去套所有模型。之前就是这么写的，后果是 lbspr 的
        # --linf/--mk/--l50/--l95 在这一步被全部丢掉——前端参数区明明填了，
        # 到模型那儿一个都没有，然后脚本报「缺必需参数」。命令行能跑、前端
        # 不能跑，差的就是这一行。
        ex_named = tools.load_exec().get(turn.ask.model_id or "") or {}
        allowed = tools.allowed_params(ex_named) if turn.ask.model_id else set(tools.ASSESS_FLAGS)
        # data_dir 是编排层参数：它已经在 ask.data_dir 里，留在 params 会被
        # 当 CLI 参数透传（argparse 不认识 → 退出码 2，看着像模型挂了）。
        extra = sorted(k for k in turn.ask.params if k not in allowed and k != "data_dir")
        if extra:
            for k in extra:
                turn.ask.params.pop(k, None)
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

        # 格式层面的问题先在这里解决：编码乱、表头前有说明、千分位、倒序、xlsx。
        # 放在体检之前，否则体检只会报「找不到年份列」，而真实原因在文件格式上。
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

        if turn.ask.kind in ("assess", "run_one"):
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
                    turn.outcome = self.runner.execute(turn.choice, turn.ask, turn.data)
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
                turn.outcome = self.runner.execute(turn.choice, turn.ask, turn.data)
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
