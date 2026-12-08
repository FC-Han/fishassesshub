# 搭建与配置

从一台干净的 Windows 机器到「跑出第一份报告」。按顺序做，每一步都有可验证的输出。

只想先看看它能干什么，跳到 [第 7 节验证](#7-验证跑通第一条命令)。

---

## TL;DR：四条命令

前提是机器上已经有 **Python ≥ 3.10** 和 **R ≥ 4.2**（Windows 版，要带 ucrt）。
没有就先装，装完 `python --version` 与 `Rscript --version` 都能报版本再往下。

```bash
git clone https://github.com/FC-Han/fishassesshub.git assess && cd assess
python -m pip install -r requirements.txt      # 三个小包，几秒
Rscript tools/install_r_deps.R                 # SPiCT 要源码编译，这步最慢
python assess.py --catch data/catch_ices.csv --resilience Low --out out/demo
```

最后一条**退出码 0**、末尾出现 `B/Bmsy at last year = 0.794`，环境就齐了，可以用了。

三件事要知道：

- 装 `spict` 需要编译器。没装 Rtools45 的话第三条会失败（见 [§1](#1-环境要求)、[§4](#4-r-私有库rlib)）。
- 要跑 `ss3` 把第三条改成 `Rscript tools/install_r_deps.R --with-ss3`。
- 机器上有多个 Python 时，`pip` 与 `python` 必须是同一个解释器（见 [§1](#1-环境要求) 的提示）。

下面的 §1–§6 是把这四条拆开、每步给期望输出与故障处理。**卡在哪一步就停在那一步**，
别硬往下走——环境问题拖到后面会以「模型失败」的形式报出来，看着像模型坏了。

---

## 0. 先确认你要哪一档

这个仓库有两种用法，成本差一个数量级：

| 档 | 你要做的事 | 需要装什么 | 大概耗时 | 磁盘 |
|---|---|---|---|---|
| **A. 跑 CSV 流水线** | 给一份渔获 CSV，出报告 | Python + R + 私有库 | 10–20 分钟 | 约 1.5 GB |
| **B. 网页界面** | 同一件事，从浏览器操做 | A 档 + 无额外依赖 | +1 分钟 | — |
| **C. 复现某个模型的官方示例** | 验证本库能把某模型跑起来 | A 档 + 该模型的外部二进制 | 每个模型 10 分钟起，ADMB 系第一次要下 283 MB | 再约 2 GB |

**绝大多数人只需要 A**。C 档是「本库的能力证明」，不是使用路径——它跑的是模型自带的示例数据，不碰你的数据。哪些模型还差外部程序，见 `docs/download-checklist.md`。

**一行都不装也能先看**：`docs/article/wechat.html`（推文排版版，配图是真跑截图）；
`agent/reports/demo-success.html` 是 2026-11-30 留下的一轮对话记录，格式比现在的报表旧，
但能看出「说了什么、跑了谁、出了什么」。看完觉得用得上，再往下装。

下面 §1–§6 是 A 档的完整步骤，§5 列了需要外部程序的模型（A 档只用到其中两行）。
**每一步都给了期望输出**——对不上就停在那一步，别往下走，否则后面会以「模型失败」
的形式把环境问题报出来。

---

## 1. 环境要求

已实测通过的组合（本仓库全部数据都来自这套环境）：

| 组件 | 版本 | 说明 |
|---|---|---|
| Windows | 10/11 x64 | **目前只在 Windows 上验证过**。PATH 分隔符、SS3 与 ASPIC 的预编译二进制、Rtools 都是 Windows 特有的；Linux/macOS 未测，不承诺可用 |
| Python | 3.13.14 | 代码用了 `str \| None` 这类联合类型语法，**≥ 3.10 才能跑** |
| R | 4.6.1 (ucrt) | ≥ 4.2。Windows 版必须带 ucrt |
| Rtools | 45 | 只在装 `spict` 时要（它不在 CRAN，只能源码编译） |

检查：

```bash
python --version          # 期望 Python 3.10 或更高
Rscript --version         # 期望 R version 4.6.x
g++ --version             # 期望 g++ (x86_64-posix-seh...) 13 或 14；没有就装 Rtools45 并加进 PATH
```

> **机器上有多个 Python 时，先确认「装依赖的」和「跑命令的」是同一个解释器。**
> 本机就同时有 Anaconda 3.12.7 与 PATH 上的 3.13.14。`pip install` 装进前者、
> `python assess.py` 用后者，报错是 `ModuleNotFoundError: No module named 'yaml'`——
> 看着像「依赖没装」，实际是装错了地方。两条命令自查：
>
> ```bash
> python -c "import sys; print(sys.executable)"   # 记住这一行，后面都用它
> python -m pip -V                                # 括号里应出现同一个路径
> ```
>
> 后面的安装命令统一写成 `python -m pip`，就是为了让它跟 `python` 走同一个解释器。

> **R 装在哪都行。** 不用改任何代码：本库按 `FISHASSESS_RSCRIPT` → `config/r_env.json` → PATH → Windows 注册表 → 常见安装路径 的顺序找 `Rscript`（实现见 `core/r_env.py:resolve_rscript`）。

---

## 2. 拿到代码

```bash
git clone <仓库地址> assess
cd assess
```

目录结构（只看这几个就够）：

```
assess.py              主入口
agent/                 多智能体（可选，见 agent/README.md）
web/                   网页界面
core/                  选型、报告、限制台账、R 环境解析
adapters/              每个模型的适配器（吃 CSV 的那 5 个在这里）
models/                每个模型一包：model.yaml + validation.yaml + 参考脚本
registry/              台账（32 条）与调用契约
library/selection/     选型档案（谁能回答什么问题）
data/                  示例数据
tools/                 校验与安装脚本
.rlib/                 私有 R 库（自己生成，不入库）
external/              外部软件与官方发布包（自己生成，不入库）
```

`.rlib/`、`external/`、`out/`、`runs/` 都不在仓库里：前两个是二进制（本机实测 `.rlib` 1.3 GB、
`external` 2.2 GB），后两个是运行产物。**它们由下面的步骤生成**。

只跑 A 档只需要 `.rlib` 里 §4 装的那批包，`external/` 可以不建。`out/` 会一直长：
每次运行落一份报告加 `runs/<key>/`，本机跑了两个月已经 3.8 GB——觉得占地方就整个删掉，
下次跑会重新生成（`--reuse` 依赖它，删了等于放弃复用）。

---

## 3. Python 依赖

```bash
python -m pip install -r requirements.txt
```

三个包，都不是重家伙：`pyyaml`（读台账与档案）、`jsonschema`（校验 schema）、
`rfc3986-validator`（`format: uri` 的校验实现）。没有 ORM、没有 Web 框架，标准库够用。

验证：

```bash
python -c "import yaml, jsonschema; print('ok')"
python -c "import jsonschema; print('uri' in jsonschema.FormatChecker().checkers)"
```

第二条必须打印 `True`。

> **为什么第三条依赖值得单独验**：jsonschema 4.26 把 uri 校验外包给 rfc3987 或
> rfc3986-validator，**两个都没装时不报错，只是少一个 checker**。于是 `format: uri`
> 退回成纯注解——台账的链接纪律、`tests/test_model_schema_gate.py` 里那条
> 「网址后面跟中文标注必须被拒」的用例，会一起静默失效。
> 症状是 `[] is not true`，看着像测试写错了，实际是校验器缺了一项。
> 这条 2026-12-08 实测踩过，所以写进 `requirements.txt` 并用
> `test_format_checker_actually_has_uri` 守着。

---

## 4. R 私有库（`.rlib/`）

本库把 R 包装进 `<仓库>/.rlib`，**不写** `R_HOME/library`、**不改** `~/.Rprofile`、**不碰** `Documents/R/win-library`。这样「用的是哪个版本的 spict」永远答得上来，也不会污染你其它 R 项目。

```bash
Rscript tools/install_r_deps.R
```

装的是跑 CSV 流水线要用的那批：

| 包 | 用途 |
|---|---|
| `remotes` | 从 GitHub 装 `spict` 与 `r4ss`（CRAN 上没有） |
| `TMB` `RcppEigen` | SPiCT 的编译依赖 |
| `spict` | SPiCT。**不在 CRAN**，脚本会从 `DTUAqua/spict` 装源码 |
| `fishmethods` | DB-SRA 的官方实现 `dbsra()` |
| `jsonlite` | 适配器把结果写成 JSON |
| `mvtnorm` `foreach` | CMSY 的 R 实现需要 |
| `LBSPR` | LB-SPR（体长数据那一档） |

脚本会把每一步写进 `.rlib/install-log.json`，包括每个包的版本与来源。失败会非零退出并停住，不吞错。
已有的包会打 `[skip]` 跳过，所以重跑是安全的、不会重装一遍。

**要跑 `ss3` 再加一个**（结果提取用 `r4ss` 读 `Report.sso`）：

```bash
Rscript tools/install_r_deps.R --with-ss3
```

> `r4ss` 必须从 `github.com/r4ss/r4ss` 装。CRAN 上的同名包只是「兼容性说明包」，装上去 `library(r4ss)` 能过，但读不了 `Report.sso`。

装完自查（**在仓库根目录跑**，不用改路径）：

```bash
Rscript -e '.libPaths(file.path(getwd(), ".rlib")); cat(as.character(packageVersion("spict")), "\n")'
```

期望最后一行是 `1.3.9` 这样的版本号——SPiCT 的版本号是 1.x，不是 5.x。
前面可能先打几行 `Setting LC_xxx=C.UTF-8 failed` 的启动警告，是 Git Bash 的 locale
与 R 的默认值不一致导致的，不影响运行，忽略即可（用 cmd 或 PowerShell 跑就没有）。

想核对整批版本：

```bash
Rscript -e '.libPaths(file.path(getwd(), ".rlib")); for (p in c("spict","fishmethods","jsonlite","LBSPR","mvtnorm","foreach","TMB")) cat(sprintf("%-12s %s\n", p, as.character(packageVersion(p))))'
```

---

## 5. 外部二进制（只有部分模型要）

**只跑 `assess.py` 那 5 个 CSV 入口的话，只有 `aspic` 与 `ss3` 需要外部程序**，
其余三个（`spict` `cmsy` `dbsra`）纯 R/Python。但工作台能调的模型更多，下表列全——
按你实际要用的模型挑，不用的不用装。

| 模型 | 要什么 | 放哪 / 怎么指定 | 在仓库里吗 |
|---|---|---|---|
| `ss3` | `ss3_win.exe` | `models/ss3/bin/ss3_win.exe` | **在**。随仓库提供（NOAA 公共领域，7.2 MB），不用另下 |
| `aspic` | `aspic7.exe` | 装官方 Windows 安装包，或设环境变量 `ASPIC_EXE=<路径>` | 不在。ASPIC 只发自安装包，没有 CRAN 包 |
| `jabba` `lbb` | JAGS 5.x | 装 JAGS 到默认位置（如 `D:/JAGS`），R 包 `R2jags` 会自己找 | 不在 |
| `asap` `amak` `gmacs` | ADMB 13.2 | `tools/admb_fetch.sh` 下载并解包到 `external/admb` | 不在（283 MB） |
| `multifan_cl` | — | 预编译版差 120 字节内存块，`blocked`，见 `docs/v0.1-status.md` §23 | — |

缺了会怎样：不静默跳过，也不换模型——对应模型直接报 `E_ENV_*` 并说明找过哪些路径
（`aspic` 报 `E_ENV_NO_ASPIC`）。所以「没装」和「装错位置」分得开。

ADMB 那 283 MB 的下载有个坑，脚本已经处理：单连接被限到 20–30 KB/s，改成 6 段 HTTP Range 并行后 8 分钟下完，并按总字节数校验。细节见 `tools/admb_fetch.sh` 头部注释。

---

## 6. 配置：三个文件与四个环境变量

### 6.1 `config/r_env.json`（R 运行时，可选）

仓库里**没有**这个文件，只有一个模板 `config/r_env.example.json`。要写就复制一份：

```bash
cp config/r_env.example.json config/r_env.json
```

```json
{
  "rscript": "D:/R-4.6.1/bin/x64/Rscript.exe",
  "r_libs": "G:/assess/.rlib",
  "rtools_home": "D:/rtools45"
}
```

| 字段 | 作用 | 留空会怎样 |
|---|---|---|
| `rscript` | R 解释器路径 | 自动探测（PATH → 注册表 → 常见路径） |
| `r_libs` | 私有库路径 | 退回 `<仓库>/.rlib` |
| `rtools_home` | 记录用，装包时参考 | 不影响运行 |

**三个字段全留空也能跑**，因为都有探测兜底。这个文件的价值只有一个：**钉死版本，用于复现**。

> 为什么模板不直接入库：绝对路径跟着仓库走，别人 clone 下来会拿到你这台机器的路径
> （`D:/R-4.6.1`、`G:/assess`），在自己的机器上要么静默失效、要么指向一个不存在的目录。
> 所以 `config/r_env.json` 在 `.gitignore` 里。

### 6.2 环境变量（优先级高于配置文件）

| 变量 | 作用 | 什么时候用 |
|---|---|---|
| `FISHASSESS_RSCRIPT` | 指定 Rscript | 机器上有多个 R 版本时钉死一个。设为**空字符串**表示「明确断言本机没有 R」（用于测环境缺失分支） |
| `FISHASSESS_R_LIBS` | 指定私有库 | 想把库放到别的盘（比如 `.rlib` 太大挪到 SSD） |
| `FAH_ROOT` | 仓库根目录 | 参考脚本用它拼 `external/`、`SS3/` 这类路径。**一般不用管**：跑 `assess.py` 时适配器自动注入，在仓库里开 R 会话时 `.Rprofile` 自动注入 |
| `ASPIC_EXE` | `aspic7.exe` 路径 | ASPIC 装在非默认位置时 |

Windows 上临时设：`set FISHASSESS_RSCRIPT=D:\R-4.6.1\bin\x64\Rscript.exe`（cmd）或 `$env:FISHASSESS_RSCRIPT=...`（PowerShell）。

### 6.3 不需要配置的东西

- **不用设 `R_LIBS`**：适配器起 R 子进程时会显式注入，并且确认包是从 `.rlib` 解析的——被系统库同名包顶替时报 `E_ENV_LIB_ESCAPE`，不会静默用错版本。
- **不用改 PATH**：除了 Rtools（装 `spict` 时要编译器）。
- **不用建数据库**：全程本地文件。大模型是可选的（见 6.4），不配也不影响任何数字。

### 6.4 大模型（可选，默认 DeepSeek）

多智能体有三种能力受它影响：**听懂不规范的口语**、**给扫描到的文件排序**、
**在规则没命中时兜底**。不配也能用——所有数字本来就由模型自己算，LLM 从不产生数字。

三种配法，任选其一：

```bash
# ① 环境变量（推荐，凭据不落盘）
set DEEPSEEK_API_KEY=sk-xxxx          # cmd
$env:DEEPSEEK_API_KEY="sk-xxxx"       # PowerShell

# ② 写进 config/llm.json（该文件已被 .gitignore 忽略）
#    复制 config/llm.example.json 改成自己的

# ③ 凭据已经在别的项目的 .env 里，用 key_file 指过去，不复制一份
#    config/llm.json: {"key_file": "D:/other/.env"}
```

配完自检一次（会真发一次请求，不是看配置对不对）：

```bash
python -m agent.chat --llm-check
```

期望：`连通正常（692 ms），回复：通了`。
失败会直接说原因：`HTTP 401 key 无效`／`HTTP 402 余额不足`／`无法连接`。
**不能因为 LLM 不通就以为整库坏了**——它会自动退回确定性规则引擎，功能完整。

换别家也行：任何 OpenAI 兼容接口，改 `base_url` 与 `model` 即可（本地 Ollama 用
`http://127.0.0.1:11434/v1` 配 `qwen2.5`）。

---

## 7. 验证：跑通第一条命令

### 7.1 环境体检（3 秒）

```bash
python assess.py --catch data/catch.csv --dry-run
```

期望看到（2026-12-08 实测）：

```
[1/4] 数据体检 …
      渔获 75 年（1926–2000）；无指数

[2/4] 模型选型 …
      --have catch_series:75
      可以回答 0 · 有条件 1 · 不可行 31
        ~ openmse

没有可执行的模型：没有模型能无条件回答这个问题；openmse：有条件
      补齐下面任一条件就能跑：
        · aspic      还要交：资源指数 CSV（用 --index 给）
        · dbsra      补齐 --m-prior（自然死亡系数 M）、--depletion（耗竭率先验）、--agemat（成熟/选择性参数） 即可运行
        · ss3        还要交：年龄组成表（year/age/n）
```

**这一步跑通就说明环境没问题了**（Python、台账、选型档案都能读）。它没跑模型，所以不需要 R。

> 别把 `不可行 31` 当验收标准：台账每加一个模型、每修一条检查，这个数就会变。
> 要核的是**形状**——四步里前两步有输出、明确说了缺什么、没抛 traceback。
> 同样的道理，「补齐条件」里点名的模型也会换（cmsy 在不给 `--resilience` 时不会出现在这里）。

### 7.2 第一条真模型：只有渔获 + 恢复力先验（约 15 秒）

```bash
python assess.py --catch data/catch_ices.csv --resilience Low --out out/demo
```

期望（2026-12-08 实测，14.7 秒）：

```
      选用 cmsy（数据档位 T0：只有渔获 + 先验）
      B/Bmsy at last year = 0.794 ratio  [0.418 – 1.139]
      F/Fmsy at last year = 1.584 ratio  [1.104 – 3.009]
```

出问题先看退出码：`2` = 环境没就绪（R 或包），`3` = 数据不合格，`4` = 没有可跑的模型，`5` = 模型自己失败。

**换成你自己的数据**：把 `--catch` 换成你的 CSV 就行，列名认 `year`/`catch` 及其中文别名
（完整清单见 [README 的输入格式](../README.md#输入格式)）。第一次跑自己的表先加 `--dry-run`：
它只体检加选型，几秒告诉你这份数据够不够、缺哪个参数，不会白跑一分钟才失败。

### 7.3 打开报告

```bash
start out/demo/assessment.html        # cmd / PowerShell
explorer out/demo/assessment.html     # Git Bash
```

单文件，不联网，双击就能看。六段：数据体检 → 选型 → 为什么是它 → 结果 → 怎么读 → 可追溯信息。

### 7.4 另外三条路径（可选）

```bash
# 渔获 + 指数，指定用 SPiCT（自动选型会选 ASPIC，见下）
python assess.py --catch data/catch.csv --index data/index.csv --model spict --out out/demo_spict

# 渔获 + 三先验 → DB-SRA
python assess.py --catch data/catch_ices.csv --agemat 4 --depletion 0.2,0.7 --m-prior 0.25,0.4 --out out/demo_dbsra

# 渔获 + 指数 + 年龄组成 → SS3（约 2 分钟）
python assess.py --catch data/ss3/catch.csv --index data/ss3/index.csv --age-csv data/ss3/age.csv --model ss3 --out out/demo_ss3
```

**为什么 7.4 第一条要加 `--model spict`**：不带 `--model` 时，同一份「渔获 + 指数」会选 ASPIC（按档位内排序键取第一个）。ASPIC 在这份合成数据上会把 `B1/K` 顶到上界，得到 `B/Bmsy = 1.999` 并在报告里连打三条警示。这是它该有的行为——不是故障，但第一次上手不适合拿它当「成功样例」。两个模型对同一份数据的结论不必相同，差异本身是信息。

### 7.5 网页界面

```bash
python web/server.py --open
```

浏览器开 `http://127.0.0.1:8848`。整个能力矩阵、选型向导、运行台、历史报告在同一屏。网页能直接跑 5 个吃 CSV 的模型，其余给出可复制命令。

### 7.6 多智能体：直接对话（推荐给「数据在自己盘里」的场景）

```bash
# 网页对话（好看的那个）
python -m agent.chat --serve
# 打开 http://127.0.0.1:8765 —— 可以在「数据文件夹」里填一个路径，让它自己进去找

# 命令行，一问一答
python -m agent.chat "支持哪些模型"

# 命令行，交互
python -m agent.chat

# 直接指一个文件夹，不给文件名
python -m agent.chat --data-dir "D:\项目\蓝鳕" "看看这片渔业的状态"
```

**它自己会做的事**（不需要你把文件整理成 `catch.csv`）：
扫目录 → 按表头判断哪张是渔获、哪张是指数 → 体检（缺年、单位、空值）→
按你手里的数据挑模型 → 跑 → 报告「诊断过没过」。全过程在 `agent/traces/` 留痕。

遇到多个同样像渔获的文件时**它会停下来问**，不会替你挑：

```
有 3 个文件都像渔获（catch.csv、ss3\catch.csv、catch_ices.csv）。
我不替你挑——挑错会得到一份用错数据的报告。回一句「用 <上面某个路径>」就行。
```

回一句 `用 catch_ices.csv` 就接着跑。也可以一句话说完：
`--data-dir D:\蓝鳕 "用 catch_ices.csv，恢复力中等，看看资源状态"`。

**查追溯**：

```bash
python -m agent.chat --trace                 # 列最近几轮：谁、用了哪个模型、结果可不可用
python -m agent.chat --trace <上面给出的路径>  # 展开那一轮的全部步骤
```

---

## 8. 常见故障

| 症状 | 原因 | 处理 |
|---|---|---|
| `ModuleNotFoundError: No module named 'yaml'`，但刚 `pip install` 过 | 装依赖的 Python 和跑命令的不是同一个 | 见 §1：`python -c "import sys; print(sys.executable)"` 对齐，用 `python -m pip install -r requirements.txt` |
| 测试报 `AssertionError: [] is not true`（`test_status_annotation_inside_docs_rejected`） | `FormatChecker` 缺 uri 检查项，`format: uri` 静默失效 | `python -m pip install rfc3986-validator`，或重装 `requirements.txt`；用 `python -c "import jsonschema; print('uri' in jsonschema.FormatChecker().checkers)"` 确认打 `True` |
| `Rscript tools/install_r_deps.R` 卡在 `[install] spict` 十几分钟 | SPiCT 不在 CRAN，要从 GitHub 拉源码编译，`TMB` 那一步本来就慢 | 别 Ctrl+C。脚本超时设的是 600 秒（`tools/install_r_deps.R:31`）；网络差就换镜像，改第 28 行 `REPOS` 为 `https://mirrors.tuna.tsinghua.edu.cn/CRAN/` |
| 退出码 2，`E_ENV_NO_R` | 找不到 Rscript | 设 `FISHASSESS_RSCRIPT`，或把 R 加进 PATH |
| 退出码 2，`E_ENV_NO_PKG：R 已找到但 jsonlite / foreach / mvtnorm 不可用` | `.rlib` 是空的（还没跑过安装脚本） | `Rscript tools/install_r_deps.R` |
| 退出码 2，`E_ENV_LIB_ESCAPE` | 包是从系统库解析到的，不是私有库 | 说明系统装了同名包，按提示移除或换 `FISHASSESS_R_LIBS` |
| 装 `spict` 时编译失败 | Rtools 缺失或版本与 R 不匹配 | 装 Rtools45，确认 `g++ --version` 有输出 |
| `E_ENV_NO_ASPIC` | 没有 `aspic7.exe` | 装 ASPIC 安装包，或设 `ASPIC_EXE` |
| 退出码 3，数据不合格 | 列名认不出 / 年份重复 / 负渔获 | 看报告第 1 段，它会指出具体哪一行哪一列 |
| 退出码 4 | 数据撑不起任何模型 | 按提示补 `--index` / 先验，或换 `--question` |
| `out/` 涨到几个 GB | 每次运行都留报告与 `runs/<key>/` | 整个删掉即可；只是放弃 `--reuse` 的复用，下次重算 |
| R 脚本报告里中文变乱码 | R 在 `C` locale 下把 UTF-8 当 latin1 读 | 已修：适配器会注入 UTF-8 locale。手工跑脚本时才可能遇到，见 `adapters/script_adapter.py` 的 `_utf8_locale` |
| `models/ss3/bin/ss3_win.exe` 被 Windows Defender 拦 | 未签名的预编译二进制 | 加白名单。它的 sha256 记在 `models/ss3/validation/` 里，可比对 |

---

## 9. 验收：怎么确认「装对了」

分两层。**第一层证明仓库没坏，第二层证明 R 真的能跑模型**——只做第一层是最容易误判的地方。

### 9.1 台账自检（各 1 秒）

```bash
python tools/check_registry.py        # 台账 / schema / 词表 / 链接纪律
python tools/license_audit.py check   # 许可台账与 registry 是否一致
python tools/kb.py --audit            # 档案与状态是否自洽
```

三条的期望结尾（2026-12-08 实测）：

```
通过：Schema、词表、链接纪律与模型包一致性均符合规范。
通过：台账 32 条与 registry 完全一致，clear 条目证据齐全。
检查 32 条
全部一致：每条都有档案、置信度合法、状态与 provenance 互不矛盾
```

### 9.2 真跑一个模型（约 15 秒，这条才算数）

```bash
python assess.py --catch data/catch_ices.csv --resilience Low --out out/demo
```

期望最后出现这两行，**退出码 0**：

```
      B/Bmsy at last year = 0.794 ratio  [0.418 – 1.139]
      F/Fmsy at last year = 1.584 ratio  [1.104 – 3.009]
```

这条走的是 CMSY（纯 R），所以它过了就说明 `Rscript`、`.rlib`、`jsonlite`、
适配器与报告链路全通。**只做 9.1 不做 9.2 会漏掉整类问题**：R 没装、
`.rlib` 空、包被系统库顶替，在 9.1 里全是绿的。

想连 ASPIC / SS3 一起验，用 `python tools/probe_models.py --fast`（约 50 秒，
四个数据族各跑一条，逐条报 `跑通`/`未跑通`）。

### 9.3 全量测试（可选，约 10 分钟）

```bash
python -m unittest discover -s tests -p "test_*.py"
```

实测 **1209 条通过、1 条跳过**（2026-12-08；9.6–12 分钟，看机器负载）。
依赖外部二进制或浏览器的用例在缺失时**跳过而不是失败**——所以它绿不代表
模型能跑，只代表逻辑层没坏。跳过的原因会打在输出里，想补就按提示装。

> 只跑其中一块会快很多，例如 `python -m unittest tests.test_doc_counts`（0.8 秒）。
> 每个测试文件守哪种静默走偏，见 [`docs/testing.md`](testing.md)。

---

## 10. 目录与产物约定

- 报告与产物都在 `--out` 指定目录下：`assessment.html`、`assessment.json`、`runs/<key>/`。
- `<key>` 是输入内容的哈希：同一份输入 + 同一版本落同一个目录，加 `--reuse` 复用，删目录强制重算。
- 想看某个模型「吃什么数据、能给什么、有什么坑」：`python tools/kb.py show <model_id>`。
- 32 条已跑通的模型里哪些能吃你的数据：`python tools/kb.py --runnable`。
