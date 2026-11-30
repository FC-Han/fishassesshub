# PLAN：SAM 与 WHAM 同数据交叉检验

日期：2026-11-26
状态：判据已定，**尚未跑**。跑之前不接受任何修改（见 §6 违规处理）。

## 1. 要回答的问题

`docs/v0.1-status.md` §9 里挂着一条一直没材料的疑问：

> 选型时说「这一族都这样」，依据是什么？换一个实现，结论会不会变？

WHAM 与 SAM 同吃「渔获 + 年龄组成 + 指数」，是数据阶梯上唯一能用同一份数据跑两个实现的档位。
本 PLAN 要把「换实现是否换结论」从猜测变成可引用的实测结论。

**不是**要证明两个模型数值相等。两个模型不可能数值相等（见 §3），追求相等是把工程问题误设成数学问题。

## 2. 数据

| 项 | 取值 |
|---|---|
| 唯一数据源 | `stockassessment::nscodData`（北海鳕鱼，1963-2015）导出的 11 个 ICES `.dat` |
| SAM 侧角色 | 原生输入，`setup.sam.data()` 直接吃 |
| WHAM 侧角色 | 由 `tools/sam2asap.R` 转成 ASAP3 `.dat`，`read_asap3_dat()` 吃 |
| 比对区间 | **1963-2014（52 年）** |
| 为什么砍掉 2015 | `cn.dat` 只有 1963-2014（52 行）；2015 年在 SAM 里是无渔获的预测年，ASAP3 需要逐年渔获才能反推 F。2015 年属结构性不可比，不是结果差异 |

导出/转换的中间产物全部落在 `runs/cross_impl/`，可重跑。

### 2.1 逐项映射（转换器必须严格遵守）

| ASAP3 段 | 来源 | 变换 |
|---|---|---|
| `n_years` / `year1` | cn.dat 行数 / 首行年 | 52 / 1963 |
| `n_ages` | cn.dat 列数 | 6 |
| `n_fleets` | 固定 | 1 |
| `n_selectivity_blocks` | 固定 | 1 |
| `n_indices` | survey 文件数 | 2 |
| `M matrix` | nm.dat[1963:2014, ] | 原值 |
| `Fecundity option` | — | 0 |
| `Fraction of year elapsed before SSB` | — | **0**（对齐 SAM 的年初 SSB） |
| `MATURITY matrix` | mo.dat[1963:2014, ] | 原值 |
| `WAA matrix-1`（fleet catch） | cw.dat | 原值（kg） |
| `WAA matrix-2`（fleet discards） | dw.dat | 原值（kg） |
| `WAA matrix-3`（SSB / Jan1） | sw.dat | 原值（kg） |
| `WEIGHT AT AGE POINTERS` | — | `1 2 1 2 3 3` |
| `Catch Data`（weight at age + 年总重） | cn × cw | 数值 = cn(千尾) × cw(kg) = t |
| `Discards at age` | dw × cn | 数值 = cn × dw；年总丢弃 = 行和 |
| `Release proportion` | 固定 0 | 6 列（不带总列） |
| `Survey index` | survey_0000k.dat | 见下 |
| `Age range for average F` | — | **2 4**（对齐 SAM 的 `conf$fbarRange = c(2,4)`） |
| `Average F report option` | — | 1（算术平均） |
| selectivity | — | **age-specific，不 fix 任何参数**（SAM 默认每个年龄一个自由参数，见 §3.4） |

survey 行的构造：
- `total_index` = 该年各年龄观测之和
- `total_index_cv` = 0.2（ASAP3 必填槽位；SAM 侧对应的方差模型不同，此值不参与判据）
- `age_comp` = survey 原值按年龄列对齐到 1..n_ages，缺的年龄补 0
- `ESS` = 50
- 该年无观测时：`total = 0`、`comp` 全 0、`ESS = 0`（总量 0 会让 `set_indices` 自动关闭该年总量观测）

> **关于 `total_index` 的两次修正（都有实测依据，第二次覆盖第一次）**
>
> **v1 → v2（读源码后，改成 0）**：`set_indices()` 里 `use_indices[y,k] <- 0` 的判据是
> `IAA_mats[y,2] < 1e-15`，即总量 ≤ 0 时该年总量观测自动关闭；年龄组成的开关走
> `use_survey_acomp`，与总量独立。据此认为「填 0 可以只用组成，与 SAM 信息对等」。
>
> **v2 → v3（跑过一次后，改回 sum）**：v2 跑出来的结果是 `pdHess = FALSE`、
> `max|grad| = 8.9e-4`、终端 SSB 6,213,685 vs SAM 147,243（差 42 倍）、终端 Fbar 0.031。
> 追溯原因：**SAM 的 survey 不是年龄组成，而是「每年龄的绝对指数」**。证据有三条——
> (a) `nscodConf$keyLogFpar` 给 survey 1 分配 5 个独立参数、survey 2 分配 4 个
> （每个年龄一个 q/selectivity 参数），不是一条共享曲线；
> (b) survey 数值未归一化（3711 / 14010 / 1723 …），量级与渔获数可比；
> (c) SAM 的 survey 似然是 `log I_ay ~ N(log(q_a · N_ay), sd)`，是绝对水平的对数正态。
>
> 也就是说 survey 承担的是**锚定 N 绝对尺度**的职责。总量填 0 等于把唯一的锚定拆掉，
> 此后只有渔获总量约束 N×F 的乘积，N 与 F 可任意缩放而似然不变——
> WHAM 于是滑到「F 极小、N 巨大」的那一支，SSB 放大了 42 倍。这是**结构性不可辨识**，
> 不是收敛不好。
>
> 改回 `sum` 后，WHAM 侧每条指数的自由度是「1 个 q + 各年龄 selectivity」，
> 在 age-specific 下恰好等于「每年龄一个 q_a」，与 SAM 的 5 / 4 个参数一一对应。

判据（§4）因此**不用数值相等**，也**不比较 objective**。

## 3. 已知不等价项（跑之前就承认，不许事后拿它当借口）

1. **似然体系不同**。SAM 用多项式 / lognormal 混合似然；ASAP3 用 `Lambda × CV × ESS` 的加权最小二乘式。**objective 数值没有可比性，不作判据。**
2. **招募的处理不同**。SAM 默认招募是固定效应（每个 cohort 一个自由参数）；WHAM 这边 `recruit_model = 2` + `NAA_re sigma = "rec"` 把招募做成随机效应，且 ASAP3 dat 里还有 `Recruitment CV = 0.5` 的惩罚。二者对招募的约束强度不同。
3. **F 的时间分布不同**。SAM 的 `pf.dat`/`pm.dat` 全 0，即 F 与 M 在年内连续均匀作用；ASAP3 是脉冲式 F。**Fbar 的数值不完全可比**，只比趋势与量级。
4. **选择性参数化**。SAM 渔获 fleet：`keyLogFsta` 第 1 行 = `0 1 2 3 4 5`（每年龄一个 F 参数），`keyLogFpar` 第 1 行全 -1（无额外选择性参数）→ 完全 age-specific。WHAM 侧同样设 age-specific 且不 fix 任何参数 → 这一项**可以对齐**，是 §3 里唯一能对齐的。
5. **区间不可比**。SAM 名义 0.9545（±2se），WHAM 名义 0.95（±1.959964se）。本 PLAN 不比区间。
6. **丢弃被合并**。nscod 有 `dw`（丢弃均重）与 `lf`（上岸比例），SAM 侧 `land.frac` 用上了它们；转换后 ASAP3 的 `Discards at age` 全填 0，即 WHAM 只见「总渔获」不见「上岸/丢弃」拆分。对 SSB/Fbar 的影响应很小（SSB 只用 cn/cw/sw/mo），但这是**真实的信息损失**，结论里必须写明。
7. **总渔获的似然量纲不同**。SAM 拟合总渔获**数**，WHAM 拟合总渔获**重量**（`Catch Total CV = 0.1`）。信息上等价（同一批 cn×cw），但不是同一个似然项。
8. **年龄组成的权重不同**。SAM 用 `keyVarObs` 估计观测方差（6 个参数自行拟合）；WHAM 用固定的 `ESS = 50`。组成观测的权重强度不由同一套机制决定。

## 4. 判据（跑之前定死，跑完不许改）

比对对象：SSB、Fbar（age 2-4 均值）两条逐年序列，1963-2014，共 52 点。
记 SAM 为 `a`、WHAM 为 `b`。

| 编号 | 指标 | 通过线 | 为什么是这个 |
|---|---|---|---|
| **C1** | SSB 序列 Spearman 秩相关 | ≥ 0.90 | 秩相关只问「顺序对不对」，对水平差与单位差免疫 |
| **C2** | SSB 逐年 log 差分的符号一致率 | ≥ 0.70 | 秩相关可能被长期单调掩盖；差分符号验的是「转折年对不对」 |
| **C3** | 终端年 2014 SSB 相对差 `|a-b|/a` | ≤ 0.35 | 做管理决策看的就是终端年；35% 是「同一量级、可互换结论」的宽松界线 |
| **C4** | Fbar 序列 Spearman 秩相关 | ≥ 0.80 | F 的构造差异最大（§3.3），阈值相应放宽 |

判定：
- **C1-C4 全过** → 结论写「同数据下换实现不换结论：SSB 趋势与资源状态判断一致，Fbar 水平不可直接互换」。
- **任一不过** → 结论写「换实现会换结论」，并**逐条指出哪一项不过、差多少**，不允许含糊成「大体一致」。
- **C1/C2 过但 C3 不过** → 结论写「趋势一致、水平不可比」，这是第三种结论，不许硬塞进前两种。

## 5. 失败判据（区分「对比失败」与「结论不同」）

以下任一发生 → 本交叉检验判定为**失败**，不得输出任何「一致性结论」：

- F1：转换后的 `.dat` 不能被 `read_asap3_dat()` 解析
- F2：`fit_wham()` 的 `convergence != 0` 或 `pdHess != TRUE`
- F3：数据校验不过——转换后 catch 总重与 `sum(cn×cw)` 相对差 > 1e-8；或年份数、年龄数、survey 观测点数与源不符
- F4：SAM 侧结果文件缺失或与 `runs/sam_official_results.json` 不一致

「对比失败」必须原样写入结论，不能因为「跑不通」就改判据说条件太严。

## 5.1 F2 触发后的处置（2026-11-26 补）

§5 只写了「判定为失败、不得输出一致性结论」，没写**失败之后这一轮该产出什么**。
补这条，是因为实测真的触发了 F2（`pdHess = FALSE`），而「什么都不说」不是可接受的交付。

规则：
1. **不判定 C1-C4**。`comparison.json` 里 `verdict` 写 `inconclusive_pdHess`，
   四个指标照算但在 JSON 里标 `diagnostic_only: true`——算出来的数是为了**说明差在哪**，
   不是判定通过与否。任何文档引用这些数，必须同时引用 `verdict`。
2. **允许输出诊断性发现**，但必须写成「观察到什么 + 证据是什么」，不得写成
   「所以选 X 不选 Y」。诊断可以用来提出下一次要验的假设。
3. **必须回答「是不是转换的错」**。回答方式是隔离实验的清单，不是表态。
   本次做的隔离实验与结果写进 notes，作为「失败模式归因」的依据。
4. **不得为了让判据通过去调模型设定**。如果发现某个设定能让 pdHess 转正，
   可以试、可以报，但必须作为**独立的一次尝试**记录（设定 + 结果 + 是否改变结论），
   不允许用它替换掉失败的那次。

## 6. 违规处理

跑完之后如果发现判据不合适（例如 C3 的 35% 太松/太紧），**不许就地改数字**。
处理方式：保留本次结果与原始判据，另开一份 `PLAN_cross_impl_sam_v2.md` 说明改了什么、为什么改，
并把两版结果并列。判据的可信度来自「跑之前定死」，一旦事后可调就一文不值。

## 7. 产物

| 路径 | 内容 |
|---|---|
| `tools/sam2asap.R` | 转换器（SAM 11 文件 → ASAP3 dat），带数据校验 |
| `runs/cross_impl/nscod_asap3.dat` | 转换产物 |
| `runs/cross_impl/convert_check.json` | 转换校验（F3 的逐项结果） |
| `runs/cross_impl/wham_nscod/` | WHAM 侧完整产物 |
| `runs/cross_impl/comparison.json` | C1-C4 逐项结果 + 辅助诊断 |
| `library/notes/cross-impl-sam-wham.md` | 结论与方法（结论只在这一份里写一次） |

## 8. 执行顺序

1. 跑 `tools/sam2asap.R`，看 `convert_check.json` 全绿（F3）
2. 跑 `wham_fit.R --dir runs/cross_impl/nscod_asap3.dat`（F1/F2）
3. 跑 `scripts/compare_sam_wham.py`（C1-C4）
4. 把结论写进 `library/notes/cross-impl-sam-wham.md`，更新 `docs/v0.1-status.md` §9
