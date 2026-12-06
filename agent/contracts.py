# -*- coding: utf-8 -*-
"""多智能体之间传什么。

为什么要把它单独成一个文件：
  五个角色如果各写各的 dict，很快就会出现「数据管家返回的是 n_years、选型器
  读的是 n_year」这种错。这种错不会报异常，只会让选型器以为「没有渔获数据」，
  然后推荐一个不需要渔获的模型——用户看到的是一个合理但错误的结果。

  所以角色之间只传这里定义的结构，字段名只有一处定义。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Ask:
    """接待角色对用户这句话的理解。不是模拟用户，是把口语转成可执行参数。"""

    kind: str                      # assess | catalog | explain | run_one | scan | unclear
    question: str = ""             # 用户到底想回答哪个问题（评估类）
    catch_path: str | None = None
    index_path: str | None = None
    # 用户只说「数据在 D:\项目\xx」时，这里装那个目录，由数据侦察角色进去找文件。
    # 与 catch_path 分开：目录不代表已经知道哪个文件是渔获。
    data_dir: str | None = None
    model_id: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    rationale: str = ""            # 为什么这么理解——给人复核用
    confidence: float = 0.0
    missing: list[str] = field(default_factory=list)
    # 形态路由的判定（agent/shaper.py 的 Shape.to_dict）。放在 Ask 上而不是
    # 另开一个返回值，是因为它改写了「这份数据该给谁」——那正是 Ask 的语义。
    shape: dict[str, Any] | None = None
    # 主表、指数之外**用户还给了哪些表**。不同模型要不同的表，选型必须看得见
    # 这些文件；只认得一张主表的话，「带了年龄组成的用户」和「只有渔获的用户」
    # 在系统眼里没有区别，于是永远选到只吃渔获的那个。
    extra_files: list[str] = field(default_factory=list)
    # 年龄组成表。单独一个字段而不是塞回 extra_files：脚本类模型的组成表要走
    # `--comp=<路径>`，藏在 extra_files 里等于「收下了但没交给模型」——
    # 上一轮用户抱怨的正是这件事（给了三张，模型只见到一张）。
    comp_path: str | None = None
    # 敏感性扫描请求（agent/sweep.py 的规格字符串，如 "m=0.2:0.6"）。
    # 与 params 分开：params 是「按这组值跑一次」，sweep 是「把这组值挨个跑一遍」。
    # 混在一起会让「M=0.5」被当成扫描范围。
    sweep: list[str] = field(default_factory=list)
    # 「你自己试试参数，看能不能定住」——按 registry 声明的假设空间自己跑
    # （agent/hypothesis.py）。与 sweep 的区别不是措辞：sweep 由用户指定扫哪一轴，
    # 这里由系统决定试哪些轴，用回顾性检验判「能不能经受住」，不是比谁拟合好。
    hypothesis: bool = False
    # 「结论不对，是我们的问题还是模型的问题」——分层归因（agent/attribution.py）。
    # 与上面两个都不同：sweep 量敏感度、hypothesis 试假设，这里**不试也不挑**，
    # 只按「口径 → 传导 → 自洽 → 分辨率」四层取证，给一个责任归属。
    # 单独一个字段是因为它可能一句话都不含「参数/假设」，却明确要判责。
    attribution: bool = False


@dataclass
class DataReport:
    """数据管家看到的实情。"""

    ok: bool = False
    catch_years: list[int] = field(default_factory=list)
    index_years: list[int] = field(default_factory=list)
    catch_span: int = 0
    index_span: int = 0
    blocking: list[str] = field(default_factory=list)   # 阻断项，有就不能跑
    warnings: list[str] = field(default_factory=list)   # 能跑但结论要打折的地方
    items: dict[str, int] = field(default_factory=dict)  # 数据项 → 年数
    summary: str = ""


@dataclass
class Choice:
    """选型角色的判定。"""

    model_id: str | None = None
    name: str | None = None
    why: str = ""
    alternatives: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    # 「只差用户一句话」的候选。与 rejected 分开：rejected 是条件不满足，
    # fillable 是「你告诉我一个数/档位就能跑」。混在一起会让用户以为全都没戏。
    fillable: list[dict[str, Any]] = field(default_factory=list)
    ok: bool = False


@dataclass
class Outcome:
    """执行角色的产出。raw 保留模型原始报告，不做二次加工。

    `ok` 与 `usable` 必须分开，这是本轮最要紧的一处改动：
      ok=true  usable=true   跑通且诊断通过 → 数可以引用
      ok=true  usable=false  跑通但诊断不合格 → **数不能引用**，只是「模型产出了东西」
      ok=false             没跑起来
    把这两件事合成一个布尔值，就会出现「诊断四项全失败的结果被当成关键量展示」——
    实测踩过：aspic 在示例数据上 error code=31、index R²=-0.066、contrast=0.0004，
    四项诊断全不过，但流程报「成功」并列出 B/Bmsy=1.999。那个数没有意义。
    """

    ok: bool = False
    usable: bool = True
    model_id: str = ""
    seconds: float = 0.0
    result_kind: str = ""          # stock_assessment | software_repro
    headline: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    failed_checks: list[dict[str, Any]] = field(default_factory=list)
    # 脚本说的「能用，但有件事你得知道」。与 failed_checks 的区别是致命与否：
    # 比如 nlminb 收敛码 1 = 末期 Hessian 秩亏，点估计照用、标准误不能用。
    # 这类话若只留在模型日志里，用户看到的就只是「诊断通过」，等于替他
    # 抹掉了唯一的保留意见。
    notes: list[str] = field(default_factory=list)
    error: str = ""
    trace_id: str = ""
    # 缺哪些输入才能跑（参数名、中文名、单位、示例值）。空表示不缺。
    # 与 error 分开：error 是「跑了但失败」，need 是「根本没跑，先补这个」。
    # 合成一句话会让用户分不清「模型坏了」和「你少填了一项」。
    need: list[dict[str, Any]] = field(default_factory=list)
    # 这次运行的落盘目录。细节追问（「中间结果在哪」）要按它去列文件；
    # 不记下来就只能重跑一遍才知道产物在哪，等于让用户为一句追问付一次模型时间。
    run_dir: str = ""
    # 自动修复记录（agent/repair.py）：第几次、看到什么错、做了什么、成没成。
    # 为空表示这次没修过。它有值的每一轮，答复都要提一句——「悄悄修好了」
    # 和「没修」一样不可接受，用户有权知道这个数是重跑出来的。
    repairs: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        # 没跑起来，就没有「结果能不能用」这回事。早先 usable 默认 True，
        # 于是「指定的模型不在候选里」这类根本没启动的失败，在界面上会被
        # 渲染成「诊断通过 · 0s」，和同一条消息里的失败原因自相矛盾。
        # 放在契约层而不是每个 return 前手写一遍：散在各处的默认值迟早漏一个。
        if not self.ok:
            self.usable = False


@dataclass
class Turn:
    """一轮对话的完整记录。每一步都能回放，这是「结论可追溯」的落地形式。"""

    user_text: str
    ask: Ask | None = None
    # 数据侦察结果（agent/scout.py 的 ScanResult）。用 Any 是为了让 contracts
    # 不反向依赖 scout——契约层只定义「有这一步」，不定义它内部长什么样。
    scan: Any | None = None
    data: DataReport | None = None
    choice: Choice | None = None
    outcome: Outcome | None = None
    report_path: str | None = None
    trace_path: str | None = None
    reply: str = ""
    # 短版答复：网页有卡片渲染清单时用它，避免「文本列表 + 卡片」重复两遍。
    # 命令行没有卡片，仍用 reply 全文。空字符串表示「没有短版，用 reply」。
    reply_brief: str = ""
    steps: list[dict[str, Any]] = field(default_factory=list)
    # 计划：动手前铺、动手后回填状态。它是「这一轮打算怎么做」的唯一存放处，
    # 与 steps 分开——steps 是流水（做了什么），plan 是意图（打算做什么）。
    plan: list[dict[str, Any]] = field(default_factory=list)
    # 预处理报告：这一轮有没有改过格式、改了哪几处、产物在哪。没预处理就是 None。
    preprocess: dict[str, Any] | None = None
    # 细节追问的回答（结构化），只在 kind=detail 时有值。
    detail: dict[str, Any] | None = None
    # 纠错角色的核查结果（agent/critic.py）：verdict + findings。
    # 它不是「再评价一遍」，是把「这一轮的结论能不能引用、为什么」写死在这一轮里，
    # 让报表、网页、追踪文件读到的是同一份判断。
    critique: dict[str, Any] | None = None
    # 形态路由没定下模型时的岔路口（agent/shaper.py 生成）。
    # 有值时答复要讲「这份数据是什么、谁能吃、差什么」，而不是一句「数据不合格」。
    fork: dict[str, Any] | None = None
    # 下一步能点的动作：[{label, text, model}]。前端渲染成按钮，点一下就是一问，
    # 省掉用户「照着答复抄一句指令」这一步——抄错一个字就是另一条链路。
    next_actions: list[dict[str, Any]] = field(default_factory=list)
    # 这一轮选中的入口自带的保留意见（台账 data_entry.advisory）。
    # 它必须在**开跑之前**就能被答复读到：等跑完再解释「为什么不能用」，
    # 用户已经花了七秒，而且会以为这是这批数据的偶然。
    advisory: str = ""
    # 用户口述参数的判定（agent/param_gate.py）：收下的、拒掉的、为什么。
    # 用户说了参数却没被采纳时必须给理由，不能静默丢——那是「看着像听了，
    # 其实没听」的最隐蔽一类欺骗。
    param_decisions: list[dict[str, Any]] = field(default_factory=list)
    # 这一轮用户亲口说的参数（不含跨轮继承的）。答复要据此说人话：
    # 「已经按你说的 M=0.5 重跑了」——而不是摆一张「参数判定」表。
    spoken_params: dict[str, Any] = field(default_factory=dict)
    # 用户没给、系统替他推的参数（agent/defaults.py 的 Fill.to_dict）。
    # 必须有这个字段：推断值一旦悄悄进了模型，报告上那个数与用户以为的输入
    # 就不是一回事了。答复、报表、trace 三处都要能读到它。
    assumed: dict[str, Any] | None = None

    def log(self, role: str, act: str, detail: Any = None) -> None:
        self.steps.append({"role": role, "act": act, "detail": detail})
