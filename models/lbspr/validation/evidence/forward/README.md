# 独立正演验证的证据

本目录是 LBSPR 从 L1 升到 L2 的唯一依据：**真值来自本项目自建的年龄结构模型，不来自 `LBSPRsim`。**

方法与预注册判据见 `../../forward/PLAN.md`。判据在跑之前写定，跑完只追加。

## 文件

| 文件 | 内容 |
|---|---|
| `results.json` | 2200 次拟合的逐例结果（SPR/FM/SL50/SL95/NLL/SPR 方差/错误信息）。R 实际输出，未加工。 |
| `summary.json` | 按情景汇总：真值、中位估计、偏差、RMSE、经验 SD、报告 SE、覆盖率、等效 F/M 滞后，以及 gating 判定。 |

`cases.json`（用例本身，940 KB）不入库——它由固定种子生成，任何人可重建。
本文件下方给了完整命令。

## 规模

11 个情景 × 200 次重复 = 2200 次拟合，样本量 500 尾/情景/次。

两臂：

- **B 臂 `linf_types`（主判定臂）**：持续性生长类型。41 个 Linf 类型按正态加权，每型沿自己的 VB 曲线走（慢生长个体终生都小），型内残余离散 2%。
- **A 臂 `age_normal`（敏感性臂）**：各龄独立正态摆动。**它的生长核与 LBSPR 的假定不一致**，保留下来专门量化这种错设的代价。

## 复现

```bash
# 1. 生成用例（固定种子，确定性）
python models/lbspr/validation/forward/forward_model.py \
    --out models/lbspr/validation/forward/_gen --reps 200

# 2. 批量拟合（一个 R 会话内循环，约 2 分钟）
R_LIBS_USER="G:/assess/.rlib" Rscript \
    models/lbspr/validation/forward/fit_cases.R \
    models/lbspr/validation/forward/_gen/cases.json \
    models/lbspr/validation/forward/_gen/results.json

# 3. 判定与汇总
python scripts/validate_lbsp_forward.py \
    --cases models/lbspr/validation/forward/_gen/cases.json \
    --results models/lbspr/validation/forward/_gen/results.json \
    --out models/lbspr/validation/evidence/forward/summary.json
```

第 1 步的种子是 `"{情景名}:{重复号}:20261119"`，因此用例可逐位重建。
第 2 步在同一 R 会话里循环 2200 次（117 秒）；若每例单起一个 Rscript 需约 1 小时。

## 结论摘要

| 情景 | 真值 SPR | 中位估计 | 相对偏差 | 覆盖率 |
|---|---|---|---|---|
| B_EQ_02（F/M=0.2） | 0.7247 | 0.7473 | +3.1% | 0.955 |
| B_EQ_05（0.5） | 0.4796 | 0.5011 | +4.5% | 0.930 |
| B_EQ_10（1.0） | 0.2720 | 0.2822 | +3.8% | 0.975 |
| B_INC（10 年升 10 倍） | 0.2720 | 0.3979 | **+46.3%** | 0.250 |
| B_DEC（降至 1/5） | 0.7247 | 0.5069 | **−30.1%** | 0.095 |
| B_EQ_05_BARANOV | 0.4796 | 0.4963 | +3.5% | 0.955 |
| A_EQ_05（错设生长核） | 0.4766 | 0.5306 | +11.3% | 0.885 |

**平衡态可用，非平衡态不能用。** F 十年升 10 倍时 SPR 高估 46 个百分点，
95% 区间覆盖率掉到 25%；F 降回 1/5 时低估 30%，覆盖率 10%。
即模型给出的是**窄而错的区间**，看不出自己错了。

## 一处必须说清的事

A 臂首轮就跑出平衡态 +6.2%/+11.3%/+17.3% 且 G1 不过。诊断后确认原因是 A 臂的生长核
（各龄独立正态）与 LBSPR 的假定（Linf 正态 + 持续性生长类型）不一致：两者组成 L1=0.0395，
差异集中在 >80 mm 尾端，而 SPR 正由尾端与大鱼比例驱动。

因此补了 B 臂并保留 A 臂作敏感性分析，判据阈值未动。详见 `PLAN.md` 第 7 节。

另有一条独立核对：本项目年龄结构生命表在 F/M=0.2/0.5/1.0 给 SPR 0.7234/0.4766/0.2670，
`LBSPRsim` 给 0.7241/0.4786/0.2710，差 0.09%/0.42%/1.5%。指标定义一致，
所以上面的偏差不能归因于「两边在算两个东西」。
