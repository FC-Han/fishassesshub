"""把「选型」和「结果」翻译成人话。

这个模块存在的理由：
  前几轮交付能跑出 B/Bmsy=0.933、OFL=37.40 这样的数，但用户拿到数之后仍然
  不知道「所以呢」。选型也一样——终端只打印一行 `✓ spict`，没说为什么是它。

  术语解释不是客套话。这个领域最容易出的错就是把不同语义的数并排放：
  `depletion`（B/B0）和 `B_over_Bmsy`（B/Bmsy）都是 0-1 之间的比值，长得像，
  含义差一整层。并排贴出来就必然被误读成「哪个更低哪个更糟」。

  所以这里按模型分派，不做通用分级。凡是不能通用解释的，宁可只描述
  「这个数是什么」，不下「好/坏」判断。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def _load_kb():
    """复用 tools/kb.py 的加载逻辑，避免第二处 yaml 解析各自漂移。"""
    spec = importlib.util.spec_from_file_location("_kb", ROOT / "tools" / "kb.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_KB = None


def profiles_by_id() -> dict[str, dict[str, Any]]:
    global _KB
    if _KB is None:
        _KB = _load_kb()
    return _KB.load_profiles()


# --------------------------------------------------------------------------- #
# 一、为什么选它
# --------------------------------------------------------------------------- #
DATA_LABEL = {
    "catch_series": "逐年渔获量",
    "abundance_index": "单条丰度指数",
    "abundance_index_multi": "多条丰度指数",
    "length_composition": "体长组成",
    "age_composition": "年龄组成",
    "catch_at_age": "渔获年龄矩阵",
    "growth_params": "生长参数",
    "natural_mortality": "自然死亡系数 M",
    "maturity_selectivity": "成熟与选择性参数",
    "depletion_prior": "耗竭率先验",
    "stock_recruit_prior": "恢复力先验",
    "tagging_data": "标记重捕数据",
    "spatial_effort": "空间分辨信息",
    "diet_composition": "食性组成",
}

# 参数型输入（用户用命令行给的，不是 CSV 序列）在解释里要区分开：
# 「我给了 M 的先验」和「我有 M 的实测序列」在模型眼里不等价，
# 混着说会让用户以为自己的数据比实际更强。
PARAM_INPUTS = {"natural_mortality", "depletion_prior", "maturity_selectivity",
                "stock_recruit_prior", "growth_params"}


def selection_note(model_id: str, have: dict[str, int | None],
                   buckets: dict[str, Any], chosen: dict[str, Any] | None = None) -> dict[str, Any]:
    """生成「为什么选这个模型」的结构化说明。

    三条理由缺一不可，否则解释等于没说：
      1. 它吃的东西你都有——逐条对上，不是笼统一句「数据满足要求」
      2. 它用到了你给的全部数据——用不满就是浪费信息，这点常被忽略
      3. 同档的其它模型为什么落选——不对比，用户无法判断是不是随便挑的
    """
    profs = profiles_by_id()
    prof = profs.get(model_id) or {}
    req = prof.get("data_requirements") or {}
    essential = [it["id"] for it in req.get("essential") or []]

    matched: list[dict[str, str]] = []
    missing: list[str] = []
    for item_id in essential:
        label = DATA_LABEL.get(item_id, item_id)
        if item_id in have:
            n = have[item_id]
            src = "参数给定" if item_id in PARAM_INPUTS else (f"{n} 年观测" if n else "已提供")
            matched.append({"item": label, "source": src})
        else:
            missing.append(label)

    # 「用到了多少你给的数据」——这条是最容易被忽略的选型理由。
    # spict 和 dbsra 在纯渔获下都可能被判可行，但 dbsra 不吃指数；
    # 用户给了指数却选了 dbsra，等于把一半信息丢掉。
    used = [k for k in have if k in essential or k in
            {it["id"] for it in req.get("recommended") or []}]
    unused = [k for k in have if k not in used]

    # 同档竞争者的落选原因。只比「同数据档」的，跨档比较没有意义——
    # 档案里的「不适用」本来就不同。
    kb = _KB or _load_kb()
    kb_reg = kb.load_registry()
    tier, tier_label = kb.tier_of(prof)
    # 「可跑但未选」最值得解释（同档且能干，为什么不选它），其次是被挡住，最后是没接入
    _RIVAL_ORDER = {"可跑但未选": 0, "被环境挡住": 1, "装好但结不出": 2, "未接入本入口": 3}
    rivals: list[dict[str, str]] = []
    for mid, p in profs.items():
        if mid == model_id:
            continue
        t, _ = kb.tier_of(p)
        if t != tier:
            continue
        bucket, why = kb.classify(mid, kb_reg.get(mid) or {})
        if bucket == "tested":
            # 同档且能跑：必须解释为什么不选它
            rivals.append({
                "model_id": mid,
                "verdict": "可跑但未选",
                "reason": _rival_reason(mid, model_id, p, have),
            })
        elif bucket == "env_blocked":
            rivals.append({
                "model_id": mid,
                "verdict": "被环境挡住",
                "reason": why,
            })
        elif bucket == "blocked":
            # 「装好了、跑起来了、但结不出量」与「没装」「没试过」是三件事。
            # 并成一句「另一个模型跑不了」会让用户以为它不存在，而实际上
            # 它可能已经调了一整天、只差一份参数——那对选型是有用的信息。
            rivals.append({
                "model_id": mid,
                "verdict": "装好但结不出",
                "reason": why,
            })
        elif bucket in ("not_scheduled", "native_build"):
            # 同档但没接入：也必须出现。否则用户会以为「这一档只有手上这一个」，
            # 而实际上可能是「另外两个还没写适配器」或「要编译」——
            # 前者是可做的工作，后者是成本问题，两者都不等于「不存在」。
            rivals.append({
                "model_id": mid,
                "verdict": "未接入本入口",
                "reason": why,
            })
    rivals.sort(key=lambda r: (_RIVAL_ORDER.get(r["verdict"], 9), r["model_id"]))

    # 输出预告：从档案的 primary questions 取，这是「跑完你会看到什么」
    will_output: list[str] = []
    for q in prof.get("questions") or []:
        if q.get("level") == "primary":
            outs = q.get("outputs") or []
            if outs:
                will_output.append(f"{_Q_LABEL.get(q['id'], q['id'])} → " + "、".join(outs))

    # 「数据满足」和「先验补足」不是一回事。
    # dbsra 的 4 项必需输入里有 3 项是命令行给的点值/先验，不是观测序列——
    # 这时的结论由先验驱动，不是由数据驱动。措辞必须区分，否则用户会以为
    # 自己「有数据」，从而高估结论的可信度。
    n_param = sum(1 for it in essential if it in PARAM_INPUTS)
    prior_driven = bool(essential) and n_param / len(essential) >= 0.5

    # 同档还有谁、为什么不在候选里。不给这个统计，「只有 1 个可行」看起来像
    # 「这一档只有 1 个模型」，而实际可能是 7 个、6 个都够不着。
    tier_stats: dict[str, int] = {}
    for mid, p in profs.items():
        if mid == model_id:
            continue
        if kb.tier_of(p)[0] != tier:
            continue
        b, _ = kb.classify(mid, kb_reg.get(mid) or {})
        tier_stats[b] = tier_stats.get(b, 0) + 1

    return {
        "model_id": model_id,
        "tier": tier,
        "tier_label": tier_label,
        "matched": matched,
        "missing": missing,
        "unused": [DATA_LABEL.get(k, k) for k in unused],
        "rivals": rivals,
        "tier_stats": tier_stats,
        "prior_driven": prior_driven,
        "n_param": n_param,
        "n_essential": len(essential),
        "will_output": will_output[:4],
        "must_read": [_plain(c) for c in (prof.get("caveats") or [])[:3]],
        "confidence": prof.get("confidence"),
    }


_Q_LABEL = {
    "status_vs_reference": "资源状态",
    "depletion_history": "开发历程",
    "reference_points": "参考点",
    "fishing_mortality": "捕捞压力",
    "age_length_structure": "年龄体长结构",
    "recruitment_environment": "补充量",
    "spatial_distribution": "空间分布",
    "index_standardization": "指数标准化",
    "life_history_params": "生活史参数",
    "mse_evaluation": "管理策略评估",
    "ecosystem_interactions": "种间关系",
    "rapid_diagnosis": "快速诊断",
    "method_selection": "方法选择",
}


def _plain(c: Any) -> str:
    if isinstance(c, str):
        return c
    if isinstance(c, dict):
        return str(c.get("statement") or c.get("text") or c)
    return str(c)


def _rival_reason(rival_id: str, chosen_id: str, rival_prof: dict[str, Any],
                  have: dict[str, int | None]) -> str:
    """为什么同档的能跑模型里，没选这一个。

    只写能从数据推出来的差异，不写「推荐度」之类的空话。
    """
    req = rival_prof.get("data_requirements") or {}
    need = {it["id"] for it in req.get("essential") or []}
    lacks = [DATA_LABEL.get(k, k) for k in need if k not in have]
    if lacks:
        return "它还需要你没有的：" + "、".join(lacks[:3])
    extra = [DATA_LABEL.get(k, k) for k in have if k not in need]
    if extra:
        return "它用不到你给的 " + "、".join(extra[:2]) + "，会丢掉这部分信息"
    return "两者数据要求相近；本次按排序键取前者，换用它对结论影响未做对比"


# --------------------------------------------------------------------------- #
# 二、结果怎么读
#
# 这里刻意**不**做一张通用阈值表。原因是各模型输出的比值语义不同：
#   spict : B_over_Bmsy / F_over_Fmsy —— 相对 MSY 水平，1 是参考点
#   dbsra : depletion —— 相对**未捕捞**生物量 B/B0，1 是原始状态，不是 MSY 水平
# 同一张表套两套语义，必然把 B/B0=0.46 读成「比 B/Bmsy=0.93 更糟」，而这两个
# 数根本不在同一把尺子上。所以按模型分派，能算的推导出来并标明是推导。
# --------------------------------------------------------------------------- #
def _grade_ratio(v: float, kind: str) -> str:
    """B/Bmsy 与 F/Fmsy 的**描述性**分级。

    这不是管理判定：B/Bmsy<1 表示生物量低于 MSY 水平，不等于「必须禁捕」。
    报告用词一律是「高于/低于 MSY 水平」，不说「健康/危险」——后者是决策，
    不是模型能回答的。
    """
    if kind == "B":
        if v >= 1.5:
            return "明显高于 MSY 水平"
        if v >= 1.0:
            return "略高于或接近 MSY 水平"
        if v >= 0.8:
            return "略低于 MSY 水平"
        if v >= 0.5:
            return "低于 MSY 水平"
        return "远低于 MSY 水平"
    if v >= 1.2:
        return "高于 Fmsy"
    if v >= 0.9:
        return "接近 Fmsy"
    return "低于 Fmsy"


def _bounds(interval: Any) -> tuple[float | None, float | None]:
    if not isinstance(interval, dict):
        return None, None
    return interval.get("lower", interval.get("p025")), interval.get("upper", interval.get("p975"))


def _spans_one(interval: Any) -> bool:
    """区间是否跨过 1.0。

    这是判「这个结论能不能用」的第一道闸：B/Bmsy 的区间一旦跨过 1，
    「高于」还是「低于」MSY 水平就没有分辨力了，点估计落在哪边只是噪声。
    任何情况下都不该在这种时候给出方向性判断。
    """
    lo, hi = _bounds(interval)
    return lo is not None and hi is not None and lo <= 1.0 <= hi


def result_note(model_id: str, results: dict[str, Any]) -> list[dict[str, str]]:
    """把结果逐条翻译成「这个数是什么 + 怎么读 + 别怎么读」。"""
    q = results.get("quantities") or {}
    status = q.get("stock_status") or {}
    refs = q.get("reference_points") or {}
    mgmt = q.get("management") or {}
    notes: list[dict[str, str]] = []

    def val(node: Any) -> float | None:
        return node.get("value") if isinstance(node, dict) else None

    if model_id == "spict":
        b_node, f_node = status.get("B_over_Bmsy") or {}, status.get("F_over_Fmsy") or {}
        b, f = val(b_node), val(f_node)
        b_spans, f_spans = _spans_one(b_node.get("interval")), _spans_one(f_node.get("interval"))
        if b is not None:
            txt = (f"B/Bmsy = {b:.2f}（点估计），{_grade_ratio(b, 'B')}。"
                   "Bmsy 是能支撑 MSY 的生物量水平，比值 1.0 即该水平。")
            if b_spans:
                txt = (f"B/Bmsy 点估计 = {b:.2f}，但区间跨过了 1.0——"
                       "「高于」还是「低于 MSY 水平」在这份数据上分辨不出来。"
                       "只能说「与 MSY 水平相当，方向不确定」。")
            notes.append({"kind": "读法" if not b_spans else "判据", "text": txt})
        if f is not None:
            txt = (f"F/Fmsy = {f:.2f}（点估计），{_grade_ratio(f, 'F')}。"
                   "比值 1.0 表示当前捕捞强度正好落在 Fmsy 上。")
            if f_spans:
                txt = (f"F/Fmsy 点估计 = {f:.2f}，但区间跨过了 1.0——"
                       "不能说「已超过 Fmsy」，只能说「无法排除已超过」。")
            notes.append({"kind": "读法" if not f_spans else "判据", "text": txt})
        # 组合句只在两边都不跨 1 时才成立；否则「过度捕捞的典型组合」是硬扣帽子
        if b is not None and f is not None and not b_spans and not f_spans:
            if b < 1 <= f:
                notes.append({
                    "kind": "组合",
                    "text": "生物量低于参考点而捕捞压力高于参考点——这是过度捕捞的典型组合。",
                })
            elif b >= 1 and f >= 1:
                notes.append({
                    "kind": "组合",
                    "text": "生物量不低于参考点、捕捞压力也不低于参考点——产量高但已压到极限附近。",
                })
        if b_spans or f_spans:
            notes.append({
                "kind": "结论",
                "text": "区间跨度太大，本次结果只能回答「大致在参考点附近」，"
                        "不能回答「偏高还是偏低」。要得到方向性结论，需要更长的序列或更好的指数。",
            })
        notes.append({
            "kind": "警示",
            "text": "区间是 delta 法在 log 尺度上算的「名义」95% 区间，未经覆盖率校准。"
                    "本库实测其实际覆盖率在 0.78-0.92，不能按「95% 置信」对外表述。",
        })
        if val(refs.get("Bmsy")) is not None:
            lo, hi = _bounds(refs["Bmsy"].get("interval"))
            if lo and hi and hi / lo > 3:
                notes.append({
                    "kind": "警示",
                    "text": f"Bmsy 的区间跨度达 {hi / lo:.1f} 倍，不足以支撑需要精确数值的 TAC 设定。"
                            "要定产量，应先补充信息再重估。",
                })

    elif model_id == "aspic":
        b, f = val(status.get("B_over_Bmsy")), val(status.get("F_over_Fmsy"))
        if b is not None:
            notes.append({"kind": "读法",
                          "text": f"B/Bmsy = {b:.2f}（点估计），{_grade_ratio(b, 'B')}。"
                                  "ASPIC 的 Bmsy 由 LOGISTIC/FOX 的产量函数形式直接算出"
                                  "（LOGISTIC 下 Bmsy=K/2），不是独立估计出来的参考点。"})
        if f is not None:
            notes.append({"kind": "读法",
                          "text": f"F/Fmsy = {f:.2f}（点估计），{_grade_ratio(f, 'F')}。"
                                  "F 是由渔获与生物量反推的年捕捞率，不是从努力量算的。"})
        if b is not None and f is not None:
            if b < 1 <= f:
                notes.append({"kind": "组合",
                              "text": "生物量低于参考点、捕捞压力高于参考点——过度捕捞的典型组合。"})
            elif b >= 1 > f:
                notes.append({"kind": "组合",
                              "text": "生物量不低于参考点、捕捞压力低于参考点——当前未过度捕捞，"
                                      "但比值超过约 1.5 时注意：本模型在 B1/K 猜低时会给出这种「双高」形状（见警示）。"})
        notes.append({
            "kind": "警示",
            "text": "本次是单次点估计：ASPIC 的区间要另跑 bootstrap（BOT 模式），本适配器未接，"
                    "所以不能对「区间有多宽」作任何陈述。",
        })
        notes.append({
            "kind": "警示",
            "text": "B1/K 是外生假设且杠杆极大：实测把它固定为 0.3/0.5 时模型会顶到边界、"
                    "B/Bmsy 直接变成 2.0。引用 B/Bmsy 之前先确认本次是「估计 B1/K」还是「固定 B1/K」，"
                    "报告 environment 里有这项。",
        })
    elif model_id == "cmsy":
        b_node = status.get("B_over_Bmsy") or {}
        f_node = status.get("F_over_Fmsy") or {}
        d_node = status.get("depletion") or {}
        b, f, d = val(b_node), val(f_node), val(d_node)
        b_spans = _spans_one(b_node.get("interval"))
        f_spans = _spans_one(f_node.get("interval"))

        if b is not None:
            if b_spans:
                notes.append({
                    "kind": "判据",
                    "text": f"B/Bmsy 中位数 = {b:.2f}，但区间跨过了 1.0。"
                            "这份数据分辨不出「高于」还是「低于 MSY 水平」，"
                            "只能说「与参考点相当，方向不确定」。"
                            "注意：中位数看着有方向，但那个方向落在区间里就算不上结论。",
                })
            else:
                notes.append({
                    "kind": "读法",
                    "text": f"B/Bmsy = {b:.2f}，{_grade_ratio(b, 'B')}。"
                            "这个数是「所有能穿过渔获序列的轨迹」在该年的中位数，"
                            "不是某一条最优轨迹——CMSY 没有最优轨迹，只有可行解集合。",
                })

        # B/K 与 B/Bmsy 差两倍，且在本模型里两者必须满足 B/Bmsy = 2·B/K。
        # 这是 Schaefer 下 Bmsy = K/2 的直接后果，可以拿来当恒等式校验。
        if d is not None:
            txt = (f"B/K = {d:.2f} —— 当前生物量占未捕捞水平的比例，"
                   "与上面的 B/Bmsy 不是同一个量。Schaefer 模型假定 Bmsy = K/2，"
                   "所以同一年的 B/Bmsy 应该正好是 B/K 的两倍。")
            if b is not None and d > 0 and abs(b - 2 * d) > 0.02 * max(b, 1e-9):
                txt += (f" 本次 B/Bmsy={b:.2f} 与 2×B/K={2 * d:.2f} 不吻合，"
                        "说明两者不是同一年或经过不同汇总，引用前需回查产物。")
            notes.append({"kind": "读法", "text": txt})

        if f is not None:
            txt = (f"F/Fmsy = {f:.2f}，{_grade_ratio(f, 'F')}。"
                   "注意 CMSY 的 Fmsy = r/2，且在 B < 0.25K 时 Fmsy 随生物量线性折减——"
                   "这是官方为「低生物量下按比例减弱」设的规则，不是模型估出来的。")
            if f_spans:
                txt = (f"F/Fmsy 中位数 = {f:.2f}，区间跨过 1.0，"
                       "只能说「无法排除已超过 Fmsy」。")
            notes.append({"kind": "读法" if not f_spans else "判据", "text": txt})

        # 参考点的单位是个真问题：不换算就意味着数值量级取决于用户给什么单位
        msy, k_est = val(refs.get("MSY")), val(refs.get("K"))
        if msy is not None and k_est is not None:
            notes.append({
                "kind": "警示",
                "text": f"MSY = {msy:.4g}、K = {k_est:.4g}，单位沿用你给的渔获单位。"
                        "本模型不做任何换算（官方脚本会把吨折成千吨）。"
                        "所以这两个数只能和自己的渔获比，不能直接与文献里的千吨值对照。",
            })

        notes.append({
            "kind": "结论",
            "text": "本次状态比值主要由生物量窗口决定，不是由渔获数据单独决定："
                    "实测同一份数据、同一 r 先验，只把窗口从专家值换成默认推断，"
                    "B/Bmsy 就变了 20%。所以引用这个比值时，必须同时说明窗口是怎么来的。",
        })

    elif model_id == "ss3":
        b_node = status.get("B_over_Bmsy") or {}
        f_node = status.get("F_over_Fmsy") or {}
        d_node = status.get("depletion") or {}
        b, f, d = val(b_node), val(f_node), val(d_node)

        if b is not None:
            notes.append({
                "kind": "读法",
                "text": f"B/Bmsy = {b:.2f}，{_grade_ratio(b, 'B')}。"
                        "SS3 的报告里 Bratio 的分母由 starter.ss 的 depl_basis 决定，"
                        "本次是 1×SSB_MSY，所以这个数可以直接读作 B/Bmsy；"
                        "若哪天改成 1（分母是 SSB_unfished），同一列数字就变成 B/B0，"
                        "结论会差一倍以上——引用前先看这一项，不要凭文件名判断。",
            })
            notes.append({
                "kind": "警示",
                "text": "这个比值是点估计，没有配对的区间。SS3 只给参数和参考点输出标准误，"
                        "Bratio 本身不带不确定性。所以不能说「显著低于 Bmsy」，"
                        "只能说「点估计低于 Bmsy」——两者在写法上必须分开。",
            })

        if d is not None:
            notes.append({
                "kind": "读法",
                "text": f"SSB/SSB_unfished = {d:.2f}。这才是 B/B0（占未捕捞水平的比例），"
                        f"与上面的 B/Bmsy 差在分母：前者对 SSB_MSY，后者对 SSB_unfished。"
                        "两个数不能混着比，也不能用其中一个去校验另一个的合理性。",
            })

        if f is not None:
            notes.append({
                "kind": "读法",
                "text": f"F/Fmsy = {f:.2f}，{_grade_ratio(f, 'F')}。"
                        "分子是末年的顶端捕捞死亡（apical F 之和），分母是 annF_MSY。"
                        "大于 1 表示当前捕捞强度超过能维持 MSY 的水平。",
            })

        msy = val(refs.get("MSY"))
        bmsy = val(refs.get("Bmsy"))
        if msy is not None and bmsy is not None:
            notes.append({
                "kind": "读法",
                "text": f"MSY = {msy:.4g}（平衡渔获量）、Bmsy = {bmsy:.4g}（对应生物量）。"
                        "单位沿用你给的渔获单位，本模型不做换算。"
                        "MSY 是「长期平均能拿多少」，不是「今年能捕多少」的许可量。",
            })

        # 轨迹是 SS3 相对纯渔获方法最实在的增量：能看到哪一年开始降
        traj = (q.get("trajectory") or {})
        years = traj.get("year") or []
        ratios = traj.get("Bratio") or []
        if len(years) >= 5 and len(ratios) == len(years):
            peak_i = max(range(len(ratios)), key=lambda i: ratios[i])
            low_i = min(range(len(ratios)), key=lambda i: ratios[i])
            notes.append({
                "kind": "读法",
                "text": f"B/Bmsy 轨迹从 {years[0]} 年的 {ratios[0]:.2f} 变到 {years[-1]} 年的 {ratios[-1]:.2f}，"
                        f"期间最高 {ratios[peak_i]:.2f}（{years[peak_i]}）、最低 {ratios[low_i]:.2f}（{years[low_i]}）。"
                        "看趋势要看这一段，而不是只盯末年一个数——末年比值相同的两条轨迹，"
                        "一条在回升、一条在下降，管理含义完全不同。",
            })
            # 与 1.0 的穿越次数能直接回答「什么时候越过参考点」
            crossings = [
                years[i + 1]
                for i in range(len(ratios) - 1)
                if (ratios[i] - 1.0) * (ratios[i + 1] - 1.0) < 0
            ]
            if crossings:
                notes.append({
                    "kind": "判据",
                    "text": f"轨迹在 {'、'.join(str(y) for y in crossings[:4])} 附近穿过 1.0。"
                            "穿越年份是「越过参考点」的时间点，"
                            "但穿越本身也受点估计误差影响，不宜精确到年。",
                })

        notes.append({
            "kind": "警示",
            "text": "生长、自然死亡、成熟、体重-体长关系、选择性、SR 关系全部来自官方 simple 模板，"
                    "不是本渔业的数据。它们决定了 Bmsy 落在哪里，因此 B/Bmsy 的**位置**带模板印记。"
                    "要把结论当本渔业的结论用，得把这些参数换成有出处的一组，再跑一次看结论移动多少。",
        })

    elif model_id == "dbsra":
        dep = val(status.get("depletion"))
        if dep is not None:
            notes.append({
                "kind": "读法",
                "text": f"耗竭率 = {dep:.2f}。这是 B/B0——当前生物量占「未捕捞」水平的比例，"
                        "不是 B/Bmsy。1.0 表示原始未开发状态，0 表示枯竭。",
            })
            # 能和 Bmsy/K 对比时，推导一个可比的 B/Bmsy。必须标明是推导值：
            # 它不是模型输出，而是「当前耗竭 / Bmsy 对应耗竭」的比值。
            bmsy, k = val(refs.get("Bmsy")), val(refs.get("K"))
            if bmsy and k and k > 0:
                ratio = dep / (bmsy / k)
                notes.append({
                    "kind": "推导",
                    "text": f"由 Bmsy/K = {bmsy / k:.2f} 反推，当前 B/Bmsy ≈ {ratio:.2f}"
                            f"（{_grade_ratio(ratio, 'B')}）。"
                            "这是推导值，不是模型直接输出；两边的区间不能相乘。",
                })
        if val(mgmt.get("OFL")) is not None:
            notes.append({
                "kind": "读法",
                "text": f"OFL = {mgmt['OFL']['value']:.2f}（过度捕捞限值，"
                        "按概率分布的 50 分位给出）。它是产量参考值，不是「今年能捕多少」的许可量。",
            })
        notes.append({
            "kind": "警示",
            "text": "所有区间都是「先验分位数」——把输入先验与残差一起抽样得到的分布分位，"
                    "不是置信区间。写成「95% 置信」是错的。",
        })
        notes.append({
            "kind": "警示",
            "text": "DB-SRA 的结论强依赖耗竭率先验。本库实测：把耗竭先验从"
                    "「有信息」换成包默认的 unif(0,1)，OFL 放大 3.25 倍。"
                    "若本次 --depletion 给得很宽，结论只能当量级参考。",
        })

    elif model_id == "lbspr":
        notes.append({
            "kind": "读法",
            "text": "LBSPR 给的是当前捕捞死亡相对 F_MSP（维持 40% 亲体生物量的水平）的比值，"
                    "以及 SPR。它不出绝对生物量，也不出 B/Bmsy。",
        })
        notes.append({
            "kind": "警示",
            "text": "本库实测：捕捞强度在数据期内发生量级变化时结论会偏——"
                    "F 十年升 10 倍时 SPR 高估 46%，降为 1/5 时低估 30%。"
                    "用前先看渔获序列是不是平稳。",
        })

    elif model_id in ("sam", "wham"):
        notes.append({
            "kind": "读法",
            "text": "年龄结构模型给出分龄的资源量、捕捞死亡与补充量。"
                    "B/Bmsy 这类比值需要模型内部先算参考点，"
                    "看报告，不同实现（SAM / WHAM）对同一数据的结论可能不一致——"
                    "本库已验证过这一点。",
        })

    if not notes:
        notes.append({
            "kind": "提示",
            "text": "该模型暂无专门的结果解读规则。数值含义请查 library/notes/ 下对应的说明。",
        })
    return notes


def format_selection(note: dict[str, Any]) -> str:
    """终端渲染。刻意保持短——解释太长就没人读了。"""
    L: list[str] = []
    L.append(f"      选用 {note['model_id']}（数据档位 T{note['tier']}：{note['tier_label']}）")
    if note["matched"]:
        head = "因为你的数据刚好满足它的要求：" if not note.get("prior_driven") \
            else "它的必需输入你能凑齐，但其中有几项是参数不是观测："
        L.append(f"        {head}")
        for m in note["matched"]:
            L.append(f"          · {m['item']}（{m['source']}）")
    if note.get("prior_driven"):
        L.append(f"        ⚠ {note['n_essential']} 项必需输入里有 {note['n_param']} 项靠命令行先验补足。")
        L.append("          这时的结论主要由先验决定，不是由数据决定——先验变了结论就变。")
    if note["missing"]:
        L.append(f"        仍缺：{'、'.join(note['missing'])}")
    if note["unused"]:
        L.append(f"        注意：你有 {('、'.join(note['unused']))}，这个模型用不到")
    if note["will_output"]:
        L.append("        跑完会给出：")
        for o in note["will_output"]:
            L.append(f"          → {o}")
    if note["rivals"]:
        L.append("        同档位的其它模型：")
        for r in note["rivals"][:4]:
            L.append(f"          {r['model_id']:<10} {r['verdict']}：{r['reason'][:56]}")
    stats = note.get("tier_stats") or {}
    if stats:
        parts = []
        for key, lbl in (("env_blocked", "被环境挡住"), ("blocked", "装好但结不出"),
                         ("native_build", "需本地编译未排"),
                         ("not_scheduled", "未排期"), ("param_module", "是参数模块"),
                         ("not_fit_model", "非拟合模型")):
            if stats.get(key):
                parts.append(f"{lbl} {stats[key]}")
        if parts:
            L.append("        本档未进候选的还有：" + "、".join(parts))
    if note["must_read"]:
        L.append("        引用结论前必须知道：")
        for c in note["must_read"]:
            L.append(f"          ! {c[:72]}")
    return "\n".join(L)


def format_result(notes: list[dict[str, str]]) -> str:
    L: list[str] = []
    for n in notes:
        L.append(f"        [{n['kind']}] {n['text']}")
    return "\n".join(L)
