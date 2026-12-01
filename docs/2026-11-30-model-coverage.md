# 模型覆盖扩展：24 个未测条目里跑通 7 个

日期：2026-11-30　｜　起点：`registry/models.yaml` 43 条中 24 条 `not_tested`、2 条 `blocked`
｜　结果：**7 个新增 `runs_example` + `l1_software_repro`**，1 个尝试后失败，14 个未动

> **追加（同日晚，见 §9）**：§6 里判为 failed 的 SSMSE 和 §7 里没动的 openmse
> **后来都跑通了**，fishbase_fishlife 也补了登记。累计 `runs_example` 从 19 条增到 **26 条**。
> 前文的数字保持当时原样不改——把「当时判错、后来修正」的过程留着，比事后抹平成一条直线更有用。

> **追加（2026-12-01）**：11 条「永远跑不通」的条目已移出活跃池——`multifan_cl` 差 120 字节内存块、
> `gadget3` 是框架不是模型、其余 9 条连代码都没有。活跃台账 **43 → 32 条，且全部 `runs_example`**，
> `not_tested` / `blocked` 归零。移出理由、重启条件与完整档案在 `registry/archive/dropped.yaml`，
> 它同时是一道闸：那 11 个 id 再回到活跃台账，单测会报错。下文所有「43 条」都是 11-30 当天的状态。

---

## 1. 一句话结论

这一轮把「体长频率」与「SS3 后处理」两条线补齐了，并且第一次跑通了**多物种评估模型**。

| 模型 | 类别 | 状态 | 最关键的一个实测数 |
|---|---|---|---|
| **r4ss** | SS3 后处理 | ✅ runs_example | 读 OM 得到的 `SSB_Virgin` 与 `truth.json` **rel = 0.000%** |
| **TropFishR** | 体长频率 | ✅ runs_example | ELEFAN_GA 的 φ′ 偏 **+2.5%**；标准 ELEFAN 贴边界 |
| **MLZ** | 体长频率 | ✅ runs_example | ML 与 MLCR 的 Z 趋势**方向相反** |
| **ss3diags** | SS3 诊断 | ✅ runs_example | 游程检验 p=0.05；4 项诊断通 2 项 |
| **ramlegacy** | 数据源 | ✅ runs_example | 56 表 / 1,372 stock / 951,775 行 |
| **rceattle** | 多物种评估 | ✅ runs_example | 3 物种、310 参数、3.8 秒收敛 |
| **fishbase_fishlife** | 生活史参数 | ✅ runs_example | 见 §5 |
| SSMSE | 闭环 MSE | ❌ failed | 安装成功，最小闭环在开发 OM 阶段失败 |

`models/*/validation.yaml` 从 17 份增到 25 份；注册表 43 条不变（这一轮没加新模型，只把已有的跑起来）。

---

## 2. r4ss：用第二个解析器核对了「真值」本身

这是本轮最有分量的一条，因为它不是在验模型，是在**验本库自己的真值**。

sd3sim 的 `truth.json` 一直是 `run_truth_scenario.R` 用正则从 `Report.sso` 里抓的。它从来没有被第二份代码复核过——如果那个正则抓错了字段，过去五轮的回收检验全部建立在错的真值上。

r4ss 读同一批 OM 目录：

| 量 | r4ss 读出 | truth.json | 相对差 |
|---|---|---|---|
| SSB_Virgin | 4,084,180,000 | 4,084,180,000 | **0.000%** |
| SSB_MSY | 1,417,980,000 | 1,417,980,000 | **0.000%** |
| Dead_Catch_MSY | 164,172,000 | 164,172,000 | **0.000%** |

三项逐位相同。**真值这一层现在是双源交叉核对过的。**

顺带得到两个副产品：

- **OM 的梯度是 3.14e-14，EM 是 3e-5 ~ 1.7e-4**。前者证明「OM 确实是按真值跑出来的」，后者是正常的估计收敛。
- **OM 组跨 5 次迭代 sd = 0，EM 组 CV 6.70%**。分组前混算得到 4.47%——那个数既不是迭代变异也不是估计误差，是两者加权。**它看起来非常合理，这正是危险的地方。**

r4ss 读出的 SS3 EM 表现：`SSB_Virgin` 均值 +0.33%（区间 −5.05% ~ +11.44%），`Dead_Catch_MSY` 均值 +0.30%。比四个剩余产量模型在同一份数据上的 |rel| 小一个量级——但**不可并列**，SS3 吃的是与 OM 同构的年龄结构数据，SP 模型只有渔获+指数。

---

## 3. TropFishR：把「ELEFAN 贴边界」从一个观察变成一条诊断

上一轮留的悬案是「ELEFAN 结果贴边界」。这轮换了数据源——用包里带**文档化真值**的 `synLFQ4`（Linf=80、K=0.5、C=0.75、M=0.5、F=0.5、25 个月度样本），问题就清楚了：

| 配置 | Linf | K | φ′ | rel(φ′) | 贴边界 |
|---|---|---|---|---|---|
| ELEFAN（三种网格都一样） | **160.00** | 0.1500 | 1.3802 | −13.8% | **Linf 上界** |
| ELEFAN_GA（40 / 60） | 75.75 | 0.5789 | 1.6420 | **+2.5%** | 无 |
| ELEFAN_GA（20 / 30） | 75.12 | 0.7338 | 1.7413 | +8.7% | 无 |
| ELEFAN_GA on synLFQ5 | 77.06 | 0.5437 | 1.6222 | +1.3% | 无 |

**三套完全不同的网格配置全部收敛到 Linf=160、K=0.15，φ′ 一位小数不差。** 这不是「ELEFAN 算错了」，是响应面沿 K–Linf 脊线是平的——目标函数只认 `φ′ = log10(K) + log10(Linf)`。所以：

> 报 ELEFAN 的 Linf 或 K 没有意义，只能报 φ′；要报 Linf/K 就必须用 ELEFAN_GA。

而且 **GA 的设置本身会改变结论**：同 seed 下 40/60 给 +2.5%，20/30 给 +8.7%，差 3.5 倍。所以引用「ELEFAN_GA 偏 2.5%」必须连设置一起报。

死亡率链条最值得记：

| 量 | 估计 | 真值 | 相对误差 |
|---|---|---|---|
| Z（catchCurve） | 0.975 ± 0.033 | 1.0 | **−2.5%** |
| M（Then_growth, 假定 20 ℃） | 0.663 | 0.5 | **+32.6%** |
| F = Z − M | 0.312 | 0.5 | **−37.6%** |

**Z 估得准，不代表 F 估得准。** Z 那 −2.5% 的精度被 M 的 +32.6% 完全吃掉。而合成数据根本没给生成水温——20 ℃ 是我填的占位值。所以这条 fail 的准确读法是「在没有温度信息时用经验式拆 Z 不可靠」，不是「Then 的公式错了」。

---

## 4. MLZ：两个变体给出相反的趋势判断

MuttonSnapper（波多黎各羊鱼，1983–2006）：

| 变体 | Z（拐点前） | Z（拐点后） | 拐点 | ΔZ |
|---|---|---|---|---|
| ML（ncp=0） | 0.597 ± 0.045 | — | — | — |
| ML（ncp=1） | 0.506 ± 0.028 | 1.004 ± 0.136 | 1992.7 | **+0.498** |
| MLCR（ncp=1, WPUE） | 0.695 ± 0.080 | 0.349 ± 0.051 | 1997.0 | **−0.346** |

**方向相反。** 这不是精度差异：ML 只用平均体长，把体长下降读成 Z 上升；MLCR 引入 CPUE 后发现 CPUE 也在变，于是把体长下降部分归给补充量。

所以「MLZ 认为捕捞压力在上升还是下降」在这份数据上**没有唯一答案**。这条判 fail，但它判的不是「MLZ 错了」，是「本库不能从它拿单一趋势结论」。

另一个发现：**这份数据集没有 M**（`M` 槽长度为 0），所以只能得 Z、得不到 F。脚本检测到后跳过 F 计算，JSON 里写 `M_available=false` ——不拿文献常见值填空。

---

## 5. ss3diags / ramlegacy / rceattle / fishbase

**ss3diags（4 项诊断通 2 项）**

- `SSrunstest`：Survey 指数 runs.p=0.05、Passed
- `SSrmse`：CPUE RMSE = 13.1%（75 观测）；len 0.09 秒
- `SSsettingsBratioF`：**失败**，`strsplit(ss3rep[["F_report_basis"]], ";") : non-character argument` —— ss3sim 生成的模型该字段不是字符串。输入口径不匹配，未绕过
- `SShcbias`：未跑，需先做 5 次 retro peels（约 12 分钟）

**ramlegacy（两个坑）**

v4.44：56 张表、1,372 个 stock、951,775 行。两个坑都写进了脚本：

1. `load_ramlegacy()` 直接坏 —— `v4.44.rds` 里某条 URL 含 NUL 字节，`readRDS` 报 `embedded nul in string`。回退到同包 `DBdata.RData` 才成功（1.7 秒、56 个对象）。
2. `tsid` 带单位后缀，实际是 `SSB-MT` 不是 `SSB`。按 `SSB` 精确匹配得 0 行。

演示取到 PSOLEPCOAST（Eopsetta jordani，US West Coast），222 年、SSB 3.35e4 → 1.03e4。

**rceattle（本库第一个跑通的多物种评估模型）**

BS2017SS，1979–2017，投影到 2050，310 个参数，3.8 秒，目标函数 10241.03。

| 物种 | B0 | SSB(2017) | 耗竭率 | F |
|---|---|---|---|---|
| Pollock | 1.027e7 | 6.366e6 | 0.719 | 0.1009 |
| Cod | 6.525e5 | 2.396e5 | 0.408 | 0.3021 |
| Arrowtooth flounder | 2.346e5 | 3.661e5 | 0.836 | 0.0259 |

两个坑：CRAN 上没有这个包（要从 GitHub `grantdadams/Rceattle` 装，带 TMB 编译）；数据集叫 `BS2017SS` 但 `nspp=3`，按名字判断物种数会错。还有一条要盯：三个物种的 steepness 都是 0.99 —— `estimateMode=0` 下那是初值不是估计值，不能引用。

**fishbase_fishlife**

`rfishbase` 5.x 改用 duckdb 后端，**首次调用会下载整份 FishBase 快照并建库**，单物种查询就要几分钟。这使它可以跑、但不适合放进「一键跑全部」的热路径。这条要写进使用约束。

---

## 6. 没做成的：SSMSE

SSMSE 0.4.0 装成功（含自带 SS3 二进制 `bin/Windows64`），`create_sample_struct()` 也能生成抽样结构。但 `run_SSMSE()` 在**开发 OM 阶段**就失败：

```
Iteration 1 failed in directory .../runs/cod
```

不到 1 分钟返回，场景目录建了但是空的，没有更细的日志。换了两种配置（`MS_vec="no_catch"` 与 `"EM"`、`nyrs_assess` 1 与 2）都是同一处失败。

**根因未定位。** 已排除：SS3 可执行（单独跑 cod 模型 66 秒成功）、抽样结构生成（成功）。剩下的怀疑点是它内部复制模型文件的路径处理与 `ss3.exe` 的放置约定，但没验证。

按本库纪律：**没查清就写没查清**，不写成「环境问题」。登记为 `execution_status: failed`。

---

## 7. 没动的 14 个，以及为什么

| 模型 | 没动的理由 |
|---|---|
| xsa / flr | FLR 栈（FLCore 等）在 Windows 上安装链长且易断；`flr` 还是 `review_required` |
| fims | 纯 C++ 框架 + R 绑定，编译量大；`documentation_status` 一直停在 in_progress |
| asap / amak / gmacs / multifan_cl | ADMB 系，需 ADMB 编译器或预编译二进制；本机无 ADMB |
| gadget2 / atlantis | 大型 C++ 工程，编译与配置成本高；atlantis 还是 `review_required` |
| lfda / fisat | 独立可执行 / Windows 桌面程序，非脚本化 |
| dcac | 版本分散，无单一发布形态 |
| ss_dl_tool | Shiny 应用，需交互 |
| fishpath / frdc_toolbox | Web 决策支持工具，不是可执行模型 |
| openmse | MSEtool 已装，但组装 OM 需要手写 `new("OM", ...)`（上一轮已记录） |

这 14 个的共同点：**卡在「不是跑不起来，是跑起来的成本高于这一轮能承担」**，而不是「不值得跑」。下一轮按「ADMB 系」与「C++ 编译」两批处理更划算。

---

## 8. 过程中自己犯的错（都修了，记在这里）

1. **`SSrunstest` 的返回是 data.frame，不是 `list$RunsTest`** —— 第一版拿到 0 列 0 行的空表还打印了「ok」。
2. **`n_points` 用 `length(zz$reg_int)`** —— `reg_int` 是起止索引 `c(9,55)`，`length()` 恒为 2。真实点数是 47。
3. **`M_empirical` 返回 1×1 矩阵** —— JSON 里变成 `[[0.663]]` 嵌套数组。
4. **R 在 C locale 下把中文写进 JSON 会变乱码** —— `nchar("按体长")` 返回 15 而不是 5，jsonlite 把非法 UTF-8 转义成 `f\f\td=...`。三个新脚本都加了 locale 守卫。
5. **`MLZ::M` 槽是空的** —— 我一开始按「M 是输入的一部分（0.27）」写，实际它不存在。
6. **ramlegacy 的 `tsid` 带单位后缀** —— 按 `SSB` 匹配得 0 行，还以为是数据缺失。

前四个都属于「程序没报错，但产物是错的」——这是我最容易漏的一类。

---

## 9. 第二轮补测：把 §6 的失败翻案，再进一个 MSE 框架

### 9.1 先说我上一轮错在哪

§6 判 SSMSE「根因未定位、登记为 failed」，§7 判 openmse「需要手写 `new("OM", ...)`」。
两条结论**都是错的**，而且错法不同：

- **SSMSE** 不是环境或路径问题，是我漏了一个必填参数。`run_SSMSE()` 用
  `tryCatch(error = function(e) e)` 把每次迭代包起来，只 `message` 一句
  「Iteration N failed in directory …」，真正的错误字符串放进返回值的
  `errored_iterations$error` 列。我当时只看了日志、没看返回值，于是一个
  「sample_struct 是必填」的配置错误，被读成了「环境问题」。
- **openmse** 不是没有现成 OM，是我按老教程找。官方给了 `OMexample(dir)` 导出
  xlsx 模板 + `XL2OM(xlsx)` 读回 OM 这条转换路，根本不需要 `new("OM", ...)`。

两条的共同教训：**「跑不通」这个判断本身也需要证据**。这次能翻案，靠的都是
把工具自己吞掉的错误重新捞出来。

### 9.2 三个新增的实测结果

| 模型 | 状态 | 关键实测数 | 最重要的负面发现 |
|---|---|---|---|
| **SSMSE** | ✅ runs_example | 83.3 秒；建议渔获 207.7→174.5 Mt（−16.0%）；OM 真值 SSB 1.898e9→1.650e9（−13.1%），末期耗竭 0.425 | EM 与 OM 是**同一套文件**，那 +0.89% 的吻合不含错配误差 |
| **openmse** | ✅ runs_example | 5.5 秒；110 个 MP 可用；4 个 MP × 8 实现 × 10 年 | **FMSYref 参照策略自己跑偏**：SB/SBMSY=0.605、F/FMSY=1.315 |
| **fishbase_fishlife** | ✅ runs_example | 53 条体长-体重关系（40 条 TL）、3 组生长参数 | 单物种冷启动 **276.5 秒**；Linf 148/115/116、K 0.12/0.208（差 73%） |

### 9.3 SSMSE：闭环真的闭上了，但数不能用

`run_SSMSE()` 跑通后，两条轨迹互相对得上：

- 建议渔获在 106 年评估后出现拐点（182.01 → 187.82 Mt，+3.19%），说明 EM 的输出
  **确实**接进了策略，闭环不是摆设。
- OM 真值 SSB 从 1.898e9 单调降到 1.650e9，末期耗竭率 0.425，落在 SSB_MSY 之上、
  当前状态之下——符合「恒 F_MSY 下缓慢向平衡收敛」的预期，没有把种群搞崩。

但两个边界必须一起说，否则这些数会被当成「这套评估够用」的证据：

1. **EM 与 OM 是同一套文件**（都拷自 `SSMSE::extdata/models/cod`）。这是官方示例的做法，
   代价是偏差里只有抽样噪声、没有模型错配。真实 MSE 必须用不同结构的 EM，
   偏差会大一个量级。
2. **iter=1**。MSE 的结论是分布（「100 次实现里跌破 10% B0 的概率」），n=1 给不出概率。

所以它停在 L1，`agent_ready=false`，不产出任何管理建议。

### 9.4 openmse：跑通了，但跑出来的东西不对

这条最有意思：**引擎正常工作，结果是错的**，而且错得有据可查。

`FMSYref` 按定义就是「用真值 F_MSY」，正常应把 SB/SBMSY 稳在 1 附近。
实测末年 SB/SBMSY=0.605、F/FMSY=1.315——参照策略的实际捕捞强度比 F_MSY 还高 31%，
种群还在往下走。**连参照策略都不自洽**，说明读进来的 OM 与它的参考点对不上。

原因找到了，在 `XL2OM()` 的 warning 里：

```
M2 Mexp Mgrad Period Amplitude Kgrad Linfgrad are not valid slots in object class Stock
SelYears AbsSelYears L5Lower L5Upper LFSLower LFSUpper VmaxLower VmaxUpper ... Fleet
Ibiascv FMSYbiascv are not valid slots in object class Obs
```

官方示例表比包版本新，这些列被**静默忽略**。于是 OM ≠ 表里写的那个 OM，
参考点自然对不上。在这种情况下比较 4 个 MP 的优劣，是在比较噪声。

我把这些 warning 用 `withCallingHandlers` 全部收下来写进报告——不是为了好看，
是因为**没有这批 warning，「参照策略跑偏」就是一个查不出原因的怪现象**。

另一个坑值得单列：只 `library(MSEtool)` 时 MP 名字找不到，`runMSE()` **不报错**，
只 warning 一句 `object 'AvC' not found`，然后返回一个 `Hist` 对象。
看起来就是「跑完了，但读不到结果」。脚本里因此加了硬断言 `stop() if (!is(mse,"MSE"))`。
这类「失败伪装成成功」比直接报错危险得多。

### 9.5 fishbase_fishlife：查得到，不等于能直接拿去用

- **慢**：rfishbase 5.x 换 duckdb 后端，首次调用拉整份 FishBase 快照，单物种 **276.5 秒**。
  比本库任何模型单次拟合都长（SS3 66 秒、CEATTLE 3.8 秒），进不了交互链路。
- **多套值并存**：`Gadus morhua` 的 Linf 有 148/115/116（差 29%）、K 有 0.12/0.114/0.208
  （差 73%）。FishBase 并列不同水域不同年份的独立研究，不替你选。
  取第一个 = 随机挑一份研究；取平均 = 编一个文献里不存在的种群。
- **口径混用**：53 条体长-体重关系里只有 40 条显式标 `Type=TL`，其余 13 条 `Type` 为 null。
  null 不代表「是 TL」也不代表「不是」，代表口径未声明——两个计数必须分开报。
- **只覆盖了半条**：FishLife 包没装没跑，所以 r/M 的预测值本轮零实测。

许可仍是 `unknown`（有条款但非软件许可证），仓库内不分发数据，证据里只留 3 行摘录。

### 9.6 顺带修掉的一个分类错误

`tropfishr` / `mlz` 跑通后，`tools/kb.py` 的 `classify()` 先判状态再判角色，
于是它们落进「已实测跑通」，在可用性表上和评估模型长得一模一样——
「跑通 = 能做评估」这个误读就是这么来的。改成**先判角色再判状态**：
参数估算模块即便跑通也留在 `param_module`，依据里写明
「已实测跑通（l1_software_repro），但产出是参数不是资源状态」。

`tests/test_explain.py` 原来断言 `bucket == "tested"` 的集合等于 `runs_example` 全集，
这两条不变式在这一处冲突了。拆成两半查：`tested` 集合 = `runs_example` 且非参数模块，
`param_module` 里属于 `runs_example` 的必须等于参数模块那部分，两半合起来仍是全集。
既不会谎报「跑过」，也不会把参数模块混进评估模型。

### 9.7 本轮总数

| 分类 | 条数 |
|---|---|
| 已实测跑通（`runs_example` + `l1`，其中 1 条 `l2`） | 24 |
| 参数估算模块·已跑通（单列） | 2 |
| 实测卡住（`blocked`） | 2 |
| 未排期（纯 R，未尝试） | 3（dcac / flr / xsa） |
| 未排期·需本地编译 | 9（ADMB 系 4、C++ 4、桌面 1） |
| 非拟合模型（角色决定） | 3 |
| **合计** | **43** |

`runs_example` 累计 **26 条**（19 → 26）。三项一致性检查全过：
`check_registry.py`、`kb.py --audit`、`license_audit.py check`，单元测试 589 项全绿。

剩下的门槛没变，还是那两类：**ADMB 系**（asap/amak/gmacs/multifan_cl，本机无编译器）
与 **C++ 编译**（fims/gadget2/atlantis）。外加 flr/xsa 卡在 FLCore 没有 R 4.6.1 的版本。

---

## 10. 第三轮：翻了三处旧判断，`runs_example` 到 29

这一轮的目标不是「多跑几个」，是把剩下 17 条逐条判死或判活。判的过程中又翻了自己三处旧案。

### 10.1 三处翻案

| # | 上一轮的判断 | 实际情况 | 差在哪 |
|---|---|---|---|
| 1 | 「FLCore 没有 R 4.6.1 的版本，flr/xsa 做不了」 | FLCore 2.6.34 的 Depends 只要 `R(>= 4.0)`，从 GitHub 一次装通 | 只查了 CRAN。FLCore 已从 CRAN 下架，但 flr 组织的仓库一直在维护 |
| 2 | 「VAST 的 check_fit 失败，判 blocked」 | `check_fit()` 返回的是**「是否发现问题」**，`TRUE` 才是有问题。返回 `FALSE` 是健康 | 按字面理解把一次成功的拟合读成了失败 |
| 3 | 「FLAssess 的 VPA 调用后静默退出」 | 三次复现结果不一致：一次返回 `FLVPA`，两次零输出终止（退出码读到 0 和 1） | 单次观察当成了结论。真实状态是**不可复现**，比「挂了」和「能用」都更麻烦 |

第 2 条最值得记：`check_fit` 的源码是 `return(invisible(problem_found))`，函数名和返回值语义反着来。这不是 VAST 的错，是我读函数时不看返回定义。代价是上一轮多花了四十分钟，还把一个可用的模型判成了 blocked。

### 10.2 三个新增的实测结果

| 模型 | 耗时 | 关键实测数 | 最该记住的一条 |
|---|---|---|---|
| **FLR / XSA** | 2.4 s | ple4 的 10 年龄组 × 61 年；终端 SSB 257,705、Fbar 0.418；5 套索引 975 点 RMS 0.7605 | 6 套索引里只有 5 套真正参与：BTS-Isis-early 落在 `tsrange=20` 窗口外，q 估成 0、残差 −Inf。不剔除就取平均，RMS 会变成 Inf |
| **VAST** | 286 s | 指数 1985→2010 **+130.78%**（峰值 1999）；重心南移 **23.2 km**、东移 11.9 km；有效面积仅 −3.14% | `t_i` 必须紧凑编码。按 `Year-min+1` 会让 10 个缺测年份得到 `index=0`，读起来像「那几年海里没鱼」 |
| **flr（框架）** | 2.3 s | 容器与运算可用；XSA 出完整结论量 | `contains_methods` 里 FLSAM/FLa4a/FLife/mse **全部未装未测**。framework 标 `runs_example` 只代表本轮验证过的组件 |

XSA 和 VAST 都有一个「看起来一样、其实完全不同」的坑，值得并列：

- XSA：**q=0 的索引**。残差是 ±Inf，不剔除就污染 RMS。
- VAST：**index=0 的年份**。不是「无鱼」，是「无观测」。

两个都是「0 到底是真值还是缺测」的问题。这类假数不会报错，只会让汇总值悄悄错掉。

### 10.3 VAST：从 blocked 翻回来，改了什么

上一轮五轮失败都是真的，只是归因错了。真实原因是**数据规模与默认复杂度不匹配**：

| 尝试 | 结果 | 真实原因 |
|---|---|---|
| EBS 狭鳕 12210 条全量 | 45 分钟未收敛 | 数据太大，本机撑不住 |
| 随机抽 2000 条 | `100% encounters` 拒绝 | 抽样把某年的零值抽没了 |
| 分层过采样保零值 | 参数退化到边界 | 零值被过采样，与真实结构不符 |
| BC cod（2574 条）+ `fit$Index` | 跑完但取不出指数 | 4.0 已无 `fit$Index`，改从 `Report$Index_ctl` 取 |
| **jacopever（1541 条、零值 19.9%）** | **286 秒跑通** | 规模与默认复杂度匹配 |

换成 jacopever 后还有两道坎，都不是调参：

1. `L_epsilon1_z` 趋近 0 → 数据不支持年际空间再分布 → `RhoConfig["Epsilon1"]=2` 结构上承认（该参数从 −1e−05 变到 −0.158）。
2. `Region="User"` 必须自带 `input_grid`；`purpose="index2"` 在本版本自带 `FieldConfig=-2/-3`，而 `Data_Fn` 只接受 `0/1/IID`，自己拒绝自己 → 改走 `purpose="index"`。

顺带纠正一个上一轮的误判：当时把「logkappa 贴界」归因为「数据撑不起空间场」。但其中一次是我把 `FieldConfig` 全设成 IID 造成的——空间项不存在了，kappa 自然无值可估。**把空间结构全关掉会制造一个假问题**，这是个反例：简化结构不等于更稳。

### 10.4 划线：13 条判死不做了

用户的要求是「实在不行的别做了」。以下 13 条按此处理，理由分类如下：

| 分类 | 条目 | 为什么不做 |
|---|---|---|
| 无独立实现 | dcac | CRAN 查不到；MacCall 2009 的 DCAC 没有可装的 R 包，只能自写。自写实现不算「支持了这个模型」 |
| ADMB 工具链 | asap / amak / gmacs / multifan_cl | 需 ADMB 编译器编译 `.tpl`。**但这条正在核实**——见 10.5 |
| C++ 完整工具链 | atlantis / fims / gadget2 | 需编译整个 C++ 代码库，依赖链长 |
| 闭源桌面 | fisat / lfda | Windows 桌面程序，无统一接口，自动化成本高于收益 |
| 框架非模型 | gadget3 | 它能跑，但 `hist_*` 全 0 的原因是「没有具体模型」。接它等于替调用方决定整个模型结构——这不是本库该做的事 |

另 3 条（`fishpath` / `frdc_toolbox` / `ss_dl_tool`）不属于「没支持」，是**角色决定**：
前者是决策支持工具、后者是 Shiny 交互界面，本来就不产出资源状态。`ss_dl_tool` 本轮特意查了仓库，
是 `ui.r`/`server.r` 的 Shiny 应用，没有批处理入口——这印证了角色判定，不是偷懒。

### 10.5 ADMB 那条路：两个事实推翻了旧判断

上一轮写「ADMB 系 4 个，本机无编译器」。核实后发现两句都不准：

1. **ADMB 官方有 Windows 安装包**：`admb-13.2-windows.zip`（283 MB），不是只能自己编。
2. **本机有 Rtools45**：`make` / `g++` / `gcc` 全部可用（`D:/rtools45`）。

所以「本机无编译器」是错的，至少 Rtools 那部分。ADMB 系是否真能跑通，取决于装完 ADMB 后能否编译各模型的 `.tpl`——正在验证。

如果通，这 4 条从「判死」转「可做」；如果不通，才真正是「实在不行」。

### 10.6 本轮总数

| 分类 | 条数 |
|---|---|
| 已实测跑通（`runs_example` + `l1`，其中 1 条 `l2`） | 27 |
| 参数估算模块·已跑通（单列） | 2 |
| 实测卡住（`blocked`） | 1（gadget3） |
| 未排期（纯 R，未尝试） | 1（dcac） |
| 未排期·需本地编译 | 9（ADMB 4、C++ 3、桌面 2） |
| 非拟合模型（角色决定） | 3 |
| **合计** | **43** |

`runs_example` 累计 **29 条**（19 → 26 → 29）。

三项一致性检查全过：`check_registry.py`（30 个模型包 / 43 条档案）、`kb.py --audit`、`license_audit.py check`，
单元测试 589 项全绿。

测试里也修了一条过期断言：`test_xsa_is_not_marked_as_needing_native_build` 原本断言
`bucket == "not_scheduled"`，xsa 跑通后必然失败——那是测试过期，不是代码错。改成断言
`bucket != "native_build"`，守住原本的意图（别因为 engine 里写了「独立程序」就判成需编译）。

---

## 11. 从「跑通过」到「能被调用」：可执行入口清单 + 多智能体

前几轮解决的是「模型能不能跑通」，这一轮解决的是另一件事：**跑通的模型怎么被程序调起**。
这两件事的差别，恰好是「库」和「能用的库」的差别。

### 11.1 缺口：29 个跑通，只有 9 个有入口

`adapters/` 里有 9 个手写适配器（spict/cmsy/dbsra/aspic/lbsp/rpath/ss3/sam/wham），
它们吃结构化 CSV。另外 20 个跑通时的形态是 `models/<id>/reference/run_*.R`——
能跑、有 JSON 报告，但没有统一入口。上层想调用它们，只能靠人记着
「这个要 Rscript 传输出目录」「那个要 cd 进去跑」。

`tools/scan_executables.py` 扫了一遍，发现三种参数形态，而且是**混着**的：

| 形态 | 条数 | 例子 |
|---|---|---|
| `argv[1] = 输出目录` | 11 | mlz、vast、xsa、ssmse、openmse… |
| 不读参数，写当前目录 | 3 | mizer、sdmtmb、sporc |
| 输出目录写死在源码里 | 4 | cmsypp、jabba、lbb、ss3sim |

于是新增 `registry/executables.yaml`（调用契约，会频繁变）与 `registry/models.yaml`
（科学属性台账，不轻易变）分开，再写 `adapters/script_adapter.py` 按契约执行。
一条 `python tools/check_schedulable.py` 就能验证「机器能不能真的调起它们」。

### 11.2 接线时踩到的四个坑

**① 相对路径 + cwd 会写进嵌套目录。** 脚本按 cwd 解析相对路径，而调度层把 cwd 设成
run_dir；若 run_dir 还是相对路径，产物会落到 `run_dir/out/x/runs/y/`。
文件确实写成功，上层却报「退出码 0 却没有产物」。修法是把 workdir 一律 `resolve()`。

**② 脚本不设 `.libPaths()` 的，换个 cwd 就找不到包。** r4ss / rceattle 的脚本里没有
`.libPaths`（当初是人手工在 R 会话里设过库路径）。挪到自动调度后表现为
`there is no package called 'r4ss'`——看着像没装，其实是没找对库。
统一用 `R_LIBS` 环境变量注入，比逐个改脚本稳。

**③ 光看 `args[1]` 会误判参数形态。** r4ss 是 `<model_root> <out_dir>`、
ss3diags 是 `<ss3_dir> <out_dir>`。按「单参 outdir」调，等于把输出目录当模型目录读。
新增 `arg_style: prefix_outdir` + `default_input_dir` 表达这类。

**④ 自动选主入口会选错。** `pick_entry()` 的规则是「`run_<id>_example.R` 优先」，
但 SPoRC 真正能跑的是 `run_sporc_test_example.R`（随包 testthat 那份）：
21 秒、收敛、`pdHess=TRUE`、末 2024 SSB=190.18 与官方期望值吻合到 4e-5。
`run_sporc_example.R` 是旧版 vignette 改写，在 RTMB 2.0 下报
`attempt to apply non-function`（`sabie$objective` 不再是函数）。
**教训：自动扫出来的入口必须人工核一次**，我一开始就把它当成了「sporc 回归」。

### 11.3 调度层实测

| 模型 | 实测耗时 | 产物 |
|---|---|---|
| r4ss / xsa / flr / rceattle / ss3diags / ramlegacy | 2.4 – 6.6 s | 报告 + 诊断全过 |
| mlz / mizer / openmse / sdmtmb | 2.5 – 12.3 s | 同上 |
| sporc | 21 s | 与官方期望值吻合 4e-5 |
| fishbase_fishlife | 15.6 s（首次 276 s） | duckdb 快照缓存后大幅提速 |
| ssmse | 90 s | 无失败迭代 |
| tropfishr | 155 s | 五个 case 全过 |
| vast | 277 s | 指数与分布指标完整 |

`pool: manual` 的 4 条（cmsypp/jabba/lbb/ss3sim）输出目录写死在源码里，未自动化——
如实留着，不做「假装能调度」。

### 11.4 多智能体：五个角色，每个都能被复核

`agent/` 下五个角色：接待 → 数据管家 → 选型 → 执行 → 汇报。
LLM 是可选增强（本机无 key，走规则引擎），**任何角色都不许产生数字**。

三处必须守住的界线，都是本轮实测踩出来的：

**① `ok` 与 `usable` 必须分开。** aspic 在一份示例数据上四项诊断全败
（`error code=31`、index R²=−0.066、`contrast=0.0004`、参数贴边），流程却报「成功」
并列出 `B/Bmsy=1.999`。这个数没有意义，但排版上完全像一条结论。
现在诊断不过时**整块不摆数**，只说不合格、哪几项不过、这份数据什么情况。

**② `repro_only` 模型拒绝用户数据。** 29 个里只有 5 个吃「渔获 CSV」。
把其余 20 个说成「能分析你的数据」，产出的每个数都是假的——所以这类请求直接拒绝。

**③ 缺先验就问，不替你猜。** 只有渔获、无指数时，CMSY 缺的只是一个恢复力档。
不该说「做不了」，也不该拿默认值顶上。实测这条闭环：
「这数据现在过度捕捞了吗」→「cmsy 就能跑，但缺恢复力档位」→「恢复力低」→
26 秒跑出 `B/Bmsy=0.7655`、`F/Fmsy=1.824`（F 超过 Fmsy 82%，处于过度捕捞）。

顺带修掉两个理解层的错：`恢复力低` 里的「恢复」曾被趋势正则吃掉，
把问句改成了 `trend`；而「恢复力低」与「恢复力很低」必须是两个档，
一旦把程度副词写成可选，所有「低」都会升格成「很低」，r 被系统性压低。

### 11.5 本轮数字

| 项 | 数 |
|---|---|
| 可自动调度模型 | 24（另 4 条 pool=manual、1 条 excluded） |
| 吃渔获 CSV 的 | 5（aspic / cmsy / dbsra / spict / ss3） |
| 吃其他形态数据 | 4（lbspr / rpath / sam / wham） |
| 软件复现（只跑示例） | 20 |
| 新增单元测试 | 23（`tests/test_agent.py`），全库 612 项 |

三项一致性检查与 612 项测试全过。

---

## 12. 第四轮：把「跑通但调不动」和「卡在安装包」一起清掉

上一轮结束时留了两笔明确的账：`pool: manual` 的 4 条（输出目录写死在源码里），
和 ADMB 系 4 条（卡在安装包下载，两次 0 字节）。这轮都动了。

### 12.1 写死输出目录的 4 条：只改「往哪儿写」

改造只动一件事：`out_dir <- "G:/assess/out/xxx"` 换成

```r
out_dir <- local({
  a <- commandArgs(trailingOnly = TRUE)
  if (length(a) >= 1 && nzchar(a[[1]])) a[[1]] else "G:/assess/out/xxx"
})
```

不传参时仍退回原固定目录，所以老证据文件还能照着老命令复现。算法与参数一行没动。

| 模型 | 改造点 | 调度实测 |
|---|---|---|
| cmsypp | 输出目录 = 工作目录；每次把官方包（CMSY++16.R / Train_*.csv / ffnn.bin）搬进 run_dir | 46.5 s |
| jabba | `out_dir` 取 argv[1] | 36.5 s |
| lbb | `out_dir` 取 argv[1] | 12.9 s |
| ss3sim | `work` 取 argv[1]（工作目录即输出目录，om/em 建在里面） | 129.2 s |
| casal | `OUT` 取 argv[1]；产物名统一成 `casal_report.json` | 7.0 s |

cmsypp 那条最容易漏：官方脚本用 `readLines("CMSY++16.R")` 按**工作目录相对路径**
读自己，调度时 run_dir 是全新空目录，不搬过去就是 `cannot open file` ——
看起来像「CMSY 坏了」，其实只是脚本不在场。

### 12.2 中文乱码：找到根因，一处修好全部

跑完这四条发现报告里的中文是乱码：`pol.sim` 后面的说明变成
`pol.simo<JABBA ee f(!f g-i3o<f0f.e94`，连 `B/Bmsy` 都被切碎。

根因不在 jsonlite，在 **locale**：本机 R 启动时 `LC_CTYPE` 是 `C`
（bash 里带进去的 `C.UTF-8` 在 Windows 上设不进，R 警告后退回 C）。
在 C locale 下，R 把 UTF-8 源码里的中文当成 latin1 字节读，写 JSON 时再转一次 UTF-8
—— 双重编码。

验证：同一个字面量，`toJSON()` 在 C locale 下输出 `d8-f\u0016\u0007f5`，
`Sys.setlocale("LC_CTYPE","Chinese_China.65001")` 之后输出正确的 `"中文测试"`。

修法不是逐个脚本加 `Sys.setlocale()`（26 个脚本，以后新加的还会漏），
而是在适配器起子进程时把 `LC_ALL / LC_CTYPE / LANG` 设成 `Chinese_China.utf8`，
并缓存探测结果（非中文 Windows 会退回 `en_US.UTF-8` / `C.UTF-8`）。
改一处，所有 R 脚本一视同仁。

### 12.3 ADMB 系：先解决编译器，再解决示例

**安装包**：`admb-13.2-windows.zip` 283 MB。单连接实测稳定在 20-30 KB/s，
2.5 小时下不完（前两次 0 字节也是这个原因，不是网络断了）。
改成 **6 段 HTTP Range 并行**（`tools/admb_fetch.sh`），
8 分钟下完 283,282,131 字节并校验总数 —— 提速约 20 倍。
关键判断依据：同一时段 GitHub Release 的小文件（MFCL 11 MB）能跑到 1.6 MB/s，
说明限速是**按连接**而不是按站点。

**编译器版本**：ADMB 包只带 g++13 的预编译静态库（`libadmb-mingw64-g++13.a`），
本机 Rtools45 是 g++14。ADMB 按编译器主版本号找库，直接报
`Unable to find ADMB library 'libadmb-mingw64-g++14.a'`。
把 g++13 的 4 个 `.a` 复制成 g++14 命名后链接成功（GCC 13→14 的 libstdc++ 向后兼容），
编译 + 运行 + Hessian + 标准误全部正常。这是本轮唯一的环境适配，且只做了一次。

**三条成功，一条受硬阻塞**：

| 模型 | 官方输入 | 实测 | 关键结论量 |
|---|---|---|---|
| ASAP | Example/Simple.dat（官方安装包自带） | 2.85 s，Hessian 61/61 | SSB(2005)=1,786.37，F(7-10)=0.0684，obj_fun 984.405 |
| AMAK | examples/atka/2022（AFSC 2022 Atka 评估） | 18.8 s，578 参数 | B100=265,432，MSY=57,187.9，终端生物量 532,393（CI 350,557–808,548） |
| GMACS | testing/wtsGMACS TannerCrab24_02（2024 真实评估） | 145 s，1467 次函数评估 | 负对数似然 16,260.8（Catches −6,893.7 / Index 310.9 / Size_comp 22,759.4） |
| MULTIFAN-CL | ofp-sam-flr4mfcl 的 skj 示例（WCPFC 2022） | **blocked** | — |

ASAP 那个坑值得单记：`ASAP3.exe xxx.dat` **忽略命令行参数**，
硬找「**exe 自身所在目录**」的 `asap3.dat`（不是进程 cwd）。
把 cwd 设成 run_dir 但 exe 留在 external/ 下，它照样去 external/ 找。
所以 exe 必须拷进 run_dir。附带好处是每个 run_dir 自包含、可原样重跑。

AMAK 的坑更隐蔽：**仓库里 tpl 与 ctl 不同代**。
`src/amak.tpl`(218,787 B) 配套 `examples/atka/2022/mod22/amak1.dat`；
配 2014 年的 `examples/atka/mod1.1.ctl` 会从 SrType 之后整体错位
（`surv_dwnwt` 读到 Steepness 的 0.8、`cv_inc` 读到 300），
一路错到最后才由哨兵 `test != 123456789` 报「Control file not read in correctly」。
症状离原因极远，这条已写进 model.yaml 的 failure_modes。

GMACS 的能力边界也如实登记了：SSB/F 时序输出挂在
`if ( mceval_phase() ) write_eval();`（gmacsbase.TPL:4966）上，
普通 `-nohess` 模式不写，`mcoutSSB.rep` 是 0 字节。
所以本库**不报 depletion** —— 没有 SSB 就没有状态判断，编一个出来是最坏的错。
去掉 `-nohess` 跑到 30 分钟未结束，如实记 fail，不写成「环境不支持」。

**MULTIFAN-CL 为什么是 blocked 而不是 failed**：
失败点很具体 —— 官方预编译 exe 把 `ARRAY_MEMBLOCK_SIZE` 编成常量 25,000,000 字节，
WCPFC 2022 SKJ 完整评估需要 25,000,120 字节，**超 120 字节就崩**
（`No memory for dvar_vectors`）。三条运行时规避都试过、都无效：

1. `-mbs 2000` 放参数之后 → 行为与不加完全相同；
2. `-mbs 2000` 放最前 → MFCL 把 argv[1] 当数据文件名，报 `Error opening file -mbs`；
3. par 文件 `parest_flags` 首值 25000 改 400000 → 无效（那是另一套内存池）。

该值是 ADMB `gradient_structure` 里的编译期常量，只能重编译；
而官方 `buildMFCL.sh` 只支持 Linux/MacOS，且依赖 `ofp-sam-admb`
（MFCL 自己的 ADMB fork）+ OpenBLAS + QD 三套源码。这是要单独排期的事，
不是反复重试能过的坑 —— 所以记 `blocked`，并把三条已试过的规避写进台账。

另外记一笔输入格式的坑：`mfclo64` 只吃 `.par`，FLR4MFCL extdata 里的 `skj.ini`
是 ini 格式，直接喂会报 `Error reading parameters from cifstream`。

### 12.4 本轮数字

| 项 | 上轮 | 本轮 |
|---|---|---|
| 可自动调度模型 | 24 | **32**（另 1 条 gadget3，是框架不是模型） |
| `runs_example` | 29 | **32**（+asap / amak / gmacs） |
| `execution_status=blocked` | 2 | 2（multifan_cl 由 not_tested 转来，理由已写明） |
| 仍 `pool: manual` | 5 | **0** |
| 单元测试 | 612 | 612（全绿，无新增但全过） |

三项一致性检查（`check_registry.py` / `license_audit.py check` / `kb.py --audit`）
全过：43 条台账、34 个模型包、43 份选型档案。

### 12.5 顺带说清楚一件事

这轮新增的三条都是 `repro_only: true`。
它们证明的是「本库能在机器上把 ASAP / AMAK / GMACS 跑起来、数字对得上」，
**不是**「你手上这批渔获数据能得出什么结论」。
ASAP 只吃自己的 dat 格式，AMAK 只吃 ctl+dat，GMACS 只吃 gmacs.dat+ctl，
把 CSV 转成这些格式是一次建模决策（年龄数、船队、选择性块、观测误差模型怎么定），
不是「换个文件后缀」。本库不做这个自动转换，也不假装能做。

---

## 13. 停手的账单：9 条不跑了，2 条留着（2026-11-30 夜）

§12 结束时台账里还剩 11 条没跑成。这一轮不新增任何跑通的模型，
而是逐条算账，给其中 9 条下了「不做」的结论。

为什么值得单独写一节：**「不做了」和「还没做」在台账里长得一模一样**，
都是「没跑」。但一个是结论、一个是待办。混着放，下次翻起来要把来龙去脉重推一遍，
而推的人不一定是当初判的人。

### 13.1 判据不是「难不难」，是「值不值」

「能不能跑通」这个问法会把人带偏：`atlantis` 编译得动，`fisat` 装得上，
`dcac` 大概半天能搞完 —— 技术上都不是死路。真正的问题是跑通之后得到什么。

按这个标准分四类：

| 类型 | 模型 | 跑通之后得到什么 |
|---|---|---|
| 没有「跑通」这个动作 | `fishpath` `frdc_toolbox` `ss_dl_tool` | 决策树 / 接口层。前者产出一套选择流程而非数字，后者产出的数字全部来自 SS3——而 SS3 已经跑通了 |
| 门槛吃掉了收益 | `fisat` `lfda` `atlantis` `fims` | 闭源 GUI 只能靠点击 → 不可复现；历史软件先要解决「有没有」；框架编译成功不产出任何可核对的结论量；接口未稳则适配器会长期失效 |
| 同族已有更好的 | `gadget2` | 与 `gadget3` 同一族，而 `gadget3` 都没算跑通（框架非模型、`hist_*` 全 0）。三代同堂只会让选型歧义 |
| 边际信息量不足 | `dcac` | catch-only 一族已有七条跑通（cmsy/cmsypp/jabba/dbsra/spict/aspic/sporc），它是第八条 |

### 13.2 每一条都写了「什么条件下捡回来」

这是 `drop_reason.revisit_if` 存在的意义：`dropped` 不是墓碑，是冻结。
条件列几条最能说明问题：

- `fisat` → FAO 发布命令行版本，或公开算法细节让本库能自行实现同名方法
- `lfda` → 能在官方或学术镜像确认一份可下载的发行版
- `atlantis` → 手上有参数齐全的应用案例（BGM + 初始化 NetCDF）可直接复用
- `gadget2` → 需要复现某篇基于 Gadget 2 的既有评估，且配置无法迁移到 gadget3
- `dcac` → 出现「只有一次渔获量 + 一个枯竭率先验」且现有七条都不适用的场景

没写「以后再说」。写「以后再说」等于没写。

### 13.3 留着没动的两条，以及为什么它们不是「待办」

| 模型 | 状态 | 差什么 | 为什么不排期 |
|---|---|---|---|
| `multifan_cl` | `blocked` | 重编译 ADMB fork（`ARRAY_MEMBLOCK_SIZE` 是编译期常量，预编译 exe 卡在差 120 字节） | 需要 Linux + ofp-sam-admb + OpenBLAS + QD，是另一件事；且真要排期，得先有金枪鱼类的具体需求 |
| `gadget3` | `blocked` | `hist_*` 全为 0，report 取不出 | 已实测能组模型、能出 nll，记录留着，等 gadget3 生态成熟可直接接上 |

这两条和 `dropped` 的差别是有没有「具体的下一步」。
`multifan_cl` 有（换工具链重编译），`gadget3` 也有（对齐参数命名），只是都不在当前优先级里。
`dropped` 的九条没有具体的下一步 —— 除非外部条件变了。

### 13.4 覆盖率该怎么说

| 说法 | 数字 | 评价 |
|---|---|---|
| 「43 个模型」 | 43 | 准确但没用，没说是能跑还是只登记了 |
| 「32 个跑通官方示例」 | 32 / 43 = 74% | 准确，但要立刻补一句：这是「软件复现」不是「方法可信」 |
| 「32 跑通 + 9 判断不跑 + 2 卡住」 | 43 | 推荐。三个数加起来等于总数，且每个都有明确含义 |

第三种说法的价值在于：**它把「我们判断过」和「我们漏了」分开了**。
一个 43 条的台账，如果只有 32 条有状态、剩下 11 条悬着，
读者无法区分是广度够但深度不足，还是根本没看。现在能区分了。

### 13.5 顺手修掉一个静默 bug

改 `kb.py` 的分桶时发现：数据档位表里 T2 显示「3 可跑 + 1 卡住 + 3 已弃 = 7 条」，
但那一档实际有 9 条——`param_module` 那 2 条（mlz / tropfishr）从来没有进过档位表。

表格照样打印，没有任何报错，只是各列加起来不等于总数。这种错最难被发现：
读的人只会觉得「数好像不对」，然后怀疑数据，而不是怀疑表格。

根因是同一个桶名列表在四处各写了一份（总览顺序、档位表列、单档标记、HTML 徽标与筛选片），
加桶时漏改任何一处都静默通过。现在提成模块常量，并加 `tests/test_kb_display.py`
断言四张表都覆盖全部桶、且档位表的列构成一个划分（不重叠、无遗漏）。
反证做过：把「参模」那列抽掉，测试立刻红，报 `档位表漏掉的桶: ['param_module']`。

改一个状态，就该顺手检查所有读这个状态的入口。这次是表格，下次可能是报告或网页。

### 13.6 选型层一条没删

9 条 `dropped` 的选型档案全部保留，仍 43 份。

理由：「本库跑不通它」和「它不该被推荐」是两件不同的事。
`fisat` 的体长频率分析法本身是正经方法，`fishpath` 的决策树是很好的对照基线。
把档案一起删掉，选型层会凭空少掉几个本可以推荐的方案 —— 这个损失比省下的执行成本大得多。

新增测试守这条：删了 dropped 模型的档案会红。

### 13.7 数字

| 项 | §12 结束 | 现在 |
|---|---|---|
| `runs_example` | 32 | 32 |
| `blocked` | 2 | 2 |
| `dropped` | 0 | **9** |
| `not_tested` | 9 | **0** |
| 模型包 | 34 | 34 |
| 选型档案 | 43 | 43 |
| 单元测试 | 612 | **628** |

---

## 14. 从 pending 到实测：ASAP 回溯 + JABBA 确定性（2026-12-01）

§13 的结论是「不跑了的别挂着」。这一节处理另一半：**挂着的 pending 里，有些其实今天就能做**。
两项从 `pending` 变成有数字的 `pass`，一项失败的根因被修掉。

### 14.1 ASAP 回溯：别自己截断 dat，官方带了 ASAPRETRO

`asap.retrospective` 之前记 pending，理由是「要改 dat 里的终端年并重建输入，属于按数据改写」。
这个理由只对了一半：**ASAP 安装包里本来就有 `ASAPRETRO.exe`**，它做的就是逐年剥终端年。
自己写截断器要同步改年数与 catch / index / 年龄组成 / 选择性 / 权重每一段的列数，
错一处就静默错位——这是典型的「重新实现一遍别人的输入解析」。

实测 5 层、13.6 秒：

| 剥到 | SSB（基准同一年） | 偏差 | F 偏差 |
|---|---|---|---|
| 2004 | 1513.22（1568.03） | −3.5% | +3.1% |
| 2003 | 1351.38（1403.11） | −3.7% | +4.8% |
| 2002 | 1219.68（1304.51） | −6.5% | +7.4% |
| 2001 | 1311.31（1283.95） | +2.1% | −0.6% |
| 2000 | 1143.44（1082.00） | +5.7% | −3.5% |

Mohn's rho：**SSB −0.0118、F +0.0222**，都远低于 0.2。逐层偏差方向不一致（两负三正），
不是单向漂移。

一个必须写下来的参数语义坑：`ASAPRETRO.exe <dat> <lastyear>` 的第二个参数是
**回溯到的最后一年**，不是层数。传 `2001` 会跑 5 次（2005…2001），传 `5` 会试图跑 2001 次
（一路剥到只剩 2 年）。这个坑不写下来，下一个人会以为传层数，然后得到 19 个 rep 文件。

### 14.2 JABBA 确定性：两层种子都要钉

原备注说「JAGS 的 RNG 由 jags.seed 单独控制，要真验得固定两层种子」——对，而且
`fit_jabba()` 本来就有 `seed = 123` 参数，只是主示例没显式传。补一个短链检查
（ni=2000/nt=1/nb=500，32.5 秒）跑两次：

- `pars` 7×5 与 `refpts` 2×4 的 **max|diff| = 0**
- K / r / q / MSY / Bmsy / Fmsy 六个量逐个 `identical`
- 种子：R 侧 `set.seed(20261201)`，JAGS 侧 `fit_jabba(seed = 20261201)`

短链只回答「同样种子会不会给出同样的数」，不回答「主示例的收敛质量」。两件事不能混。

### 14.3 gadget3：hist_* 全 0 修掉了，但仍不记为跑通

根因有两条，都不是「参数名没对上」这么笼统：

1. `attr(fn, "parameter_template")` 是**命名 list**，不是 data.frame。
   旧写法 `params$value[grep(...)] <- 1e5` 等于往 NULL 里写，参数一个都没改到。
2. `hist_*` 来自 `g3a_report_history(actions)`，`g3a_report_detail()` 只给
   `dstart_*` 与 `detail_*`。名字里没有 hist，找错函数就会以为「report 没输出」。

修完实测 `hist_fish__num` 10×1×5×44 全非零，首年末各龄数量随龄递减
（449k / 235k / 122k / 64k / 33k），`hist_fish__wgt` 也非零。
`probe_min.R` 现在会在 hist 全 0 时 `stop()`，不再静默通过。

但 **执行状态仍是 `blocked`**：官方 vignette 是结构演示，没有「估一个模型、给一组结论量」
的动作。框架能算 ≠ 有一个可评估的模型。这条界线不因为 hist 修好了就移动。

### 14.4 数字

| 项 | §13 结束 | 现在 |
|---|---|---|
| 验证检查 通过 / 待办 / 未通过 | 172 / 34 / 18 | **174 / 32 / 18** |
| 单元测试 | 628 | **638** |
| `runs_example` | 32 | 32（gadget3 仍未计入） |
| `blocked` | 2 | 2 |

### 14.5 一句话

**pending 不等于「只能等」——先看官方工具里有没有现成的。** ASAPRETRO 就是一个例子：
它一直在安装包里，而我们把「自己截断 dat」当成了唯一路径，于是把一个 13 秒的检查挂了三天。
