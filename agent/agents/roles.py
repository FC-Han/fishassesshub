# -*- coding: utf-8 -*-
"""七个角色。每个角色都自己调模型做判断，工具只给事实。

与旧实现最大的区别：这里没有「先体检→再选型→再执行」的固定顺序。
规划智能体看当前状态决定下一步；选型、参数、执行、审核都可以被反复调用，
也可以跳过——比如用户只是问「为什么这个数低」， planner 会直接叫 critic。
"""

from __future__ import annotations

from typing import Any

from agent import needs, shaper, tools
from agent.agents import kb
from agent.agents.base import Agent, State


# --------------------------------------------------------------------------- #
# 规划
# --------------------------------------------------------------------------- #
class Planner(Agent):
    name = "规划"
    role = "决定下一步调用哪个角色，并维护任务清单"
    system = """你是渔业资源评估系统的规划智能体。你不直接算模型，也不直接回答用户，
你负责判断「现在最该做什么」，然后点名一个角色去做。

可用角色（next 只能取这些值）：
  data      数据智能体：认数据形态、评质量、决定要不要预处理
  selector  选型智能体：结合用户要求、数据特征、模型知识库选模型
  param     参数智能体：决定哪些参数能从数据推断、哪些必须问用户、用户说的值合不合理
  executor  执行智能体：真正调用模型，失败时判断是重试、换模型还是问用户
  critic    审核智能体：判断结果能不能引用，回答用户对结果的质疑
  report    报告智能体：把这一轮整理成一份可存档的完整报告（网页/HTML）
  reporter  汇报智能体：把这一轮做了什么、结果是什么讲给用户
  ask_user  信息不足，向用户提一个具体问题
  done      这一轮可以收尾了

判断原则：
1. 用户只是追问上一轮结果（为什么、靠谱吗、用了什么参数）→ critic，不必重跑。
2. 用户给了新数据但还没认过 → data。
3. 数据认完了但没选模型 → selector。
4. 选完模型但参数没定 → param。
5. 参数齐了但还没跑 → executor。
6. 跑完了、审核过了 → reporter（或 done）。
7. 执行失败且执行智能体已判断无法继续 → ask_user 或 reporter。
8. 用户明确要报告、要存档、要导出一份东西（「出一份报告」「存下来」
   「发给我导师范」）→ report；报告写完通常就可以 done——report 里已经
   补齐了给用户的答复，不必再派一次 reporter。
9. 不要重复调用已经完成且没有新信息输入的同一角色。
   特别注意：数据智能体一旦给出 shape 且 quality 不是 blocked，就算完成，
   下一步必须是 selector；不要因为「单位没确认」「预处理没执行」再派一次 data。
   report 也一样：report_path 已有值就不要再派一次。
"""
    schema = """{"thought":"一句话判断","next":"data|selector|param|executor|critic|report|reporter|ask_user|done",
"instruction":"给下一个角色的具体任务","ask":"只有 next=ask_user 时填，向用户问的那一句话","reason":"为什么是这一步"}"""

    def prompt(self, state: State, instruction: str = "") -> str:
        d = kb.digest()
        done = [f"{h['agent']}:{h['action']}" for h in state.history]
        return (
            f"用户这句话：{state.user_text}\n"
            f"附带的文件：{list(state.files) or '无'}\n"
            f"用户已口述的参数：{state.params or '无'}\n"
            f"已经做过的步骤：{done or '还没开始'}\n"
            f"待办：{state.todo or '未列'}\n"
            f"风险：{state.risks or '无'}\n"
            f"知识库概览：{d['n']} 个模型；按数据形态分组 {d['by_shape']}\n"
            f"数据现状：{('已完成' if (state.data or {}).get('_done') else '未完成')}"
            f"{self.facts_only(state.data, 1800) if state.data else '（还没认）'}\n"
            f"选型现状：{self.facts_only(state.selection, 1200) if state.selection else '还没选'}\n"
            f"参数现状：{self.facts_only(state.param_plan, 1200) if state.param_plan else '还没定'}\n"
            f"执行现状：{self.facts_only(state.outcome, 1200) if state.outcome else '还没跑'}\n"
            f"报表现状：{state.report_path or '还没生成'}\n"
            f"当前答复：{(state.answer or '')[:200] or '还没写'}\n"
            f"上一轮记忆：{self.facts_only(state.memory[-2:], 800) if state.memory else '无'}\n"
            f"额外指令：{instruction or '无'}"
        )


# --------------------------------------------------------------------------- #
# 数据
# --------------------------------------------------------------------------- #
class DataAnalyst(Agent):
    name = "数据"
    role = "认数据形态、评质量、决定预处理"
    system = """你是数据智能体，负责判断用户给的表是什么、能不能用、要不要先整理。

你会拿到工具的实测结果（列名、年份范围、行数、体检发现）。基于这些事实回答：
  · shape：数据形态，只能取 catch_series / abundance_index / length_composition /
    age_composition / catch_at_age / geo / directory / query / unknown
  · quality：ok / fixable / blocked
  · preprocess：要做什么整理（只描述动作，不编造整理后的数值）
  · ask：只有形态确实无法判断（unknown）或数据根本不能用（blocked）时，
    才向用户问一句最关键的话

不要因为列名不标准就判 blocked——先看数据本身能不能对上形态。
单位、物种数、是否单船队这类问题不要在这里问：形态明确时先往下走，
由参数智能体判断它是否真的影响所选模型；很多模型对单位不敏感。"""
    schema = """{"shape":"数据形态","quality":"ok|fixable|blocked",
"preprocess":["要做的整理动作"],"ask":"无法判断时问用户的话","reason":"依据"}"""

    def observe(self, state: State) -> dict[str, Any]:
        """工具事实：形态、体检、缺项。这一段完全不经过模型。"""
        fact: dict[str, Any] = {"files": dict(state.files), "shapes": [], "probe": None,
                                "errors": []}
        paths = [p for p in state.files.values() if p]
        for p in paths[:4]:
            try:
                s = shaper.detect(p)
                fact["shapes"].append(s.to_dict())
            except Exception as exc:      # 单个文件认不出，不该中断整轮
                fact["errors"].append(f"{p}: {exc}")
        catch = state.files.get("catch") or state.files.get("csv")
        index = state.files.get("index")
        if catch or index:
            try:
                rep = tools.probe(catch, index)
                # DataReport 的 ok/blocking/warnings 都是属性，不是方法。
                # 写成 rep.ok() 会得到 "'bool' object is not callable"，
                # 数据智能体就只能在「体检失败」上打转、反复问用户。
                fact["probe"] = {
                    "ok": bool(rep.ok), "items": list(getattr(rep, "items", []) or []),
                    "summary": getattr(rep, "summary", ""),
                    "blocking": [str(x) for x in (getattr(rep, "blocking", []) or [])][:5],
                    "warnings": [str(x) for x in (getattr(rep, "warnings", []) or [])][:5],
                    "years": len(getattr(rep, "catch_years", []) or []),
                }
            except Exception as exc:
                fact["errors"].append(f"体检失败: {exc}")
        return fact

    def prompt(self, state: State, instruction: str = "") -> str:
        fact = state.data or {}
        return (f"用户这句话：{state.user_text}\n"
                f"工具实测：{self.facts_only(fact, 5000)}\n"
                f"额外指令：{instruction or '无'}")


# --------------------------------------------------------------------------- #
# 选型
# --------------------------------------------------------------------------- #
class Selector(Agent):
    name = "选型"
    role = "结合用户要求、数据特征与知识库选模型"
    system = """你是模型选型智能体。你要回答的不是「哪个模型最有名」，而是
「对这位用户这份数据、这个问法，哪个模型真的能给出可信结论」。

你会拿到两样东西：
  1. 数据智能体认定的形态与质量；
  2. 知识库检索出的候选卡片，每张卡都写着它吃什么数据、有哪些阻断规则、
     验证到什么程度、有什么已知限制。

选型必须同时满足：
  · 数据形态对得上（这是硬条件，不是加分项）；
  · 用户问的问题它答得了（状态量、参考点、 depletion、MSY、分布……）；
  · 阻断规则没有一条被违反；
  · 结论可信度与验证等级匹配；有保留意见的可以用，但必须说明。

输出里的 evidence 只能引用候选卡里出现过的事实（规则编号、验证等级、
限制原文、数据要求），不许自己补。找不到合适模型时 model_id 留空，
在 ask 里说明缺什么，不要硬选一个。

一个重要区分：缺「数据」与缺「一句话就能给的先验」不是一回事。
如果模型只差一个恢复力档位、耗竭率区间、M 先验或成熟年龄——这些只有用户
能拍板、但一句话就能补——仍然把模型选出来，把缺口写进 missing，让参数
智能体去问；不要因为缺这类先验就把 model_id 留空。留空等于把「问一句就好」
说成「没有模型能做」，用户会以为这份数据白给了。"""
    schema = """{"model_id":"候选里的 model_id，或空字符串","why":"为什么是它，两句话内",
"evidence":["引用候选卡里的规则/限制/验证等级"],"alternatives":[{"model_id":"...","why":"..."}],
"missing":["还缺的输入"],"ask":"没有合适模型时问用户的话","reason":"排除其他候选的关键理由"}"""

    def prompt(self, state: State, instruction: str = "") -> str:
        shape = (state.data or {}).get("shape") or []
        cands = (state.data or {}).get("_candidates") or []
        # 候选在 state 里只存 id（省上下文），检索命中的理由要重新查一次。
        if cands and isinstance(cands[0], str):
            full = {c["model_id"]: c for c in kb.search(state.user_text, top=30)}
            cands = [full.get(x, {"model_id": x, "why_in": []}) for x in cands]
        if not cands:
            q = f"{state.user_text} {' '.join(shape if isinstance(shape, list) else [shape])}"
            cands = kb.search(q, shape=shape if isinstance(shape, list) else [shape], top=8)
            if state.data is not None:
                state.data["_candidates"] = [c["model_id"] for c in cands]
        # 输入形态不匹配的直接不进候选：检索是按「要哪些数据项」匹配的，
        # ss3 要 age_composition、用户正好有一张，于是它会被检索到——但它要的
        # 是一个装着 starter.ss / forecast.ss 的**目录**。放进候选里，模型看到
        # 「形态对得上」就会选，跑到一半才发现吃不下（实测卡在 Bmark_years）。
        # 与其事后拒绝，不如不让它出现。
        from agent import tools
        paths = [p for p in (state.files or {}).values() if isinstance(p, str) and p]
        dropped = [c["model_id"] for c in cands
                   if not tools.form_compatible(c["model_id"], paths)]
        if dropped:
            cands = [c for c in cands if c["model_id"] not in dropped]
            if state.data is not None:
                state.data["_candidates"] = [c["model_id"] for c in cands]
        dropped_note = ""
        if dropped:
            dropped_note = (f"\n已排除（输入形态不合适：它们要一个装着模型输入文件的目录，"
                            f"这一轮给的是 CSV）：{'、'.join(dropped)}\n")
        briefs = "\n\n".join(
            (kb.brief(c["model_id"]) or "") + f"\n（检索命中：{'；'.join(c.get('why_in') or [])}）"
            for c in cands[:8]
        )
        # 这一轮已经试过、诊断没过的模型。不告诉它，它会把同一个模型再选一次
        # ——候选里它本来就是「形态最贴」的那个，模型没有理由自己避开。
        tried = [m for m in (state.tried_models or []) if m]
        retry = ""
        if tried:
            retry = (f"\n已试过且诊断未过的模型（不要再选）：{'、'.join(tried)}"
                     f"\n这次请换另一个能吃同一份数据的候选，并在 why 里说明"
                     f"为什么它更可能有可用结论（更少的假设、更稳的估计）。")
        return (f"用户要求：{state.user_text}\n"
                f"用户想要的问题：{state.question}\n"
                f"数据形态：{shape}\n"
                f"数据质量：{(state.data or {}).get('quality')}（{(state.data or {}).get('reason','')}）\n"
                f"{dropped_note}"
                f"候选卡片：\n{briefs}\n"
                f"{retry}\n"
                f"额外指令：{instruction or '无'}")


# --------------------------------------------------------------------------- #
# 参数
# --------------------------------------------------------------------------- #
class ParamAdvisor(Agent):
    name = "参数"
    role = "决定参数从哪来、该不该问、用户说的值合不合理"
    system = """你是参数智能体。模型需要的每个参数，只有三种合法来源：
  1. 用户已经明确给出（use）；
  2. 能从这份数据可靠算出来，或有公认的经验关系且依据写清楚（infer，必须在
     basis 里写明用哪一列/哪条关系，并且该计算会由工具执行，不是你心算）；
  3. 只能问用户（ask）。

你的任务是逐项判断，不许为了「能跑」而编一个默认值——一个编出来的 M 会一路
传到 B/Bmsy，用户还看不出来。用户口述的值也要判：不在模型声明范围内、
量纲明显不对、与数据矛盾，要指出来并给替代说法，而不是照单全收。

边界：工具已经判断「不缺参数」时，说明模型声明的必填项都齐了，脚本内部
有默认值。此时不要再凭空要求模型声明之外的先验（例如 cmsy 的 startbio），
更不要因此阻塞执行——那会让用户填一份模型根本没收的输入。只有
`missing` 非空，才把对应项放进 ask。"""
    schema = """{"use":{"参数名":值},"infer":{"参数名":{"from":"数据列或关系","basis":"依据"}},
"ask":[{"arg":"--m","zh":"自然死亡系数 M","why":"为什么必须问","how":"用户可以怎么回答"}],
"reject":[{"arg":"--m","value":0.5,"why":"为什么不合理","suggestion":"可以怎么说"}],
"reason":"总体判断"}"""

    def observe(self, state: State) -> dict[str, Any]:
        mid = (state.selection or {}).get("model_id") or ""
        ex = tools.load_exec().get(mid) or {}
        ui = tools.param_ui(ex)
        declared = []
        for it in ui:
            declared.append({k: it.get(k) for k in
                             ("arg", "zh", "required", "default", "choices", "unit")
                             if it.get(k) is not None})
        miss = tools.missing_params(ex, state.params) or []
        # 选型器与参数层必须同一口径。param_ui 的 required 只说「模型声明的必填项」，
        # 而 cmsy 的 r 先验是二选一（resilience / r_range），选型器把它算成
        # 「缺必需数据：恢复力先验」。不在这里对齐，就会出现：参数说齐了 → 执行 →
        # CLI 以「cmsy 不在候选」拒绝 → 执行智能体换模型 → 用户看到莫名换了 openmse。
        gaps: list[dict[str, Any]] = []
        shapes = (state.data or {}).get("shape") or []
        have = {s: None for s in (shapes if isinstance(shapes, list) else [shapes])}
        if mid and have:
            try:
                ch = tools.select(have, [state.question or "status_vs_reference"])
                gaps = [n for f in ch.fillable if f["model_id"] == mid for n in f["needs"]]
            except Exception:
                gaps = []
        return {
            "model": mid,
            "exec_ready": not miss,
            "declared": declared,
            "allowed": sorted(tools.allowed_params(ex)) if mid else [],
            "missing": miss[:8],
            "prior_gaps": gaps[:4],
            "user_given": dict(state.params),
            "data_columns": (state.data or {}).get("columns") or [],
        }

    def prompt(self, state: State, instruction: str = "") -> str:
        fact = state.param_plan or {}
        obs = fact.get("_observed") or {}
        answer = ""
        if state.answer_to:
            # 用户回的往往是「100」「毫米」这种短答，脱离问题看不出在答什么。
            # 把上一轮的问题原文一起给它，它才知道该把这个值填进哪个参数。
            answer = (f"上一轮你问用户的是：{state.answer_to[:300]}\n"
                      f"用户这一轮的回答：{state.user_text}\n"
                      f"如果这句话就是在回答你刚才问的那个参数，把值填进 use；"
                      f"用户已经拍板的值优先采纳，不要用你自己的判断把它否掉，"
                      f"除非它明显超出合理范围（那种情况写进 reject 并说明）。\n")
        return (f"用户要求：{state.user_text}\n"
                f"选中的模型：{obs.get('model')}\n"
                f"模型声明的参数：{self.facts_only(obs.get('declared'), 3000)}\n"
                f"模型接受的参数名：{obs.get('allowed')}\n"
                f"用户已给：{obs.get('user_given')}\n"
                f"工具判断还缺：{self.facts_only(obs.get('missing'), 1500)}\n"
                f"数据里可用的列：{obs.get('data_columns')}\n"
                f"{answer}"
                f"额外指令：{instruction or '无'}")


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #
class Executor(Agent):
    name = "执行"
    role = "调用模型，失败时判断下一步"
    system = """你是执行智能体。模型由工具真正运行；你负责在拿到结果后判断：
  · 成功且诊断通过 → next=ok
  · 跑通但诊断不过 → next=ok（结果由审核智能体决定能不能引用，不归你改）
  · 缺参数/数据不合格 → next=ask，说明要用户补什么
  · 环境或模型自身报错 → next=retry（换参数重试）或 switch（换模型）
  · 同一个错误重试两次仍失败 → stop，不要无限重试

你只能根据工具返回的错误原文判断，不许猜一个原因。"""
    schema = """{"next":"ok|retry|switch|ask|stop","why":"依据错误原文的判断",
"fix":{},"new_model":"next=switch 时填","ask":"next=ask 时问用户的话"}"""

    def prompt(self, state: State, instruction: str = "") -> str:
        out = state.outcome or {}
        return (f"模型：{out.get('model_id')}\n"
                f"是否启动：{out.get('ok')}\n诊断是否通过：{out.get('usable')}\n"
                f"错误原文：{str(out.get('error') or '')[:1500]}\n"
                f"缺的输入：{self.facts_only(out.get('need'), 1200)}\n"
                f"已尝试次数：{sum(1 for h in state.history if h['agent'] == '执行' and h['action'] == 'run')}\n"
                f"额外指令：{instruction or '无'}")


# --------------------------------------------------------------------------- #
# 审核
# --------------------------------------------------------------------------- #
class Critic(Agent):
    name = "审核"
    role = "判断结果能否引用，回答用户对结果的质疑"
    system = """你是审核智能体。工具已经给出确定性诊断（收敛、梯度、参数贴界、
区间、回顾性等）与结果数字；你负责把它们翻译成「这个结论能不能用、为什么」。

规则：
  · 诊断未通过 → 明确说「这些数不能用」，不要替模型圆场；
  · 用户问「为什么这个数低/高」→ 只能用这个模型自己的假设与已知限制解释，
    不许另编一套听起来专业的说法；
  · 用户问「靠谱吗」→ 把限制、区间、验证等级一起摆出来；
  · 不许产生新的数字，只能引用上下文里的数。"""
    schema = """{"usable":true,"verdict":"可用|有保留可用|不可引用",
"why":"关键依据","caveats":["必须一起读的限制"],
"answer":"如果用户在追问，这里是回答；否则空字符串","reason":"判断依据"}"""

    def prompt(self, state: State, instruction: str = "") -> str:
        return (f"用户这句话：{state.user_text}\n"
                f"问题类型：{state.question}\n"
                f"执行结果：{self.facts_only(state.outcome, 3500)}\n"
                f"确定性核查：{self.facts_only(state.critique, 2500)}\n"
                f"选型理由：{self.facts_only(state.selection, 1200)}\n"
                f"额外指令：{instruction or '无'}")


# --------------------------------------------------------------------------- #
# 汇报
# --------------------------------------------------------------------------- #
class Reporter(Agent):
    name = "汇报"
    role = "把这一轮的决策与结果讲成人话"
    system = """你是汇报智能体。把这一轮发生了什么、结论是什么，用用户能懂的话说清楚。

要求：
  · 开头先回答用户最关心的事：跑了没有、结果能不能用、为什么；
  · 说明选了哪个模型、为什么（一句话，引用选型智能体给的依据）；
  · 数字只能引用上下文里工具给出的值，一个都不许自己补；
  · 不写文件路径（报表入口由界面提供），最多说一句「完整报表已经生成」；
  · 不可引用时不要摆关键量，说清楚哪项诊断没过；
  · 可用时必须给 1–2 个关键数（有区间就把区间一起给），不能只写「见报表」——
    用户问的是「我的资源怎么样」，让他去点开网页才看到 B/Bmsy 等于把答案藏起来；
  · 如果这一轮换过模型（步骤里有 retry_alternative），必须说明：先选了谁、
    哪项诊断没过、换成了谁、为什么现在这个能用。用户有权知道结论来自哪个
    模型、以及为什么不是第一个——不说清楚，他会以为系统一开始就选的这个。
  · 这一轮没有真的跑模型时（沿用上一轮结果），不要写成「刚跑完」「重跑了」，
    说「按上一轮的结果」；
  · 如果参数里有系统补齐的（参数补齐那一段非空），用一句话交代来源：
    从你的表里推的，还是按物种从 FishBase 取的。不要写成一串参数值。
    注意：「参数决定」那段说某项缺，而「参数补齐」里有这一项，就是**已经补上了**，
    不要再跟用户说缺——实际送进模型的是补齐后的值。
  · 如果系统整理过用户的表（数据整理那一段非空），必须用一句话说清改了几处、
    最要紧的是哪几处（编码、表头、单位行、排序、千分位），并说明原文件没动、
    模型用的是整理后的那份。用户上传的是一张乱表，却只看到「数据够用」，
    会以为系统没看清他的数据——这一句是让他能复核的唯一入口。
    整理失败时同样要说，别让用户以为数据被悄悄改过。
  · 不要解释调度过程（为什么停在这一步、为什么没再跑一遍），用户问的是结果；
  · 不超过 240 字，不堆术语，不列内部字段名。"""
    schema = """{"reply":"给用户的答复，180 字以内"}"""

    def prompt(self, state: State, instruction: str = "") -> str:
        ran = any(h.get("agent") == "执行" and h.get("action") == "run"
                  for h in state.history)
        # 参数补齐的记录：用户没给、是系统从表里推的或从 FishBase 取的。
        # 不传给汇报，答复里就会把它们当「用户给的参数」——用户改天复核时
        # 找不到自己什么时候填过 Linf=148。
        filled = [h for h in state.history if h.get("action") == "param_defaults"]
        # 换模型的记录：步骤名只写得出「retry_alternative」，写不出「谁换成了谁、
        # 前面那个为什么没过」。汇报要交代这件事，就得把 detail 给它。
        swaps = [h for h in state.history
                 if h.get("action") in ("retry_alternative", "no_alternative")]
        return (f"用户这句话：{state.user_text}\n"
                f"这一轮有没有真的跑模型：{'跑了' if ran else '没有（沿用上一轮结果）'}\n"
                f"知识库概览（事实）：{self.facts_only(state.catalog, 2500)}\n"
                f"执行结果：{self.facts_only(state.outcome, 3000)}\n"
                f"选型：{self.facts_only(state.selection, 1500)}\n"
                f"审核：{self.facts_only(state.critique, 1500)}\n"
                f"参数决定：{self.facts_only(state.param_plan, 1200)}\n"
                f"参数补齐（用户没给、系统推的）："
                f"{self.facts_only(filled[-1].get('detail') if filled else None, 1500)}\n"
                f"数据整理（系统改过用户的表）："
                f"{self.facts_only([{k: r.get(k) for k in ('source', 'role', 'ok', 'n_rows', 'changes', 'blocking')} for r in (state.normalized or [])], 1500)}\n"
                f"换模型记录："
                f"{self.facts_only([{'换下': h['facts'].get('from'), '换上': h['facts'].get('to'), '没过的项': h['facts'].get('failed'), '说明': h['reason']} for h in swaps if isinstance(h.get('facts'), dict)], 1200) if swaps else '这一轮没有换模型'}\n"
                f"这一轮步骤：{[h['agent'] + ':' + h['action'] for h in state.history]}\n"
                f"额外指令：{instruction or '无'}")


# --------------------------------------------------------------------------- #
# 报告
# --------------------------------------------------------------------------- #
class ReportWriter(Agent):
    name = "报告"
    role = "把这一轮整理成一份可存档、可转交的完整报告"
    system = """你是报告智能体。你要交给用户一份能存档、能转给同事或导师复核的报告。
报告里的数字、表格、诊断项都由程序从模型输出写进去，你**一个字都不许自己填数**。

你的产出是这份报告的骨架与口径：
  · 标题：说清这是什么数据、什么模型、回答什么问题，不要「评估报告」四个字了事；
  · 摘要：3 句话以内，第一句必须是「结果能不能用」，第二句是结论本身，
    第三句是关键限制。读者只看摘要也要知道该不该采信；
  · 强调：开头要提醒的事，每条一句短句。诊断没过、区间跨参考点、年份太旧、
    缺关键数据、模型只吃渔获这类事，必须写在这里，不许藏到文末；
  · 章节：这一轮实际走过了哪些环节，哪些值得展开（数据整理、选型依据、
    参数来源、诊断细节、模型限制）。没走过的环节不要写。

严格按事实写：
  · 没跑模型 → 摘要必须直说这一轮没有执行模型，不许写成「评估完成」；
  · 跑通但诊断不过 → 摘要必须写「结论不可引用」，不能只说「已完成分析」；
  · 审核说「有保留可用」→ 不能写成「结果可靠」。
  · 不知道物种、海区、船队时，标题里只写数据与模型，**不要猜**，也不要写「（?）」
    这种占位——宁可标题朴素，也不要在标题里放一个自己都不确定的判断。
宁可写得克制，也不要让读者高估这份结论。"""
    schema = """{"title":"报告标题","summary":"3 句话以内的摘要",
"emphasis":["开头要提醒的事，每条一句短句"],"audience":"复核这份结论的人",
"sections":["data","selection","param","result","critique","collab"],
"reason":"这样组织的依据"}"""

    def prompt(self, state: State, instruction: str = "") -> str:
        return (f"用户这句话：{state.user_text}\n"
                f"这一轮的答复：{state.answer or state.ask or '（还没写）'}\n"
                f"数据：{self.facts_only(state.data, 2000)}\n"
                f"选型：{self.facts_only(state.selection, 1500)}\n"
                f"参数：{self.facts_only(state.param_plan, 1200)}\n"
                f"执行：{self.facts_only(state.outcome, 3000)}\n"
                f"审核：{self.facts_only(state.critique, 2000)}\n"
                f"协作记录：{[h['agent'] + ':' + h['action'] for h in state.history]}\n"
                f"额外指令：{instruction or '无'}")
