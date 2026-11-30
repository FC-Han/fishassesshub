# DB-SRA — 基于耗竭的渔获量削减分析

> 状态：`documentation_status: complete`｜`execution_status: runs_example`｜`validation_status: l1_software_repro`
> 本文件是**人读层**。机器读 `model.yaml`，验证记录在 `validation.yaml`，实测细节在 `../../library/notes/dbsra.md`。

---

## 1. 基本信息

| 项 | 内容 |
|---|---|
| 全名 | Depletion-Based Stock Reduction Analysis |
| 实现 | **`fishmethods::dbsra`**（CRAN） |
| 开发者 | 方法：Dick & MacCall 2011；实现：Gary A. Nelson（Massachusetts DMF） |
| 主要用途 | 只有渔获序列 + 耗竭先验的数据贫乏资源 |
| 文档 | https://cran.r-project.org/web/packages/fishmethods/fishmethods.pdf |
| 工具箱定位 | http://toolbox.frdc.com.au/wp-content/uploads/2022/11/DBSRA3.html（点名为 supported version） |
| 引擎 | R（蒙特卡洛抽样 + `optimize` 反解 K） |
| 许可证 | `GPL (>= 2)`；示例数据 cowcod 再分发范围未核，故 registry 为 `review_required`，仓库内不复制该数据 |
| 本机版本 | 1.13.1，源码 tarball sha256 `87a19e9d…47c51f` |

**安装**（不需要 Rtools，CRAN 有 Windows 二进制）：

```bash
"D:/R-4.6.1/bin/x64/Rscript.exe" tools/install_r_deps.R G:/assess
```

`fishmethods` 已在 `model_pkgs` 里。它会连带装 `lme4` / `data.table` / `bootstrap` / `numDeriv`
（全部走 CRAN 二进制），装完逐个断言解析在 `.rlib` 内。**不要**单独 `install.packages("fishmethods")`——
那会落到系统库，`require_private_lib` 会拒绝。

## 2. 一句话说清它是什么

给一段**从开发之初到现在的渔获史**，加上你对**末端耗竭率 B/B0** 的判断（一个分布，不是一个数），
反解出能让轨迹穿过这个耗竭率的未开发承载量 K，再派生 MSY / Bmsy / Fmsy / OFL。

它不是在估计资源状态，而是在**把你的先验翻译成一组自洽的参考点**。

**与 SPiCT 的分界不在数据量，在信息结构**：SPiCT 用丰度指数校准绝对尺度，指数与模型不一致时
似然会把它拉回来；DB-SRA 用耗竭先验校准，先验错了没有任何机制能发现。所以：

- 有指数 → SPiCT（或 SAM）；
- 没有指数、但能对耗竭率给出可辩护区间 → DB-SRA；
- 没有指数、也给不出耗竭先验 → 没有模型可用。这不是本库的缺口，是方法的固有性质。

## 3. 目录里有什么

```
models/dbsra/
├── model.yaml                     机器可读元数据、适用规则 R01-R09、失败模式、已知局限
├── validation.yaml                10 项检查（9 pass + 1 非 gating pending）
├── reference/
│   └── dbsra_run.R                可复现的官方示例脚本（--official / --btk-mean / --btk-unif / --agemat）
└── validation/evidence/
    ├── official/                  官方示例一次运行的产物
    │                              （key_quantities / input_used / diagnostics / estimates / parameters /
    │                                values_all / values_accepted / r_run.log）
    ├── prior_sensitivity/         8 个臂的敏感性实验（耗竭先验 4 档 + 默认 unif + 3 种子 + agemat）
    └── validation_run.json        可重复性、恒等式、先验回显、前缀一致性、副作用清单
```

示例数据 `cowcod` **不入库**：由 `data(cowcod, package="fishmethods")` 从已安装的包里读。
`Biotraj-dbsra.csv`（单次 2.5MB）也不入库，行数记在 `diagnostics.json`。

## 4. 怎么跑

```bash
# 官方示例（seed=20260101, nsims=2000，约 26 秒）
"D:/R-4.6.1/bin/x64/Rscript.exe" models/dbsra/reference/dbsra_run.R \
    --out models/dbsra/validation/evidence/official --seed 20260101 --nsims 2000

# 完整验收（两次运行 + 逐字节比对 + 恒等式 + 先验回显 + 前缀一致性 + 副作用核对）
"C:/Users/34953/.workbuddy/binaries/python/envs/default/Scripts/python.exe" scripts/validate_dbsra.py

# 敏感性分解（8 臂 × 26 秒 ≈ 3.5 分钟）
"C:/Users/34953/.workbuddy/binaries/python/envs/default/Scripts/python.exe" scripts/dbsra_prior_sensitivity.py
```

`validate_dbsra.py` 退出码：0 通过 / 2 环境未就绪 / 3 运行失败 / 4 不可复现 /
5 恒等式或先验回显不符 / 6 守卫判错。

## 5. 已实测的结果（cowcod，1900–2008，109 年，nsims=2000）

| 项 | 中位数 | 2.5%–97.5%（**先验分位数，不是置信区间**） |
|---|---|---|
| MSY | 87.8 MT/yr | 57.0 – 240.7 |
| OFL | 42.3 MT | 6.0 – 154.5（**25.6 倍**） |
| Bmsy | 2322 MT | 1507 – 5751 |
| Fmsy | 0.038 /yr | 0.017 – 0.076 |
| B_refyr（末端生物量） | 1119 MT | 234 – 4250 |
| K | 5974 MT | 3778 – 13883 |
| 接受的模拟 | 509 / 2000（25.45%） | — |

同种子两次运行 5 个产出文件**逐字节一致**；`nsims=500` 是 `nsims=2000` 的严格前缀（500 行最大绝对差 0）。

## 6. 三个必须知道的事实（都是实测，不是推理）

### 6.1 默认的耗竭先验等于没有先验

`btk` 的默认值是 `unif(0,1)`——耗竭率在 [0,1] 上均匀，也就是「我不知道，任何值都可能」。
实测把文档先验 `beta(mean=0.1, sd=0.1)` 换成默认值：

| | 文档先验 | 默认 unif(0,1) |
|---|---|---|
| OFL 中位数 | 42.3 | **137.4（3.25 倍）** |
| 实现耗竭率中位数 | 0.185 | **0.503** |
| 是否报错 | — | **不报错，输出结构完全正常** |

### 6.2 接受准则不是中性筛子，而且偏向危险的一侧

dbsra 只保留满足 `min(B)>0`、`max(B)≤K`、K 可反解的模拟。这不是拟合优度筛选，是可行性筛选，
但它不中性：

| 耗竭先验均值 | 抽到的耗竭率中位数 | 接受样本的中位数 | 筛选倍数 |
|---|---|---|---|
| 0.10 | 0.081 | 0.185 | **2.28** |
| 0.20 | 0.185 | 0.240 | 1.30 |
| 0.30 | 0.291 | 0.311 | 1.07 |
| 0.40 | 0.395 | 0.397 | 1.00 |
| unif(0,1) | 0.493 | 0.503 | 1.02 |

含义：**你越认为资源被耗尽，模型越把耗竭率往回调**。把 0.1 的先验交进去，拿回来的是 0.185。
这是乐观方向的偏移。三个种子分别 2.28 / 2.24 / 2.26，结构性而非噪声。

### 6.3 区间是先验分位数，所以本模型没有「覆盖率」这个量

其它模型的 p025–p975 来自似然或方差估计，可以用模拟-重估检验覆盖率。DB-SRA 没有似然：
接受样本就是「与渔获史自洽的可行解集合」，区间宽度由先验宽度决定。文档先验下 OFL 的
p975/p025 = 25.6 倍——把这段读成「95% 置信」，等于宣称一个 25 倍宽的区间是精确的。

**这也是本模型成熟度上限的直接原因**：L2 的口径是统计验证（偏差 + 区间覆盖率），
对没有似然的模型定义不出来。写 L2 反而是骗人。

## 7. 敏感性排序：先验 > 结构 > 蒙特卡洛噪声

| 轴 | 变化 | OFL 中位数变化 |
|---|---|---|
| 耗竭先验 | 均值 0.10 → 0.40 | 42.3 → 99.5（**2.35 倍**） |
| 耗竭先验 | 默认 unif(0,1) | 42.3 → 137.4（**3.25 倍**） |
| 结构参数 | agemat 11 → 5 | 42.3 → 45.6（+8%） |
| 蒙特卡洛 | 3 个种子（nsims=2000） | 中位数极差 6.15% |

所以「多跑几次」「调 nsims」都不是提高可信度的办法——先验不动，结论就不会动。

## 8. 为什么只到 L1

L1 = 软件复现成立：官方示例可跑、同种子逐字节可复现、四条恒等式自洽、先验回显无静默替换、
守卫对 11 类坏输入有效（38 项测试反证）、副作用可审计，并且把「结论由先验决定」与
「接受准则有偏」两件事量化披露。

L2 不写：不是没做到，是对本模型**不适用**（见 6.3）。补得上的是另一类证据——
真实资源上的回顾性检验（逐年截断重估，看 B/B0 与 OFL 的漂移），记为
`validation.yaml#retrospective_validation`（pending，非 gating）。
