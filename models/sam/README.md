# SAM — 状态空间年龄结构评估模型

> 状态：`documentation_status: complete`｜`execution_status: runs_example`｜`validation_status: l1_software_repro`
> 本文件是**人读层**。机器读 `model.yaml`，验证记录在 `validation.yaml`，实测细节在 `../../library/notes/sam.md`。

---

## 1. 基本信息

| 项 | 内容 |
|---|---|
| 全名 | State-space Assessment Model |
| 包名 | **`stockassessment`**（不是 `sam`，更不是 CRAN 上的 `SAM`） |
| 开发者 | Nielsen 等，DTU Aqua |
| 主要用途 | ICES 多国基准评估（北海、波罗的海等） |
| 官方仓库 | https://github.com/fishfollower/SAM |
| 文档 | https://fishfollower.r-universe.dev/stockassessment |
| 引擎 | R + C++（TMB） |
| 许可证 | `DESCRIPTION` 明文 `License: GPL-2`；示例渔业数据再分发范围未核，故 registry 为 `review_required` |
| 本机版本 | 0.12.1，commit `cb8ae80c` |

**安装**（一条命令，约 11 分钟；脚本里做了工具链检查与装后断言）：

```bash
# 唯一需要手动做的一步：Rtools45 不在默认位置，R 自己找不到，必须进 PATH
export PATH="/d/rtools45/x86_64-w64-mingw32.static.posix/bin:/d/rtools45/usr/bin:$PATH"

"D:/R-4.6.1/bin/x64/Rscript.exe" tools/install_stockassessment.R G:/assess
```

脚本做的事：缺 `plot.matrix` 就从 CRAN 装 → 没有源码就浅克隆 GitHub → `R CMD INSTALL`
装进 `.rlib`（**必须显式传 `R_LIBS`**，否则子进程找不到依赖，实测会在 lazyload 阶段失败并回滚）
→ 回读 `system.file()` 断言落在私有库内 → 写 `.rlib/install-log-stockassessment.txt`。

为什么不用 `install.packages()`：包不在 CRAN（CRAN 的 `SAM` 是另一个包），
r-universe 的源码下载会 302 到 r2.ropensci.org 并返回 403（2026-11-21 实测）。

## 2. 一句话说清它是什么

把**补充量 R 与捕捞死亡 F 当作随机效应**的年龄结构模型：观测方程描述指数与渔获如何被看到，
过程方程描述真实种群如何演化。因此它能同时给出 SSB、分龄 F、补充量及其不确定性，
而 SPiCT 只能给一个状态变量（生物量）。

**与 SPiCT 的分界**：SPiCT 要渔获 + 指数、20 年尺度、门槛低；SAM 要年龄组成，
换来选择性、队列强度与参考点。数据不够时选 SAM 不是"更严谨"，是"跑不动"。

## 3. 目录里有什么

```
models/sam/
├── model.yaml                     机器可读的元数据、适用规则 R01-R07、失败模式、已知局限
├── validation.yaml                9 项检查（8 pass + 1 非 gating pending）
├── reference/
│   ├── sam_fit.R                  可复现的官方示例脚本（--official）
│   └── data/                      官方示例数据（nscod 的 .dat 全套 + 上游回归基准）
│       ├── cn.dat … survey.dat    与上游 tests/nscod/ 同一批文件
│       ├── fit.expected.Rdata     上游回归基准拟合对象（L1 的比对锚点）
│       └── upstream_nscod_script.R  上游原始脚本，保留以便对照
└── validation/evidence/
    ├── official/                  一次确定性运行的产物（key_quantities / diagnostics /
    │                              series.csv / upstream_check / input_used / r_run.log）
    └── validation_run.json        两次运行的可重复性与各项判定
```

## 4. 怎么跑

```bash
# 官方示例，产物写入指定目录
"D:/R-4.6.1/bin/x64/Rscript.exe" models/sam/reference/sam_fit.R <out_dir> --official

# 完整验收（两次独立运行 + 与上游基准比对 + 配置守卫）
"C:/Users/34953/.workbuddy/binaries/python/envs/default/Scripts/python.exe" scripts/validate_sam.py
```

`validate_sam.py` 退出码：0 通过 / 2 环境未就绪 / 3 运行或诊断失败 / 4 不可复现 / 5 与基线或上游不符。

## 5. 已实测的结果

| 项 | 值 |
|---|---|
| objective | 145.516678075642 |
| max\|gradient\| | 4.11e-11 |
| 终端 SSB (2015) | 147 242.9 t（101 111.0 – 150 655.9） |
| 终端 Fbar | 0.39518（0.33452 – 0.46858） |
| 终端 Recruitment | 275 718.2（263 292.4 – 545 727.3） |
| 拟合约耗时 | 2.6 秒 |
| 与上游基准差 | objective 1.2e-10；SSB/Fbar/Rec 相对差 ≤ 2.5e-11 |

## 6. 三个必须知道的坑

1. **包名陷阱**：CRAN 上有个同名 `SAM`，是 *Sparse Additive Modelling*。装错不报错，
   只会让 `sam.fit` 不存在。本库已实测踩中并写进 `validation.yaml#package_identity`。
2. **`fbarRange` 反向 → Fbar 全零**：拟合照常收敛、SSB 不变，但 `fbartable()` 整表为零，
   等于伪造"完全没有捕捞"。反向与越界两种情况都由 `check_config()` 拦。
3. **越界与维度不符会让进程崩溃**：`fbarRange=c(2,99)`、`keyLogFpar` 行数不对，
   都会触发 TMB/Eigen 断言，`tryCatch` 接不住。所以校验必须发生在调用之前。

## 7. 为什么只到 L1

L1 = 软件复现成立：官方示例可跑、数值可复现、输出可提取、诊断逐条机检，
且**与上游回归基准一致**（这一条比"自己跑两遍一样"强，它证明算的是同一个模型）。

L2 需要模拟-重估，才能回答"偏差多大、区间覆盖多少"。SAM 一次拟合 2.6 秒，
按 SPiCT 那套（11 情景 × 200 次）约 1.6 小时起，且要先解决"怎样生成带年龄结构的已知真值"
——这不是顺手能做完的事，故本轮不做，也不写 L2。
