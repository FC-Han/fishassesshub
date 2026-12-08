# 路线图：从「32 条跑通」到「32 条可信」

最后核对：2026-12-01。所有数字均出自当次实测，复算命令见文末。

`docs/TODO.md` 记「已确认存在、但决定不做」的事；这份记「要做、以及先做哪个」。
两者不重叠：TODO 里的条目在这份里不会再出现一次。

---

## 0. 现状：执行层已经收尾，缺口全在验证层

| 层 | 数字 | 含义 |
|---|---|---|
| 执行 | **32 条全部跑通**（11 条已移入 `registry/archive/dropped.yaml`） | 「还能不能多跑一个」这件事已经到头了 |
| 验证 | 228 项检查 = **176 通过 / 31 待办 / 21 未通过**（其中 4 项是结论） | 真正的欠账在这里 |
| 深度 | 32 条跑通的里 **31 条只到 L1、1 条到 L2**（`lbspr`） | 「跑通」不等于「估得准」 |

两条补充，避免误读：

- **活跃台账里不存在「悬着」的条目**——32 条全部 `runs_example`，每条都至少有 L1。
  2026-12-01 把 11 条永远跑不了的条目整块移入 `registry/archive/dropped.yaml`
  （含 `blocked` 的两条），它们不再进选型、也不再出现在「支持哪些模型」里。
- **21 项 `fail` 里有 4 项是已完成的科学结论，不是没做完**（真正欠账 17 项）。`cmsy / dbsra / jabba / spict`
  的 `external_truth_recovery` 已按 `models/ss3sim/reference/RECOVERY_PROTOCOL.md`
  跑满 n=5、事前写过预判、事后对得上账（`cmsy` 的 `Bmsy/B0` 实测 +44.0%、sd 0.0%，
  与协议第 98 行预判逐字吻合）。它们是「剩余产量假设 vs 年龄结构真值」的结构性错配证据。
  **不要动它们，也不要试图「修好」——改了就是抹掉结论。**

所以这份路线图只有一个目标：**把 32 条从 L1 往 L2 推，而且优先推那些「有现成台架、边际成本最低」的。**

---

## 1. P0：把回收台架从「4 条剩产量」扩成「能力族」

### 为什么排第一

`truth_recovery` 一类有 **11 条待办**，占全部 31 项待办的三分之一，是单块最大的缺口。
而台架已经跑通并锁死了判据：`run_truth_scenario.R`（正演）+ `run_sp_recovery.py`（接线，447 行）
+ `RECOVERY_PROTOCOL.md`（判据，跑前写下、事后不可改）。

接线器模式是「**只接线、不改模型**」：正演拿真值 → 转成该模型的输入 → 走它自己的入口脚本
→ 按无量纲量算回收误差。加一条模型的实际改动是 `extract()` 里一个分支（约 15 行）
加一份对照量映射，**不是重写一遍实验**。

### 但必须分四批，因为卡点各不相同

| 批次 | 模型 | 卡点 | 成本 |
|---|---|---|---|
| **B1** | `cmsypp` | 与 `cmsy` 同族，台架换个入口即可 | 最低 |
| **B2** | `openmse`、`ssmse` | 它们**自带 OM**，回收实验是原生用法，不需要外部正演 | 低 |
| **B3** | `asap`、`amak`、`xsa`、`rceattle` | 需写「SS3 输出 → 各自 dat/FLStock」的映射 | 中 |
| **B4** | `lbb`、`mlz`、`vast`、`fishbase_fishlife` | ss3sim 产**年龄结构**，这四条要体长频率 / 空间 / 参数回收 | 高，**本轮不做** |

### 一个必须先定的科学口径（否则 B3 会得出假结论）

现有协议的容差 `|rel(MSY/B0)| ≤ 0.50`、`|rel(Bmsy/B0)| ≤ 0.40`、`|rel(末 B/B0)| ≤ 0.25`
是**为跨族错配定的**——真值是年龄结构模型，被检验的是剩余产量模型，所以放得很宽。

B3 的四个模型**本身也是年龄结构模型**。如果直接套 50% 的容差，
「同一个模型族的两次拟合」会被一个为跨族错误准备的宽松尺子量，**必然假通过**。

**做法**：B3 另立一份 `RECOVERY_PROTOCOL_AGESTRUCT.md`，容差按「同族重复性」收紧
（文献量级 10–20%），并且在跑之前写下预判。不允许事后按结果调容差。

### 完成标准

- 每条模型在 `validation.yaml` 里 `truth_recovery` 从 `pending` 变成
  `pass` / `fail` / `noise`（三种都算完成，`pending` 不算）。
- `fail` 与 `noise` 必须带 n≥5 的 `mean_rel` 与 `mean|rel|` 双数字，以及同号率。
- 容差与判据所在文件在 `evidence` 里可点开。
- B4 四条在 `validation.yaml` 里写「不做，因为 X」，不留 `pending`。

---

## 2. P1：把「稳不稳」这把尺子铺开（retrospective）

### 为什么是第二批

`retrospective` 类还有 3 条待办（`amak`、`gmacs`、`dbsra` 的
`retrospective_validation`），外加 `xsa.retrospective` 一项 fail。
而 `asap` 已经把模板做完了：5 层逐年剔末点、SSB rho −0.0118、F rho +0.0222。

剥末点重估是**最便宜的一致性检验**：不改数据、不加模型假设，只是把同一套流程跑 5 遍。
它直接回答报告里那句「趋势判断靠得住吗」。

### 做法

- 复制 `models/asap/reference/asap_retrospective.py` 的「跑 N 层 → 提序列 → 算 Mohn's rho」骨架。
- `gmacs` 先解决 P2 里的 Hessian 问题（见下），否则 rho 只有点估计、没有区间。
- `xsa` 的 fail 要重判：是方法已知行为（像 `spict` 那样写进引用纪律），还是实现有错。

### 完成标准

每条给出 `rho_SSB` 与 `rho_F` 两个数，并明确标注：**|rho| > 0.20 时，「越晚的评估越偏」
必须写进每一次引用**（`spict` 的 −0.365 就是这个处理方式，照抄即可）。

---

## 3. P2：区间校准，和三个硬伤

### 3.1 区间校准（`forward_interval_calibration` 3 条 + `sam` 1 项 fail）

`aspic`、`rpath`、`wham` 待办，`sam.interval_calibration_forward` 已 fail。
现在这些模型都给了名义 95% 区间，但**没有一条有实测覆盖率**。
给了不能对外表述的误差范围，比不给更危险。

做法：正演已知真值 → 反演 → 数「真值落在区间内」的比例。n≥100 才有意义，所以要能批量跑。
先做 `sam`（已有 fail，说明有人试过，接着查为什么没过）。

### 3.2 `gmacs.hessian`（硬伤，优先修）

去掉 `-nohess` 跑 30 分钟被 SIGTERM，没等到 Hessian 反演。后果很具体：
**GMACS 的结论没有标准误，只能给点估计**，而且它同时卡着 P1 的 rho。

两条路，选一条并写进 `validation.yaml`：
- 加长超时（放到后台跑，最长 2 小时）跑到收敛；
- 承认它只给点估计，并在 `output_contract` 层标注「无 SE」。

### 3.3 三个「保留 FAIL 是有意的」项

`mizer.valid_params`（官方示例 `erepro > 1`）、`spict.retrospective_acceptance`、
`lbspr.real_assessment_benchmark_available`——这三项**已经判对了**，不需要修，
需要的是确认它们的警告出现在所有对外产物里。这属于展示层，不是模型层。

---

## 4. P3：工程层，让别人能接手

前置判断：**这层不影响任何科学结论，但决定这个库在别人机器上还成不成立。**
按「挡住别人用」的严重程度排：

| 项 | 现状 | 完成标准 |
|---|---|---|
| CI | 1209 项测试只能手动跑 | GitHub Actions 一个 job 跑三条校验 + unittest；缺 `.rlib` 的 R 测试 skip 不 fail |
| `external/manifest.yaml` | 1.97 GB 二进制，来源只散落在 notes 里 | 名字/URL/sha256/布局四项齐全，`tools/fetch_external.py` 能重建 |
| R 依赖分档 | 9 个包有脚本，另 29 个手工装的 | `install_r_deps.R --tier {core,models,all}`，或按模型声明 `requirements` |
| 产物清理 | `out/` 1.9 GB 无策略 | `tools/prune.py --keep-days N` |

Linux 可移植性（`C1`）排在 CI 之后：没有 CI 就没有地方长期验证它。

---

## 5. P4：卡住的两条已结案（2026-12-01）

`multifan_cl` 与 `gadget3` 已由 `blocked` 转 `dropped`，**`blocked` 清零**，执行层无遗留。
理由不再复述，见 `registry/models.yaml` 各自 `drop_reason`：

- `multifan_cl`：差 120 字节是编译期常量，重编译需整套 ADMB fork 工具链，成本高于增量；
- `gadget3`：框架不是模型，没有可估示例就没有可核对的结论量。

真出现金枪鱼空间分解评估需求、或拿到具体 Gadget 3 应用案例时，按 `revisit_if` 重启。

---

## 6. 不做什么（防止路线图被读成许愿单）

- **不把 4 条 `external_truth_recovery` 的 fail 改成 pass**。它们是结论。
- **不给 B4 四条强凑正演器**。`lbb` 用自己的 B&H 方程正演等于自证；
  `fishbase_fishlife` 是参数库不是评估模型，它的「回收」该另设计，不该塞进这个协议。
- **不追求「32 条全到 L2」**。有些模型（`decision_support` 类、纯 index 模型）
  本来就没有「估得准不准」这个维度，硬推只会造出假证据。
- **不动归档里的 11 条**。重启条件写在 `registry/archive/dropped.yaml` 的 `revisit_if` 里，
  条件没出现就不碰。它们不会再占活跃台账的位置。

---

## 附：把数字重新算一遍

```bash
python tools/check_registry.py                 # 32 条、执行状态分布
python tools/kb.py --audit                     # 档案一致性

# 检查项分布
python - <<'EOF'
import glob, yaml
from collections import Counter
v = Counter()
for f in glob.glob('models/*/validation.yaml'):
    d = yaml.safe_load(open(f, encoding='utf-8'))
    for c in d.get('checks') or []:
        v[c.get('verdict') or c.get('status')] += 1
print(dict(v), sum(v.values()))
EOF
```

基线（2026-12-07 重算）：`runs_example 32 / dropped 11 / blocked 0`；
检查项 `pass 176 / pending 31 / fail 21`（其中 4 项 `fail` 是已完成结论）。
