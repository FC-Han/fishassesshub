# SAM 与 WHAM 同一份数据的交叉检验

> 状态：**对比失败（F2）**。判决 `inconclusive_pdHess`，四个判据指标只作诊断，**不构成
> 「换实现是否换结论」的结论**。
> 数据：`stockassessment::nscodData`（北海鳕鱼，1963-2014，52 年 × 6 龄，1 渔获 fleet + 2 调查）。
> 执行记录：`models/wham/validation/PLAN_cross_impl_sam.md`（判据跑前定死）、
> `runs/cross_impl/`（转换产物、WHAM 运行目录、比对结果）。
> 环境：R 4.6.1 / stockassessment 0.12.1 / wham 2.1.0.9014。

## 1. 结论（先说失败，再说观察）

**按 PLAN §5，本轮不输出「换实现会不会换结论」的判定。** WHAM 侧 `pdHess = FALSE`，
即区间估计不可信，属于 F2（拟合不合格），不是「结论不同」。

在此前提下，**观察到**（不是判定）：

| 判据 | 指标 | 值 | 阈值 | 结果 |
|---|---|---|---|---|
| C1 | SSB 秩相关 | 0.918 | ≥0.90 | 过 |
| C2 | SSB 逐年 log 差分符号一致率 | 0.529 | ≥0.70 | 不过 |
| C3 | 终端 SSB 相对差 | 2.713 | ≤0.35 | 不过 |
| C4 | Fbar 秩相关 | 0.839 | ≥0.80 | 过 |

辅助量：SSB 中位相对差 4.08（即中位年 WHAM 比 SAM 大 408%），最大 21.2；
WHAM/SAM 比值首年 22.2、终端 3.7。

**这组数的形状很有意思，也是本轮唯一值得带走的东西**：秩相关都过（0.92 / 0.84），
差分符号一致率不过（0.53，接近抛硬币），水平差 3.7-22 倍且倍数在收窄。
翻译成人话：**两条曲线都在降，都认为「过去比现在好」，但转折年对不上、绝对水平差一个量级。**
这正是「秩相关能过、差分符号过不了」的典型形态——只看秩相关会得出「一致」的错误印象。

## 2. 做了什么

写了一个单向转换器 `tools/sam2asap.R`：SAM 标准 11 个 ICES `.dat` → ASAP3 `.dat`。

它做完不算完，会把刚写的文件用 `wham::read_asap3_dat()` **读回来**，与源数据逐项比
（`convert_check.json`）。这一步是必要的：这一族已经踩过六次「写完就信」的坑。

读回校验 13 项全过（相对差 ≤ 1e-8）：n_years / n_ages / n_fleets / n_indices / year1 /
M / maturity / WAA_catch / WAA_ssb / CAA_at_age / CAA_total / survey_total_index /
survey_comp_nonzero，外加 Fbar 年龄区间 `2 4` 与 SAM 的 `conf$fbarRange` 一致。

所以**数据映射不是本次失败的原因**——这一条后面还有隔离实验佐证（§4）。

## 3. 失败的直接表现

| 项 | SAM | WHAM |
|---|---|---|
| 收敛码 | 0 | 0 |
| pdHess | TRUE | **FALSE** |
| max\|gradient\| | — | 1.99e-04 |
| 终端 SSB（2014） | 147,243 | 458,262 |
| 终端 Fbar | — | 0.168 |
| 1963 年 N1 | 496,600 | 1,889,278 |

`Fmax = -Inf`，`log_NAA` 从第 2 个年龄起掉到 -10 量级（N2 ≈ 3e-5）——
说明模型把中老龄的 N 压到接近 0，而把 N1 抬到很大。这是一个**病态解**。

**N1 差 3.8 倍（496,600 vs 1,889,278）是整个 SSB 差异的源头**：SSB 主要由 N 乘以
成熟度与体重构成，N1 一放大，SSB 就跟着放大。

## 4. 是不是转换的错：隔离实验清单

PLAN §5.1 要求「必须回答是不是转换的错，回答方式是隔离实验清单，不是表态」。
逐项单独改动，其余全部不动：

| 改动 | pdHess | 终端 SSB |
|---|---|---|
| 基线（age-specific 全自由） | FALSE | 458,262 |
| 选择性改 logistic | FALSE | 194,270 |
| 选择性用 vignette m1 的 `fix_pars` | FALSE | 375,655 |
| M 全改 0.3 | FALSE | 444,969 |
| M1 从 1.2 压到 0.4 | FALSE | 435,022 |
| `recruit_model = 1` | FALSE | 415,812 |
| `fracyr_spawn = 0.4167` | FALSE | 399,760 |
| `NAA_re sigma = "none"` | FALSE | 458,262（与基线完全相同） |
| 招募偏差 λ = 0 | FALSE | 458,262（与基线完全相同） |

两条「完全相同」说明这两项在 `recruit_model = 2` 下对目标函数没有作用——
惩罚来自 dat 里的 `Recruitment CV`，不是 `NAA_re$sigma`，也不是那个 λ。
这条本身值得记住：**改 WHAM 的招募结构，改 `Recruitment CV`，别改 `lambda`。**

**八种设定全为 FALSE**，而同一台机器、同一个包里，官方示例 SNEMAYT 是 TRUE
（本轮重跑复核：objective 2354.261、AIC 4840.5、pdHess TRUE，与改动前逐位一致）。
所以不是环境、不是安装、不是转换器——是**这份数据在 WHAM 的这套参数化下不可辨识**。

## 5. 为什么不可辨识（有数据支撑的推断，不是猜测）

1. **age 1 几乎无捕捞**。nscod 的 catch 集中在 2-4 龄，1 龄渔获相对其丰度可忽略。
   于是 N1 与 F1 的关系近乎 `C1 = N1 × F1`，而 C1 极小 —— N1 可以大范围变动而不改变似然。
2. **M1 = 1.2 把这条线索进一步掐断**。1 龄自然死亡率这么高，N1 到 N2 的传递几乎全是
   M 决定的，N1 对下游的约束更弱。
3. **整体尺度只有一个自由度，靠招募惩罚来钉**。把 N 整体放大 k 倍、F 缩小 k 倍，
   渔获不变；只有招募的先验/惩罚能选出唯一的 k。SAM 用估计出来的过程误差
   （`logSdLogN`）做这件事，WHAM 用 `Recruitment CV = 0.5` 的二次惩罚——
   两者不是同一个强度，于是落在不同的 k 上（差 3.8 倍）。
4. **Hessian 在那个近不可辨识的方向上非正定**，于是 `pdHess = FALSE`。
   SAM 的参数化（`keyLogFsta` 让 F 按年龄、按年成块共享）在这个方向上恰好仍然正定，
   所以它能给出 Hessian ——**这不代表 SAM 更「对」，只代表它的 Hessian 没暴露这件事**。

第 4 条是这一轮最值得记住的一句：**pdHess = TRUE 是「Hessian 在这个参数化下正定」，
不是「参数可辨识」**。这是「收敛 + 有 Hessian 不是算对了」的第 7 次变体，
前面六次分别在 wham.md 与本库其它笔记里。

## 6. 对选型的意义（只到「提假设」这一层）

不说「SAM 比 WHAM 好」，也不说「WHAM 不能用」。能说的是：

- 对「**强自然死亡 + 1 龄弱捕捞**」这类数据，WHAM 的默认参数化给不出可信区间，
  至少要额外把尺度钉住（固定 q、给 F 或 N1 加强先验、或改用能约束尺度的数据）。
  这条应当写进 `models/wham/model.yaml` 的适用范围，作为一条**拒绝理由**而不是缺陷。
- 选型时若用户数据是这种形态（高 M、早期渔获以中龄为主），把 SAM 排在 WHAM 前面
  是有依据的；如果只有 WHAM 可用，必须先做一次尺度敏感性检验再报数。
- **不能**用「两者同族所以结论一样」作为省事的理由。本轮至少证明了：同族、同数据、
  趋势方向一致，但转折年与绝对水平可以完全不同。

## 7. 明确未做 / 未穷尽

- 没有穷尽 WHAM 的设定空间。固定 q、给 N1 加先验、把 catch λ 调低、改用全龄状态空间
  （`sigma = "rec+1"`）都没试。**所以「WHAM 在这份数据上一定失败」这个结论不成立**，
  能成立的只有「本轮试过的九种设定都失败」。
- 没有做模拟-重估，不知道 WHAM 在这个数据上的偏差与覆盖率。
- 转换是单向的（SAM → ASAP3），没有写 ASAP3 → SAM。反向转换的坑不会比正向少。
- 丢弃被合并进总渔获（`Discards at age` 全 0），`lf`/`dw` 的信息在 WHAM 侧丢失。
  本轮的差异不能全部归因于实现，也有这一条设定差异的贡献。
- 只跑了SAM 的官方示例设定（`nscodConf` 默认），没有跑 SAM 的其它配置。

## 8. 复现

```bash
# 1. 转换 + 自检（13 项）
Rscript tools/sam2asap.R .scratch/sam_rt/export runs/cross_impl/nscod_asap3.dat

# 2. WHAM 拟合
Rscript models/wham/reference/wham_fit.R runs/cross_impl/wham_nscod \
        --dir runs/cross_impl/nscod_asap3.dat --sel free --naa none

# 3. 比对（会打印 verdict 与四个判据）
python scripts/compare_cross_impl.py \
       --sam runs/sam_official_results.json \
       --wham runs/cross_impl/wham_nscod \
       --out runs/cross_impl/comparison.json
```

`--naa none` 在 `recruit_model = 2` 下与默认 `rec` 的结果逐位相同（§4 已记），
换成 `--naa rec` 复现结果不变。转换器是确定性的：连跑两次 `convert_check.json` 逐字节一致。

证据副本在 `models/wham/validation/evidence/cross_impl/`（`convert_check.json`、
`comparison.json`、`wham_diagnostics.json`）。`runs/` 被 `.gitignore` 覆盖，只是现场。

依赖：`.scratch/sam_rt/export/` 下的 11 个 ICES 文件（由 `tools/export_sam_official_data.R`
从 `nscodData` 导出，可重跑）；`runs/sam_official_results.json` 由
`scripts/run_sam_official.py` 产出。
