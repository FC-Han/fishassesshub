# FishAssessHub 模型总目录：候选清单与核实报告

生成日期：2026-11-18　｜　配套文件：`registry/models.yaml`、`tools/check_registry.py`

---

## 1. 这份清单做了什么

对渔业资源评估领域**有公开代码或文档、且被官方机构或同行评议文献实际使用**的模型与工具做了一轮系统清点，登记 43 个条目，并对每一条区分了三种核实状态：

| 状态 | 含义 | 数量 |
|---|---|---|
| `verified` | 官方仓库或文档在 2026-11-18 实际检索命中，且属官方组织名下 | 26 |
| `partial` | 存在同名仓库分属不同组织，主仓归属待确认 | 1 |
| `unverified` | 只确认了名称、方法文献或所属机构，**未确认官方 URL**（`repo` 一律为 `null`） | 16 |

**「广泛使用」的入选依据**（四条满足两条以上，按定性判断，未做引用计量）：
① 被 NOAA / ICES / SPC-WCPFC / DFO / NIWA 等机构用于常规评估；
② 有同行评议的方法学文献；
③ 有公开代码或官方文档；
④ 被 2024–2026 年的工具综述收录（如 Cope 2024 / SS-DL 系列综述）。

> 说明：本次**没有**做引用量或使用频次统计，因此不给出「排名」。清单按「角色 + 家族」组织，不按流行度排序——对模型库来说，排序会误导选型，角色与适用边界才有用。

---

## 2. 先分清三类东西，再谈清单

这是整个项目最容易出结构性错误的地方，也是你特别点出的风险。43 个条目按**角色**而非按名气分类：

| 角色 | 定义 | 条目数 | 典型 |
|---|---|---|---|
| `assessment_model` | 资源状态估计模型本体，输出 B、F、参考点 | 23 | SS3、SAM、SPiCT、JABBA、LBSPR |
| `estimation_module` | 只估参数（增长、死亡、选择性），本身不给资源状态结论 | 4 | TropFishR、MLZ、LFDA、FiSAT |
| `mse_toolkit` | 管理策略评估与闭环模拟 | 5 | openMSE、ss3sim、SSMSE、FishPath |
| `framework` | 承载多个模型的框架/平台 | 5 | FLR、FIMS、VAST、sdmTMB |
| `interface` | 后处理、诊断、报表，不自带模型 | 2 | r4ss、ss3diags |
| `index_model` | 指数标准化与时空分布，产出评估的**输入** | 2 | VAST、sdmTMB |
| `data_source` | 基准数据或生活史参数 | 2 | RAM Legacy、FishBase/FishLife |

三个必须点明的边界：

1. **TropFishR 不是评估模型。** 它估 Linf、K、M、Z、选择性，是 LBSPR / LBB / VPA 的**输入参数来源**。把它标成 assessment_model，智能体会拿 ELEFAN 的输出当资源状态结论。
2. **SAMtool ≠ SAM。** SAMtool 是 Blue-Matter 的方法工具箱（含 SCA、SP、DDSS），SAM 是 DTU 的状态空间模型（R 包名 `stockassessment`）。两者无代码继承关系。更麻烦的是 **openMSE 一个包同时装了管理程序（DLMtool）和评估方法（SAMtool）**——「模型 / 软件 / 管理程序混在一起」在这个包里是物理同处，必须靠 `role` 字段拆开。
3. **VAST / sdmTMB 是 `index_model`。** 它们产出 CPUE 标准化指数与分布指标，不是资源状态。这一条对你的 SDM 方向反而最关键：三维生态位那套产出同样属于「输入层」，不该和评估结论同层展示。

---

## 3. 清单总表

### 3.1 剩余产量模型（surplus_production，7）

| ID | 模型 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `spict` | SPiCT | assessment_model | R + TMB | `DTUAqua/spict` | 未核实 | 1 |
| `jabba` | JABBA | assessment_model | R + JAGS | `jabbamodel/JABBA` | 未核实 | 1 |
| `cmsy` | CMSY | assessment_model | R | `SISTA16/cmsy` | 未核实 | 1 |
| `cmsypp` | CMSY++ | assessment_model | R | **未确认** | 未核实 | 1 |
| `aspic` | ASPIC | assessment_model | 独立 C 程序 | **未确认** | 未核实 | 3 |
| `dbsra` | DB-SRA | assessment_model | R（实现分散） | **未确认** | 未核实 | 2 |
| `dcac` | DCAC | assessment_model | R（实现分散） | **未确认** | 未核实 | 3 |

### 3.2 基于体长的方法（length_based，7）

| ID | 模型 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `lbspr` | LBSPR | assessment_model | R | CRAN `LBSPR` | 已核实（L2 独立正演） | 1 |
| `lbb` | LBB | assessment_model | R + JAGS | **未确认** | 未核实 | 2 |
| `ss_dl_tool` | SS-DL Tool | assessment_model | R + Shiny（SS3 框架） | `shcaba/SS-DL-tool` | 未核实 | 2 |
| `tropfishr` | TropFishR | estimation_module | R | CRAN `TropFishR` / `tokami/TropFishR` | 未核实 | 2 |
| `mlz` | MLZ | estimation_module | R | **未确认** | 未核实 | 3 |
| `lfda` | LFDA / CEDA | estimation_module | 独立程序 | **未确认** | 未核实 | 3 |
| `fisat` | FiSAT II | estimation_module | Windows 桌面 | **未确认** | 未核实 | 3 |

### 3.3 年龄结构综合评估（age_structured_integrated，11）

| ID | 模型 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `ss3` | Stock Synthesis 3 | assessment_model | ADMB (C++) | `nmfs-ost/ss3-source-code` | CC0-1.0（待以 LICENSE 为准） | 1 |
| `sam` | SAM | assessment_model | R + C++ | `fishfollower/SAM`（r-universe） | 未核实 | 1 |
| `wham` | WHAM | assessment_model | R + TMB | **未确认** | 未核实 | 2 |
| `asap` | ASAP | assessment_model | ADMB | **未确认** | 未核实 | 2 |
| `multifan_cl` | MULTIFAN-CL | assessment_model | C++ (ADMB) | `PacificCommunity/multifan-cl` | Simplified BSD | 2 |
| `sporc` | SPoRC | assessment_model | R + TMB | `chengmatt/SPoRC` | 未核实 | 3 |
| `amak` | AMAK | assessment_model | ADMB | **未确认** | 未核实 | 3 |
| `casal` | CASAL | assessment_model | C++ (ADOL-C) | **未确认** | 未核实 | 3 |
| `gadget2` | Gadget2 | assessment_model | C++ | `gadget-framework/gadget2` | 未核实 | 3 |
| `gadget3` | Gadget3 | assessment_model | C++ | `gadget-framework/gadget3` | 未核实 | 3 |
| `gmacs` | GMACS | assessment_model | ADMB | `GMACS-project/GMACS_tpl-cpp_code` | 未核实 | 3 |

### 3.4 VPA 类与框架（1 + 4）

| ID | 模型 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `xsa` | XSA | assessment_model | R (FLR) | **未确认** | 未核实 | 3 |
| `fims` | FIMS | framework | C++ + R | **未确认** | 未核实 | 1 |
| `flr` | FLR | framework | R | `flr/FLAssess` / flrproject.org | GPL | 2 |
| `vast` | VAST | index_model | R + TMB | `James-Thorson-NOAA/VAST` | 未核实 | 3 |
| `sdmtmb` | sdmTMB | index_model | R + TMB | `pbs-assess/sdmTMB` | 未核实 | 3 |

### 3.5 生态系统模型（4）

| ID | 模型 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `rceattle` | CEATTLE | assessment_model | R + TMB | `grantdadams/Rceattle` | 未核实 | 3 |
| `atlantis` | Atlantis | framework | C++ | `Atlantis-Ecosystem-Model` | 未核实 | 3 |
| `rpath` | Rpath | framework | R | noaa-edab.github.io/Rpath | 未核实 | 3 |
| `mizer` | mizer | framework | R | **未确认** | 未核实 | 3 |

### 3.6 MSE 与决策支持（5）

| ID | 工具 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `openmse` | openMSE（MSEtool+DLMtool+SAMtool） | mse_toolkit | R | `Blue-Matter/openMSE` | GPL-3 | 1 |
| `ss3sim` | ss3sim | mse_toolkit | R | `ss3sim/ss3sim` | 未核实 | 2 |
| `ssmse` | SSMSE | mse_toolkit | R | `nmfs-ost/SSMSE` | MIT | 3 |
| `fishpath` | FishPath | mse_toolkit | Web | fishpath.org | 未核实 | 3 |
| `frdc_toolbox` | Stock Assessment Toolbox | mse_toolkit | Web | toolbox.frdc.com.au | 未核实 | 3 |

### 3.7 工具链与数据（4）

| ID | 工具 | 角色 | 引擎 | 官方来源 | 许可证 | 批 |
|---|---|---|---|---|---|---|
| `r4ss` | r4ss | interface | R | `r4ss/r4ss` | 未核实 | 1 |
| `ss3diags` | ss3diags | interface | R | `jabbamodel/ss3diags`（待确认主仓） | 未核实 | 2 |
| `ramlegacy` | RAM Legacy DB | data_source | R | `ropensci/ramlegacy` | MIT | 2 |
| `fishbase_fishlife` | FishBase / FishLife | data_source | DB + R | **未确认** | 未核实 | 2 |

---

## 4. 六个必须知道的坑（都是这次核实出来的，不是推测）

1. **SPiCT 不在 CRAN。** 直接访问 CRAN 的 `spict` 包页返回 404。正确安装方式是 `remotes::install_github("DTUAqua/spict/spict")`，Windows 还需要 Rtools。网上大量二手教程写 `install.packages("spict")`，照抄必失败——这正好是「AI 照着旧文档装包」的典型翻车场景。

2. **JABBA 有一堆同名仓库。** 检索会同时命中 `jabbamodel/JABBA`（官方）、`JustBayle/JABBA`、`efletcherPIFSC/JABBA` 等镜像或 fork。仓库页里都写着同一段 README，肉眼几乎无法分辨。只能认组织名。

3. **SAM 的包名不叫 sam。** 是 `stockassessment`，主分发走 `fishfollower.r-universe.dev`，不是 CRAN。

4. **SAMtool ≠ SAM，且 openMSE 把 MPC 和评估模型装在一个包里。** 见第 2 节。

5. **MULTIFAN-CL 2025 年才开源。** 之前是许可分发，现在是 Simplified BSD、版本 2.2.7.6，但仓库只有 4 次提交，文档仍以 PDF 用户指南为主。「有 GitHub 仓库」不等于「能一条命令跑通」——它大概率是第一批里适配成本最高的一个。

6. **许可证是最大合规风险：43 条里只有 6 条有明确许可证信息。** GitHub 上没有 LICENSE 文件在法律上默认「保留所有权利」，**不能当开源使用**。而 FishAssessHub 计划公开发布并再分发示例数据，这一点不解决就是硬伤。SPiCT 与 JABBA 的仓库文件树中均未见 LICENSE 文件（以仓库根目录文件列表为准）——它们恰好是你第一批要做的两个。

---

## 5. 第一批的调整建议

你的原方案是 CMSY++ / LBSPR / SPiCT / JABBA / SAMtool / SAM / SS3 / FIMS。我建议做 4 处调整，理由都是可核实的：

| 调整 | 原方案 | 建议 | 理由 |
|---|---|---|---|
| ① CMSY++ 降级 | 第一批执行 | 先用 **CMSY** 走到 L1，CMSY++ 等官方代码渠道核实后再进 | CMSY 有自称 official 的仓库与 2019 用户指南；CMSY++ 只确认到 2021 用户指南（DOI），代码分发不确定 |
| ② r4ss 提前 | 未列入 | 把 `r4ss` 提到第一批 | SS3 的输出解析、回顾性、敏感性都靠它；自己解析 `report.sso` 是无底洞 |
| ③ FIMS 移出执行库 | 首批可执行目标 | 只做 L0 文档跟踪 + 季度复查 | 框架仍在建设、模块不全、接口未稳定，现在写适配器会被反复推倒重写 |
| ④ 追加 SS-DL（可选） | 未列入 | 作为第九个候选 | 它跑在 SS3 架构上，跑通它等于预付一部分 SS3 适配成本，且体长型 data-poor 是刚需 |

**更可验收的首版成功标准**（替代「整理 30–50 个」这类过程指标）：

- 5 个模型（SPiCT、JABBA、CMSY、LBSPR、SS3）达到 **L2**：能复现官方示例、输出与参考结果在容差内一致、诊断项全部可程序化判定；
- 每个模型一份 `model.yaml` 通过 schema 校验，且 `applicability_rules` 里至少 3 条规则是**可机检的**（不是自然语言描述）；
- 许可证 100% 有结论（允许「不可再分发，仅调用」这种结论）。

「整理了多少个」不是成功指标，「几个能跑通且可复现」才是。

---

## 6. 覆盖缺口（诚实说明）

- **16 条没有官方 URL**：ASPIC、DB-SRA、DCAC、LBB、MLZ、LFDA、FiSAT、WHAM、ASAP、AMAK、CASAL、XSA、FIMS、mizer、FishBase/FishLife、CMSY++。其中 WHAM 与 ASAP 最可能进第二批，应优先补。
- **完全没有覆盖**：ICCAT 自身体系的 VPA/BSP 实现、IOTC 与 CCSBT 的评估实践、贝叶斯工具（如 fishStan）、以及中国近海常用的本地化流程（多为 ELEFAN + 经验公式组合，少有独立软件）。这批对「面向中国渔业」的定位可能是缺口，建议单独一轮。
- **没有量化使用频次**：所以本清单不能回答「哪个模型用得最多」，只能回答「哪个模型有官方来源、扮演什么角色」。

---

## 7. 待核实清单

| 类别 | 数量 | 处理方式 |
|---|---|---|
| 官方 URL 未确认 | 16 | 逐个访问作者机构页或文献 Data Availability 声明；确认前 `repo` 保持 `null` |
| 许可证未确认 | 37 | 优先审计 SPiCT、JABBA、LBSPR、SAM（第一批要公开发布的） |
| 主仓归属存疑 | 1 | `ss3diags` 在 `jabbamodel` 与 `nmfs-ost` 两个组织下均有同名仓库，需确认哪个是主仓 |
| SS3 许可证口径 | 1 | 第三方索引显示 CC0-1.0，需以仓库 `LICENSE` 文件原文为准 |

---

## 8. 下一步（按优先级）

1. **补 WHAM / ASAP / FIMS 的官方入口**——它们是第二批和一票否决项（FIMS 决定长期路线，不核实就没法判断要不要等）。
2. **许可证审计前五个**——SPiCT、JABBA、CMSY、LBSPR、SS3。这决定 FishAssessHub 能不能公开发布。
3. **定 `model.yaml` 的 JSON Schema**——当前 yaml 只是目录层；模型深描层需要的字段（输入 Schema、参数约束、适用规则、失败模式）还没定。
4. **SPiCT 竖切片**——装包、跑 handbook 示例、记录报错与耗时。跑通之前不要写它的 `model.yaml`，否则写的是想象。
5. **用 ramlegacy 搭 benchmarks**——有官方评估结果作参照，L2 的「复现」才有客观标准。

---

## 附：如何复现本报告的核实结果

```bash
# 环境：Windows / Git Bash，python 3.13 + pyyaml 6.0.3
cd G:/assess
python tools/check_registry.py
# 期望输出：条目总数 43，link_status 分布 {verified:26, partial:1, unverified:16}
#           batch 分布 {1:10, 2:12, 3:21}，已登记许可证 6/43
#           通过：结构、词表与链接纪律均符合规范。
```

校验脚本强制三条纪律：未核实的条目不携带任何 URL；声明核实过的必须有可访问入口；许可证为空时不允许在备注里断言「可自由分发」。
