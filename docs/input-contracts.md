# 每个模型要什么数据（自动生成）

> 本文件由 `tools/contract_doc.py` 从 `registry/input_contracts.yaml` 生成，
> 不要手改——改了也会被下一次生成覆盖。要改契约请改 YAML。

> 生成时间基准：2026-12-04


## 一、按「你手里有什么」查

| 你有的表 | 能吃它的模型 |
|---|---|
| 原生输入 | amak、asap、casal、gmacs、r4ss、sam、ss3diags、wham |
| 渔获序列 | cmsy、cmsypp、dbsra、jabba |
| 体长组成 | lbb、lbspr、tropfishr |
| 渔获序列+相对丰度指数+年龄组成 | rceattle、sporc、ss3 |
| 带经纬度的逐条记录 | sdmtmb、vast |
| 渔获序列+相对丰度指数 | aspic、spict |
| 逐年平均体长 | mlz |
| 逐年逐龄渔获+相对丰度指数 | xsa |
| 食性/生态规格 | rpath |

## 二、逐个模型

| 模型 | 必需 | 可选 | 渔获单位 | 最少年数 |
|---|---|---|---|---|
| `amak` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（AMAK 控制文件） | 10 |
| `asap` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（ASAP3 .dat） | 10 |
| `aspic` | 渔获序列、相对丰度指数 | — | 用户单位 | 10 |
| `casal` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（CASAL2 config.csl2） | 10 |
| `cmsy` | 渔获序列 | — | 用户单位 | 10 |
| `cmsypp` | 渔获序列 | — | 用户单位 | 10 |
| `dbsra` | 渔获序列 | — | 用户单位 | 10 |
| `gmacs` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（gmacs.dat 及其 ctl） | 10 |
| `jabba` | 渔获序列 | 相对丰度指数 | 用户单位 | 10 |
| `lbb` | 体长组成 | — | 由 --unit 声明（cm/mm） | 10 |
| `lbspr` | 体长组成 | — | 由 --unit 声明（cm/mm） | 10 |
| `mlz` | 逐年平均体长 | — | 由 --unit 声明（cm/mm） | 10 |
| `r4ss` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（SS3 Report.sso） | 10 |
| `rceattle` | 渔获序列、相对丰度指数、年龄组成 | — | t | 10 |
| `rpath` | 食性/生态规格 | — | 由规格文件自带（B/PB/QB 与渔获同一年⁻¹量纲） | 10 |
| `sam` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（ICES .dat） | 10 |
| `sdmtmb` | 带经纬度的逐条记录 | — | 用户单位 | 10 |
| `spict` | 渔获序列、相对丰度指数 | — | 用户单位 | 10 |
| `sporc` | 渔获序列、相对丰度指数、年龄组成 | — | kt | 10 |
| `ss3` | 渔获序列、相对丰度指数、年龄组成 | — | 用户单位（渔获 t 最常见） | 10 |
| `ss3diags` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（SS3 Report.sso） | 10 |
| `tropfishr` | 体长组成 | — | 由 --unit 声明（cm/mm） | 10 |
| `vast` | 带经纬度的逐条记录 | — | 用户单位（密度或生物量） | 10 |
| `wham` | 原生输入（.dat / 运行目录） | — | 由原生格式自带（ASAP3 .dat） | 10 |
| `xsa` | 逐年逐龄渔获、相对丰度指数 | — | 用户单位（渔获全表同一重量单位） | 10 |

## 三、每张表要有哪些列

| 数据项 | 列 | 说明 |
|---|---|---|
| 渔获序列 | 年份、渔获 | long |
| 相对丰度指数 | 年份、指数 | long |
| 年龄组成 | 年份、年龄、尾数 | long |
| 体长组成 | 年份、体长、尾数 | long |
| 逐年平均体长 | 年份、平均体长 | long |
| 逐年逐龄渔获 | 年份、年龄、渔获数量 | long |
| 带经纬度的逐条记录 | 年份、经度、纬度、观测值 | long |
| 食性/生态规格 | — | json |
| 原生输入（.dat / 运行目录） | — | native |

## 四、表之外还要什么（容易漏）

- **`amak`**：输入目录（控制文件第一行写数据文件名）。
- **`asap`**：ASAP3 .dat 或装着它的运行目录。
- **`casal`**：CASAL2 目录（config.csl2 + config/*.csl2）。
- **`dbsra`**：渔获表之外还要三组先验（`--m-prior`、`--depletion`、`--agemat`），它们不是 表、无法从 CSV 里认出来，所以不在 requires 里。缺任何一项适配器都会阻断 （agemat 缺了会静默改变产量函数的滞后结构，属于「必须拦」那一类）。 区间要用户给：FishBase 只提供 M 的点估计，把点估计摊成区间就是编先验。
- **`gmacs`**：gmacs.dat / .ctl / .prj / 渔获与体长组成。
- **`r4ss`**：SS3 运行目录（含 Report.sso）。
- **`sam`**：ICES .dat 文件集（cn/cw/lf/sw/mo/nm/pf/pm/vb/survey），格式由 ICES 规定。
- **`ss3diags`**：SS3 运行目录（含 Report.ssso）——与 r4ss 同一份产物，用途不同。
- **`wham`**：ASAP3 .dat；格式由 NMFS 规定。

## 五、单位：只有两个模型有硬性内部单位

其余模型的单位由用户自定，**同一次运行内前后一致**即可。下面这两个不行——它们的脚本内部按固定单位运算：


### `rceattle`

- 官方单位：**t**
- 接受：t、kt、kg、n（脚本负责换算）
- 同一份报告里混用：weight 用 kg；ssb 用 kt
- Rceattle 内部是**三套单位混用**：渔获吨、体重 kg、SSB 千吨（与官方 BS2017SS 一致：catch=935714、Wage1=0.0132、B0=1.027e7）。 把渔获按 kg 传入会大 1000 倍，模型只能把 F 顶到上界去「捕光」， 表现为「N 年 log_F 贴界」——诊断说的是真话，但原因在换算不在数据。

### `sporc`

- 官方单位：**kt**
- 接受：t、kt、kg、n（脚本负责换算）
- 同一份报告里混用：weight 用 kg；ssb 用 kt
- SPoRC 内部是**千吨**（示例数据 sgl_rg_sable_data：ObsCatch 3.1–30.0、 WAA 1.07–5.85 kg、admb_spbiom 131–189）。 按 kg 传入等于放大 1e6 倍，目标函数一个方向全平 → singular convergence。
