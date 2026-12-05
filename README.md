# FishAssessHub · 渔获数据 → 资源评估

![FishAssessHub 流水线横幅](docs/assets/hero.svg)

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![平台](https://img.shields.io/badge/平台-Windows%20x64-0078D6)
![测试](https://img.shields.io/badge/测试-901%20passing-2ea043)
![模型台账](https://img.shields.io/badge/模型台账-32%20条-6f42c1)
![CSV 入口](https://img.shields.io/badge/CSV%20入口-5%20条-0ea5e9)

> [!NOTE]
> 给一份渔获 CSV，自动判断数据够不够、该用哪个模型，跑完出一份**带限制说明**的报告。
>
> 工作台默认是**多智能体协作**：规划智能体先拆任务、再决定下一步派谁；数据、选型、
> 参数、执行、审核、汇报各自做判断。选型不是关键词匹配，而是读仓库里的模型知识库
> （每个模型吃什么数据、有哪些阻断规则、验证到几级、实测栽在哪）。
> 智能体只做判断与解释，**所有数字仍由工具与模型脚本产出**；没配模型凭据时它会
> 直说「不能智能决策」，不会静默退回一套固定流程假装还在思考。
>
> 确定性的单命令通道仍保留：`python assess.py ...` 与 `--rules` 模式不依赖任何模型凭据，
> 同样的输入永远走同样的分支。

```bash
python assess.py --catch data/catch_ices.csv --resilience Low --out out/demo
```

最短闭环：一条命令 → `out/assessment.html`，双击就能看，不需要网络。

也可以从网页走：

```bash
python web/server.py --open        # http://127.0.0.1:8848
```

32 条已跑通模型的能力矩阵、选型向导、运行台与历史报告在同一屏。这个页面是确定性的
能力矩阵，能直接跑其中 5 个（`spict dbsra cmsy ss3 aspic`），其余给出可复制的命令——
为什么这么划，见 [web/README.md](web/README.md)。

想要「32 个模型都能点、能对话、能追问」的，走工作台：

```bash
python -m agent.chat --serve      # http://127.0.0.1:8765
```

区别是**数据形态**，不是谁更全。按「现在能不能读你的数据」分五档：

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
> 接入方式见 [`docs/extend.md`](docs/extend.md) 的「给模型接用户入口」。

工作台把这 32 条都摆出来并标明各自的边界，点一下就真跑，不会把「示例结果」说成「你的资源」。

---

## 路线图

```mermaid
flowchart LR
    A["渔获 CSV"] --> B["数据体检"]
    B --> C{"选型<br/>能答 / 有条件 / 不可行"}
    C --> D["模型执行"]
    D --> E["报告 HTML + JSON"]
    E --> F["数值与限制一起返回"]
    B -. 缺输入 .-> G["列出补哪个参数"]
    D -. 跑不动 .-> H["如实报失败，不换模型重试"]
```

选型的第三档不是「排序后三名」，而是「数据条件下根本不可行」。每一条排除都写具体原因。

---

## 目录

| 想做什么 | 去哪 |
|---|---|
| 第一次用，从零装起来 | [环境](#环境) · [docs/setup.md](docs/setup.md) |
| 跑第一条命令 | [30 秒上手](#30-秒上手) |
| 知道它不会替你做什么 | [它不做什么](#它不做什么) |
| 准备自己的数据 | [输入格式](#输入格式) |
| 看懂产物 | [输出与报告](#输出与报告) |
| 选哪个模型 | [支持哪些模型](#支持哪些模型) · [选型与解释](#选型与解释) |
| 写进脚本 | [退出码](#退出码) · [命令行全参数](#命令行全参数) |
| 查还没做完的事 | [docs/TODO.md](docs/TODO.md) |

---

## 30 秒上手

**先体检**（3 秒，不跑模型，也不需要 R）：

```bash
python assess.py --catch data/catch.csv --dry-run
```

这一步能跑通，说明仓库本身没问题。

**只有渔获 + 一个恢复力先验**（最短的完整链路）：

```bash
python assess.py --catch data/catch_ices.csv --resilience Low --out out/demo
```

实测输出 `B/Bmsy = 0.794 [0.418 – 1.139]`、`F/Fmsy = 1.584 [1.104 – 3.009]`。

用真实数据是有意的：换成 `data/catch.csv`（合成数据）也跑得通，但那份数据的区间是
`[0.049 – 0.793]`——宽到几乎不能用，第一次上手容易被它劝退。

> [!IMPORTANT]
> **为什么必须给这个先验**：纯渔获能跑的方法都得有先验，区别只在于先验是什么。
> 不给的话它会直说没有可执行的模型，并列出补哪个参数能跑——不会替你猜一个。

```text
没有可执行的模型：没有模型能无条件回答这个问题；openmse：有条件
      补齐下面任一条件就能跑：
        · aspic      补齐 --index 即可运行
        · dbsra      补齐 --m-prior、--depletion、--agemat 即可运行
        · cmsy       补齐 --resilience 即可运行
```

**渔获 + 指数**：

```bash
python assess.py --catch data/catch.csv --index data/index.csv --out out/
```

有指数就进 T1 档（渔获 + 丰度指数），信息量比纯渔获高一档。

> [!WARNING]
> 自动选型会选 **ASPIC**（按档位内排序键取第一个）。它在这份合成数据上会把
> `B1/K` 顶到上界、得到 `B/Bmsy = 1.999`，并在报告里连打三条警示——这是它该有的行为，不是故障。

想直接看 SPiCT（状态空间，给区间）：

```bash
python assess.py --catch data/catch.csv --index data/index.csv --model spict --out out/spict
```

实测 `B/Bmsy = 1.664 [1.353 – 2.048]`。两个模型对同一份数据的结论不必相同
——它们的误差结构与假设不同，差异本身就是信息。

**只有渔获，但要跑**（DB-SRA，代价是三项先验）：

```bash
# 成熟年龄：产量函数的滞后项，必填
# 末端耗竭率 B/B0 的先验区间
# 自然死亡系数：中位数,对数标准差
python assess.py --catch data/catch_ices.csv \
    --agemat 4 \
    --depletion 0.2,0.7 \
    --m-prior 0.25,0.4 \
    --out out/dbsra
```

想省时间可以加 `--dry-run`，只做体检和选型，不跑模型（几秒出结果）。
**先看结果再调参数**。

---

## 也可以只说一句：数据在哪个文件夹

上面那条是「你自己整理好 CSV，指给我」。但真实情况往往是
「我数据都在 `D:\项目\蓝鳕`，你自己看」——里面混着中文文件名、注释行、
Excel、旧版本子目录。这时用多智能体工作台入口：

```bash
python -m agent.chat --serve          # 网页对话：http://127.0.0.1:8765
python -m agent.chat --data-dir "D:\项目\蓝鳕" "看看这片渔业的状态"
```

它会自己扫目录、按表头判断哪张是渔获、哪张是指数，体检、选型、跑完出结论：

```
它：看了 D:\项目\蓝鳕：扫了 6 个文件。找到 6 个像数据的表。
    · catch.csv｜像渔获｜1926–2000，75 行    年份列「year」+ 渔获列「catch」
    · cpue汇总.csv｜像指数｜1986–2015，30 行  年份列「year」+ 指数列「index」
    · ss3\age.csv｜像年龄组成｜1971–2001，527 行
    有 3 个文件都像渔获。我不替你挑——挑错会得到一份用错数据的报告。
    回一句「用 <上面某个路径>」就行。
```

**拿不准就停下来问**，是这里的核心设计，不是能力不足。所有角色都不许造数：
数字只从模型算出来，LLM 只帮忙理解口语与给候选排序。每轮都写
`agent/traces/*.json`，`python -m agent.chat --trace` 可查当时到底怎么走的。

### 说人话就行：参数、质疑、脏表

跑过一轮之后，接着说就行，不用记命令、不用重传文件：

```text
你：用 M 为 0.5 / M=0.5 / 把 M 设成 0.5
                           → 沿用上一轮的数据和模型重跑，回一句「已经按你说的 M=0.5 重跑了」
你：这个数靠谱吗            → 自查结论、限制、区间一起摆出来
你：为什么 B/Bmsy 这么低    → 用这个模型自己的读法解释，不另编一套
你：为什么不能用 / 哪一项没过 → 逐条列实测值与判据，不只说「有未通过项」
你：扫一下 M 从 0.2 到 0.6   → 敏感性扫描：N 组逐个跑，出表 + 图 + 一句「在哪个区间翻转」
```

参数说人话就行，不用记"设成""调到"这些动词。模型认就直接执行，回一句
"已经按你说的 M=0.5 重跑了"；不认就说清楚为什么，能换成近似参数
（例如 `M` → `M 先验区间`）还会告诉你怎么说。档位写错、数字填成文字这类
值在**开跑前**就剔掉，不会混进报告。

上传的表不规整也能处理：GBK / UTF-16 编码、竖线或分号分隔、表头前挂着
说明行、xlsx 合并单元格，都会先认出来再整理，原文件不动，改动逐条记录。
只有涉及业务口径的歧义（同一年出现多个物种、两个列都可能是渔获）才停下
来问——那种情况下自动合并等于替你选了一个口径。

**出错会自己修，但只修该修的。** R 包没装就装上再跑一次；参数名写成 `l_inf`
这种拼法会认回来；文件名和内容对不上（说是指数表、其实是渔获）会换角色重整理。
而目标函数不收敛、诊断不过这两类**绝不重试**——那需要换参数，换参数就变成
「调参调出来的结果」，不是拟合结果。每次修复都记在 trace 里，也会在答复里说一句。

### 网页工作台：和命令行同一套能力

`--serve` 打开的是三栏工作台，不是精简版：

| 位置 | 能做什么 |
|---|---|
| 左栏 · 模型库 | 25 个模型（全部能吃你的数据，2026-12 逐个实测跑通；这批样本下有 3 个诊断不通过，会自己标「结论不可引用」、列出是哪一项、并说这条数据缺什么）+ 7 件工具箱（框架 / 数据源 / MSE，单独一档挂在下面，点一下也能跑示例，但会标「不产资源结论」）；点模型＝选中它（参数与输入框就位，按 Enter 才跑），点工具箱＝直接跑示例，按 `?` 看它要什么数据 |
| 中栏 · 对话 | 说人话、拖 CSV/Excel、填路径；回答带计划、关键量、诊断、产物、追溯 |
| 中栏 · 参数折叠区 | 指定模型后，**按该模型的 `param_ui` 现画必填项**（lbspr 的 Linf/MK/L50/L95、mlz 的 Linf/K/t0/Lc、fishbase 的物种名）。缺哪项、什么单位、示例值都给在标签上 |
| 右栏 · 本轮 | 计划每一步的真实状态、模型与耗时、产物文件清单 |

命令行的每个开关在网页上都有对应物，反过来也一样：

| 命令行 | 网页 |
|---|---|
| `--data-dir` / `--catch` / `--index` | 数据文件夹输入框 / 选择文件 / 拖拽（`.xlsx` 也行） |
| `--model` / `--question` / `--resilience` / `--agemat` / `--depletion` / `--m-prior` | 「参数」折叠区里同名输入 |
| `--dry-run`（只出计划） | 「只出计划」按钮 |
| `--clean`（只整理数据） | 「只整理数据」按钮 |
| `--trace` | 每轮卡片底部的「本轮追溯」 |

**模型专属参数不在网页上另写一份**：它们在 `registry/executables.yaml` 的
`data_entry.param_ui` 里声明（`arg` / 中文名 / 单位 / 类型 / 示例 / 是否必填），
`/api/models` 原样下发，前端照着画。这样「命令行的 `--linf` 在网页上填哪儿」
不需要两边各维护一份，白名单也不会和表单漂移——`tests/test_frontend_entry.py`
里有一条专门守这件事：**表单里出现的每个字段都必须被执行层的白名单接受**，
否则就是「填了、被丢了、报告里用的是脚本默认值」。

**跑完可以接着追问**：「诊断是什么」「参数多少」「中间结果在哪」「生成了哪些文件」
「为什么选它」「怎么读这些数」——答案从上一轮运行目录与 `assessment.json` 里取，
取不到就说取不到，不会用通用知识补一段。

**每轮都会落一份可存档的 HTML 报表**（卡片底部「完整报表」）。第一屏是结论概览：
判定标签 + 关键量（带区间）+ 一句话，往下依次是数据体检、执行计划（每步真实状态）、
数据整理（改了哪几处、产物在哪）、选型依据、结果表、自查发现（按严重度着色、
每条可展开看证据）、逐步追溯。报表里的数字全部来自模型输出，页面不复算任何一个。

**报表由报告智能体定口径**：它只写标题、三句以内摘要、开头要先提醒的那几条，
数字与诊断项由程序照原样填进页面。让模型写正文，它会把「诊断未通过」润色成
「分析完成」——口径错了比数字错更隐蔽，读者不会去核对一整句话。说「整理成一份
完整报告」会走这个角色；跑过模型的轮次也会自动落一份，不用专门开口要。

### 五个新角色，各有各的边界

- **形态路由 Shape**（`agent/shaper.py`）：动手之前先认这份数据是什么——渔获序列、
  体长频率表、逐年平均体长、SS3 输出目录、ICES/ASAP3 `.dat`、Ecopath 规格。
  形态决定交给谁：体长表直接给 lbb，SS3 目录给 r4ss/ss3diags，认不出才退回渔获口径。
  不这么做的话，一份 `year,length_mm,count` 的表会得到「找不到 catch 列」——
  而吃它的模型就在库里。只认数据自己写的证据（列名里的 mm/cm、目录里的 Report.sso），
  认不出来就明说，不硬猜。
- **规划 Planner**：动手前铺一份计划，动手后把每步的真实状态填回去。计划里
  **不写结果数字**，也不允许事后加计划外的步骤。
- **数据预处理 Preprocessor**：编码、说明行、千分位、倒序、xlsx、年龄长表都在这里处理。
  原文件一个字节不动；**同一年出现多行不自动合并**（多物种还是多船队，是业务口径）；
  产物必须重新过一遍体检才算成功。
- **解释 Detail**：只回答上一轮**真跑过**的那次，十类主题封闭登记。诊断没过时
  不摆关键量——摆出来就会被引用。
- **纠错 Critic**：结论交出去之前核一遍。判 `block`（诊断未过、只跑示例、没跑成）
  或 `warn`（序列太短、缺年、无区间、区间跨一个数量级、B/Bmsy 与 F/Fmsy 同侧矛盾）。
  确定性规则，每条结论都带 evidence；**只标问题，不改数字、不重跑模型**。

细节见 [`agent/README.md`](agent/README.md)。

### 接不接大模型都能用

接待与选型都能用规则引擎跑完，接上大模型只是让「说人话」更宽容一点。**仓库里没有任何凭据**，
key 只从下面三处来，一处都没配就自动退回规则引擎：

```bash
# 推荐：环境变量，凭据不落盘
export DEEPSEEK_API_KEY=sk-xxx          # Windows: set DEEPSEEK_API_KEY=sk-xxx
python -m agent.chat --llm-check        # 真发一次请求，确认通不通

# 或者复制模板再填（该文件已被 .gitignore 忽略，不会跟着仓库走）
cp config/llm.example.json config/llm.json
```

第三种是 `key_file`：key 已经在别的项目的 `.env` 里，指过去即可，不必复制凭据。
任何 OpenAI 兼容接口都行（改 `base_url` + `model`）。留痕文件 `agent/traces/*.json`
**只记模型名与是否配置**，不记 key 本身，`tests/test_agent_scan.py` 里有一条用例守着这件事。

---

## 它不做什么

评估结果的每一步都要能追溯。一个会「自己想办法」的流水线，出错时没法复现它当时怎么想的。
因此下面四条是硬边界，不是「暂未实现」：

| 不做 | 为什么 |
|---|---|
| 不猜缺失值 | 缺一年渔获补 0 等于宣布那年没捕捞，跳过等于宣布相邻两年相连。这两种选择让结论差一个量级，得你来定 |
| 不自动换模型重试 | SPiCT 跑不动就报告跑不动。偷偷换成 DB-SRA 给你一个能看的数，是最坏的「贴心」 |
| 不出没有限制的数字 | 所有数值都带着「它在什么条件下不成立」一起返回，报告里印在数字正下方 |
| 不伪造先验 | 需要先验的模型，缺什么就说缺什么，并告诉你用哪个参数补 |

---

## 输入格式

CSV，两列就够。**列名中英文都认**，年份要能解析成 4 位数字。

> 每个模型到底要哪几张表、每张表要哪些列、单位怎么算，现在有一份**唯一声明**：
> [`docs/input-contracts.md`](docs/input-contracts.md)（由 `registry/input_contracts.yaml`
> 生成，不会与代码漂移）。跑之前会先按它核对一遍，缺列/单位不对会当场返回一句
> 能照着改的话，而不是等模型报「参数贴界」。
>
> 单位那一节现在逐个模型说清三件事：**本层做不做换算、报告里的数是吨还是千吨、
> 声明错了会不会被拦**。背景见 [`docs/2026-12-05-unit-and-scale.md`](docs/2026-12-05-unit-and-scale.md)
> ——SSB 曾被标成 `kt` 而实际是吨（差 1000 倍，且没有任何诊断会响）。
>
> 表之外还有一样东西容易漏：**补充-补充关系**。两个年龄结构模型的默认都是
> 「平均补充量」，它不承认「亲鱼少 → 补充少」，长年高渔获的序列上会把衰退
> 压平——同一份真值数据（末期耗竭 0.127），用 mean 报 0.29/0.36，用
> Beverton-Holt 报 0.18/0.28。所以序列超过 15 年还在用默认值时，契约层会
> 给一条 C14 警告。背景见 [`docs/2026-12-05-structural-assumptions.md`](docs/2026-12-05-structural-assumptions.md)。

```csv
year,catch
1995,1200.5
1996,1350.2
1997,980.0
```

| 列 | 认可的写法 |
|---|---|
| 年份 | `year` `yr` `time` `年份` `年` `年度` |
| 渔获 | `catch` `landings` `removals` `渔获` `渔获量` `产量` `捕捞量` `tonnes` |
| 指数 | `index` `cpue` `abundance` `biomass` `survey` `指数` `丰度` `资源量` |

年龄组成用单独的长表（`--age-csv`），一岁一行：

```csv
year,age,count,nsamp
1995,3,12,180
1995,4,25,180
```

> [!NOTE]
> 长表而非宽表是刻意的：宽表的列名就是年龄，列名一改（`1+` 写成 `1plus`）就会静默丢箱；
> 长表每行自带年龄，丢不了。

仓库自带四份示例，可以直接拿来试错：

| 文件 | 内容 | 配套 |
|---|---|---|
| `data/catch.csv` | 合成渔获，1926–2000（75 年） | 与 `data/index.csv` 同年段 |
| `data/index.csv` | 同期的相对丰度指数 | 与 `data/catch.csv` 配 |
| `data/catch_ices.csv` | 真实数据：ICES 安康鱼渔获，1986–2015（30 年） | 只有渔获，配先验用 |
| `data/ss3/{catch,index,age}.csv` | 渔获 + 指数 + 年龄组成长表，1971–2001 | 走 `--model ss3` |

前三份是给 `assess.py` 的；`data/ss3/` 那三份是同一份数据的三个视角，缺一份 SS3 就跑不了
（它替换的是官方模板里的三段观测，不是「可选补充」）。

**宽度容错**（都实测过）：

- 表头前有 `#` 注释行 → 自动跳过多行直到真表头
- 逗号 / 分号 / 制表符分隔 → 自动判断
- `1,234` 千分位 → 识别为 1234
- 从新到旧排列 → 自动转升序（模型假定升序，倒序会让递推方向反过来）
- `渔获量（吨）` 这类带单位的表头 → 剥掉括号内容再匹配

**不认的情况会明确报错**，不会猜：找不到列、多个年份列、年份重复、负渔获、整列为空。

---

## 输出与报告

```text
out/
├── assessment.html      单文件报告，双击就能看，不需要网络
├── assessment.json      同一份内容的机器可读版
└── runs/<key>/          模型原始产物（参数、序列、诊断、日志）
```

`<key>` 是输入的哈希。同一份输入 + 同一版本会落到同一个目录，加 `--reuse` 直接复用上次结果。删掉目录即可强制重算。

报告分六段：**数据体检 → 模型选型 → 为什么是它 → 评估结果 → 这些数怎么读 → 可追溯信息**。

### 为什么报告里限制那么多

因为那些限制是真的。举个实例——SPiCT 在官方示例数据上的 `B/Bmsy = 0.933`，这个数旁边必须跟着三句话：

- 该数据集存在方向性回顾偏差，B/Bmsy 被系统性低估（Mohn's rho −0.365）
- 模拟中终端值的中位相对误差 −0.276，即资源状态会被判断得比实际更差
- 名义 95% 区间的实测覆盖率只有 0.776–0.880，不能按 95% 置信度对外表述

把这些从报告里拿掉，数字还是那个数字，但它已经不是同一个结论了。所以**限制不是免责声明，是数值的一部分**。

报告里每条限制都挂在**具体字段**上：`L01` 出现在 B/Bmsy 和 F/Fmsy 卡片下方，`L04` 出现在三个参考点卡片下方。
没有「全局免责」这种写法——限制写太多等于没写，人会学会无视整个区块。

---

## 支持哪些模型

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
[`docs/extend.md`](docs/extend.md)。

---

## 选型与解释

选型不只看「谁能跑」，还看「谁能回答你问的问题」。默认问的是 `status_vs_reference`（资源状态相对参考点），用 `--question` 换：

```bash
python assess.py --list questions     # 看全部 13 个科学问题
python assess.py --list data          # 看全部 19 个数据项
```

选型给出**三档**而不是排序：可以回答 / 有条件回答 / 不可行。每一条排除都写具体原因，
并告诉你用哪个参数能补上（`→ 用 --index 提供指数 CSV`）。总分一出现，「数据条件」就会悄悄变成「推荐结论」。

### 选中之后，它会解释为什么

选完模型，终端和报告都会多出一节「为什么是它」：必需输入逐项对上、跑完会给出什么、
同档位的其它模型为什么落选、引用前必须知道的坑。

如果某几项必需输入是靠命令行先验补的（不是观测数据），会明确标成**先验驱动**——
dbsra 就是 4 项里 3 项靠先验，这时结论随先验变，不随数据变。

### 结果出来后，它会解释怎么读

报告第 05 节把数字翻译成判断，同时标出判断的可靠度。最典型的一条：

> SPiCT 的点估计 B/Bmsy=0.93 看着像「略低于 MSY 水平」，但它的区间是 [0.30, 2.94]，
> **跨过了 1.0**。所以这里只能说「与 MSY 水平相当，方向不确定」，不能说「略低」。

同理，`B/B0` 和 `B/Bmsy` 的分母不同（未捕捞生物量 vs MSY 对应生物量），报告不会拿同一把尺子量。
dbsra 的 `depletion=0.46` 会额外汇出一个**标明为推导值**的 `B/Bmsy≈1.17`，否则这个数容易被读成「资源已枯竭」。

---

## 环境

**完整的从零搭建步骤在 [`docs/setup.md`](docs/setup.md)**，含每一步的可验证输出与故障表。这里是压缩版。

**要求**：Windows 10/11 x64、Python ≥ 3.10（实测 3.13.14）、R ≥ 4.2（实测 4.6.1 ucrt），
装 `spict` 时还要 Rtools45。**目前只在 Windows 上验证过**，Linux/macOS 未测，不承诺。

```bash
python -m pip install -r requirements.txt   # pyyaml + jsonschema，就这两个
Rscript tools/install_r_deps.R              # R 包装进 .rlib/，不污染系统环境
Rscript tools/install_r_deps.R --with-ss3   # 要跑 ss3 再加 r4ss（从 GitHub 装）
```

**为什么单独一个 `.rlib/`**：R 包默认装进 `R_HOME/library` 或 `Documents/R/win-library`，
装上之后「用的是哪个版本的 spict」就没人答得上来。本库把包装进仓库内的私有库，
`preflight()` 还会检查包是不是**真的从私有库解析**的——被系统库同名包顶替时报
`E_ENV_LIB_ESCAPE`，不静默用错版本。

**要改路径就设环境变量**（优先级高于 `config/r_env.json`）：

| 变量 | 作用 |
|---|---|
| `FISHASSESS_RSCRIPT` | 指定 Rscript（机器上有多个 R 版本时钉死一个） |
| `FISHASSESS_R_LIBS` | 指定私有库（想放到别的盘） |
| `ASPIC_EXE` | `aspic7.exe` 路径（ASPIC 只发自安装包） |
| `FAH_ROOT` | 仓库根；跑 `assess.py` 时由适配器自动注入，在仓库里开 R 会话时 `.Rprofile` 自动注入 |

配置文件是可选的：仓库只带模板 `config/r_env.example.json`，要钉死版本才复制成 `config/r_env.json`。
三个字段都有探测兜底，**不建这个文件也能跑**。

**CSV 流水线不需要任何外部二进制**，除了 `aspic`（要装 ASPIC）和 `ss3`
（`models/ss3/bin/ss3_win.exe` 随仓库提供，不用另下）。其余 29 个模型的官方示例要的各路二进制，
见 `docs/download-checklist.md`。

---

## 退出码

| 码 | 含义 | 该往哪走 |
|---|---|---|
| 0 | 成功产出评估结果 | — |
| 2 | 环境未就绪（缺 R、缺包、缺外部二进制）。所有 `E_ENV_*` 都归这里 | 先把环境装好 |
| 3 | 数据不合格（体检有阻断项） | 改数据 |
| 4 | 没有可执行的模型 | 补参数或换问法 |
| 5 | 模型执行失败 | 查模型本身 |

把 `2` 和 `5` 分开是刻意的——前者让人去装东西，后者让人去查模型，混在一起会把人送到错误的方向。

---

## 命令行全参数

```text
--catch PATH        渔获 CSV（必需）
--index PATH        指数 CSV
--age-csv PATH      年龄组成长表 CSV：year,age,count[,nsamp]（SS3 必需）
--agemat N          成熟年龄（DB-SRA 必填）
--depletion A,B     耗竭率先验区间，如 0.2,0.7
--m-prior M,S       M 先验：中位数,对数标准差，如 0.25,0.4
--resilience LEVEL  恢复力档位：High/Medium/Low/Very low（CMSY 必填）
--r-range A,B       专家给定的 r 区间，如 0.2,0.8（CMSY，与 --resilience 二选一）
--startbio A,B      起始生物量窗口 B/K，如 0.4,0.8（CMSY，可选）
--endbio A,B        末端生物量窗口 B/K，如 0.2,0.6（CMSY，可选）
--npoints N         CMSY 抽样点数，默认 5000
--question Q        要回答的问题，默认 status_vs_reference
--out DIR           输出目录，默认 out/
--model ID          强制指定模型，跳过自动选型
--dry-run           只体检 + 选型，不跑模型
--timeout SEC       模型墙钟上限，默认 900
--reuse             复用同一输入的历史运行
--nsims N           DB-SRA 模拟次数，默认 2000
--seed N            随机种子，默认固定以保证可复现
```

对话入口（`python -m agent.chat`）另有几个和网页同义的开关：

```text
--sweep KEY=LO:HI   敏感性扫描，如 --sweep dep=0.3:0.7 / --sweep resilience=High,Low
                    可给两次（两个参数做笛卡尔积）；要配合 --model 用
--sweep-max N       扫描组数上限，默认 12（超了报错让你收窄，不静默截断）
--data-dir DIR      给一个文件夹，让智能体自己进去找数据
--clean             只整理数据格式，不评估
--serve             起网页工作台
--trace [PATH]      看留痕：不给值列最近几轮，给路径看那一轮的全部细节
```

---

## 测试

```bash
python -m unittest discover -s tests -p "test_*.py"
```

949 条，约 5 分钟（含真跑 R/ADMB 模型的集成测试；只跑纯逻辑部分用 `-k` 挑子模块会快很多）。九类各守一边：

- `tests/test_assess_cli.py` — **链路层**的六种静默走偏：年限按跨度算而非按观测算、缺失值被当 0、倒序没纠正、报告只服务一个模型、没值的地方印 0、运行目录用相对路径被拼两次
- `tests/test_explain.py` — **解释层**的四种「说得比算得还确定」：区间跨过 1.0 却给出方向判断、B/B0 被套上 B/Bmsy 的分级、先验驱动被说成数据满足、推导值没标成推导值
- `tests/test_wham_official.py` 等 — **模型层**的复现与上游比对
- `tests/test_agent_scan.py` — **旧编排层（--rules 模式）**：扫描只读（前后字节与 mtime 不变）、多个同分候选不自动挑、给侦察角色的 `data_dir` 不许透传给 `assess.py`、留痕里不许出现凭据
- `tests/test_agent_planner.py` — **计划层**：执行步不因「只出计划」被删、mark 不许新增步骤、
  没走到的步骤必须写明为什么
- `tests/test_agent_preprocess.py` — **预处理层**：GBK/千分位/倒序/xlsx 都要修对，
  同年多行必须拦下而不是求和，原文件字节不变
- `tests/test_agent_detail.py` — **追问层**：没跑过就直说、诊断没过不摆数、
  「跑一下 spict」不许被当成问参数
- `tests/test_agent_critic.py` — **纠错层**：诊断没过必须判 block、只跑示例不许说成资源状态、
  没执行模型时不许出「未发现问题」、区间跨一个数量级要点名、两轮结论方向相反要提示
- `tests/test_script_data_entry.py` — **接入层**：每个 `data_entry.script` 必须存在、
  `arg_style` 合法、`--key=value` 传参不丢；`csv_capable()` 里列出的 adapter
  必须真在 `assess.py` 的 CSV 入口里（防「台账说能跑、实际 skipped」）
- `tests/test_frontend_entry.py` — **网页入口层**：点名体长模型不许被渔获体检拦、
  模型参数要一路到执行器（不被接待层收走）、目录类模型拿到 `data_dir` 而渔获模型
  拿不到、`param_ui` 里每个字段都必须在执行层白名单里
- `tests/test_csv_plugins.py` — **扩展层**：插件放进去就会被发现、占位插件不进调度、
  一个插件写崩不连累其余模型、脚手架插 YAML 要插对列表（插错回滚而不是留半截）
- `tests/test_drop_decision.py`、`tests/test_kb_display.py` — **台账层**：放弃一个模型必须留下理由与重启条件（且双向绑死，理由不许挂在别的状态上）；知识库那四张展示表必须覆盖全部分桶，档位表各列之和要等于该档总数

---

## 文档导航

| 文档 | 什么时候看 |
|---|---|
| [`docs/setup.md`](docs/setup.md) | 装环境。从零到跑出第一份报告，每步都有可验证的输出 |
| 本文件 | 它是什么、吃什么数据、支持哪些模型、参数与退出码 |
| [`docs/extend.md`](docs/extend.md) | 想加一个模型：两条路径、三条契约、五本账怎么对齐 |
| [`docs/TODO.md`](docs/TODO.md) | 哪些事还没做完、为什么、做到什么算完成 |
| [`docs/model-matrix.md`](docs/model-matrix.md) | 32 个模型 × 能力/数据要求的对照表 |
| [`docs/download-checklist.md`](docs/download-checklist.md) | 想复现某个模型的官方示例，还差什么要你自己下 |
| [`docs/2026-11-30-model-coverage.md`](docs/2026-11-30-model-coverage.md) | 模型覆盖率的来龙去脉：跑通、卡住、以及为什么主动放弃 11 条 |
| [`docs/2026-12-04-model-coverage.md`](docs/2026-12-04-model-coverage.md) | 25 个能吃用户数据的模型逐个真跑的清单：谁跑通、谁判不可用、修了哪 18 处断点 |
| [`docs/2026-12-04-autonomy.md`](docs/2026-12-04-autonomy.md) | 自动修复的边界（哪些错能修、哪些绝不修）、敏感性扫描怎么用、诊断追问为什么能说到具体哪一条 |
| [`docs/2026-12-04-param-inference.md`](docs/2026-12-04-param-inference.md) | 缺的 Linf/M/L50 怎么从数据里推、凭什么、什么时候坚决不推 |
| [`docs/article/wechat-param-inference.md`](docs/article/wechat-param-inference.md) | 公众号推文：认表、挑模型、推参数、判能不能用（配图由 `docs/article/make_figs.py` 生成） |
