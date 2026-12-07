# -*- coding: utf-8 -*-
"""智能体运行时：规划智能体决定下一步，其余角色各自做决策。

这里刻意不写「体检 → 选型 → 参数 → 执行 → 汇报」的顺序。运行时只做四件事：
  1. 维护共享状态；
  2. 问规划智能体「下一步是谁」；
  3. 调那个角色，把结果写回状态；
  4. 防止死循环、核对数字来源，最后交给汇报。

所以同一套运行时既能处理「跑一下这份数据」，也能处理「为什么这个数低」——
后者会直接被规划智能体派给审核角色，不会又跑一遍模型。
"""

from __future__ import annotations

import dataclasses
import re
import time
from typing import Any

from agent import critic as critic_mod
from agent import tools
from agent.agents import kb
from agent.agents.base import State, available
from agent.agents.roles import (Critic, DataAnalyst, Executor, ParamAdvisor,
                                Planner, Reporter, ReportWriter, Selector)
from agent.contracts import Ask, Choice, Outcome, Turn

MAX_STEPS = 12
# 同一个角色最多被规划智能体调用几次。超过就说明它在原地打转，
# 宁可收尾并说明，也不要让用户等一个无限循环。
MAX_PER_ROLE = 3


def _attach_paths(files: dict[str, Any]) -> list[str]:
    """`attach` 在两条入口上的形状不一样，这里统一成路径列表。

    命令行只挂单张附件（`files["attach"] = "路径"`），网页上传把拖进来的每一张
    都挂上去（`files["attach"] = ["路径1", "路径2"]`）。下游一直只按前一种写，
    于是 `attach[0]` 在上传路径上拿到整个列表，`Path(list)` 直接抛 TypeError，
    用户看到「内部异常，已中止」。两边都能跑才算接上了，所以在这里摊平。
    """
    out: list[str] = []
    for key, val in files.items():
        if key != "attach" and not key.startswith("attach"):
            continue
        if isinstance(val, (list, tuple)):
            out.extend(str(v) for v in val if v)
        elif val:
            out.append(str(val))
    return out


def _comp_path(files: dict[str, Any]) -> str | None:
    """哪份文件该当年龄组成表：显式给的 comp，或者附件里**没被认成主表**的那张。

    `attach` 装的是全部附件，主表也在里头。若直接取第一张，同一份 `year,catch`
    会被当成年龄表再整理一遍，报「年龄组成表需要年龄+数量两列」，报告里就多出
    一条 `normalize_failed`——用户看着自己的干净表被说成整理失败，而系统接着
    按「数据有问题」往下走。
    """
    explicit = files.get("comp")
    if explicit:
        return str(explicit)
    taken = {files.get("catch"), files.get("csv"), files.get("index")}
    for p in _attach_paths(files):
        if p not in taken:
            return p
    return None


def _same_data(mine: dict[str, Any], prior: dict[str, Any]) -> bool:
    """这一轮带的数据和上一轮是不是同一份。

    追问轮能不能接上上一轮，全看这个判断。判错的代价是双向的：说「都换了」
    等于每句追问都从头来一遍（用户已经答过的先验再问一次）；说「没换」则会
    把旧数据的结果按在新数据上。

    不能直接比 dict。`attach` 在两条入口上形状不同（网页传列表、命令行传单值），
    而且会话存上一轮时只留角色键，两边永远不等。所以只比角色键，附件单独按
    集合比：两边都有附件才算「换了附件」，一边没有是入口差异，不是新数据。
    """
    def roles(d: dict[str, Any]) -> dict[str, str]:
        return {str(k): str(v) for k, v in (d or {}).items()
                if k != "attach" and not str(k).startswith("attach")
                and not isinstance(v, (list, tuple, dict))}

    m_role, p_role = roles(mine), roles(prior)
    if not m_role or not p_role:
        return True
    if m_role != p_role:
        return False
    m_at, p_at = set(_attach_paths(mine)), set(_attach_paths(prior))
    if m_at and p_at and m_at != p_at:
        return False
    return True


class AgentRuntime:
    """一条任务的多智能体协作。"""

    def __init__(self, *, timeout: float = 45.0) -> None:
        self.planner = Planner(timeout=timeout)
        self.data_agent = DataAnalyst(timeout=timeout)
        self.selector = Selector(timeout=timeout)
        self.param_agent = ParamAdvisor(timeout=timeout)
        self.executor = Executor(timeout=timeout)
        self.critic = Critic(timeout=timeout)
        self.reporter = Reporter(timeout=timeout)
        self.writer = ReportWriter(timeout=timeout)
        self.timeout = timeout
        self._last: State | None = None

    # ------------------------------------------------------------------ #
    def run(self, text: str, *, files: dict[str, str] | None = None,
            params: dict[str, Any] | None = None,
            memory: list[dict[str, Any]] | None = None,
            prior: State | None = None) -> State:
        p = dict(params or {})
        forced = str(p.pop("model_id", "") or p.pop("model", "") or "").strip()
        # 网页的「数据目录」放在 params 里传进来，但它是文件入口而不是模型参数。
        # 不挪出去，它会被当成 CLI 参数透传，脚本直接退出码 2。
        p.pop("dry_run", None)
        ddir = str(p.pop("data_dir", "") or "").strip()
        f = {k: v for k, v in (files or {}).items() if v}
        if ddir:
            f["dir"] = ddir
        st = State(user_text=text, files=f,
                   params=p, memory=memory or [], catalog=kb.digest())
        if forced:
            # 用户在前端点名了模型：这是他的决定，不再让选型智能体覆盖。
            # 旧实现踩过这个坑——用户选了 cmsy，自动选型却换成了别的。
            st.selection = {"model_id": forced, "why": "用户指定了这个模型",
                            "evidence": [], "alternatives": [],
                            "candidates": [forced], "forced": True}
        if prior is not None:
            if prior.ask and not prior.outcome:
                # 用户这句是在回答上一轮的提问（「恢复力低」），不是新任务。
                # 沿用提问前的数据与选型，但不沿用空结果——否则会答成
                # 「按上一轮结果看…还没有结果」这种自相矛盾的话。
                st.params.update(prior.params or {})
                st.selection = dict(prior.selection or {})
                st.data = dict(prior.data or {})
                # 用户这句是回答参数问题，不是要换模型。打上标记，选型智能体
                # 再被派到时不重新选——实测踩过：答完 Linf 之后模型从 lbb
                # 换成了 lbspr，用户完全没提，追问的参数也对不上了。
                if (st.selection or {}).get("model_id"):
                    st.resumed = True
                    st.resume_kind = "param"
                st.answer_to = str(prior.ask or "")
                st.params.update(_answered_prior(prior.ask, text))
                st.note("规划", "resume_ask", f"接上一轮提问：{str(prior.ask)[:60]}",
                        {"params": st.params})
            else:
                # 用户这一轮没有给新数据、也没有给新参数，问的是「刚才那个结果」。
                # 不接上上一轮的事实，「为什么这个数低」「把结果出一份报告」都会
                # 答成「你还没跑过」——上一轮的结论在内存里，没道理丢掉。
                _recall(st, prior)
        self._last = st

        if not available():
            st.failure = ("智能体需要模型凭据才能决策。请配置 DEEPSEEK_API_KEY，"
                          "或在 config/llm.json 里写 api_key；没配之前不会假装在智能。")
            st.done = True
            return st

        # 每一轮开头都过一遍「这张表模型能不能直接吃」，而不是等规划器派 data。
        # 追问轮（用户答参数）会跳过 data 省一次调用——预处理跟着一起被跳过，
        # 于是模型又拿到原始那份「统计年、渔获量」的表报缺列，用户上一轮明明
        # 已经整理过了。这一步只读表头、不写文件，已经标准的表分文不动。
        self._normalize(st)

        counts: dict[str, int] = {}
        for _ in range(MAX_STEPS):
            plan = self.planner.think(st, "决定下一步")
            nxt = str(plan.get("next") or "").strip()
            why = str(plan.get("reason") or "")
            st.note("规划", "plan", why, {"next": nxt, "thought": plan.get("thought")})

            if nxt in ("done", "ask_user", "reporter"):
                # 只有明确要「问你」时才收在提问上。规划智能体返回 done 时
                # 就算顺手填了 ask 字段，也必须先让汇报智能体把结论说完——
                # 否则用户拿到一句追问，却看不到已经跑出来的结果。
                if nxt == "ask_user":
                    st.ask = _with_swap_note(st, str(plan.get("ask") or "").strip())
                    st.done = True
                    st.note("规划", "ask_user", st.ask)
                    break
                # 答复与报表都齐了还派汇报，只会把同一件事说第二遍——而且用户
                # 看到的最后一句会和报告里的「答复」对不上。done 与 reporter
                # 走同一个判断：报告智能体出报告前已经替用户写好答复了。
                if st.answer and st.report_path:
                    st.note("规划", "skip_reporter", "答复与报表都已完成，不再重复汇报")
                    st.done = True
                    break
                self._report(st, plan.get("instruction") or "")
                break

            # 答复与报表都齐了还派汇报，只会把同一件事说第二遍。
            if nxt == "reporter" and st.answer and st.report_path:
                st.note("规划", "skip_reporter", "答复与报表都已完成，不再重复汇报")
                st.done = True
                break

            counts[nxt] = counts.get(nxt, 0) + 1
            if counts[nxt] > MAX_PER_ROLE:
                st.note("规划", "loop_guard", f"{nxt} 已调用 {counts[nxt]} 次，强制收尾")
                self._report(st, "说明为什么停下来")
                break

            instr = str(plan.get("instruction") or "")
            if nxt == "data":
                self._data(st, instr)
            elif nxt == "selector":
                self._select(st, instr)
            elif nxt == "param":
                self._params(st, instr)
            elif nxt == "executor":
                self._execute(st, instr)
            elif nxt == "critic":
                self._critique(st, instr)
                # 诊断不过且候选里还有别的模型：换一个再跑，别把「不可引用」
                # 当最终答复。这一跳不走规划器，避免它又派一次 critic。
                if self._maybe_retry(st):
                    continue
            elif nxt == "report":
                self._write_report(st, instr)
            else:
                st.note("规划", "unknown_next", f"无法识别的角色：{nxt}")
                self._report(st, "说明这一步没做成")
                break

            if st.done:
                break

        if not st.done:
            st.failure = "这一轮没有在限定步数内收尾（规划智能体一直在换步骤）。"
            st.done = True
            if not st.answer:
                self._report(st, "如实说明没有收尾")
        return st

    # ------------------------------------------------------------------ #
    def _normalize(self, st: State) -> None:
        """过不了体检的表，先自动整理一遍，再交给数据智能体判断。

        为什么要放在 `_data` 之前：legacy 路径（orchestrator._clean）早就在做
        这件事，但这条路径没接。于是数据智能体把病因说得非常准——
        「文件开头有标题/说明行，需先跳过说明行、重新识别表头」——
        说完没有人执行，转头判 blocked 并让用户自己去改表。用户手里那张
        从统计年鉴导出的表本来系统能修，却被退回成「你的数据有问题」。

        触发条件与 legacy 一致：**这份文件自己过不了体检**。能过的一律不动，
        不额外造一份产物让用户分不清该用哪份。

        整理失败也照样记录：失败原因要跟着结论走，不能静默回到原表上跑。
        """
        from pathlib import Path

        from agent import preprocess

        if not st.files:
            return
        outdir = (Path(__file__).resolve().parents[2] / "agent" / "runs"
                  / time.strftime("%Y%m%d-%H%M%S") / "normalized")
        # 组成表也要过这一道。preprocess 早就支持 role="age"（长表解析、
        # 宽表转长表、按年龄排序、跳过同一年多年龄的「重复」检查），但这里
        # 的循环以前只写死 catch/index，于是**唯一一个吃组成表的入口没人管**：
        # 带说明行或中文列名的组成表送进 R 脚本后 pick() 找不到列，脚本里
        # `if (!nrow(comp_tab)) comp_tab <- NULL` 把它静默丢掉，最后报告写
        # 「没有提供年龄组成」——那张表一直在用户手里，是我们自己扔了。
        plan = [("catch", st.files.get("catch") or st.files.get("csv"), "catch"),
                ("index", st.files.get("index"), "index"),
                ("comp", _comp_path(st.files), "age")]
        for key, src, role in plan:
            if not src:
                continue
            # 同一份源文件只整理一次。用记录里的 source 判重，不往 st.files
            # 里塞标记——下游会把 files 的值当路径用，塞个 "1" 进去，
            # 形态识别就会去 open("1")。
            if any(r.get("source") == src for r in st.normalized):
                continue
            # 已经能过体检就一点都别动。判据与 _clean 同源：体检说 ok 就算 ok。
            if self._file_ok(src, role):
                continue
            try:
                res = preprocess.normalize_with_retry(
                    src, outdir, role_hint=role, name=f"{key}.csv")
            except Exception as exc:      # 整理本身崩了，不能连带把这一轮判死
                st.risks.append(f"{Path(src).name} 自动整理出错：{exc}")
                continue
            rec = res.to_dict()
            st.normalized.append(rec)
            if res.ok:
                st.files[key] = res.path
                st.note("数据", "normalize",
                        f"{Path(src).name} 整理成标准表（{len(res.changes)} 处调整）"
                        f"，{res.n_rows} 行 {res.years[0]}–{res.years[1]}", rec)
            else:
                st.note("数据", "normalize_failed",
                        "；".join(rec.get("blocking") or [])[:300], rec)
                st.risks.append(f"{Path(src).name} 自动整理没成功")

    def _file_ok(self, path: str, role: str) -> bool:
        """这份文件能不能直接交给模型：体检通过 **且** 列名已是标准名。

        只判体检是不够的。体检认「统计年」「年份」这类中文列名；模型适配器
        只认 `year, catch`。补上中文别名之后体检放行，整理被跳过，模型拿到
        一份列名是「统计年、渔获量」的表照旧报「找不到年份列」——用户看到
        的是「系统刚检查过说没问题，跑起来又说缺列」。
        """
        from agent import preprocess

        return preprocess.model_ready(path, role)

    def _data(self, st: State, instr: str) -> None:
        # 整理已经在 run() 开头做过（追问轮会跳过 data，绑在这里就会漏）。
        # 这里再调一次是幂等的：同一份源文件只整理一次，见 _normalize 的判重。
        self._normalize(st)
        obs = self.data_agent.observe(st)
        st.data = dict(obs)
        dec = self.data_agent.think(st, instr)
        if dec.get("_error"):
            st.note("数据", "error", dec["_error"])
            st.risks.append("数据智能体没有给出判断")
            return
        shape = str(dec.get("shape") or "unknown")
        # 代码纠偏：一张 `year,age,count` 表既能当「渔获年龄矩阵」也能当「年龄组成」，
        # 单看它分不出来，数据智能体按「更高阶的能力」判成 catch_at_age。但同一批里
        # 已经有总量渔获表时，它只能是组成——总量已经由那张表提供。
        # 判错的代价不是一句提示：选型据此选 ss3（要逐年逐龄渔获），拿组成表去跑，
        # 跑到一半失败；而 rceattle / sporc 正等着这张表当 age_composition。
        # 提示词写「注意区分」挡不住这种按能力排序的偏好，所以在代码里定。
        shape, shape_fix = _settle_shape(shape, st)
        if shape_fix:
            st.note("数据", "shape_fix", shape_fix, {"shape": shape})
        quality = str(dec.get("quality") or "unknown")
        probe = st.data.get("probe") or {}
        # 体检没有阻断项时，质量就是 ok。数据智能体容易因为「单位没确认」
        # 「没做预处理」把 quality 判成 fixable，规划智能体看到 fixable 就又派
        # 一次 data——实测会连续三轮打转。体检通过就等于可用于选型；
        # 单位是否敏感交给参数智能体按模型判断。
        if probe.get("ok") and not probe.get("blocking"):
            quality = "ok"
        # 把形态判定里的列名提到顶层。参数智能体要靠它判断「这份数据里到底
        # 有什么、能不能推出某个参数」；只放在 shapes 里它读不到，于是每份
        # 体长表、年龄组成表都会得到一句「数据列清单为空」，然后反过来向用户
        # 要本来就在文件里的东西。
        cols: list[str] = []
        for s in (st.data.get("shapes") or []):
            for c in (s.get("columns") or []):
                if c and c not in cols:
                    cols.append(c)
        st.data.update({
            "shape": shape,
            "quality": quality,
            "preprocess": dec.get("preprocess") or [],
            "reason": str(dec.get("reason") or ""),
            "_done": True,
        })
        if cols:
            st.data["columns"] = cols
        st.note("数据", "judge", st.data["reason"],
                {"shape": shape, "quality": st.data["quality"]})
        # 只有「认不出形态」或「数据根本不能用」才值得打断用户。
        # 形态已经明确还追问单位/物种，会把本可以继续的流程卡在这里——
        # 单位是否敏感由参数智能体按所选模型判断，不归数据智能体。
        if dec.get("ask") and (shape == "unknown" or st.data["quality"] == "blocked"):
            st.ask = str(dec["ask"])
            st.done = True
        elif dec.get("ask"):
            st.risks.append("数据智能体有疑问但不影响继续：" + str(dec["ask"])[:120])
        if shape == "unknown":
            st.risks.append("数据形态没能认出来")

    def _select(self, st: State, instr: str) -> None:
        if (st.selection or {}).get("forced"):
            st.note("选型", "skip", "用户点名了模型，不覆盖他的选择")
            return
        if st.resumed and (st.selection or {}).get("model_id"):
            st.note("选型", "skip", "这一轮只是在补上一轮的信息"
                                   f"（{st.resume_kind}），沿用已选模型 "
                                   + str(st.selection["model_id"]))
            return
        dec = self.selector.think(st, instr)
        if dec.get("_error"):
            st.note("选型", "error", dec["_error"])
            st.risks.append("选型智能体没有给出判断")
            return
        cands = set((st.data or {}).get("_candidates") or [])
        mid = str(dec.get("model_id") or "").strip()
        # 已经试过且诊断没过的模型不许再选。规划器按形态最贴的那个再选一次
        # 是最自然的反应，但那样只是把同一条死路走第二遍。
        if mid and mid in (st.tried_models or []):
            st.note("选型", "reject_tried", f"{mid} 这一轮已经试过且诊断没过，不再选它")
            st.risks.append(f"选型又选了已试过的 {mid}，已拒绝")
            mid = ""
        if mid and cands and mid not in cands:
            # 模型只能在检索到的候选里选。它自己发明一个没被检索到的 id，
            # 等于把知识库绕过去了——这里直接拒掉，并记录下来。
            st.note("选型", "reject_out_of_candidates", f"{mid} 不在候选 {sorted(cands)}")
            st.risks.append(f"选型给出了候选外的模型 {mid}，已拒绝")
            mid = ""
        if mid and not tools.form_compatible(
                mid, [p for p in (st.files or {}).values() if isinstance(p, str)]):
            # 兜底：候选中已经把形态不匹配的剔掉了（见 roles.Selector.prompt），
            # 这里再拦一次，因为「候选之外不许选」只在候选非空时才生效。
            ex = tools.load_exec().get(mid) or {}
            what = ((ex.get("data_entry") or {}).get("data_zh")
                    or "一个装着模型输入文件的目录")
            st.note("选型", "reject_form",
                    f"{mid} 的用户输入是「{what}」，这一轮给的是 CSV 文件")
            st.risks.append(f"选型选了输入形态不匹配的 {mid}（要目录，给的是 CSV），已拒绝")
            mid = ""
        st.selection = {
            "model_id": mid,
            "why": str(dec.get("why") or ""),
            "evidence": [str(x) for x in (dec.get("evidence") or [])][:6],
            "alternatives": dec.get("alternatives") or [],
            "missing": dec.get("missing") or [],
            "candidates": sorted(cands),
        }
        st.note("选型", "choose", st.selection["why"],
                {"model": mid, "evidence": st.selection["evidence"]})
        if not mid:
            st.ask = str(dec.get("ask") or "这份数据没有匹配到能给出可信结论的模型，"
                                       "你能补充采样方式或想回答的问题吗？")
            st.done = True

    def _params(self, st: State, instr: str) -> None:
        obs = self.param_agent.observe(st)
        st.param_plan = {"_observed": obs}
        dec = self.param_agent.think(st, instr)
        if dec.get("_error"):
            st.note("参数", "error", dec["_error"])
            st.risks.append("参数智能体没有给出判断")
            return
        use = dec.get("use") if isinstance(dec.get("use"), dict) else {}
        # 只接受模型声明过的参数名；其余留在 reject/ask 里说明。
        #
        # 键要先归一化再比：模型把参数写成 `--linf`（照抄 CLI 旗标）是最常见的
        # 输出形式，而白名单里是 `linf`。不做这一步，用户明明给了 Linf=100，
        # 参数也全被丢掉，执行时仍然报「缺 4 项必填」——用户看到的却是
        # 「你已经说了，系统没收到」，这比不问更让人火大。
        allowed = {_key(x) for x in (obs.get("allowed") or [])}
        kept: dict[str, Any] = {}
        dropped: list[dict[str, Any]] = []
        for k, v in use.items():
            nk = _key(k)
            if nk in allowed:
                kept[nk] = v
            else:
                dropped.append({"arg": k, "value": v, "why": "模型不接受这个参数名",
                                "suggestion": ""})
        st.params.update(kept)
        st.param_plan.update({
            "use": kept,
            "infer": dec.get("infer") or {},
            "ask": dec.get("ask") or [],
            "reject": (dec.get("reject") or []) + dropped,
            "reason": str(dec.get("reason") or ""),
        })
        st.note("参数", "decide", st.param_plan["reason"],
                {"use": kept, "ask": st.param_plan["ask"],
                 "exec_ready": obs.get("exec_ready")})
        asks = st.param_plan["ask"]
        # 选型器认「缺先验」，param_ui 却不认——两边打架时先按选型器的口径问清楚。
        # 不问这一句的后果很具体：执行才被 CLI 拒，然后换模型、换到别人头上。
        gaps = [g for g in (obs.get("prior_gaps") or [])
                if str(g.get("param") or "") not in st.params]
        if gaps and not st.done:
            how = "；".join(str(g.get("how") or g.get("param")) for g in gaps[:3])
            st.ask = f"{obs.get('model')} 还差一项只有你能定的先验：{how}"
            st.note("参数", "ask_prior", st.ask)
            st.done = True
            return
        # 工具说「不缺参数」时，模型不能凭想象再要一份先验。实测踩过：
        # cmsy 的 param_ui 是空的、missing 也是空的，参数智能体却坚持要
        # startbio 区间，把一条本可以跑通的链路卡在提问上。
        if asks and (obs.get("missing") or not obs.get("exec_ready", True)):
            # 一次问完，不要一问一答挤牙膏。lbspr 缺 Linf、M/K、L50/L95 三样，
            # 只问第一项的话用户要来回四轮才能出结果——他每轮都得重新组织语言，
            # 而这三项本来一句话就能给全。
            items = asks[:3]
            lines = []
            for a in items:
                label = str(a.get("zh") or a.get("arg") or "参数").strip()
                how = str(a.get("how") or "").strip()
                lines.append(f"· {label}" + (f"：{how}" if how else ""))
            head = str(items[0].get("why") or "还差几项输入").strip()
            tail = f"\n（还有 {len(asks) - 3} 项，先给这几项也行）" if len(asks) > 3 else ""
            st.ask = f"{head}\n这些一次说清就行：\n" + "\n".join(lines) + tail
            st.done = True
        elif asks:
            st.risks.append("参数智能体建议补充，但工具判断参数已齐，继续执行："
                            + "；".join(str(a.get("zh") or a.get("arg")) for a in asks[:3]))

    def _execute(self, st: State, instr: str) -> None:
        mid = (st.selection or {}).get("model_id") or ""
        if not mid:
            st.risks.append("没有选中模型，无法执行")
            return
        files = st.files
        catch = files.get("catch") or files.get("csv")
        index = files.get("index")
        # 整理过的 comp 优先于原始附件：_normalize 把产物写在 files["comp"]，
        # 而原附件还挂在 attach 上。若还按 attach 优先，等于整理完又用回脏表。
        # 附件里的主表本身不算 comp——同一份 `year,catch` 再当年龄表递给模型，
        # 就是「拿渔获当年龄组成」，模型只会报缺列。
        comp = _comp_path(files)
        # 跑之前先把缺的参数补齐。这条链路原来直接把 st.params 交给 tools.run，
        # 于是参数推断（defaults.fill）只有老的单体入口才走——多智能体这条路
        # 遇到 lbspr 缺 Linf、xsa 缺 M 只会报「缺参数」，而参数智能体已经说过
        # exec_ready（它看的是台账的 required，脚本内部默认值不算缺）。
        # 顺带把 species 摘出来：它不是模型参数，是「去 FishBase 取 L∞/K/M」
        # 的查询串，传给适配器会被当成非法参数。
        params = dict(st.params)
        # 参数先进一道闸门：写法归一（`l_inf` → `linf`）、丢掉「用默认值」这类
        # 说明文字。这条链路上原来没有这一步——它只有老的单体入口有，于是
        # 智能体重试时把 `startbio` 传成 `"defaulted"`，脚本收到字面量，
        # 退出码 5，重试一次还是 5，用户看到的是「连续两次跑不出来」。
        from agent import repair as _repair
        params, _fixes = _repair.normalize_params(mid, params)
        if _fixes:
            st.params = dict(params)
            st.note("参数", "param_normalize",
                    "改了 %d 处参数：%s" % (len(_fixes), "、".join(
                        f.get("from", "") for f in _fixes)), {"fixes": _fixes})
        species = str(params.pop("species", "") or "").strip() or None
        try:
            from agent import defaults as _defaults
            ex = tools.load_exec().get(mid) or {}
            f = _defaults.fill(mid, ex, params,
                               [catch, index, comp, files.get("dir")], species=species)
            if f.any:
                params = f.params
                st.params = dict(params)
                st.note("参数", "param_defaults",
                        "补了 %d 项：%s" % (len(f.guessed), "、".join(g.key for g in f.guessed)),
                        f.to_dict())
            elif species and f.notes:
                st.note("参数", "species_unresolved", "；".join(f.notes[:2]))
        except Exception as exc:      # 推断失败不该阻断执行，但要留痕
            st.note("参数", "defaults_error", f"参数推断没跑成：{exc}")
        try:
            out = tools.run(mid, catch=catch, index=index, comp=comp,
                            data_dir=files.get("dir"),
                            params=params, timeout_s=900.0)
        except Exception as exc:          # 工具本身炸了，也要留下原文
            out = Outcome(ok=False, usable=False, model_id=mid,
                          error=f"执行工具异常：{exc}")
        st.outcome = _outcome_dict(out)
        st.note("执行", "run", f"{mid} ok={out.ok} usable={out.usable}",
                {"error": str(out.error or "")[:300], "seconds": out.seconds})

        if out.ok:
            # 跑通之后先做确定性核查，再让执行智能体判断要不要重试。
            self._critique(st, "对刚跑完的结果做确定性核查")
            return

        dec = self.executor.think(st, instr)
        nxt = str(dec.get("next") or "stop")
        st.note("执行", "decide", str(dec.get("why") or ""), {"next": nxt})
        if nxt == "retry":
            fix = dec.get("fix") if isinstance(dec.get("fix"), dict) else {}
            st.params.update(fix)
            st.risks.append(f"按执行智能体的判断重试，改动：{fix}")
        elif nxt == "switch" and dec.get("new_model"):
            old = mid
            st.selection = {**(st.selection or {}),
                            "model_id": str(dec["new_model"]),
                            "why": f"原模型 {old} 执行失败，执行智能体改选它：" + str(dec.get("why") or "")}
            st.risks.append(f"从 {old} 换到 {dec['new_model']}")
        elif nxt == "ask":
            st.ask = str(dec.get("ask") or "执行失败了，需要你补一条信息。")
            st.done = True
        elif nxt == "stop":
            st.risks.append("执行失败且无法自动恢复")

    def _critique(self, st: State, instr: str) -> None:
        # 同一份执行结果只审一次。规划器看到 usable=False 会以为「还没审」，
        # 于是反复派 critic（实测连派 4 次，最后靠 loop_guard 收场），
        # 四次模型调用写下的结论一字不差。这里按结果标识挡掉。
        key = str((st.outcome or {}).get("trace_id") or id(st.outcome))
        if st.critique and st.critiqued == key:
            st.note("审核", "skip", "这份执行结果已经审过，不重复审")
            return
        crit = _deterministic_critique(st)
        st.critique = crit
        dec = self.critic.think(st, instr)
        if dec.get("_error"):
            st.note("审核", "error", dec["_error"])
            st.risks.append("审核智能体没有给出判断，只保留确定性核查")
            st.critiqued = key
            return
        st.critique.update({
            "agent_usable": dec.get("usable"),
            "agent_verdict": str(dec.get("verdict") or ""),
            "agent_why": str(dec.get("why") or ""),
            "caveats": [str(x) for x in (dec.get("caveats") or [])][:5],
            "answer": str(dec.get("answer") or ""),
        })
        st.critiqued = key
        st.note("审核", "verdict", st.critique["agent_why"],
                {"verdict": st.critique["agent_verdict"]})

    def _maybe_retry(self, st: State) -> bool:
        """诊断不过时，换一个候选模型再试一次。

        用户要的是「能跑通、能出结论」，不是「按最精确的匹配硬跑到底」。
        首选模型形态最贴（spict：唯一同时吃渔获+指数的候选）却诊断不过
        （收敛、生产曲线、标准误都没过），这时把「这个数不能引用」当最终
        答复交出去，等于用户给了数据什么也没得到——而候选里就有能吃同类
        数据、结论可用的模型。

        边界全部写死，不交给模型判断：
          · 只在「跑完了、但诊断没过」时降级。崩了、缺参数的，换模型不是解法。
          · 只降一次。降两次就等于「试到某个能出数为止」，那是 p-hacking。
          · 已试过的模型从候选里剔除，选型器看得见（Selector.prompt 会列出来）。
          · 换过谁、为什么换，写进 history——最后必须告诉用户。
        """
        o = st.outcome or {}
        if not o.get("ok") or o.get("usable"):
            return False
        if st.alt_tries >= 1:
            return False
        cur = str((st.selection or {}).get("model_id") or "")
        alts = [str(a.get("model_id")) for a in ((st.selection or {}).get("alternatives") or [])
                if isinstance(a, dict) and a.get("model_id")]
        tried = list(st.tried_models) + ([cur] if cur else [])
        alts = [a for a in dict.fromkeys(alts) if a not in tried]
        if not alts:
            st.note("选型", "no_alternative", "诊断没过，但候选里没有可换的模型")
            return False
        st.tried_models = tried
        st.alt_tries += 1
        cands = list((st.data or {}).get("_candidates") or [])
        st.selection = {
            "model_id": "", "why": "", "evidence": [], "alternatives": [], "missing": [],
            "candidates": cands, "_retry_from": cur, "_retry_to": alts,
        }
        st.param_plan = None
        st.outcome = None
        st.critique = None
        st.critiqued = ""
        st.note("选型", "retry_alternative",
                f"{cur} 诊断没过，改用候选 {'/'.join(alts[:3])} 再试一次",
                {"from": cur, "to": alts[:3],
                 "failed": [c.get("check") for c in (o.get("failed_checks") or [])][:4]})
        return True

    def _write_report(self, st: State, instr: str) -> None:
        """报告智能体：先定这份报告的口径，再由程序把事实渲染成 HTML。

        分工必须这么切：模型决定「标题、摘要、开头提醒什么」，程序决定
        「数字、表格、诊断项写什么」。让模型直接写报告正文，它就会顺手把
        结论润色得比证据更漂亮——那正是这套系统最不该出现的东西。
        """
        if st.report_path:
            st.note("报告", "skip", f"这一轮已经有报表：{st.report_path}")
            return
        # 报告里的「答复」一栏不能空着。规划智能体派报告时常常还没让汇报开口，
        # 这里先补一句人话再落盘——否则用户点开报告，第一屏就缺了结论。
        if not st.answer:
            st.note("汇报", "compose", "出报告前先把这一轮讲清楚")
            self._compose(st, "用两三句话讲清结果与能不能引用")
        dec = self.writer.think(st, instr)
        meta: dict[str, Any] = {}
        if dec.get("_error"):
            st.note("报告", "error", dec["_error"])
            st.risks.append("报告智能体没有给出结构，按事实直接生成报表")
        else:
            meta = {
                "title": str(dec.get("title") or "").strip(),
                "summary": str(dec.get("summary") or "").strip(),
                "emphasis": [str(x) for x in (dec.get("emphasis") or [])],
                "audience": str(dec.get("audience") or "").strip(),
            }
            meta = _clean_meta(st, meta)
            st.report = meta
            st.note("报告", "outline", str(dec.get("reason") or ""),
                    {"title": meta.get("title"), "emphasis": meta.get("emphasis")})
        path = _render_report(st, meta)
        if path:
            st.report_path = str(path)
            st.note("报告", "write", f"报表已生成：{path.name}")
        else:
            st.risks.append("报表没能写成（渲染失败）")

    def _report(self, st: State, instr: str) -> None:
        st.note("汇报", "compose", instr or "把这一轮讲清楚")
        self._compose(st, instr)
        st.done = True
        # 这一轮真的跑过模型才自动落报表。追问轮沿用上一轮结果时不再写一份
        # ——同一个结论生成七八个 HTML，用户反而找不到哪份是最终版。
        ran = any(h.get("agent") == "执行" and h.get("action") == "run" for h in st.history)
        if ran and st.outcome and not st.report_path:
            path = _render_report(st, _plain_meta(st))
            if path:
                st.report_path = str(path)
                st.note("报告", "write", f"报表已生成：{path.name}")

    def _compose(self, st: State, instr: str) -> None:
        """只负责把这一轮讲成人话，不负责收尾。报告要先拿到它再落盘。"""
        dec = self.reporter.think(st, instr)
        if dec.get("_error"):
            st.answer = _safe_reply(st)
            st.note("汇报", "fallback", dec["_error"])
            return
        text = str(dec.get("reply") or "").strip()
        bad = _numbers_not_in(text, st.numeric_whitelist())
        if bad:
            # 汇报里出现了工具没产出的数字：让它带着违规清单重写一次。
            st.note("汇报", "number_guard", f"发现无来源数字：{bad[:6]}")
            again = self.reporter.think(
                st, f"以下数字在工具输出里找不到来源，必须删掉或改写成定性描述：{bad}。"
                    "其余内容保持。")
            text2 = str((again or {}).get("reply") or "").strip()
            if text2 and not _numbers_not_in(text2, st.numeric_whitelist()):
                text = text2
            else:
                text = _safe_reply(st)
        # 卡片上写 1.2499，答复里写 1.24990827，同一屏两个数看着像打架。
        # 只改显示精度，不改值：模型本来也不该给数据撑不起的位数。
        from agent.report_writer import _tidy
        text = _tidy(text or _safe_reply(st))
        st.answer = _note_phrase(_unusable_phrase(text, st), st)


def _note_phrase(text: str, st: State) -> str:
    """判定可用、但模型自己留了保留意见时，答复里必须把它带出来。

    契约层分两级：`why_not` 是「别用」，`notes` 是「能用，但…」。后者最容易被
    吞掉——诊断全过、headline 有数、报表漂亮，唯一那句「标准误不能用」留在
    模型日志里。用户看到一个干净的结果，会以为它没有条件。
    """
    out = st.outcome or {}
    if not out or not out.get("ok") or not out.get("usable"):
        return text
    notes = [str(n).strip() for n in (out.get("notes") or []) if str(n).strip()]
    if not notes:
        return text
    # 已经提到就不用补：避免同一句在正文和结尾各说一遍。
    head = notes[0]
    probe = [p for p in ("Hessian", "标准误", "收敛码", "秩亏") if p in head]
    if probe and any(p in text for p in probe):
        return text
    return (text.rstrip() + "\n\n另外一句得说在前面：" + head)


_UNABLE_WORDS = ("不能用", "不能引用", "不可用", "不可引用")


def _unusable_phrase(text: str, st: State) -> str:
    """判定不可用时，答复里必须有一句「这些数不能用」。

    这条不能交给模型：它是这一轮最重要的结论，措辞却随模型心情变——同一屏上
    详情块写着「这些数不能用」、正文写「结果不能引用」，用户会以为是两件事。
    所以这里只做一件事：没有这句话就补上，有就不动。
    """
    out = st.outcome or {}
    if not out or not out.get("ok") or out.get("usable"):
        return text
    tail = _suggest_search(out)
    if any(w in text for w in _UNABLE_WORDS):
        return text + tail
    return "这些数不能用（诊断没通过，原因见下）。" + text + tail


def _suggest_search(out: dict[str, Any]) -> str:
    """不可用时，如果这个模型有可比较的结构假设，提示可以搜一遍。

    为什么要主动提：搜索的入口是「你自己试试」，用户不知道这句话存在，
    功能等于没有。而「跑不通/定不住」正是该搜的时候——它不是「模型坏了」，
    常常是「换一条结构假设就定住了」。手边就给一句话，比让他自己想怎么问有用。
    """
    mid = str(out.get("model_id") or "")
    if not mid:
        return ""
    try:
        from agent import hypothesis as _hyp, tools

        axes = [a for a in _hyp.axes_from_spec(tools.load_exec().get(mid) or {})
                if a.searchable]
    except Exception:
        return ""
    if not axes:
        return ""
    names = "、".join(a.zh for a in axes[:3])
    return (f"\n\n这个模型有 {len(axes)} 条可比较的结构假设（{names}）。"
            "要不要我按声明的假设空间跑一遍，看有没有一组设定能经受住回顾性检验？"
            "说一句「你自己试试参数」就行；如果一组都过不了，我会直接说定不住、"
            "以及还缺什么。")


# --------------------------------------------------------------------------- #
def _outcome_dict(out: Outcome) -> dict[str, Any]:
    d = dataclasses.asdict(out)
    # raw 可能很大且含模型元信息；给智能体只留关键量，避免它把元信息当结论。
    raw = d.get("raw")
    if isinstance(raw, dict):
        d["raw"] = {k: raw.get(k) for k in ("quantities", "diagnostics", "self_verdict")
                    if k in raw}
    return d


# 诊断项英文名 → 用户能懂的说法。只在交代「为什么换模型」时用，不参与判定。
_CHECK_ZH = {
    "convergence": "没正常收敛", "sd_finite": "标准误非有限",
    "production_curve": "生产曲线形状不合格", "osa_residuals": "残差诊断没过",
    "retrospective": "回顾性偏差超标", "uncertainty": "不确定性区间不合格",
    "initial_values": "结果对初值敏感", "boundary": "参数贴在边界上",
    "fit": "拟合质量不够", "contrast": "数据对比度不足",
}


def _with_swap_note(st: State, text: str) -> str:
    """换过模型又转去问用户时，把来历补在最前面。

    用户上一句还在等结论，这一句直接问参数，读起来像换了话题。交代一句
    「谁先跑过、哪项没过、换成了谁」，他才明白为什么现在要补这个先验。
    这段是代码拼的，不走模型——模型写这段时会把「诊断没过」写成
    「进行了一些调整」。
    """
    if not text or not st.alt_tries:
        return text
    swap = next((h for h in reversed(st.history)
                 if h.get("action") == "retry_alternative"
                 and isinstance(h.get("facts"), dict)), None)
    if not swap:
        return text
    f = swap["facts"]
    failed = "、".join(_CHECK_ZH.get(str(x), str(x))
                      for x in (f.get("failed") or [])[:3])
    to = (f.get("to") or [""])[0]
    head = f"先说一句：{f.get('from') or '首选模型'} 先跑过，"
    head += f"{failed}，已换成 {to}。\n" if failed else f"诊断没过，已换成 {to}。\n"
    return head + text


def _settle_shape(shape: str, st: State) -> tuple[str, str]:
    """形态判定的代码纠偏。返回 (纠偏后的形态, 纠偏理由或空)。

    只纠一种错：把「年龄组成」当成了「渔获年龄矩阵」。两者都是 `year,age,<值>`，
    差别在**值列叫什么**——`year,age,catch` 是渔获按年龄分解（xsa 吃），
    `year,age,n` 是采样计数，只是结构。数据智能体按「更高阶的能力」判前者，
    于是拿一张组成表去当逐年逐龄渔获跑，跑到一半失败
    （实测：ss3 卡在 forecast.ss 的 Bmark_years）。

    判据交给 `needs.survey`，不在两处各写一份列名表。
    """
    try:
        from agent import needs
    except Exception:                     # 认不出就先不要改，别把好判断改坏
        return shape, ""
    if shape != "catch_at_age":
        return shape, ""
    paths = [p for p in (st.files or {}).values() if isinstance(p, str) and p]
    try:
        sv = needs.survey(paths)
    except Exception:
        return shape, ""
    if "catch_at_age" in sv or "age_composition" not in sv:
        return shape, ""
    return "age_composition", (
        "这份 `year,age,<值>` 表的值列是采样计数（n / count），不是渔获量，"
        "按年龄组成用；当成年逐龄渔获会让量级差几个数量级且不报错")


def _deterministic_critique(st: State) -> dict[str, Any]:
    """复用既有核查规则，保证「跑通≠可用」不依赖模型心情。"""
    mid = (st.selection or {}).get("model_id") or ""
    out = st.outcome or {}
    try:
        outcome = Outcome(
            ok=bool(out.get("ok")), usable=bool(out.get("usable")),
            model_id=out.get("model_id") or mid, seconds=float(out.get("seconds") or 0),
            headline=out.get("headline") or [], diagnostics=out.get("diagnostics") or {},
            failed_checks=out.get("failed_checks") or [], error=str(out.get("error") or ""),
            need=out.get("need") or [], raw=out.get("raw") or {},
        )
        ask = Ask(kind="assess", model_id=mid,
                  catch_path=st.files.get("catch") or st.files.get("csv"),
                  index_path=st.files.get("index"))
        turn = Turn(user_text=st.user_text, ask=ask, outcome=outcome,
                    data=_data_report(st), choice=Choice(model_id=mid, ok=True))
        return critic_mod.critique(turn) or {}
    except Exception as exc:
        return {"verdict": "unknown", "summary": f"确定性核查未能完成：{exc}",
                "findings": []}


def _data_report(st: State):
    files = st.files
    try:
        return tools.probe(files.get("catch") or files.get("csv"), files.get("index"))
    except Exception:
        return None


def _numbers_not_in(text: str, allowed: set[str]) -> list[str]:
    """找出汇报里没有工具来源的数字。

    允许的东西：整数年份、模型名里的数字（如 ss3）、单位换算词。
    宁可误报让它重写，也不要让一个编出来的数过关。
    """
    bad: list[str] = []
    vals: list[float] = []
    for s in allowed:
        try:
            vals.append(float(s))
        except ValueError:
            pass
    for tok in re.findall(r"-?\d+(?:\.\d+)?", text or ""):
        if tok in allowed:
            continue
        try:
            v = float(tok)
        except ValueError:
            continue
        if 1900 <= v <= 2100:       # 年份不是估计值
            continue
        # 汇报把 1.24990827 写成 1.25 或 1.2499 不是编造。按相对误差放行，
        # 否则每一条正常摘要都会被判成「无来源数字」，逼它退化成没有数的空话。
        if any(abs(v - a) <= max(1e-9, abs(a) * 1e-2) for a in vals):
            continue
        bad.append(tok)
    return bad


def _headline_sentence(out: dict[str, Any]) -> str:
    """把关键量直接说出来，而不是「见报表」。

    兜底答复以前写「具体数值见报表」——可用户问的就是「我的资源怎么样」，
    把答案藏进网页等于没答。位数统一取 3 位有效数字：与卡片同屏时不会出现
    1.2499 和 1.24990827 两个数看着像打架。
    """
    rows: list[str] = []
    for h in (out.get("headline") or [])[:3]:
        if not isinstance(h, dict):
            continue
        name = h.get("name_zh") or h.get("name") or h.get("label")
        v = h.get("value")
        if not name or v is None:
            continue
        try:
            s = f"{name}={float(v):.3g}"
            lo, hi = h.get("lo"), h.get("hi")
            if lo is not None and hi is not None:
                s += f"（{float(lo):.3g}–{float(hi):.3g}）"
        except (TypeError, ValueError):
            continue
        rows.append(s)
    return ("关键量：" + "、".join(rows) + "。") if rows else ""


def _safe_reply(st: State) -> str:
    """汇报智能体不可用时的保守答复：只陈述状态，不复述任何数字。"""
    mid = (st.selection or {}).get("model_id") or "—"
    out = st.outcome or {}
    crit = st.critique or {}
    if st.ask:
        return st.ask
    if not out:
        return f"这一轮还没跑到执行：选中的是 {mid}。"
    if not out.get("ok"):
        return f"{mid} 没有跑起来：{str(out.get('error') or '未知原因')[:160]}"
    if not out.get("usable"):
        return (f"{mid} 跑完了，但诊断没通过，这些数不能用。"
                f"{crit.get('summary') or ''}")
    return (f"{mid} 跑完了，诊断通过。"
            f"{_headline_sentence(out)}{crit.get('summary') or ''}")


# --------------------------------------------------------------------------- #
# 报表：把 State 翻译成 report_writer 认的那一轮，并落盘
# --------------------------------------------------------------------------- #
def _key(name: Any) -> str:
    """参数名归一到白名单的写法。

    模型常照抄 CLI 旗标（`--linf`），而模型声明里的名字是 `linf`；
    只差两个连字符，参数却会被整条丢掉，执行时仍旧报「缺必填参数」。
    """
    return str(name or "").strip().lstrip("-").replace("-", "_").lower()


# 什么样的追问值得接上上一轮的结果。能力咨询（「支持哪些模型」）不该接：
# 那会把一个清清楚楚的目录问题，答成对上个数据集的评价。
_FOLLOWUP_RE = re.compile(
    r"报告|存档|导出|保存|发给|打印|下载|为什么|凭什么|靠谱|可信|这个数|这些数|"
    r"结果|结论|解释|评价|怎么看|复现|再看")

# 用户明确要换模型/换做法时，这一轮是真新任务，不能按续跑处理——
# 否则「换 spict 试试」会被「沿用上一轮模型」的守卫吃掉。
_SWITCH_RE = re.compile(r"换|改用|试试|另一个|别的模型|重新选", re.I)


def _resume_kind(prior: State, text: str) -> str:
    """判断这句话是「补上一轮」还是「开新任务」。

    返回 "param"（在答上一轮问的参数）、"recall"（在问上一轮的结果）或 ""。

    为什么不能只看关键词：用户答参数时说的是「0.3」「用 100 厘米」「M 给 0.2」，
    没有一个字能命中 _FOLLOWUP_RE。旧实现因此直接不续跑，规划器从零开始派
    数据+选型，模型就被悄悄换掉了——实测同一段对话两次，一次 sporc→sporc，
    另一次 sporc→spict→jabba。

    更可靠的信号是上一轮自己的记录：参数智能体把要问的项写进了
    param_plan["ask"]，那份清单非空就说明系统在等人补参数。
    """
    t = str(text or "").strip()
    if not t:
        return ""
    if _SWITCH_RE.search(t):
        return ""
    asks = (prior.param_plan or {}).get("ask") or []
    follow = bool(_FOLLOWUP_RE.search(t))
    if (asks or prior.ask) and not follow:
        return "param"
    if follow:
        return "recall"
    return ""

# 档位词从「最具体」往「最泛」排：「很低」必须先于「低」命中，
# 否则所有 Very low 都会被读成 Low，先验区间整体上移。
_LEVEL_WORDS = [
    (re.compile(r"很低|极低|非常低|very\s*low", re.I), "Very low"),
    (re.compile(r"低|low", re.I), "Low"),
    (re.compile(r"中等|适中|中|medium", re.I), "Medium"),
    (re.compile(r"高|high", re.I), "High"),
]


def _answered_prior(ask: str, text: str) -> dict[str, Any]:
    """用户只回一个「低」时，把它接回上一轮问的那个先验。

    系统问「恢复力档位：高 / 中 / 低 / 很低」，用户回「低」是最自然的答法。
    不做这层，参数智能体收到的只是一个孤零零的「低」，只能再问一遍。
    """
    if "恢复力" not in str(ask or ""):
        return {}
    t = str(text or "").strip()
    for pat, level in _LEVEL_WORDS:
        if pat.search(t):
            return {"resilience": level}
    return {}


def _recall(st: State, prior: State) -> None:
    """把上一轮的执行事实接进这一轮。"""
    if not (prior and prior.outcome):
        return
    # 这一轮带了与上一轮不同的文件 = 新数据，按新任务处理，允许重新选型。
    # 同一个路径重复传（前端每轮都把已上传的路径带上）不算新文件。
    if not _same_data(st.files, prior.files):
        return
    kind = _resume_kind(prior, st.user_text)
    if not kind:
        return
    psel = (prior.selection or {}).get("model_id")
    mine = (st.selection or {}).get("model_id")
    if mine and psel and mine != psel:
        return
    st.files = st.files or dict(prior.files)
    st.selection = st.selection or prior.selection
    st.data = prior.data
    st.outcome = prior.outcome
    st.critique = prior.critique
    st.param_plan = prior.param_plan
    st.resumed = True
    st.resume_kind = kind
    st.answer_to = str(prior.ask or "")
    detail = ("接着补上一轮问的参数" if kind == "param"
              else "沿用上一轮的执行结果（这一轮没有新数据）")
    st.note("系统", "recall", f"{detail}：{psel or '—'}")


def _as_turn(st: State, reply: str = ""):
    """State → Turn。报表渲染器只认 Turn，转换放在这里，渲染器不感知智能体。"""
    from agent.contracts import Ask, Choice, Outcome, Turn

    mid = str((st.selection or {}).get("model_id") or "")
    out = st.outcome or {}
    outcome = None
    if out:
        outcome = Outcome(
            ok=bool(out.get("ok")), usable=bool(out.get("usable", True)),
            model_id=str(out.get("model_id") or mid),
            seconds=float(out.get("seconds") or 0),
            result_kind=str(out.get("result_kind") or ""),
            headline=list(out.get("headline") or []),
            raw=out.get("raw") if isinstance(out.get("raw"), dict) else {},
            diagnostics=out.get("diagnostics") or {},
            failed_checks=list(out.get("failed_checks") or []),
            error=str(out.get("error") or ""),
            trace_id=str(out.get("trace_id") or ""),
            need=list(out.get("need") or []),
            run_dir=str(out.get("run_dir") or ""),
        )

    choice = None
    if st.selection:
        alt = st.selection.get("alternatives") or []
        rejected = [{"model_id": str(a.get("model_id") or a.get("id") or ""),
                     "reason": str(a.get("reason") or a.get("why") or "")}
                    for a in alt if isinstance(a, dict)]
        choice = Choice(model_id=mid or None, ok=bool(mid),
                        why=str(st.selection.get("why") or ""), rejected=rejected)

    ask = Ask(kind="assess", model_id=mid or None,
              catch_path=st.files.get("catch") or st.files.get("csv"),
              index_path=st.files.get("index"),
              question=st.question)
    return Turn(
        user_text=st.user_text, ask=ask, data=_data_report(st), choice=choice,
        outcome=outcome, critique=st.critique,
        reply=reply or st.answer or st.ask or st.failure,
        steps=[{"role": h.get("agent"), "act": h.get("action"),
                "detail": h.get("facts")} for h in st.history],
    )


def _slug(s: str) -> str:
    return re.sub(r"[^0-9a-zA-Z]+", "-", s).strip("-")[:40] or "run"


def _render_report(st: State, meta: dict[str, Any] | None = None):
    """落一份 HTML 报表。失败不当致命错误——答复已经给用户了，报表是附赠。"""
    from pathlib import Path

    from agent.report_writer import _write_html

    try:
        root = Path(__file__).resolve().parents[2]
        outdir = root / "agent" / "reports"
        outdir.mkdir(parents=True, exist_ok=True)
        from datetime import datetime
        mid = str((st.selection or {}).get("model_id") or "no-model")
        name = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{_slug(mid)}.html"
        return _write_html(_as_turn(st), outdir / name, collab=st.history,
                           meta=meta or {}, param_plan=st.param_plan)
    except Exception as exc:
        st.note("报告", "error", f"报表渲染失败：{exc}")
        return None


def _clean_meta(st: State, meta: dict[str, Any]) -> dict[str, Any]:
    """报告智能体写的文字也要过数字与口径两道关。

    它会顺手把「诊断未通过」写成「已完成分析」——这不是数字问题，是口径问题，
    而口径错了比数字错得更隐蔽：读者不会去核对一句话。
    """
    allow = st.numeric_whitelist()
    meta = dict(meta)
    if not meta.get("title"):
        meta["title"] = _plain_meta(st)["title"]
    if not meta.get("summary") or _numbers_not_in(meta["summary"], allow):
        meta["summary"] = _plain_meta(st)["summary"]
    keep: list[str] = []
    for line in meta.get("emphasis") or []:
        s = str(line).strip()
        if not s or _numbers_not_in(s, allow):
            continue
        keep.append(s)
    crit = st.critique or {}
    if str(crit.get("verdict") or "") == "not_usable" and not any(
            "引用" in x or "不能" in x for x in keep):
        # 审核已经判定不可引用，摘要里却没有一句对应的话：补一条事实。
        keep.insert(0, "诊断未通过，本报告不展示关键量，这些数不能用。")
    meta["emphasis"] = keep[:6]
    return meta


def _plain_meta(st: State) -> dict[str, Any]:
    """不调模型时的报告口径：只用工具已经产出的事实。"""
    from agent import shaper

    mid = str((st.selection or {}).get("model_id") or "")
    shape = str((st.data or {}).get("shape") or "")
    shape_zh = shaper.SHAPE_ZH.get(shape, "")
    bits = [b for b in (shape_zh, mid) if b]
    title = (" · ".join(bits) + " 评估报告") if bits else "这一轮的协作记录"
    crit = st.critique or {}
    out = st.outcome or {}
    em: list[str] = []
    if out and not out.get("ok"):
        em.append("模型没有跑起来，本报告只有失败原因，没有任何结论。")
    elif out and not out.get("usable"):
        em.append("诊断未通过，本报告不展示关键量，这些数不能用。")
    for x in (crit.get("caveats") or [])[:3]:
        s = str(x).strip()
        if s and not _numbers_not_in(s, st.numeric_whitelist()):
            em.append(s)
    for r in st.risks[:3]:
        s = str(r).strip()
        if s:
            em.append(s)
    return {"title": title, "summary": str(crit.get("summary") or ""),
            "emphasis": em, "audience": "复核这份结论的人"}


def run(text: str, *, files: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
        memory: list[dict[str, Any]] | None = None,
        prior: State | None = None) -> State:
    return AgentRuntime().run(text, files=files, params=params,
                              memory=memory, prior=prior)
