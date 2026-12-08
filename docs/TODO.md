# 待办：已知未完成的事

最后核对：2026-12-07。这里只记**已经确认存在、但这一轮不处理**的问题，
每条都写清「为什么没做」和「做到什么算完成」。

**不在这份清单里的东西**：2026-12-01 移出活跃台账的 11 条不是待办——
它们是结论。理由、重启条件与移出前的完整档案在 `registry/archive/dropped.yaml`。
活跃台账现在是 32 条，全部 `runs_example`；中间态（`not_tested` / `blocked` / `dropped`）清零。

**要做的事、以及先做哪个**：见 `docs/ROADMAP.md`。这份只回答「为什么不现在做」，
那份只回答「按什么顺序做」，同一条不会在两份里各写一遍。

---

## 每条待办的用途标签

「待办多」和「项目不完善」是两件事。下面按**这份项目要拿去干什么**分组，
不是按严重程度——同一件事对「自己跑数据」可能是零成本，对「开源给别人用」可能是硬门槛。

标签含义：`自己用` = 只在这台机器上跑自己的数据；`论文` = 要往论文/答辩里写结论；
`开源` = 要让别人克隆下来能装能跑。`卫生` = 与任何结论无关，纯属整洁。

| 条目 | 用途 | 不做会怎样 |
|---|---|---|
| **C3** `external/manifest.yaml` | 论文 · 开源 | 换台机器就得靠记忆重建 1.97 GB 依赖。**唯一「不做就废」的一条** |
| **A1** `truth_recovery` 11 项 | 论文 | 报告只能说「跑通了」，不能说「估得准」 |
| **A2** 剩下 17 项 `fail` | 论文 · 开源 | 引用这些模型时漏标已知行为，等于把方法缺陷写成结论 |
| **A3** 只有 1 条到 L2 | 论文 | 对外表述若不带这个比例，「32 个跑通」会被读成「32 个可信」 |
| **A1** 其余 20 项（区间校准 3 + 回顾 3 + 单模型 14） | 论文 | 单点缺口，只影响对应模型能不能进你的正文 |
| **C2** R 依赖声明 | 开源 | C 档（复现官方示例）在别人机器上装不齐 |
| **C1** Linux 未验 | 开源 | 只影响承诺范围，不影响结论。文档已写「不做承诺」 |
| **D3** CI | 开源 | 四条自检只能手动跑 |
| **C5** 子进程偶发 | 自己用 | 只影响网页上传那条路，命令行不受影响。已加防护与重试 |
| **C4** 兜底路径 | 卫生 | 手工单独跑 R 脚本时落到 `G:/assess` |
| **D1/D2/D4** 产物与散落文件、旧网页 | 卫生 | 永远不做也不影响任何结论 |

**一句话**：`自己用` 现在是 0 条必做（C5 已有防护）。剩下 12 条里，
只有 C3 一条是「不做就废」，其余都是「不做就少一份证据」。

---

## A. 从「能跑」到「可信」：验证缺口

这是当前最大的缺口。`runs_example` 只证明「软件跑起来了、数字对得上官方产物」，
不证明「这个方法在这份数据上给出的结论可信」。

### A1. 31 项检查仍为 `pending`

全库 228 项检查里：**通过 176 / 待办 31 / 未通过 21**（2026-12-07 重算）。

`用途标签：论文`　`不做会怎样：能说「跑通」，不能说「估得准」`

待办集中在四类，按影响面排序：

| 类别 | 项数 | 涉及模型 | 缺什么 | 为什么要专门做 |
|---|---|---|---|---|
| 真值回收 `truth_recovery` | **11** | amak, asap, cmsypp, fishbase_fishlife, lbb, mlz, openmse, rceattle, ssmse, vast, xsa | 已知真值正演 → 反演 → 算回收误差 | 缺它就只能说「跑通了」，不能说「估得准」。台架已就绪（`run_truth_scenario.R` + `run_sp_recovery.py` + `RECOVERY_PROTOCOL.md`），加一条模型约 15 行接线 |
| 区间校准 `*_interval_calibration` | **3** | aspic, rpath, wham | 名义 95% 区间的实测覆盖率 | 有区间但没有覆盖率证据，等于给了个不能对外表述的误差范围 |
| 回顾一致性 `*retrospective*` | **3** | amak, dbsra, gmacs | 逐年剔末点重估，看参数是否单向漂移 | 这是「结论稳不稳」最便宜的一把尺子。缺它，报告里的趋势判断没有支撑。**asap 已完成**：5 层，SSB rho −0.0118、F rho +0.0222 |
| 单模型专属 | **14** | 见下 | 各自一格 | 只影响该模型能不能进正文 |

单模型专属那 14 项（机器可读的清单见文末脚本）：
`cmsy.explicit_r_prior_required`、`cmsypp.batch_400_stocks`、`flr.sam_a4a_untested`、
`lbb.linf_sensitivity`、`mizer.observation_fit`、`r4ss.plots_path`、
`sdmtmb.spatial_cv`、`sdmtmb.spatiotemporal`、`sporc.cross_backend_vs_admb`、
`sporc.multi_region_and_tagging`、`sporc.forward_sim_recovery`、`ss3.year_window_shift`、
`ss3diags.hindcast_bias`、`ss3sim.coverage_study`。

**完成标准**：任一模型的这两项要么有实测数字（哪怕是坏数字），要么在 `validation.yaml` 里
写明「不做，因为 X」。不允许长期停在 `pending`——`pending` 和「没查」在台账上看不出区别。

### A2. 21 项检查为 `fail`：4 项是结论，17 项是欠账

`用途标签：论文 · 开源`　`不做会怎样：引用这些模型时漏标已知行为，等于把方法缺陷写成结论`

**先分清两种 `fail`**，混在一起会让人以为有 21 个 bug：

| 类型 | 项数 | 模型 | 性质 |
|---|---|---|---|
| 已完成的科学结论 | **4** | cmsy / dbsra / jabba / spict 的 `external_truth_recovery` | 「剩余产量假设 vs 年龄结构真值」的结构性错配证据。**不要动，也不要试图修好——改了就是抹掉结论**（详见 `docs/ROADMAP.md` 第 0 节） |
| 真正的欠账 | **17** | 见下 | 有的是方法已知行为必须标注，有的是样本不足，有的是真没做完 |

**真正的欠账 17 项，按「数拿到了没有」分五堆**——这个分法比按模型分有用，
因为它直接告诉你下一步该干什么：

| 堆 | 项数 | 含义 | 下一步 |
|---|---|---|---|
| **① 有数，结论就是不行** | 6 | 检查跑完了、数字有了，结论是「这方法在这份数据上就这样」，写进引用即可 | 不修，标注 |
| **② 跑不起来 / 算不完** | 4 | 连数都没拿到 | 这几个才是「可以再试」的 |
| **③ 覆盖不到 / 没有数据** | 3 | 缺输入或缺基准，不是模型差 | 有数据源再说 |
| **④ 裁决不接用户数据** | 3 | 用户数据填不满，只能跑官方示例 | 已裁决，不接 |
| **⑤ 参数物理不可实现** | 1 | 官方演示参数自身越界 | 保留 FAIL 作警示 |

**① 有数，结论就是不行（6 项）**——`mlz.variant_agreement`（ML 与 MLCR 的 ΔZ 方向相反：
+0.498 vs −0.346）、`sam.interval_calibration_forward`（终端 Fbar 覆盖 0.906，二项
p=0.0003）、`spict.simulation_interval_calibration`（覆盖率普遍低于名义 0.95，
MSY 只到 0.776）、`spict.retrospective_acceptance`（Mohn's rho −0.365）、
`tropfishr.mortality_partition`（M +32.6% / F −37.6%，因为合成数据没给水温、20 ℃ 是占位值）、
`openmse.reference_mp_self_consistent`（参照策略实际 F/F_MSY=1.315，**这条直接否掉本轮
全部 MP 排序的可用性**）。这 6 条是**结果不是 bug**，改了就是造假。

**② 跑不起来 / 算不完（4 项）**——`flr.vpa_behaviour`（三次复现，一次返回、
两次进程直接消失，退出码 0 与 1 都有；`try()` 接不住，因为不是抛错是进程没了）、
`gmacs.hessian`（去 `-nohess` 跑 30 分钟被 SIGTERM）、`xsa.retrospective`（FLXSA 直接抛
`negative length vectors are not allowed`，连量都没产出——对 XSA 来说回溯一致性是最关键
诊断，这条做不成 L1 就是天花板）、`ss3diags.settings_bratio_f`（`F_report_basis` 不是字符串，
ss3diags 假定它一定是，属输入口径不匹配）。**这 4 条是唯一「再投入可能真的能拿到数」的一堆。**

**③ 覆盖不到 / 没有数据（3 项）**——`fishbase_fishlife.cold_start_latency`（实测 276.5 秒，
是判定阈值的 55 倍；rfishbase 5.x 改 duckdb 后端后首次调用拉整份快照。**这条直接决定
`agent_ready=false`**）、`fishbase_fishlife.fishlife_not_covered`（只调了 rfishbase，
没装也没跑 FishLife，所以「已跑通」只覆盖一半）、`lbspr.real_assessment_benchmark_available`
（不是模型不达标，是找不到「同期有年龄结构评估 + 体长样本可得」的种群）。

**④ 裁决不接用户数据（3 项）**——`rceattle.user_data_entry_feasibility`（56 个组件里缺
WAA/MatAA/年龄组成/选择性…没有年龄组成，选择性曲线完全没约束）、
`sporc.user_data_entry_feasibility`、`vast.user_data_entry_feasibility`。
影响面是「只能跑官方示例」，不能接真实数据。

**⑤ 参数物理不可实现（1 项）**——`mizer.erepro_realisable`：官方示例参数集稳态下
`erepro=1.0001`，超过 1 这个物理上限，mizer 自己告警
「requires an unrealistic value greater than 1 for erepro」。
保留 FAIL 而不是抹掉——用演示参数出的结论必须标注。
（旧记录把这条错记成了 `validParams=FALSE`，2026-12-07 更正：真正的判据是 `erepro_realisable`。）

### A3. 只有 1 条到 L2

`用途标签：论文`　`不做会怎样：对外表述若不带比例，「32 个跑通」会被读成「32 个可信」`

32 条跑通的里，31 条是 L1（软件复现）、1 条是 L2（统计验证，`lbspr`）。
（另有 11 条已移入 `registry/archive/dropped.yaml`，它们没有可验证的产物。）
**这不是缺陷，是诚实的当前状态**：把一条模型推到 L2 需要正演-反演对照实验，成本远高于跑通示例。
但对外表述必须一直带着这个比例，否则「32 个模型跑通」会被读成「32 个模型可信」。

---

## B. 执行层：已结案（2026-12-01）

`用途标签：已结案`　`不做会怎样：什么都不影响，这一节不是待办`

原本挂了 2 条 `blocked`，现已**全部转 `dropped`**——不是「还没做完」，是「算清了不值得做」。
理由写在各自 `drop_reason` 里，实测证据留在 `model.yaml` 的 `failure_modes`，不删。

| 模型 | 曾经的卡点 | 为什么不再等 |
|---|---|---|
| `multifan_cl` | 预编译 exe 把 `ARRAY_MEMBLOCK_SIZE` 编成 25,000,000，SKJ 需要 25,000,120，差 120 字节；三条运行时规避实测全无效 | 要跑通只能在 Linux/MSYS2 下用 `ofp-sam-admb`+OpenBLAS+QD 重编译，本机无 MSVC、WSL 被安全策略禁用。为一个模型搭整套交叉编译链，成本高于增量 |
| `gadget3` | `hist_*` 全 0 的根因已于 2026-12-01 修完（参数模板是 list、hist 来自 `g3a_report_history`），但它是**框架不是模型** | 没有官方可估示例，就产不出 B/Bmsy、MSY、趋势。与其他评估模型比「谁估得准」在方法上不成立——比较对象还没被定义 |

两条共同点：**继续投入不会产生可核对的结论量**。所以 `blocked` 清零，当前分布是
`runs_example 32 / dropped 11`，「没跑通」这个问题到此结案。

---

## C. 环境与可移植性

### C1. 只在 Windows x64 上验证过

`用途标签：开源`　`不做会怎样：只影响承诺范围，不影响结论`

`ss3_win.exe`、ASPIC 自安装包、Rtools 都是 Windows 特有的。
Linux/macOS 上能跑多少，**没有测过，不做承诺**。

**要做的**：至少在 Linux 上把 CSV 路径（cmsy/dbsra/spict）跑通一次，再决定是否写进文档。

### C2. R 依赖只覆盖 CSV 路径

`用途标签：开源`　`不做会怎样：C 档（复现官方示例）在别人机器上装不齐`

`tools/install_r_deps.R` 装的是跑 CSV 流水线需要的 9 个包。
另外 29 个模型各自的 R 包（`JABBA`、`r4ss`、`ss3sim`、`R2jags`、`MSEtool`、`FLCore`…）
当年是逐个手工装的，没有统一脚本，也没有 lock 文件。

**影响**：C 档（复现官方示例）在别人机器上装不齐。
**要做的**：给每个模型加 `requirements` 声明，或按档位拆成 `install_r_deps.R --tier {core,models,all}`。

### C3. `external/` 无法自动重建

`用途标签：论文 · 开源`　`不做会怎样：换台机器就得靠记忆重建 1.97 GB 依赖`
**这是全部 12 条里唯一「不做就废」的一条。**

`external/` 现在 1.97 GB（ADMB 283 MB、MFCL、cmsyPlusPlus、SS3、VAST…），
每个子目录怎么来的、版本是什么，只散落在各模型的 `notes` 与 `docs/download-checklist.md` 里。

**要做的**：一份 `external/manifest.yaml`（名字 / 来源 URL / sha256 / 解包后布局），
加一个 `tools/fetch_external.py` 按 manifest 重建。这样「换台机器」才不靠人记忆。

### C4. 路径仍以 `G:/assess` 作兜底默认

`用途标签：卫生`　`不做会怎样：手工单独跑 R 脚本时落到 G:/assess`

参考脚本里的项目路径已统一改成 `file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ...)`：
走适配器时 `FAH_ROOT` 会被自动注入，没问题；**手工单独跑 R 脚本时**没设 `FAH_ROOT` 就会落到 `G:/assess`。

**要做的**：兜底值改为「从脚本自身位置往上推三层」，彻底去掉盘符假设。
**为什么没做**：22 个脚本各写一套推导容易漂，值得单独抽一个 `models/_shared/root.R`，
但那要改所有 `source()` 的相对路径，风险大于收益，等有第二个使用者时再做。

### C5. 子进程在启动阶段被终止：网页这条路偶发（已加防护与重试，根因未回溯证实）

`用途标签：自己用`　`不做会怎样：网页上传跑 cmsy 偶发失败；命令行不受影响`

同一份数据、同一条命令、同一个解释器：

- 在终端里跑 `python assess.py --catch … --model cmsy --resilience Low` → 80 秒，正常出结果；
- 在 `python -m agent.chat --serve` 的请求线程里由 `tools._run_via_cli` 起同一个进程
  → **0.03 秒**、退出码 5、stdout/stderr 全空、没有 `assessment.json`。

已排除的怀疑（逐条实测，都不是它）：
`attach` 列表形状（已修）、参数占位词 `defaulted`（已拦）、`PYTHONPATH` 里的
`sitecustomize.py` shim（已从子进程环境剥掉，仍复现）、线程环境（另起
`ThreadingHTTPServer` 在请求线程里调 `tools.run`，79 秒成功）、`--out` 落在项目目录内
（终端里写同一目录正常）。

已落地的取证：每轮写 `cli_argv.txt`（实际命令）与 `cli_env.txt`（executable / cwd / pid /
线程名 / returncode / 耗时）；失败时错误信息不再留空。样例见 `agent/runs/20261207-130449/`。

**影响**：网页上传这条路跑 cmsy 会失败，命令行不受影响。执行智能体拿不到错误原文，
只能重试两次再让用户选别的模型——用户看到的是「跑不出来」，不是「环境不允许起进程」。

**2026-12-07 追加：穷举到这个程度，问题不在代码里。**

按上面留的线索做完了，结论是「否」：

| 实验 | 结果 |
|---|---|
| 服务进程里 `subprocess.run([python,"-c","print(1)"])` | rc=0，0.21–0.23s |
| 同上，但 `env=_child_env()`（真实调用走的那条） | rc=0，0.06s |
| 服务进程里 `assess.py --help` | rc=0，0.25s |
| 服务进程里完整 cmsy（`env=_child_env()`） | **rc=0，79.5s** |
| 服务进程里完整 cmsy（完整继承环境） | **rc=0，80.3s** |
| 真实 `python -m agent.chat --serve` 走 `/api/run`，两轮 | **105.7s / 103.5s，正常出报表** |

所以「该进程创建任何子进程都失败」不成立，`_child_env()` 也不是原因——带着它、不带它，都能跑通。

失败只集中在 **13:01–13:05 那四分钟**，且横跨两个不同的服务进程（`pid=8868` 与 `pid=47588`），
说明不是「某个僵死的旧进程」在服务。此后同样的命令、同样的数据、同样的服务形态，
连续三次正常。**当时的瞬时状态没能回溯证实是哪一项**（安全软件扫描刚写过的 `.py`、
文件被独占、进程/句柄配额占满，三者都会表现为「0.0x 秒 + 零输出 + 退出码 5」）。
退出码 5 尤其不能当判据：`assess.py` 自己在「模型执行失败」时也返回 5。

**已落地（不依赖根因）**：

- `_looks_like_spawn_block()`：用**耗时**判定（< 2s、零输出、无 `assessment.json`），
  不用退出码。跑了几十秒才失败的一律不重试，免得让用户白等一遍。
- 判定成立时**自动重试一次**（间隔 0.8s）。这类受阻是瞬时的，重试通常就过去了，
  用户在网页上不该因为一次几十毫秒的拦截被建议「换个模型」。
- 重试也过不去时，错误信息指向「启动阶段被终止」并列出常见成因，不再是一片空白。
- `cli_env.txt` 补上**全量环境键名 + 指纹**（`env_keys=…` / `env_fingerprint=…`），
  下次再出现时可以直接比对「那次环境到底差在哪」，且不把凭据写进文件。

**还剩什么**：若重试后仍失败，说明是**持续性**限制而不是瞬时拦截。这时应该看
`cli_env.txt` 的指纹与键名差异，以及失败时刻是否伴随大量其它进程——真到那一步再说。

---

## D. 工程卫生

### D1. 产物目录无清理机制

`用途标签：卫生`　`不做会怎样：磁盘慢慢变满，任何结论都不受影响`

`out/` 1.9 GB、`web/runs/` 198 MB、`runs/` 29 MB，都是历史运行累积。
报告与产物同目录（有意为之，便于整体拷贝），但没有「保留最近 N 次」的策略。

**要做的**：`tools/prune.py --keep-days 30`，或在 `--out` 里写一个 `.keep` 策略。

### D2. 调试脚本与散落文件未清理

`用途标签：卫生`　`不做会怎样：根目录看着乱，任何结论都不受影响`

`.scratch/`（50+ 个 `sam_dbg*.R`）、根目录的 `fmin.log`、`ss3_win.log`、`Rplots.pdf`、
`sam_forward.json`、`sporc_report.json`、`vast_report.json`。
已加入 `.gitignore`，没有删——它们是当时的排错痕迹，删了不可恢复。

### D3. 没有 CI

`用途标签：开源`　`不做会怎样：四条自检只能手动跑，别人提交的改动没人兜底`

1209 项测试只能手动跑。四条自检（`check_registry` / `license_audit` / `kb --audit` / `unittest`）
很适合做成 push 时自动跑。

**要做的**：GitHub Actions，一个 job 装 Python 依赖跑测试与三条校验；
R 相关的测试在缺少 `.rlib` 时应当 skip 而不是 fail（现在已有这个行为）。

### D4. 旧网页只驱动 5 个模型

`用途标签：卫生`　`不做会怎样：旧界面能用范围窄，新的对话入口不受影响`

`web/server.py` 那条通道能真跑的是 `spict dbsra cmsy ss3 aspic`，其余给可复制命令。
**为什么这样划**：网页跑长任务要处理并发、超时、中断，先把 5 条最短路径做扎实。

**2026-12-01 补充**：新的对话入口 `python -m agent.chat --serve` 走的是 agent 通道，
能吃 CSV 的模型都能驱动（`aspic/cmsy/dbsra/spict` 四条 + 经 `script_adapter` 的那批），
并带数据侦察与留痕。旧网页保留原样，不做迁移——两套界面各有用途，
但**判定逻辑只有一份**（都走 `assess.py` / `agent.tools`），不会出现「这边能跑那边不能」。

### D5. ~~多智能体未接真实 LLM~~ 已解决（2026-12-01）

`用途标签：开源（仅剩评测集）`　`不做会怎样：对外提供服务前缺一份「它不乱来」的证据`

原计划「只在理解口语这一步接 LLM，其余保持确定性」。实际落地比原计划多一处、
但边界更严：

| 位置 | 允许做什么 | 不允许 |
|---|---|---|
| 接待 `Intake` | 规则没命中时，把口语解析成 `{kind, model_id, question}` | 抽参数（参数只走正则，抽不到就空着） |
| 侦察 `scout.llm_rank` | 在**已扫出的文件名**里排序、标角色 | 新增文件名、编造列名或数值 |

两处的共同约束没变：**LLM 不产数字**。所有数字仍由 `assess.py` 跑模型得出，
trace 里记了每轮 LLM 有没有参与、用的哪个模型。

**仍未做的**：那份 ≥20 条的评测集（覆盖提示注入与超范围请求）。
现在靠的是「LLM 只能改理解、不能改结论」这个结构性约束，而不是靠评测证明它不乱来。
真要对外提供服务之前，这份评测集得补上。

### D6. 报告卡片的绝对量没带单位

`用途标签：论文`　`不做会怎样：读者按吨读千吨，小一千倍，而报告不会因此报错`

`MSY`、`Bmsy`、`K` 这类绝对量在报告卡片上只印数字（推文那张图上是 `154,630`），
单位只写在限制条目里，而且有的模型连限制里都不提。口径本身就不统一：
`cmsy` 适配器明确不折算（`models/cmsy/reference/cmsy_run.R` 第 11 行写着「官方第 352 行
把渔获除以 1000，这里不除」），`cmsypp` 用的是官方脚本，内部折了
（`models/cmsypp/reference/CMSY++16.R` 第 449 行）。同一个库里两种口径，卡片长得一样。

**要做的**：`key_quantities` 加 `unit` 字段，卡片在数字旁标 `千吨` / `吨` / `无量纲`；
`unit` 缺失时显式印「单位未声明」，不猜。这条是 2026-12-08 写推文时自己读错才发现的——
写稿时按吨读，把 154,630 千吨写成了 15.5 万吨。

---

## 附：把上面这些数字重新算一遍

```bash
# 检查项分布（2026-12-07 基线：{'pass': 176, 'pending': 31, 'fail': 21}，共 228）
python - <<'EOF'
import glob, yaml
from collections import Counter
v, detail = Counter(), []
for f in glob.glob('models/*/validation.yaml'):
    d = yaml.safe_load(open(f, encoding='utf-8'))
    for c in d.get('checks') or []:
        s = c.get('status') or c.get('verdict')
        v[s] += 1
        if s != 'pass':
            detail.append(f"{d.get('model_id')}/{c.get('check_id')}  {s}")
print(dict(v))
print("\n".join(detail))
EOF

python tools/kb.py --audit
```

**数字过期了怎么办**：`docs/TODO.md`（本篇）与 `docs/ROADMAP.md` 是**活文档**，以重算结果为准；
`docs/v0.1-status.md`、`docs/2026-*-*.md` 是按日期定格的历史快照，里面的数字**不回溯改**——
改了就看不出当时的状态。发现两者矛盾时，信活文档 + 跑一遍上面的脚本。

最近一次对齐就是这件事：2026-12-01 记的 `224 / 174 / 32 / 18` 已经过期，
实测是 `228 / 176 / 31 / 21`（台账随模型增补在长，文档没跟上）。
