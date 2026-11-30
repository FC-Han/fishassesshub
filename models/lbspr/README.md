# LBSPR — 基于体长的产卵潜力比模型

> 状态：`documentation_status: complete`｜`execution_status: runs_example`｜`validation_status: l1_software_repro`
> 本文件是**人读层**。机器读 `model.yaml`，验证记录在 `validation.yaml`，实测细节在 `../../library/notes/lbspr.md`。

---

## 1. 基本信息

| 项 | 内容 |
|---|---|
| 全名 | Length-Based Spawning Potential Ratio |
| 开发者 | Adrian Hordyk（`ar.hordyk@gmail.com`） |
| 方法文献 | Hordyk et al. 2015a/b（年龄结构版）；Hordyk et al. 2016（GTG 版，**默认**） |
| 官方仓库 | https://github.com/AdrianHordyk/LBSPR |
| 文档 | `citation("LBSPR")`；vignette 在包内 `doc/LBSPR.Rmd` |
| 引擎 | R（含 Rcpp 编译代码） |
| 许可证 | DESCRIPTION 明文 `GPL-3`；**示例渔业数据的再分发范围未核**，故 registry 保持 `review_required` |

**安装**（包名全大写，这是最常见的失败点）：

```r
# install.packages("lbSPR")  ← 必 404
install.packages("LBSPR")
```

本项目已把它装进私有库，不污染系统：

```bash
Rscript tools/install_r_deps.R "$(pwd)"     # 装进 .rlib/
```

---

## 2. 它回答什么、不回答什么

| 回答 | 不回答 |
|---|---|
| SPR（产卵潜力比，0–1） | **B/Bmsy**（模型结构不同，阈值体系不可互换） |
| F/M（apical F ÷ 成体 M） | 绝对生物量 |
| 选择性曲线 SL50 / SL95 | 年际轨迹（单年估计噪声大） |
| 逐年标准误（`@Vars`，**可用**） | 参考点（SPR 目标须外部给定，如 40%） |

**必须先接受的前提**：资源处于或接近平衡态。新开渔场、休渔期、崩溃恢复期的数据会得到系统性偏移的 SPR，且不报错、不给警告。

---

## 3. 怎么跑

```bash
# 官方示例（包内置数据，6 年）
Rscript models/lbspr/reference/lbsp_fit.R <in_dir> <out_dir> --official

# 自己的数据
Rscript models/lbspr/reference/lbsp_fit.R <in_dir> <out_dir>
#   in_dir/params.json  {linf, mk, l50, l95, l_units, bin_width, use_cpp, ...}
#   in_dir/lengths.csv  第一列体长组中点，其余列各年计数，列名为年份
```

Python 适配器走同一条 R 入口，不另开分支：

```python
from adapters.lbsp_adapter import LbspAdapter, LbspInput
a = LbspAdapter("runs")
a.preflight()                      # 环境 + 包来源（必须落在 .rlib）
print(a.validate_input(data))      # 八条规则
art = a.run(data)
res, diag = a.extract_results(art), a.diagnose(art)
```

一键验证 L1（两次独立运行 + 与基线逐位比对）：

```bash
python scripts/validate_lbsp.py
python -m unittest tests.test_lbsp_adapter -v
```

---

## 4. 产物怎么看

| 文件 | 内容 |
|---|---|
| `key_quantities.json` | 逐年 SPR/FM/SL50/SL95、平滑序列、均值、参数、`use_cpp` |
| `diagnostics.json` | 三项判定（边界 / 标准误 / 缺失年份）+ 描述性拟合偏差 |
| `per_year.csv` / `smoothed.csv` | 逐年原始点估计 / 平滑估计 |
| `error.txt` | 仅失败时生成 |

**关键区别**：`per_year.csv` 是逐年原始估计，`smoothed.csv` 是 Kalman/RTS 平滑结果，两者数值不同
（官方示例 2014 年 SPR 原始 0.3507、平滑 0.45）。报告「当前状态」时要说清用的是哪一个。

---

## 5. 六个「不报错只出错」的坑（全部实测）

1. **`validObject` 漏检** `MK==0`（只查 `<0`）与 `L95>=Linf`（L50/L95/Linf=66/120/100 能通过校验）。
   `SL50`/`SL95` 为空时它抛 `argument is of length zero`——因为对两个 `numeric(0)` 做了比较。
2. **`MK=0` 的真实错误被覆盖**为 `$ operator is invalid for atomic vectors`。
3. **`useCPP` 不是等价开关**：C++ 与纯 R 实现的 SPR 差约 0.88%，在 40% 阈值附近可翻转结论。
4. **`DataDir()` 必须 `library()` 之后调用**；`LBSPR::DataDir()` 静默返回 `NA`。
5. **`BinWidth` 在 freq 路径不参与计算**（取 1/5/10/20 结果相同），体长间距错了不会被纠正。
6. **无表头的 CSV 会丢失年份**，被读成 1..N，不报错。

另有两条与「精度」有关：`FM`/`SL50`/`SL95` 与平滑序列在包内被量化到两位小数（FM 落在 0.01 网格），
只有 SPR 全精度；样本量放大 1.5 倍时点估计完全不变而 NLL 恰好放大 1.5 倍，所以 NLL 不能跨数据集比较。

---

## 6. 为什么它还不是 L2

包内没有官方验收清单，也没有独立基准数据。用 `LBSPRsim` 生成「真值」再重估属于**自洽性检验**——
估计器收回自己仿真的参数，只能验证实现，不能验证平衡假定被违反时错多少。后者需要一个独立正演模型，
尚未设计。因此 `validation.yaml` 里 `simulated_truth_recovery` 保持 `pending`，`overall_status` 停在
`l1_software_repro`。这不是保守，是避免让使用者以为「统计已验证」。
