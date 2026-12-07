# -*- coding: utf-8 -*-
"""对话入口：命令行与网页。

两种用法都走同一个 Orchestrator，不各写一套逻辑——否则「网页能答、命令行不能答」
这种不一致会变成最难查的 bug。

    python -m agent.chat                          # 交互
    python -m agent.chat "支持哪些模型"            # 单问
    python -m agent.chat --catch c.csv "看看状态"  # 带数据
    python -m agent.chat --serve --port 8765      # 网页

网页端刻意不做的事：
  · 不在服务端保存用户上传的原始数据到长期目录（只写进本轮 run 目录，随 run 清理）；
  · 不把失败包装成「请稍后重试」——失败原因原样返回，包括模型自己报的错；
  · 不隐藏「这一步用了哪个模型、为什么」——每轮都带 steps 回去。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import llm, planner  # noqa: E402
from agent.orchestrator import get as get_orchestrator  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
UPLOADS = ROOT / "agent" / "uploads"


def _utf8_stdio() -> None:
    """把标准流统一成 UTF-8。

    Windows 控制台默认是 cp936，而管道（echo ... | python -m agent.chat）里
    流进来的是 UTF-8 字节。不统一的话，中文指令在第二行开始就会被解成乱码，
    表现为「问了一句，它没反应」——最难查的那种静默失败。
    """
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(sys, name, None)
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass


def _headline_zh(out: Any) -> list[dict[str, Any]]:
    if out is None:
        return []
    try:
        from agent.report_writer import zh_label

        def _one(h: dict[str, Any]) -> dict[str, Any]:
            # 脚本自己写了 name_zh 就用它的：那是模型作者给的口径（「最新年
            # SPR（产卵潜力比）」），比一张全局词表准确。以前这里无条件覆盖，
            # 于是右侧卡片显示的是 SPR_latest、F_over_M_latest 这种变量名。
            if h.get("name_zh"):
                return dict(h)
            return dict(h, name_zh=zh_label(h.get("name") or h.get("label") or ""))
        return [_one(h) for h in (out.headline or [])]
    except Exception:
        return list(out.headline or [])


def _payload(turn) -> dict[str, Any]:
    """一轮对话的对外形状。原始报告单独放，避免把大 JSON 塞进对话气泡。"""
    from agent import trace as tr

    out = turn.outcome
    scan = turn.scan
    plan = turn.plan or []
    dry = any(s.get("id") == "execute" and s.get("status") == "skipped"
              and "只出计划" in str(s.get("note") or "") for s in plan)
    return {
        "reply": turn.reply,
        # 网页有卡片时用短版：同一份文件清单不必「文本一遍 + 卡片一遍」
        "reply_brief": getattr(turn, "reply_brief", "") or None,
        "kind": turn.ask.kind if turn.ask else "unclear",
        "report_url": ("/reports/" + Path(turn.report_path).name) if turn.report_path else None,
        "trace_url": ("/traces/" + Path(turn.trace_path).name) if turn.trace_path else None,
        "model_id": out.model_id if out else (turn.choice.model_id if turn.choice else None),
        "result_kind": out.result_kind if out else None,
        "usable": out.usable if out else None,
        # 关键量补一份中文名：模型给的是 "B/Bmsy at last year" 这种，
        # 终端已经翻译过（zh_label），网页拿到的也该是同一份措辞。
        "headline": _headline_zh(out),
        # 纠错结论：网页右栏与卡片要显示「能不能引用」，否则用户只看到漂亮的数
        "critique": turn.critique,
        # 台账里这个入口自带的保留意见。它有值就说明「这次跑出来的东西大概率
        # 不能引用」——这件事在开跑前就该能看见，而不是等诊断失败才补一句解释。
        "advisory": turn.advisory or None,
        # 用户口述参数的判定：收下/拒掉/为什么。前端要把它做成看得见的卡片，
        # 否则「没照办」只藏在文字答复里，用户以为系统听懂了。
        "param_decisions": getattr(turn, "param_decisions", None) or [],
        "seconds": out.seconds if out else None,
        # 有没有真的执行。网页右栏要区分「选中的模型」与「真跑过的模型」，
        # 只出计划时把候选模型标成已运行，是最容易误导人的一处。
        "executed": bool(out is not None and out.ok),
        "failed_checks": (out.failed_checks if out else [])[:8],
        "error": (out.error if out else None),
        "steps": turn.steps,
        # 计划：这一轮打算做什么、做到哪一步。与 steps 分开——steps 是流水，
        # plan 是意图；用户抱怨「为什么这么久/为什么没跑」时看的是后者。
        "plan": plan,
        "dry_run": dry,
        "question": turn.ask.question if turn.ask else None,
        "run_dir": (out.run_dir or None) if out else None,
        # 侦察与选型的细节放这里，前端用折叠区展示——它们不该抢结论的位置，
        # 但缺了就没法回答「你凭什么这么选」。
        "scan": scan.to_dict() if scan is not None and hasattr(scan, "to_dict") else None,
        "preprocess": turn.preprocess,
        "detail": turn.detail,
        # 数据形态：网页要显示「我把它认成了什么」，否则自动路由看起来像自作主张。
        "shape": (turn.ask.shape if turn.ask else None),
        # 下一步能点的动作。网页渲染成按钮，点一下就是一句话——
        # 让用户照着答复手抄一句指令，抄错一个字符就是另一条链路。
        "next": getattr(turn, "next_actions", None) or [],
        "data": tr._plain(turn.data),
        "choice": tr._plain(turn.choice),
        "llm": llm.status(),
    }


def _payload_state(st) -> dict[str, Any]:
    """智能体模式一轮的对外形状。字段与旧 _payload 对齐，前端不用分叉。"""
    out = st.outcome or {}
    sel = st.selection or {}
    crit = st.critique or {}
    head = out.get("headline") or []
    try:
        from agent.report_writer import zh_label
        head = [dict(h) if h.get("name_zh") else
                dict(h, name_zh=zh_label(h.get("name") or h.get("label") or ""))
                for h in head]
    except Exception:
        pass
    decisions = []
    for r in (st.param_plan or {}).get("reject") or []:
        decisions.append({"key": str(r.get("arg") or "").lstrip("-"),
                          "value": r.get("value"), "status": "rejected",
                          "why": str(r.get("why") or ""),
                          "suggestion": str(r.get("suggestion") or "")})
    for k, v in (st.param_plan or {}).get("use", {}).items():
        decisions.append({"key": k, "value": v, "status": "accepted",
                          "why": "", "suggestion": ""})
    steps = [{"role": h["agent"], "act": h["action"],
              "detail": h.get("facts")} for h in st.history]
    return {
        "reply": st.answer or st.ask or st.failure,
        "kind": "agent",
        # 完整报表：与旧流水线同一个入口，前端「完整报表」按钮读这个字段。
        # 智能体模式以前没有这一项，于是网页上永远没有可点的报告。
        "report_url": ("/reports/" + Path(st.report_path).name) if st.report_path else None,
        "report_title": (st.report or {}).get("title") or None,
        "model_id": sel.get("model_id") or out.get("model_id"),
        "usable": out.get("usable"),
        "headline": head,
        "critique": crit or None,
        "param_decisions": decisions,
        "seconds": out.get("seconds"),
        "executed": bool(out.get("ok")),
        "failed_checks": (out.get("failed_checks") or [])[:8],
        "error": out.get("error"),
        "steps": steps,
        "plan": [{"id": h["agent"], "label": h["agent"], "status": "done",
                  "note": h.get("reason") or ""} for h in st.history],
        "dry_run": False,
        "question": st.question,
        "scan": None,
        "preprocess": None,
        "detail": None,
        "shape": st.data if st.data else None,
        "next": [],
        "data": st.data,
        "choice": ({"model_id": sel.get("model_id"), "why": sel.get("why"),
                    "alternatives": sel.get("alternatives") or []}
                   if sel else None),
        # 多智能体协作记录：谁在什么时候做了什么、依据是什么。
        # 这是与旧流水线最直观的区别，前端单独折叠展示。
        "agents": [{"agent": h["agent"], "action": h["action"],
                    "reason": h.get("reason") or ""} for h in st.history],
        "llm": llm.status(),
    }


def _match_payload(paths: list[str]) -> dict[str, Any]:
    """用户给的这几张表各自是什么、能跑哪些模型、还缺什么。

    这是「选模型」那一步的输入。顺序很重要：先认表、再清点模型要什么，
    而不是先假设用户有一份渔获表、再去筛哪些模型吃它——后者会把
    「要年龄组成的 rceattle」直接筛掉，哪怕用户手里正好有年龄组成。
    """
    from agent import needs as _needs
    from agent import shaper, tools

    cats = {r["model_id"]: r for r in tools.catalog() if r["conclusion"]}
    sv = _needs.survey(paths)
    tables: list[dict[str, Any]] = []
    for p in paths:
        c = _needs.classify(p)
        tables.append({
            "name": Path(p).name,
            "path": p,
            "shape": c["shape"],
            "shape_zh": shaper.SHAPE_ZH.get(c["shape"], c["shape"]),
            "items": [{"key": i, "zh": tools.ITEM_ZH.get(i, i)} for i in c["items"]],
            "why": c["why"],
        })
    raw = [r for r in _needs.match(sv) if r["model_id"] in cats]
    rows = [{
        "model_id": r["model_id"],
        "name": cats[r["model_id"]].get("name") or "",
        "ready": r["ready"],
        "need_zh": "、".join(tools.ITEM_ZH.get(i, i) for i in r["need"]),
        "have_zh": "、".join(tools.ITEM_ZH.get(i, i) for i in r["have"]),
        "missing_zh": _needs.missing_zh(r),
        "missing": r["missing"],
        "coverage": round(r["coverage"], 2),
    } for r in raw]
    return {
        "tables": tables,
        "models": rows,
        "ready": [x["model_id"] for x in rows if x["ready"]],
        "summary": _needs.coverage_zh(raw),
        # 认不出来的表要单独点出来：静默略过等于让用户以为它被用上了。
        "unknown": [t["name"] for t in tables if not t["items"]],
    }


# --------------------------------------------------------------------------- #
# 网页
# --------------------------------------------------------------------------- #
# 每个浏览器标签一个编排器：会话记忆（上一轮的数据文件、上一轮结果）必须隔离，
# 否则两个窗口互相把对方的「上一轮」覆盖掉，追问会答到别人的数据上。
# 上限是硬的：本地工具没有鉴权，不设上限就是一个可以被无限撑大的字典。
_SESSIONS: dict[str, Any] = {}
_SESSION_CAP = 20


class ChatSession:
    """一个浏览器标签 / 一个命令行会话。

    智能体模式是默认路径：规划智能体调度，各角色自己调模型决策。
    `legacy=True` 时才走旧的确定性流水线——它保留给离线环境与既有回归测试，
    不再是产品的主路径。两条路都在这一个会话对象里，记忆不会串。
    """

    def __init__(self) -> None:
        self.memory: list[dict[str, Any]] = []
        self.files: dict[str, str] = {}
        self.params: dict[str, Any] = {}
        self._legacy = None
        # 上一轮的完整状态。追问「为什么这个数低」「把结果出一份报告」要靠它：
        # memory 里只留摘要，够规划智能体判断，不够报表渲染。
        self.last_state: Any = None

    def _legacy_handle(self, text: str, files: dict[str, str] | None,
                       params: dict[str, Any] | None):
        from agent.orchestrator import Orchestrator
        if self._legacy is None:
            self._legacy = Orchestrator()
        return self._legacy.handle(text, files=files, params=params)

    def handle(self, text: str, *, files: dict[str, str] | None = None,
               params: dict[str, Any] | None = None,
               legacy: bool = False) -> dict[str, Any]:
        if legacy:
            return _payload(self._legacy_handle(text, files, params))

        from agent.agents import AgentRuntime

        f = {k: v for k, v in (files or {}).items() if v}
        p = dict(params or {})
        gave_new = bool(f) or bool(p)
        # 没给新文件时沿用上一轮：用户说「用 M 为 0.5」不该再传一次 CSV。
        if not f and self.files:
            f = dict(self.files)
        if f:
            self.files = dict(f)
        self.params.update(p)

        st = AgentRuntime().run(text, files=f, params=self.params,
                                memory=self.memory[-3:],
                                prior=(None if gave_new else self.last_state))
        self.last_state = st
        # 本轮真正采用的参数要记住。用户上一轮答了「恢复力低」，下一轮说
        # 「用 M 为 0.5」时不该再把恢复力问一遍——那是同一份数据、同一个模型，
        # 先验已经定过了。只记模型接受的参数，data_dir 这类入口不进来。
        self.params.update({k: v for k, v in (st.params or {}).items() if k != "dir"})
        # 整理过的表要接上：下一轮若还用原路径，同一份表会被从头再整理一遍，
        # runs/ 下堆出一串同名 catch.csv，而用户以为「上一轮已经弄好了」。
        for _k in ("catch", "index"):
            _v = (st.files or {}).get(_k)
            if _v:
                self.files[_k] = _v
        if st.answer or st.ask:
            self.memory.append({
                "user": text,
                "answer": (st.answer or st.ask)[:600],
                "model": (st.selection or {}).get("model_id"),
                "usable": (st.outcome or {}).get("usable"),
                "headline": (st.outcome or {}).get("headline") or [],
                "failed_checks": (st.outcome or {}).get("failed_checks") or [],
                "diagnostics": (st.outcome or {}).get("diagnostics") or {},
                "selection": st.selection,
            })
            self.memory = self.memory[-3:]
        return _payload_state(st)


def session(sid: str | None) -> ChatSession:
    key = (sid or "default")[:64]
    if key not in _SESSIONS:
        if len(_SESSIONS) >= _SESSION_CAP:
            _SESSIONS.pop(next(iter(_SESSIONS)))
        _SESSIONS[key] = ChatSession()
    return _SESSIONS[key]


def _entry_hint(mid: str, ex: dict[str, Any], is_csv: bool) -> str:
    """模型列表里那行「怎么调它」。

    这里不是装饰：sam 那类吃目录的模型，写成 `python -m agent.chat "跑一下 sam"`
    会让人以为一句话就能跑，而它实际需要先准备好一整套 .dat。
    提示写错比不写更坏——用户会照着做，然后疑惑为什么不行。
    """
    if is_csv:
        return f"python assess.py --model {mid}"
    de = ex.get("data_entry") or {}
    script = de.get("script")
    if script:
        runner = "Rscript" if str(script).endswith(".R") else "python"
        style = de.get("arg_style")
        # 输入是查询串的（fishbase 要物种名），示例命令里得把那个开关写出来，
        # 否则用户照着跑只会得到默认物种的结果。
        q = "".join(f" --{a.replace('_', '-')}=<值>" for a in (de.get("query_args") or []))
        if style == "csv_plus_outdir":
            return f"{runner} {script} <你的输入文件> <输出目录>"
        if style == "prefix_outdir":
            return f"{runner} {script} <你的输入目录> <输出目录>"
        return f"{runner} {script} <输出目录>{q}"
    return f'python -m agent.chat "跑一下 {mid}"'


def _models_payload() -> dict[str, Any]:
    """模型库：哪些能吃用户数据、哪些只跑示例、现在能不能真跑。

    这三件事必须分开给，否则「32 个模型」会被读成「32 个能吃我的数据」。
    """
    from agent import tools

    csv_set = tools.csv_capable()
    other_set = tools.other_data_capable()
    # 有适配器但入口还没接上的，单独标出来。他们的 data_input 非空，
    # 若只看 data_input 就会被标成「能吃你的数据」，点下去却返回 skipped。
    unwired = set(tools.adapter_not_wired())
    all_rows = tools.catalog()
    # 只把「会产出资源结论」的留在这张清单里。框架（flr / mizer）、MSE 工具箱
    # （openmse / ss3sim / ssmse）、数据源（ramlegacy / fishbase）不是拿来跑
    # 你的渔获的：它们的产物是容器、模拟样本、或别人算好的数。把它们挂在
    # 「还没接你的数据」下面，等于承诺「再等等就能用」——而它们永远不会。
    # 台账里仍留着它们的核验记录，只是不再作为候选出现在模型库里。
    toolbox = [r["model_id"] for r in all_rows if not r["conclusion"]]
    rows: list[dict[str, Any]] = []
    for r in all_rows:
        if not r["conclusion"]:
            continue
        mid = r["model_id"]
        ex = tools.load_exec().get(mid) or {}
        can = bool(ex) and (ex.get("pool") or "auto") == "auto" and ex.get("kind") != "none"
        if mid in csv_set and mid != "ss3":
            data_zh = "渔获 CSV（+ 可选指数）"
        elif mid == "ss3":
            data_zh = "渔获 + 指数 + 年龄组成 CSV"
        elif mid in other_set:
            # 有 data_entry 的以它自己声明的说法为准：同一个 data_input
            # （比如 catch_at_age）在 sam 那里是「一整套 ICES .dat」，
            # 写成「渔获年龄矩阵」会让人去找一张根本不存在的表。
            data_zh = ((ex.get("data_entry") or {}).get("data_zh")
                       or "、".join(tools.ITEM_ZH.get(k, k) for k in r["data_input"]))
        elif mid in unwired:
            data_zh = "适配器已就绪，入口待接"
        else:
            # 卡片这一行只放结论，卡住的**原因**单独给（blocked 字段）当悬停说明：
            # 把一整句核验结论塞进一行小字，等于让它在界面上消失。
            data_zh = "只吃包内示例"
        rows.append({
            **r,
            "can_run": bool(can and r["runs"]),
            # 「能吃你的数据」= 现在真能把文件交给它并跑起来，不是「台账里有 data_input」
            "takes_user_data": mid in csv_set or mid in other_set,
            "takes_csv": mid in csv_set,
            "data_zh": data_zh,
            "entry": _entry_hint(mid, ex, mid in csv_set),
            # 参数表单与输入形态一并下发：前端靠它渲染「该填什么」，
            # 以前只给模型名，用户点了指定模型之后仍然只有一个空输入框，
            # 于是 lbspr 这类缺参数就拒绝开跑的模型在网页端等于不可用。
            "blocked": r.get("blocked") or "",
            "param_ui": tools.param_ui(ex),
            "input_form": tools.input_form(ex),
            "required_args": [tools._arg_key(x["arg"]) for x in tools.required_params(ex)],
        })
    rows.sort(key=lambda x: (not x["takes_csv"], not x["can_run"], x["model_id"]))
    return {"rows": rows, "csv": sorted(csv_set), "toolbox": sorted(toolbox),
            # 工具箱单独一份带名字的清单：只给 id 列表的话，前端没法在「指定模型」
            # 里把它列出来，于是 mizer 这类「能跑但不产结论」的东西就彻底消失——
            # 用户看到的是「昨天还在、今天跑不了」，而不是「它属于工具」。
            "toolbox_rows": tools.toolbox_rows(all_rows),
            "total": len(rows),
            "takes_csv": len(csv_set),
            # 「能吃你的数据」比「吃渔获 CSV」更宽：体长组成那一档也算。
            "takes_user_data": sum(1 for x in rows if x["takes_user_data"]),
            "can_run": sum(1 for x in rows if x["can_run"])}


class Handler(BaseHTTPRequestHandler):
    server_version = "FishAssessAgent/0.2"

    def log_message(self, fmt: str, *args: Any) -> None:  # 静音默认访问日志
        return

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, code: int, obj: Any) -> None:
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def do_GET(self) -> None:  # noqa: N802
        p = urlparse(self.path).path
        if p in ("/", "/index.html"):
            f = STATIC / "chat.html"
            if not f.exists():
                self._json(500, {"error": "缺少 agent/static/chat.html"})
                return
            self._send(200, f.read_bytes(), "text/html; charset=utf-8")
            return
        if p == "/api/status":
            from agent import tools
            self._json(200, {"llm": llm.status(), "catalog": tools.catalog_digest()})
            return
        if p == "/api/models":
            self._json(200, _models_payload())
            return
        if p == "/api/questions":
            # 问题词表以 library/selection/dimensions.yaml 为准，不在前端硬编码：
            # 硬编码的副本迟早和选型器漂移，漂移时前端还照样给人选。
            import yaml as _yaml
            try:
                dims = _yaml.safe_load(
                    (ROOT / "library" / "selection" / "dimensions.yaml").read_text(encoding="utf-8"))
                rows = [{"id": q["id"], "label": q.get("label") or q["id"]}
                        for q in (dims.get("questions") or []) if q.get("id")]
            except Exception as exc:
                self._json(500, {"error": f"读不到问题词表：{exc}", "rows": []})
                return
            self._json(200, {"rows": rows})
            return
        if p == "/api/traces":
            from agent import trace as tr
            self._json(200, {"rows": tr.recent(30)})
            return
        if p.startswith("/traces/"):
            # 追溯文件以 JSON 返回，前端折叠区直接渲染
            f = (ROOT / "agent" / "traces") / Path(p).name
            if f.exists() and f.suffix == ".json":
                self._send(200, f.read_bytes(), "application/json; charset=utf-8")
            else:
                self._json(404, {"error": "trace 不存在"})
            return
        if p.startswith("/reports/"):
            f = (ROOT / "agent" / "reports") / Path(p).name
            if f.exists() and f.suffix == ".html":
                self._send(200, f.read_bytes(), "text/html; charset=utf-8")
            else:
                self._json(404, {"error": "报告不存在"})
            return
        self._json(404, {"error": "not found"})

    def _save_one(self, f: dict[str, Any], stamp: str, idx: int) -> str | None:
        """落一个附件。只取 basename，防目录穿越。

        目录用**内容哈希**，不用上传时间戳。加时间戳的好处是绝不重名，坏处是
        同一份表拖两次会变成两条路径，于是追问轮判定「你换了数据」，上一轮
        选好的模型和已定的先验全丢——实测第二轮回一个「低」，它没有接着 cmsy
        跑，而是重新选到 dbsra，再要五个先验。文件身份该由内容决定：内容没变
        就复用同一个文件，内容变了自然落到另一个目录，两份都留着。
        """
        if not isinstance(f, dict) or not (f.get("content") or f.get("b64")):
            return None
        name = Path(str(f.get("name") or f"file{idx}.csv")).name
        if f.get("b64"):
            # Excel 是二进制，按文本传会坏。前端用 base64，这里解回字节。
            import base64
            try:
                data = base64.b64decode(str(f["b64"]))
            except (ValueError, TypeError) as exc:
                raise ValueError(f"{name} 的 base64 解不开：{exc}") from exc
        else:
            data = str(f.get("content")).encode("utf-8")
        import hashlib
        sub = UPLOADS / hashlib.sha1(data).hexdigest()[:12]
        sub.mkdir(parents=True, exist_ok=True)
        # 保留原文件名：这个名字会一路显示到界面上（「20261202-134557-0-catch.csv」
        # 用户认不出那是自己刚拖进去的文件，会怀疑系统拿错了数据）。
        dest = sub / name
        if dest.exists():
            if dest.read_bytes() == data:
                return str(dest)                    # 同一份表，就地复用
            dest = sub / f"{dest.stem}-{idx}{dest.suffix}"
        dest.write_bytes(data)
        return str(dest)

    def _upload(self, body: dict[str, Any], stamp: str) -> dict[str, Any]:
        """把网页/拖拽传来的文件落成本轮临时文件。

        两种传法并存：
          · `files: [{name, content|b64}, ...]` —— 任意多张表，现在的默认；
          · `catch` / `index` / `file`        —— 老的三槽位，保住已有调用方。

        多张表必须都留下来。不同模型要不同的表（rceattle 要年龄组成、vast 要
        带坐标的逐条记录），而旧的字典只有三个槽位，第 3 张会挤进同一个 `file`
        键上互相覆盖——用户以为给了三张，模型只见到一张。

        落盘后再按**内容**（不是文件名）认主表：识别成渔获序列的那份进 `catch`，
        识别成指数的进 `index`，其余留在 `attach` 里供逐模型清点。识别不出来时
        退成「第一张当主表」，这样体长表、年龄表至少还能进形态路由，而不是被
        `has_data = bool(catch)` 判成「没给数据」。
        """
        from agent import needs as _needs

        files: dict[str, Any] = {}
        UPLOADS.mkdir(parents=True, exist_ok=True)
        paths: list[str] = []

        raw = body.get("files")
        if isinstance(raw, list) and raw:
            for i, f in enumerate(raw[:16]):  # 上限只是防误拖整个目录
                p = self._save_one(f, stamp, i)
                if p:
                    paths.append(p)

        for key in ("catch", "index", "file"):
            f = body.get(key)
            if isinstance(f, dict) and (f.get("content") or f.get("b64")):
                p = self._save_one(f, stamp, len(paths))
                if not p:
                    continue
                if key == "file":
                    paths.append(p)
                else:
                    files[key] = p
                    paths.append(p)

        if paths:
            files["attach"] = list(dict.fromkeys(paths))

        # 按内容认主表：先找真正的渔获序列，再退到「第一张」。
        if "catch" not in files and paths:
            pick = None
            for p in paths:
                if "catch_series" in _needs.classify(p)["items"]:
                    pick = p
                    break
            files["catch"] = pick or paths[0]
        if "index" not in files and paths:
            for p in paths:
                if p == files.get("catch"):
                    continue
                if "abundance_index" in _needs.classify(p)["items"]:
                    files["index"] = p
                    break
        return files

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path not in ("/api/chat", "/api/run", "/api/clean", "/api/match"):
            self._json(404, {"error": "not found"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(min(length, 8 * 1024 * 1024))
            body = json.loads(raw.decode("utf-8") or "{}")
        except (ValueError, UnicodeDecodeError) as exc:
            self._json(400, {"error": f"请求体不是合法 JSON: {exc}"})
            return

        stamp = time.strftime("%Y%m%d-%H%M%S")
        try:
            files = self._upload(body, stamp)
        except ValueError as exc:
            self._json(400, {"error": str(exc)})
            return
        text = str(body.get("text") or "").strip()
        params = body.get("params") if isinstance(body.get("params"), dict) else {}
        params = dict(params)
        # 网页上填的数据文件夹：与命令行 --data-dir 等价，交给侦察角色。
        # 只接受本机路径——这个服务默认绑 127.0.0.1，不对外暴露。
        data_dir = body.get("data_dir")
        if isinstance(data_dir, str) and data_dir.strip():
            params["data_dir"] = data_dir.strip()

        if path == "/api/run":
            mid = str(body.get("model_id") or "").strip()
            if not mid:
                self._json(400, {"error": "缺少 model_id"})
                return
            text = text or f"跑一下 {mid}"
            params["model_id"] = mid
        if path == "/api/clean":
            text = text or "整理这份数据"
        if path == "/api/match":
            # 只清点，不跑模型：用户拖进几张表时立刻告诉他「这些表现在能跑谁」，
            # 而不是等他点「发送」、等一轮对话才被告知「数据不合格」。
            paths = list(files.get("attach") or [])
            if not paths:
                self._json(400, {"error": "没有收到文件"})
                return
            try:
                self._json(200, _match_payload(paths))
            except Exception as exc:
                self._json(500, {"error": f"{type(exc).__name__}: {exc}"})
            return

        try:
            o = session(body.get("session") or body.get("session_id"))
            payload = o.handle(text, files=files, params=params,
                               legacy=bool(body.get("legacy")) or _DEFAULT_LEGACY)
            self._json(200, payload)
        except Exception as exc:  # 未预期异常必须原样暴露，不吞
            self._json(500, {"error": f"{type(exc).__name__}: {exc}", "reply":
                             "内部异常，已中止。这类错误通常意味着编排层有 bug，不是数据问题。"})


_DEFAULT_LEGACY = False


def serve(port: int, host: str, *, rules: bool = False) -> int:
    global _DEFAULT_LEGACY
    _DEFAULT_LEGACY = rules
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"对话服务已启动： http://127.0.0.1:{port}/", flush=True)
    print("LLM:", "已接入 " + str(llm.status()["model"]) if llm.available() else "未接入（走规则引擎，功能完整）", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)
    return 0


# --------------------------------------------------------------------------- #
# 命令行
# --------------------------------------------------------------------------- #
def cli(text: str | None, catch: str | None, index: str | None,
        data_dir: str | None = None, params: dict[str, Any] | None = None,
        *, legacy: bool = False) -> int:
    sess = ChatSession()
    files = {"catch": catch, "index": index} if catch else {}
    p = dict(params or {})
    if data_dir:
        p["data_dir"] = data_dir

    def run_one(line: str) -> None:
        payload = sess.handle(line, files=files, params=p, legacy=legacy)
        agents = payload.get("agents") or []
        print()
        if agents:
            # 把协作链打出来：用户能看见「谁做了什么、依据是什么」，
            # 而不是只拿到一句结论。这是智能体模式与流水线最直观的区别。
            print("协作：" + " → ".join(f"{a['agent']}·{a['action']}" for a in agents))
            for a in agents:
                if a.get("reason"):
                    print(f"  · {a['agent']}：{a['reason'][:100]}")
            print()
        print(payload.get("reply") or "")
        if payload.get("report_url"):
            # 命令行没有「点一下」这回事，给绝对路径才能直接打开。
            # 网页那边仍然是 /reports/... 的链接。
            print(f"\n报表：{ROOT / 'agent' / 'reports' / Path(payload['report_url']).name}")
        if payload.get("trace_url"):
            print(f"追溯：{payload['trace_url']}")

    if text:
        run_one(text)
        return 0

    print("模型评估助手。输入 q 退出。")
    print("可以问：「支持哪些模型」「vast 是干什么的」「跑一下 mizer」，")
    print("也可以只说数据在哪：「数据在 D:////项目////蓝鳕，看看资源状态」。")
    print("跑完之后接着问「诊断」「参数」「中间结果」「为什么选它」，都能对上那一轮。")
    while True:
        try:
            line = input("\n> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if line.lower() in {"q", "quit", "exit"}:
            return 0
        if not line:
            continue
        run_one(line)


def show_trace(arg: str) -> int:
    """追溯：列最近几轮，或展开某一轮的全部步骤。"""
    from agent import trace as tr

    if arg in ("recent", "list", ""):
        rows = tr.recent(15)
        if not rows:
            print("还没有留痕记录。跑一轮对话就有了。")
            return 0
        print(f"{'时间':20s} {'类型':8s} {'模型':14s} {'结果':10s} 用户原话")
        for r in rows:
            verdict = ("可用" if r["usable"] else "诊断未过") if r["ok"] else "未执行"
            if r["ok"] is None:
                verdict = "—"
            print(f"{(r['ts'] or '')[:19]:20s} {(r['kind'] or ''):8s} "
                  f"{(r['model'] or '—'):14s} {verdict:10s} {(r['user_text'] or '')[:40]}")
        print(f"\n共 {len(rows)} 条。看单条详情：python -m agent.chat --trace <路径>")
        return 0

    data = tr.load(arg)
    if not data:
        print(f"读不到这个 trace：{arg}")
        return 1
    print(json.dumps(data, ensure_ascii=False, indent=2))
    return 0


def _sweep_cli(args: Any, params: dict[str, Any]) -> int:
    """命令行敏感性扫描：结果直接打表，产物路径也报出来。

    为什么要求点名模型：扫描是「同一个模型换参数重跑」，选型结果不参与。
    自动选型后再扫，扫的可能是另一个模型的另一套参数，比不出来。
    """
    from agent import sweep as _sweep

    model_id = params.get("model")
    if not model_id:
        print("扫描要指定模型：--model cmsy --sweep dep=0.3:0.7")
        print("（扫描是同一个模型换参数重跑，不先定模型没得比）")
        return 2
    try:
        specs = [_sweep.parse_spec(s) for s in args.sweep]
        _sweep.plan(specs, max_runs=args.sweep_max)      # 先试展开，不合格当场说
    except ValueError as exc:
        print(str(exc))
        return 2

    outdir = ROOT / "agent" / "runs" / time.strftime("%Y%m%d-%H%M%S") / "sweep"
    base = {k: v for k, v in params.items() if k != "model"}
    total = len(_sweep.plan(specs, max_runs=args.sweep_max))
    print(f"扫 {model_id}：{total} 组，每组几十秒，预计 {total * 25 // 60 + 1} 分钟。")

    def _progress(i: int, n: int, combo: dict[str, Any], row: dict[str, Any]) -> None:
        tag = "✓" if row["usable"] else ("!" if row["ok"] else "✗")
        print(f"  [{i}/{n}] {combo} {tag} {row['seconds']}s"
              + (f"  {row['error'][:80]}" if not row["ok"] else ""))

    res = _sweep.run(model_id, specs, base_params=base, catch=args.catch,
                     index=args.index, data_dir=args.data_dir,
                     outdir=outdir, timeout_s=900.0, log=_progress)

    keys = [s["key"] for s in specs]
    print("\n" + "  ".join(f"{k:>12s}" for k in keys)
          + "".join(f"{_sweep._short(m):>16s}" for m in res["metrics"]) + "   可用")
    for r in res["rows"]:
        cells = "  ".join(f"{str(r.get(k)):>12s}" for k in keys)
        for m in res["metrics"]:
            v = r["metrics"].get(m)
            cells += f"{('—' if v is None else f'{v:.4g}'):>16s}"
        cells += "   " + ("✓" if r["usable"] else ("!" if r["ok"] else "✗"))
        print(cells)
    print(f"\n{res['n_ok']}/{res['n_runs']} 组跑通，{res['n_usable']} 组诊断通过，"
          f"共 {res['seconds']}s。")
    print("\n" + res["verdict"])
    print("\n这是敏感度，不是推荐值——选一个让诊断最好看的取值报出去，等于用结果反选输入。")
    print(f"\n表：{res['csv']}")
    if res["png"]:
        print(f"图：{res['png']}")
    print(f"页：{res['html']}")
    return 0 if res["n_ok"] else 1


def main() -> int:
    _utf8_stdio()
    ap = argparse.ArgumentParser(description="模型评估多智能体：对话入口")
    ap.add_argument("text", nargs="?", help="一句话提问；留空进入交互模式")
    ap.add_argument("--catch", help="渔获 CSV（也接受 xlsx/tsv，会自动整理）")
    ap.add_argument("--index", help="丰度指数 CSV")
    ap.add_argument("--data-dir", help="数据文件夹：让智能体自己进去找渔获与指数")
    # 下面这几个与 assess.py 同名同义：网页端能点的参数，命令行也得能给，
    # 否则「网页能跑出带先验的结果、命令行不能」会被当成两个产品。
    ap.add_argument("--model", help="强制指定模型，跳过自动选型")
    ap.add_argument("--question", help="要回答的问题 id，默认 status_vs_reference")
    ap.add_argument("--resilience", help="恢复力档位：High/Medium/Low/Very low")
    ap.add_argument("--agemat", type=int, help="成熟年龄（DB-SRA 必填）")
    ap.add_argument("--depletion", help="耗竭率先验区间，如 0.2,0.7")
    ap.add_argument("--m-prior", help="M 先验：中位数,对数标准差，如 0.25,0.4")
    # 物种名不是模型参数：模型不估它。它是「去 FishBase 取 L∞/K/M」的查询串，
    # 用于把 ss3/sporc 那类静默默认的生物学参数换成这个物种的。
    ap.add_argument("--species", metavar="学名",
                    help="物种学名（如 Gadus chalcogrammus），从 FishBase 取 L∞/K/M 补生物学参数")
    ap.add_argument("--dry-run", "--plan", dest="dry_run", action="store_true",
                    help="只出计划与选型，不执行模型")
    ap.add_argument("--clean", action="store_true",
                    help="只整理数据（格式标准化），不做评估")
    # 敏感性扫描：与「调参」分开。它不挑最优值，只把「参数变化时结论怎么动」列出来。
    ap.add_argument("--sweep", action="append", metavar="KEY=LO:HI",
                    help="敏感性扫描，如 --sweep dep=0.3:0.7 或 --sweep resilience=High,Low；"
                         "可给两次（两个参数做笛卡尔积）")
    ap.add_argument("--sweep-max", type=int, default=12,
                    help="扫描组数上限（默认 12，超过先让你收窄而不是闷头跑）")
    ap.add_argument("--rules", action="store_true",
                    help="走旧的确定性流水线（默认走多智能体协作）")
    ap.add_argument("--serve", action="store_true", help="启动网页对话服务")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--llm-check", action="store_true", help="实测 LLM 连通性后退出")
    ap.add_argument("--trace", nargs="?", const="recent",
                    help="查看追痕：不给值=列最近几轮；给路径=看那一轮的全部细节")
    args = ap.parse_args()

    if args.trace:
        return show_trace(args.trace)

    if args.llm_check:
        s = llm.selfcheck()
        print(f"模型：{s['model'] or '未配置'}　地址：{s['base_url'] or '未配置'}")
        print(f"凭据来源：{s['key_source'] or '无'}")
        if s["ok"]:
            print(f"连通正常（{s['latency_ms']} ms），回复：{s['reply']}")
            return 0
        print(f"不通：{s['error']}")
        return 1

    if args.serve:
        return serve(args.port, args.host, rules=args.rules)

    params: dict[str, Any] = {}
    for key in ("model", "question", "resilience", "agemat", "depletion", "m_prior",
                "species"):
        val = getattr(args, key, None)
        if val not in (None, ""):
            params[key] = val
    if args.dry_run:
        params["dry_run"] = True

    text = args.text
    if args.clean:
        text = text or "整理这份数据"
    if args.sweep:
        return _sweep_cli(args, params)
    return cli(text, args.catch, args.index, args.data_dir, params,
               legacy=args.rules)


if __name__ == "__main__":
    raise SystemExit(main())
