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

from agent import llm, tools
from agent.contracts import Ask, Choice, DataReport, Outcome, Turn

ROOT = Path(__file__).resolve().parents[1]

# 问题 id → 人话。选型器要的是 id，用户说的是人话，中间这层不能省。
QUESTION_ALIASES = [
    (re.compile(r"状态|枯竭|资源怎么样|还行吗|B/B|生物量水平"), "status_vs_reference"),
    (re.compile(r"MSY|最大持续|能打多少|产量上限"), "msy"),
    (re.compile(r"过度|捕捞压力|F/F|捕得太狠"), "overfishing"),
    (re.compile(r"趋势|在变好|在变差|下降|恢复(?!力)|rebound"), "trend"),
    (re.compile(r"重建|恢复需要|多久能"), "rebuild"),
]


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

        # 指定的模型名
        mentioned = self._match_model(t)

        if has_data:
            q = self._question(t)
            return Ask(
                kind="assess", question=q, catch_path=catch, index_path=index,
                model_id=mentioned, params=p,
                rationale="用户提供了数据文件，按评估处理"
                          + (f"；提到模型 {mentioned}，只在该模型可用时才采用" if mentioned else ""),
                confidence=0.85 if mentioned else 0.9,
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
        return tools.run(
            choice.model_id,
            catch=ask.catch_path, index=ask.index_path,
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
            ]
            return "\n".join(x for x in lines if x)

        if ask.kind == "explain":
            return self._explain(ask.model_id)

        if ask.kind == "run_one":
            ex = tools.load_exec().get(ask.model_id or "")
            if not ex:
                return f"{ask.model_id} 没有可执行入口。"
            if out and out.ok:
                # 真跑过就报实况，但仍必须说明这批数来自示例数据
                lines = [f"{ask.model_id} 跑通了（{out.seconds:.1f} 秒）。"]
                if out.result_kind == "software_repro":
                    lines.append("注意：这是**包内示例数据**上的结果，不是你数据的评估。"
                                 "它证明的是工程链路通，不是任何真实资源的状况。")
                if out.headline:
                    lines.append("\n它产出的量（示例数据）：")
                    from agent.report_writer import fmt as fmt_num
                    lines += [f"  · {h.get('label')}: {fmt_num(h['value'])}"
                              for h in out.headline[:6]]
                return "\n".join(lines)
            if out and not out.ok:
                return f"{ask.model_id} 没跑起来：\n  {out.error}\n\n失败原样返回，不包装成「环境问题」。"
            if ex.get("repro_only"):
                return (f"{ask.model_id} 只跑包内自带的示例数据（不是你的数据）。"
                        f"{ex.get('note') or ''}\n"
                        "要分析你自己的数据，请把渔获 CSV 一起给我。")
            return f"{ask.model_id} 需要数据才能跑，请提供渔获 CSV。"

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
        return "\n".join(body)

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


class Orchestrator:
    """把五个角色串起来。每步都记进 turn.steps，可回放。"""

    def __init__(self) -> None:
        self.intake = Intake()
        self.steward = DataSteward()
        self.selector = Selector()
        self.runner = Runner()
        self.reporter = Reporter()
        # 会话记忆只记「上一轮用的数据文件」，用于「换成 spict 再跑」这类追问。
        # 不记结论、不记模型——那些每轮都必须由工具重新算，记忆里的数字会过期。
        self._last_files: dict[str, str] = {}

    def handle(self, text: str, files: dict[str, str] | None = None,
               params: dict[str, Any] | None = None,
               write_report: bool = True) -> Turn:
        turn = Turn(user_text=text)

        files = {k: v for k, v in (files or {}).items() if v}
        inherited = False
        if not files and self._last_files:
            files = dict(self._last_files)
            inherited = True
        elif files:
            self._last_files = dict(files)

        turn.ask = self.intake.interpret(text, files, params)
        if inherited and turn.ask.kind in ("assess", "run_one"):
            turn.ask.rationale += "；沿用上一轮的数据文件"
            turn.ask.kind = "assess"
        turn.log(self.intake.name, "interpret", turn.ask.__dict__)

        if turn.ask.kind in ("assess", "run_one"):
            turn.data = self.steward.inspect(turn.ask)
            turn.log(self.steward.name, "inspect", {
                "ok": turn.data.ok, "items": turn.data.items,
                "blocking": turn.data.blocking, "summary": turn.data.summary,
            })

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
                turn.outcome = self.runner.execute(turn.choice, turn.ask, turn.data)
                turn.log(self.runner.name, "execute", {
                    "ok": turn.outcome.ok, "seconds": turn.outcome.seconds,
                    "error": turn.outcome.error, "result_kind": turn.outcome.result_kind,
                })

        if turn.ask.kind == "assess" and turn.data and turn.data.ok:
            turn.choice = self.selector.choose(turn.data, turn.ask)
            turn.log(self.selector.name, "choose", {
                "model_id": turn.choice.model_id, "ok": turn.choice.ok, "why": turn.choice.why,
            })
            if turn.choice.ok:
                turn.outcome = self.runner.execute(turn.choice, turn.ask, turn.data)
                turn.log(self.runner.name, "execute", {
                    "ok": turn.outcome.ok, "seconds": turn.outcome.seconds,
                    "error": turn.outcome.error, "trace_id": turn.outcome.trace_id,
                })

        turn.reply = self.reporter.compose(turn)

        if write_report:
            try:
                from agent.report_writer import write_html
                turn.report_path = str(write_html(turn))
                turn.log(self.reporter.name, "write_report", {"path": turn.report_path})
            except Exception as exc:  # 报表生成失败不该把答复也弄丢
                turn.log(self.reporter.name, "write_report_failed", str(exc))

        return turn


_DEFAULT: Orchestrator | None = None


def get() -> Orchestrator:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Orchestrator()
    return _DEFAULT
