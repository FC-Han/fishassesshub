# 支持哪些模型：每个入口吃什么、跑过没有

日期：2026-12-07　对象：`registry/models.yaml`、`models/<id>/reference/`

这份文件装的是 `README.md` 里原本很长的一节：数据档位表、逐个入口的能力与适用场景、
以及几个**用之前必须知道**的坑。README 只保留一张速查表，判断依据都在这里。

判断有没有「接上」的方法很土：入口脚本叫 `run_*_from_*.R|py` 或走 `assess.py`，就是接上了；
指向 `run_*_example.R` 的，跑的是包内示例。

## 一、按「现在能不能读你的数据」分档

区别是**数据形态**，不是谁更全。按「现在能不能读你的数据」分档：

| 档 | 条数 | 模型 | 说明 |
|---|---|---|---|
| 吃渔获（+指数）CSV | 7 | `spict` `aspic` `cmsy` `dbsra` `ss3` `jabba` `cmsypp` | 给两份 CSV 就出结论；`cmsypp` 还要一个恢复力档（它决定 r 的先验，换档 MSY 成倍变化） |
| 吃带经纬度的逐条记录 | 2 | `sdmtmb` `vast` | 年/经度/纬度/密度四列 → 年度指数标准化 + 分布重心。`sdmtmb` 十秒级，**并把设定改变带来多少变化算给你看**（实测 pcod：网格 ±40/60% → 13.8%，iid/off → 17.7%）；`vast` 约 5 分钟，换来有效面积、空间场诊断与它自己的 `check_fit` 判据（实测 1541 条 / 16 年：296 秒、`check_fit` 通过、无贴边参数） |
| 吃体长数据 | 4 | `lbb` `lbspr` `mlz` `tropfishr` | `lbb` 自动整理成官方要求的两份表；`lbspr` 把长表聚成 0–Linf 的等宽网格；`mlz` 吃「逐年平均体长」；`tropfishr` 用 ELEFAN 给生长参数（有月份就按月份取样本）。单位换算、重分箱、不可用年份的剔除都记进报告 |
| 吃逐龄渔获 + 分龄指数 | 1 | `xsa` | 长表装配成 `FLStock` 再交给 `FLXSA`；M 必填、指数必须分龄 |
| 吃模型原生格式 | 7 | `rpath` `sam` `wham` `asap` `amak` `gmacs` `casal` | `rpath` 吃 Ecopath 规格 JSON；`sam` 吃一整套 ICES `.dat`；`wham` 吃 ASAP3 `.dat`；`asap` 直接跑你的 `asap3.dat`；`amak`/`gmacs` 吃你的一整套控制文件；`casal` 吃你组好的 `config.csl2`。**不给它们造中间格式**——转换错时它们照样收敛，只是给出别的数据的结论 |
| 吃你跑完的 SS3 目录 | 2 | `r4ss` `ss3diags` | 指一个含 `Report.sso` 的目录，读出 SSB、参考点、收敛梯度，或跑残差游程/RMSE 判据。它们是后处理层，真实用法本来就是「我跑完 SS3，看它到底说了什么」 |
| 吃渔获 + 指数 + 年龄组成（综合评估） | 2 | `rceattle` `sporc` | 都能跑。`sporc` 判**可用**（末期耗竭 0.141）；`rceattle` 贴界年数已归零（F 0.2–3.8、末期耗竭 0.383），只剩 `zero_n_penalty` 一条，标 `usable=false`。两者早先的诊断不过都是**量纲错**——SPoRC 与 Rceattle 的渔获要千吨/吨，这层曾按 kg 送。修完才知道「收敛不了」与「模型不行」之间隔着适配代码 |
| 不属于「跑你的数据」 | 7 | `flr` `mizer` `ramlegacy` `ss3sim` `ssmse` `openmse` `fishbase_fishlife` | 容器框架 / 群落模型 / 数据源 / 模拟器 / MSE——产物不是对你这份资源的评估。**它们仍在左栏「工具箱」一档里，点一下就能真跑**（标注「只跑示例、不产资源结论」）。`fishbase_fishlife` 仍可直接点名：给物种名取 Linf / K / M，正好补上面那些模型的先验 |

> **「能跑通」和「能解决实际问题」差的不是模型，是数据装配层。**
> 模型跑通只证明「给它对的输入，它能算」；要算你的数据，中间还差三步：
> 把用户表整理成模型要的形态（单位、分箱、列名）、补齐它缺的生物学参数（Linf/K/M）、
> 以及判断这份数据在它的假设下能不能用。这三步没人替你做，数就是假的。
> 本项目把它们做成可见的一层：`lbb` 的用户入口会把 cm 换成 mm、把频率聚成官方格式，
> 还会按 LBB 自己的判据剔除掉不可用的年份；`lbspr` 的网格上界写成
> `max(最大观测, Linf·(1+3·CVLinf))` 并在报告里写明理由；`mlz` 把 ML 与 MLCR
> 两种读法并列给出来，不替用户挑一个。每一处改动都落在报告里。
> 剩下 7 件工具不是「做不了你的问题」，卡的地方也不一样：`flr` 是框架（结论在 `xsa` 那条）、
> `ramlegacy` 是数据库下载器、`ss3sim`/`ssmse`/`openmse` 是模拟与 MSE、`mizer` 是群落模型
> （性状表可以给，但捕食核与种间作用是替用户写生态系统）、`sporc`/`rceattle` 现在也吃你的数据了，
> 但实测结论主要由假设而非数据决定（详见各自 `validation.yaml`，以及报告里的 `usable` 字段）；
> `cmsypp` 的两处上游问题已修好（`jags.parallel` 的 worker 找不到包内函数 `jags`；
> 官方 CPUE 分支把 `init.q` 写成 `q.init`），修法与实测见 `models/cmsypp/validation.yaml`。
> 接入方式见 [`extend.md`](extend.md) 的「给模型接用户入口」。

工作台把这 32 条都摆出来并标明各自的边界，点一下就真跑，不会把「示例结果」说成「你的资源」。

## 二、逐个入口：吃什么、适用什么、从哪进

下表只列**现在真能把你的文件交给它、并且真跑过**的入口。判断方法很土：入口脚本叫
`run_*_from_*.R|py` 或走 `assess.py`，就是接上了；指向 `run_*_example.R` 的，跑的是包内示例。

没列进来的模型不是「做不了这件事」，而是缺「把你的文件装配成它输入」那一层——
每个模型卡在哪，写在它自己 `models/<id>/validation.yaml` 的 `# 为什么 agent_ready=false`
那行里，`支持哪些模型` 会把原话列出来。

| 模型 | 吃什么 | 适用 | 入口 |
|---|---|---|---|
| `spict` | 渔获 + 指数 | 有相对丰度指数、想要 B/Bmsy 与参考点 | `assess.py` |
| `dbsra` | 渔获 + 三项先验 | 只有渔获，能给耗竭率与 M 先验 | `assess.py` |
| `cmsy` | 渔获 + 恢复力先验 | 只有渔获、连耗竭率都给不出，只能定 r 档位 | `assess.py` |
| `cmsypp` | 渔获序列（`year,catch`，可选 `cpue`）+ `--resilience` | 同上，但想要**显式后验分位**（2.5%/97.5%）而不只是一个可行区间 | `models/cmsypp/reference/run_cmsypp_from_csv.R` |
| `aspic` | 渔获 + 一条相对丰度指数 | 有指数、年份连续 ≥15 年，想要 MSY 与 K | `assess.py` |
| `ss3` | 渔获 + 年龄组成（+指数） | **有 10 年以上年龄组成**，想要轨迹与分龄结构 | `assess.py --age-csv` |
| `xsa` | 逐年逐龄渔获（`year,age,catch`）+ 一套**分龄**调查指数 + M | 有年龄结构渔获和调查指数，想要逐年 Fbar / SSB / 补充量。指数必须是分龄的，合计指数调不了每个龄的 F | `models/xsa/reference/run_xsa_from_csv.R` |
| `r4ss` | SS3 运行目录（含 `Report.sso`） | 已有 SS3 评估结果，想读出 SSB/参考点/收敛诊断 | `models/r4ss/reference/run_r4ss_example.R <目录> <输出>` |
| `ss3diags` | SS3 运行目录 | 想知道这份 SS3 评估站不站得住（残差游程、RMSE） | `models/ss3diags/reference/run_ss3diags_example.R <目录> <输出>` |
| `lbspr` | 体长频率 + Linf/MK/L50/L95 | 数据贫乏、只有体长频率，想知道 SPR | `models/lbspr/reference/run_lbsp_from_csv.py` |
| `sam` | ICES `.dat` 文件集 | 有分龄渔获与指数，想要 SSB/F 轨迹与区间 | `models/sam/reference/run_sam_from_dat.py` |
| `wham` | ASAP3 `.dat` | 同上，另一实现（可与 SAM 互校） | `models/wham/reference/run_wham_from_dat.py` |
| `asap` | 你的 `asap3.dat`（或装着它的运行目录） | 手里就有 NOAA 的 ASAP 输入，想原样跑一遍并读出 SSB/Fbar/目标函数 | `models/asap/reference/run_asap_example.py --dat=<.dat>` |
| `amak` | 你的 AMAK 输入目录（控制文件 + 它第一行指的数据文件） | AFSC 那套 AMAK 配置；给目录即跑，认控制文件看**内容**不看文件名 | `models/amak/reference/run_amak_example.py --dir=<目录>` |
| `gmacs` | 你的 GMACS 输入目录（`gmacs.dat` / `.ctl` / `.prj` / 体长组成） | 甲壳类评估。注意：普通模式不写 SSB 时序（挂在 `mceval_phase` 上），所以只报似然结构与是否收敛 | `models/gmacs/reference/run_gmacs_example.py --dir=<目录>` |
| `tropfishr` | 体长频率 `year,[month],length,count` | 想知道**生长**而不只是相对趋势：给 phi'、Linf、K 与 Z。**不报 F**（拆 M/F 要实测水温，缺了偏 −38% 还不报错） | `models/tropfishr/reference/run_tropfishr_from_csv.R` |
| `mlz` | 逐年平均体长 + Linf/K/t0/Lc/M | 只有「年份 + 平均体长 + 样品数」的报表，连体长频率都没有。Lc 是模型必需项（缺了 JAGS 直接报 `Lc length=0`）。Linf/K/t0 要生长研究才能给，从年均体长推不出来，所以这四项仍然问你——能推的那几个参数由 `agent/defaults.py` 补 | `models/mlz/reference/run_mlz_from_csv.R` |
| `sporc` | 分龄数据目录（SSB/Rec/Catch/组成） | 有分龄结构，想要 RTMB 的高速综合模型 | 还没接：11 个 `Setup_Mod_*` 里数据只能定 3 个（渔获/渔业指数/调查指数），选择性与数据权重没有任何观测量能约束 |
| `rpath` | Ecopath 规格 JSON（功能群 + 食物矩阵 + 渔获） | 生态系统的物质流：EE、营养级、谁在吃什么（**稳态，没有 B/Bmsy**） | `models/rpath/reference/run_rpath_from_spec.py` |
| `sdmtmb` | 长表（渔获 + 经纬度 + 年份） | 有空间坐标，想做时空分布或指数标准化 | `models/sdmtmb/reference/run_sdmtmb_from_csv.R` |
| `mizer` | 物种参数 + 体长谱 | 多物种群落、体长谱动力学 | 还没接：要物种性状表（`w_inf`/`k_vb`/`w_mat`/`beta`/`sigma`）**外加**捕食核与种间作用；而且实测只给性状表时，稳态生物量的标度是任意的（3.4e11、无单位），只有相对量与 LFI 能读 |
| `casal` | 你组好的 CASAL2 模型目录（`config.csl2` + `config/*.csl2`） | 分龄综合评估的第二个实现；从 CSV 生成那四份 DSL 等于替你决定年龄结构/选择性/渔具划分，所以只收「你已经组好的模型」 | `models/casal/reference/run_casal2_demo.py --model-dir=<目录>` |
| `jabba` | 渔获 + 一条 CPUE（+se） | 有指数、想要**显式后验**而不只是点估计 | `models/jabba/reference/run_jabba_example.R` |
| `lbb` | 体长频率 + 一份 ID 表 | 只有体长、连渔获都不全；只想判「是不是在未成年时被捕光」 | `models/lbb/reference/run_lbb_from_csv.R` |
| `fishbase_fishlife` | 物种名（查询串） | 缺 Linf/K/M/Lm 先验；也是上面几个模型的参数来源 | `models/fishbase_fishlife/reference/run_fishbase_example.R --species=` |
| `ss3sim` | **情景表**（不是观测数据） | 需要**已知真值**来检验方法本身，而不是评估某个资源 | 不是「吃数据」的模型：产物是模拟样本 |

`ss3` 是唯一能为「年龄组成」数据给出结果的入口（`sam`/`wham` 要的是目录格式，不走 CSV）。
它跑的是官方预编译二进制（`models/ss3/bin/ss3_win.exe`，7.2 MB，不需要 ADMB 编译链），
以 `ss3-user-examples` 的 `simple` 为模板替换观测数据。

> [!WARNING]
> **用 `ss3` 前必须知道**：生长、自然死亡、成熟、选择性、SR 关系**全部取模板默认值**。
> 实测把 M 从 0.10 改到 0.15（一个常规取值差异），B/Bmsy 就从 0.407 跳到 0.591（+45%）。
> 所以它现在给出的数是「模板参数下的数」，不是「这个渔业的数」——报告里 L01 会写明。

`dbsra` 与 `cmsy` 都能吃「只有渔获」，但需要的先验不同：dbsra 要末端耗竭率区间与 M，
cmsy 只要恢复力档位。给的先验越具体，结论越受先验约束——这不是精度差别，是「谁在决定答案」的差别。

**`ss3sim` 是这批里唯一有真值的**：它用 SS3 正演出已知真值的种群，再用 SS3 反演，
于是「回收误差」成为一个能算的数（实测 SSB 全期 mean|rel| 6.36%）。
但它只有 1 个 iteration，所以那是一个 realization，不是覆盖率——本库没有因此把任何模型升到 L2。

> [!WARNING]
> **`mizer` 的演示参数不能用**：`NS_params` 在求稳态时 Sprat 需要 `erepro = 1.0001 > 1`
> ——繁殖效率的物理上限是 1，包会把它截到 1 并告警。我们保留这个 FAIL 而不是抹掉：
> 用演示参数出的结论必须标注。
> （2026-12-02 更正：早前这处写的是「通不过 `validParams()`」——那是判据写错，
> `validParams()` 返回的是修好的参数对象而不是布尔值，`isTRUE()` 恒为 FALSE。）

> [!WARNING]
> **`aspic` 前必须知道**：输入文件第二列填什么取决于类型行。填 `CE`（捕捞努力率）时
> ASPIC 用 `yield/effort` 反推 CPUE；要直接给相对丰度指数，类型行必须是 `CC`。
> 把 CPUE 填进 `CE` 不会报错，模型照样收敛——实测 K 偏大 67 倍、MSY 直接顶到搜索上界。
> 本库的适配器只生成 `CC`，但如果你手改过 `.a7inp`，这条得记着。

### 完整清单：32 条已跑通模型

按「数据档位 × 可执行性」分八类。查：

```bash
python tools/kb.py                              # 总览：32 条怎么分、每档有几个能跑
python tools/kb.py show ss3                     # 单个模型全档：科学问题/数据要求/不适用/已知坑
python tools/kb.py --tier 3                     # 按数据档位列模型
python tools/kb.py --question rapid_diagnosis   # 反查：谁能回答这个问题
python tools/kb.py --runnable                   # 只列真能跑的
python tools/kb.py --html out/kb.html           # 生成可筛选的浏览页面
python tools/kb.py --audit                      # 分类是否覆盖全部登记、状态是否自洽
```

八类的界线（**「未排期」不等于「装不上」，「装好但结不出」也不等于「没装」，
「不跑了」也不等于「没想过」**）：

| 类别 | 条数 | 含义 |
|---|---|---|
| 已实测跑通 | 32 | 有产物、有校验、可复现。活跃台账里的全部成员（其中 `tropfishr` / `mlz` 是参数估算模块，`kb.py` 单独成档，不产出资源状态） |
| 已归档不跑 | 11 | 判断过、算过账、不划算：`registry/archive/dropped.yaml`。理由与重启条件原样保留 |

> [!NOTE]
> 只剩两行，不是表缩水了，是中间态被清干净了：`not_tested`、`blocked`、
> 「装好但结不出」全部归零。**台面上不再有没人认领的条目**——留一个 `not_tested`
> 就等于留一个待办，而待办和结论在台账上长得一样，翻起来得重新判断一遍。
>
> 2026-12-01 把 11 条永远跑不了的条目移出活跃池（`multifan_cl` 差 120 字节内存块、
> `gadget3` 是框架不是模型、其余 9 条连代码都没有）。理由、重启条件、以及移出前的
> 完整档案（`sources` / `failure_modes`）都在 `registry/archive/dropped.yaml`，
> 它同时是一道闸：那 11 个 id 再出现在活跃台账里，单测会报错。

「没跑通」到底缺什么（哪些我能自己装、哪些必须你下载），见 `docs/download-checklist.md`。

SAM / WHAM 不在 `assess.py` 里：它们要的是目录，不是 CSV。用
`models/sam/reference/sam_fit.R`、`models/wham/reference/wham_fit.R` 直接调用。

### 想加一个模型

```bash
python tools/new_model.py mymodel --family surplus_production --engine "R + TMB" --kind repro
```

一条命令铺好模型包、台账登记与选型档案，并跑一遍自检告诉你还差什么。
**不需要改 `assess.py`：** 能吃用户数据的模型在自己的 `models/<id>/csv_model.py`
里自注册，主程序只查表。契约、五个账本怎么对齐、踩过的坑，见
[`extend.md`](extend.md)。

---

每个模型卡在哪，写在它自己 `models/<id>/validation.yaml` 的
`# 为什么 agent_ready=false` 那行里，`python tools/kb.py` 会把原话列出来。
