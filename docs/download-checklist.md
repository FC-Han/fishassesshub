# 还差什么：43 个条目的分流清单

日期：2026-11-29（第五轮更新）　｜　对应问题：「怎么还有这么多没跑通，需要我下载什么」

---

## 0. 结论先行

**你现在已经不用下载任何东西了。**（2026-11-29 更正：上一轮说「只有一个要发邮件的 Atlantis」——
那也是错的，Atlantis 的源码是公开的，见 §3.1。）

本轮（第五轮）**没有新增模型，也没有改变任何下载需求**——修的是登记：
`casal` 补了 model.yaml + validation.yaml（目录从 `casal2` 改名为 `casal`），
`cmsy`/`ss3` 补了 validation.yaml，`gadget3`/`vast` 的 blocked 卡点落成了 model.yaml。
同时删掉三处写错的 L2 豁免（`aspic`/`casal`/`ss3` 的理由都是「还没做到」而不是「做不到」），
并给校验器加了反向检查，堵住「注册表说有、目录里没有」这一类假绿。

| 分流 | 数量 | 含义 | 你要做什么 |
|---|---|---|---|
| 已跑通（有本机产物 + 可重跑脚本 + 验证记录） | **17** | SPiCT / CMSY / CMSY++ / DB-SRA / LBSPR / SS3 / SAM / WHAM / Rpath / ASPIC / JABBA / LBB / SPoRC / sdmTMB / mizer / ss3sim / **CASAL2（本轮补登记）** | 无 |
| 已装、卡在别处 | 4 | TropFishR、MLZ（ELEFAN 贴边界）、Gadget3（框架，取数未通）、VAST（数据撑不起默认空间随机场） | 无 |
| 我能自己装（CRAN 二进制） | 4 | MSEtool、DLMtool、openMSE、rfishbase | 无 |
| 我能自己装（源码 + 本机编译） | 4 | FIMS、FLCore/FLR、rceattle、ssmse | 无，除非编译失败 |
| **需要你动手** | **1** | **MULTIFAN-CL（你已下载，但包内无示例）** | **见 §3** |
| 本质不可代码调用 | 4 | FISAT II、SS-DL tool、FishPath、FRDC toolbox | 无（要用就人工点） |
| 工具与数据（没有「跑通」这个状态） | 5 | r4ss、ss3diags、ramlegacy、fishbase、dcac | 无 |
| 待核实（仓库地址/可获取性） | 4 | ASAP、AMAK、GMACS、XSA | 无，我先查 |

**为什么看起来那么多**：43 条里只有不到 30 条是「能给出评估结论的模型」，剩下的分别是
工具（读结果的）、数据源（下载的）、框架（要具体模型才有意义的）和 GUI/网页（点着用的）。
「跑通」这个词对后三类没有定义，所以它们永远停在 `not_tested`——这不是缺东西，是分类问题。

---

## 1. 已经能跑的 17 个

| 模型 | 数据族 | 验证等级 | 关键实测 |
|---|---|---|---|
| SPiCT | 剩余产量（渔获+指数） | L1（区间覆盖率实测 0.78–0.92，因此不升 L2） | `models/spict/validation/evidence/` |
| CMSY | 纯渔获 | L1（本轮补：与官方输出逐量一致；184 字段重跑 0 差异） | `models/cmsy/validation.yaml` |
| **CMSY++** | **渔获 + 一段 CPUE（贝叶斯）** | **L1（输入侧 0.00%；BSM 同机重跑噪声 4.9–7.4%）** | `models/cmsypp/validation/` |
| DB-SRA | 纯渔获 | L1 + L2 豁免（无似然） | `models/dbsra/` |
| LBSPR | 体长组成 | **L2**（2200 次正演，覆盖率 0.930–0.975） | `models/lbspr/validation/` |
| SS3 | 年龄组成 | L1（本轮补：6473 行重跑 0 实质差异；**不是**「逐位相同」） | `models/ss3/validation.yaml` |
| SAM | 年龄结构（目录式输入） | L1 | `models/sam/` |
| WHAM | 年龄结构（TMB） | L1 | `models/wham/` |
| **SPoRC** | **年龄结构（RTMB）** | **L1（对官方硬编码期望值 3.6e-7）** | `models/sporc/validation/` |
| Rpath | 生态系统（Ecopath） | L1（与 EwE 逐组对齐 3.8e-8） | `models/rpath/validation/` |
| ASPIC 7 | 剩余产量（渔获+指数） | L1（正演回收 MSY −0.56%） | `models/aspic/validation/` |
| JABBA 2.3.7 | 剩余产量（渔获+CPUE，贝叶斯） | L1（真值回收：MSY +11.7%，Fmsy −62.4%） | `models/jabba/validation/` |
| LBB（脚本） | 体长频率 | L1（官方示例跑通，输出解析契约 3 项） | `models/lbb/validation/` |
| **CASAL2** | **四份 DSL 配置（不吃 CSV）** | **L1（113 字段重跑 0 差异；末两年补充量贴界，已记 L02）** | `models/casal/validation.yaml` |
| **sdmTMB** | **空间长表（渔获+经纬度+年）** | **L1（sanity 9 项；mesh 285→111 节点使固定效应变 9.06%）** | `models/sdmtmb/validation/` |
| **mizer** | **多物种体长谱** | **L1（四条自洽检验过；官方 NS_params 通不过 validParams，记为 fail）** | `models/mizer/validation/` |
| **ss3sim** | **情景表（不评估资源）** | **L1 + 有真值的回收误差（SSB 6.36%、单向低估）** | `models/ss3sim/validation/` |

**为什么 ss3sim 不算升到 L2**：它跑的是 1 个 iteration。回收误差是**一个 realization**，
不是覆盖率。要谈覆盖率得跑几十次，本库不做那种「n=1 就宣布准确度」的事。

### 1.1 ASPIC 这轮做了什么

`D:\ASPIC7 Suite` 装好之后，先确认它是**控制台程序**而不是 GUI：
`aspic7.exe -help` 自己写着「ASPIC has no GUI — you provide an input file and receive an output file」。
所以它天然可调用，单次运行 0.2–5.6 秒。

踩到的第一个坑是**输入格式的语义**，不是调用方式：

| 坑 | 现象 | 根因 |
|---|---|---|
| `CE` 与 `CC` 混用 | 模型收敛、`B/Bmsy` 看着合理，但 `K` 偏大 67 倍、`MSY` 顶到上界 | CE 的**第二列是努力率 f**，CC 的第二列才是相对丰度。把 CPUE 填进 CE，等于告诉模型「这是努力量」 |
| `B1K` 行 | `FATAL input error: B1/K parameters, input file, line 10` | 必须在**第 10 行**；SSE 下若 `estflag=1`，还要 `min max penalty <weight>` 三段，缺一段就报这个错，但报错不区分「行错」还是「字段错」 |
| FOX 形状 | 换 FOX 直接 FATAL，LOGISTIC 同样的文件却能跑 | 第 8 行 `Maximum F, N restarts, N steps` 手册说 N steps 只在广义模型需要，**实测 FOX 少给第三个值就报错** |
| 覆盖提示 | 子进程永久挂起、外层超时杀掉、没有任何输出 | 输出文件已存在时 `aspic7` 交互提问 `Overwrite?`，stdin 是 pipe 就没有回车。适配器每次先删旧 `.fit` 并喂一个换行 |

验证用的是**已知真值的正演-反演**（`models/aspic/reference/synth_validate.py`），4 项判据跑前写死：

| 实验 | 判据 | 实测 | 结果 |
|---|---|---|---|
| E1 确定性回收 | MSY ≤5%、Bmsy ≤5%、B/Bmsy ≤10% | MSY **−0.56%**、Bmsy **+2.38%**、B/Bmsy **−1.86%** | PASS |
| E2 观测噪声 | 20 次 CV=10%，MSY 中位 ≤20%、收敛率 ≥90% | MSY 中位 **4.90%**、收敛率 **100%** | PASS |
| E3 形状错配 | LOGISTIC→FOX 的 B/Bmsy 偏移 ≤15% | **+1.19%**（0.698→0.706） | PASS |
| E6 重复性 | 同输入两次逐位一致 | 一致 | PASS |

**最该记住的是没设判据的两项（它们进的是限制台账，不是通过/不通过）：**

- **B1/K 的杠杆是 2.91 倍**。固定成 0.30 时 `MSY` 撞上界 1.027e8、`B/Bmsy` 直接变成 2.0（等于 B=K，模型失效）；
  固定 0.50 同样撞界；0.70 得 0.687、0.90 得 0.744、0.99 得 0.766。真值 0.711。
  换句话说：**B1/K 猜低 0.2，结论不是偏一点，是方向反了。**
- **序列长度改变量级，不是精度**。真值 0.711，21 年得 0.698（−1.9%）、12 年得 0.598（−16%）、8 年得 0.909（+28%），
  而三档诊断都判 `usable=True`——诊断只查内部一致性，查不出「历史太短、参考点没被约束」。

### 1.2 CASAL2 这轮做了什么

`G:\assess\casal\Casal2_Win64.zip` 解压后是 `casal2.exe` + 三个示例 + 一个 R 提取包。
**那个 R 包（Casal2_26.06.tar.gz）只负责读配置与画图，不含求解器**——所以它不能替代 exe。

官方 `Examples/Simple`（Chatham Rise hake，30 年龄组）修一处笔误后跑通：

- 笔误：`estimation.csl2` 的 profile 把 `upper_bound 10000 / lower_bound 100000` 写反，
  v26.06 解析期直接拒绝（「lower_bound value (100000) is invalid. Must be less than upper_bound (10000)」）。
  按「B0 在 1e4~1e5 之间」的意图交换两行。
- 结果（`models/casal/reference/run_casal2_demo.py`，3.7 秒）：
  **B0 = 52706.6、38 年 SSB（1975 → 2012，52631 → 26199）、末 SSB/SSB0 = 50.9%、目标函数 1367.28**，
  附 Hessian 矩阵（可算标准误）。2 条边界警告（2011/2012 补充量乘子顶到上界 3）。

另两个示例（`2stock`、`LengthBasedModel`）在 v26.06 下**跑不了**，原因是语法语义变更而不是笔误：
`categories male.west.cr+male.east.cr` 在旧版是「合并两类共享一个选择性」，新版把 `+` 当成枚举，
于是「categories 有 8 个元素、selectivities 只给 2 个」报错。**修了就不是原示例了，所以没修。**

---

## 2. 你不用动手的（我自己装 / 我自己试过）

### 2.1 TropFishR 1.6.6、MLZ 0.1.5：装好了，但我不记为跑通

- 自建 von Bertalanffy 合成体长频数（Linf=80、K=0.6、2001–2008、2 cm 组），
  `ELEFAN(method="optimise")` 搜索范围 60–110 / 0.2–1.2，结果落在 **Linf=60.0、K=0.200**（正好下边界）。
- 换包内 `synLFQ7`，跑到上边界（Linf=100）。

两处都贴边界，说明问题在**我的调用方式或数据准备**，不在包。
「装上并能调用」与「跑通」之间隔着一轮正演验证——项目里已经有两次同类教训。

### 2.2 Gadget3：装上了，能建模型、能跑，但取不到结论量

- CRAN 二进制 1.1-0（依赖 TMB / RcppEigen 已在私有库），`g3_to_r()` 能把 action 列表编译成 R 函数。
- 我用 `g3a_time + g3a_growmature + g3a_naturalmortality + g3a_initialconditions_normalcv +
  g3a_renewal_normalcv + g3a_age` 组了单种群模型，`fn(params)` 跑出 nll，
  `attr(out, "hist_fish__num")` 是 length×area×age×time 四维数组。
- **卡点**：hist 全为 0——初始条件/补充的参数命名（`init.scalar × init.age`、`rec.scalar`）
  与我的赋值没对上，`g3a_report_detail` 的输出也没进返回值。
- 判断：gadget3 是**框架**不是模型。没有具体模型就没有可比的结论量，接它等于替调用方决定
  整个模型结构。状态记 `blocked`（不是 `not_tested`：试过、跑起来了、卡在取数）。

### 2.3 CRAN 上直接能装（二进制，几分钟）

MSEtool、DLMtool、openMSE、rfishbase

（本轮从这一栏搬走了两个：**mizer** 与 **sdmTMB** 装好并实测跑通，已进 §1。）

### 2.4 要本机编译的（Rtools45 已就绪，编到 `.rlib`）

| 包 | 来源 | 说明 |
|---|---|---|
| FIMS | `NOAA-FIMS/FIMS` | C++ + R 绑定，编译重 |
| FLCore/FLR | `flr/FLCore` | 生态较重（几十个包互相依赖） |
| rceattle、ssmse | 仓库地址 **待核实** | 两个 404，可能改名或转移 |

> **VAST 已从这一栏移除**：4.0.0 编译成功、依赖装齐（INLA 用 `fmesher` 顶替），
> 但五种数据规模/结构都过不了它自己的 `check_fit`，见 §2.5。

### 2.5 VAST：编译不是问题，数据的零值结构才是

| 尝试 | 结果 |
|---|---|
| 全量 12210 条 | 40 分钟超时 |
| 随机抽样 | `Some years and/or categories have 100% encounters` |
| 分层过采样零值 | 参数退化到边界，`check_fit` 失败 |
| 补掉 2 条 `TOW.LENGTH..KM.` 的 NA | 仍失败（7 年数据撑不起默认空间随机场） |

它是 `index_model`，产出是评估的**输入指数**而不是资源状态。要真用起来，第一步不是装，
而是**降复杂度**（减 knots、去时空交互）——而那就不是「官方示例」了，结论性质要另说。

> GitHub 在本机是「能下但要用代理」：`api.github.com` 走系统代理可达，
> `remotes::install_github()` 的下载器读不到代理，所以统一改成
> 「curl 取 codeload 的 tarball → `R CMD INSTALL`」。Rpath 就是这么装上的。

---

## 3. 还需要你动手的两件（真正要你动的只有一件）

> §0 的表把「需要你动手」记作 1 条，是因为 P1 的结论是**现在别动**。
> 列在这里是为了让「为什么不动」有据可查，不是派活。

### P1　Atlantis：源码是公开的，卡的是构建与参数化，不是授权（2026-11-29 更正）

上一轮写的「要发邮件拿源码 + VS2015 编译不了」**两条都不成立**：

| 上轮说法 | 实际 |
|---|---|
| 源码不公开，要邮件申请 | 公开在 `Atlantis-Ecosystem-Model/AtlantisTrunk`（v3.6723），含源码目录、六个 VS 解决方案（2005–2015）、configure+Makefile、Dockerfile |
| VS2015 编译不了 | 仓库里有 `atlantis_VS2015.sln`；那句结论出自旧的 `Atlantis-model` wiki，是历史版本状态 |
| 预编译包要邮件要 | release 页**没有二进制资产**——这条歪打正着，但不是「要邮件」而是「确实不发二进制」 |

- **真正的门槛**：①NetCDF4 开发库 + C++ 编译器；②每个应用要一整套 BGM 几何、
  physics/biology/forcing 参数与初始化 NetCDF。框架能编 ≠ 能出一份生态结论。
- **许可证**：CSIRO 学术许可，Permitted Use 仅限评估/研究/教学，**排除商业用途**，
  且不得与 GPL 类条款的代码结合。原文写明「装/用即视为同意」，注册只是推荐 → 不阻塞获取。
  所以 `license_status` 记 `review_required`，不是 `clear`。
- **我的建议**：现在别动。要动就先定一个具体应用（哪个海区、哪套 BGM、哪些功能群），
  否则编出来也只是一份「代码能跑」的证据，与 §2.1 的 TropFishR 是同一种假跑通。

### P2　MULTIFAN-CL：你已经下载了，但包内没有示例

- `G:\assess\multifan\multifan-cl-v2.2.7.6-windows-x86_64.zip` 解压只有 7 个 DLL + `mfclo64.exe`，
  **没有任何示例数据**。`mfclo64.exe` 的用法是 `progname datafile inparfile outparfile`。
- 所以要跑它，得先自己造两样东西：`.frq`（体长频率 + 渔获 + 努力量，按渔具/区域/时间分块）
  与 `.ini`（参数与开关）。这两份格式是 MFCL 特有的定长文本，没有示例就只能照文档逐字段拼，
  而拼错不报错、只给一个「看起来合理」的结果——风险很高。
- **更划算的路**：去 `OFP-SAM/mfcl` 或 WCPFC 的技术文档里找一份 **bet.frq / bet.ini**
  （skipjack/bigeye 的公开示例）。你要是能拿到，我这边接起来就是几小时的事；
  拿不到的话，投入产出比不如今先把 TropFishR 校准。

---

## 4. LFDA：那个 R 包是个同名误会

你问「LFDA 应该有专门的 R 包吧」——**没有，而且 CRAN 上那个 `lfda` 是另一回事**：

| | CRAN `lfda` 1.1.3 | 渔业 LFDA（MRAG，Length Frequency Distribution Analysis） |
|---|---|---|
| 全称 | **Local** Fisher Discriminant Analysis | Length Frequency Distribution Analysis |
| 干什么 | 降维/特征提取（Sugiyama 2005），输入是特征矩阵 + 类别标签 | 体长频数 → 生长参数（ELEFAN / Bhattacharya）、死亡系数、VPA |
| 作者 | Yuan Tang（统计学习方向） | MRAG（英国，DFID 资助），Free Pascal + GUI |
| 关系 | **完全无关，只是缩写撞了** | — |

装 `install.packages("lfda")` 得到的是降维工具，跟渔业一点关系没有。
渔业 LFDA 本身没有 R 绑定，它是 Windows 可执行程序 + GUI，官网多次迁移，只剩归档下载。

**但功能上不需要它**：LFDA 的核心（ELEFAN 生长参数、体长转换渔获曲线、VPA）在 R 里有两套等价实现：

| 包 | 覆盖 | 状态 |
|---|---|---|
| **TropFishR** | ELEFAN / ELEFAN_GA、catchCurve、VPA、yield per recruit | 已装，ELEFAN 未校准（见 §2.1） |
| **aLBI** | 体长指标（Froese 2004）+ Cope & Punt 决策树 + 三层不确定性 | CRAN 可装，未试 |

建议：**别装 LFDA**，把时间花在 TropFishR 的校准上（那是同一批方法的现代实现，而且能自动化）。

---

## 5. Ecopath 系列：能加，而且已经加好了

`EwE6.exe` **没法**代码调用（.NET 窗体、无命令行入口、引擎是进程内单例），
但 Ecopath 模型可以：**EwE 建模 → `File > Export Model > To XML`（.eiixml）→ Rpath**。

本轮 L1 证据：Rpath 与 **EwE 自己导出的** Basic estimates 逐组对齐——
Western Bering Sea 36 组里 33 组可比，生物量最大相对偏差 **3.83e-8**、EE 最大绝对偏差 **2.10e-7**；
自建 7 功能群合成模型往返，EE 最大偏差 **4.4e-16**。

所以 `D:/Ecopath` 的用法是：**用来建模和导出，不用来跑批**。

它不能回答：没有时间维度（无 B/Bmsy、无参考点）、EE 是解出来的不是估出来的（无标准误）、
输入决定结论（实测 Benthos 的 P/B −33%，其 EE 从 0.549 升到 0.823）。

---

## 6. 下一步（按我建议的顺序）

1. **把本库的估计器接上 ss3sim**——这是目前唯一能拿到真值的路。spict / dbsra / cmsy / jabba
   都只有观测、没有真值，L1 只能停在「复现作者的输出」。接上去之后，「回收误差」对它们才是可算的。
   注意：接之前先决定每个估计器吃什么档位的数据，并跑够 iteration 数（30 个约 1 小时）。
2. **把 TropFishR 校准到能收回已知真值**——已装好，是体长族第二个实现
3. **ASPIC 补 bootstrap（BOT 模式）**——补上之后它就能给区间，也才能从 L1 升 L2
4. **CASAL2 找一个能跑的第二示例**——`Simple` 已经通了，`2stock`/`LengthBased` 的语法差异值得单独查一次
5. ~~补齐 `models/casal/model.yaml`~~ **已做（2026-11-29）**：同时发现 `cmsy`/`ss3` 缺
   validation.yaml、`gadget3`/`vast` 缺 model.yaml，都已补；`check_registry.py` 加了反向检查
   `check_package_coverage`（从注册表反查包覆盖，目录名必须等于 model_id），配 9 条测试。
6. ~~Atlantis 发邮件~~ **已取消**：源码公开，不需要申请；要动它得先定具体应用场景
7. **核实 ASAP / AMAK / GMACS / XSA 的可获取性**，再决定是我编还是你下

**不建议现在做的**：Gadget3 深挖、MULTIFAN-CL 从零造输入、Atlantis 硬上、
VAST 硬调（降复杂度能通，但那已经不是「官方示例」）。
