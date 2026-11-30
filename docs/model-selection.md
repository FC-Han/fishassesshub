# 模型选型规范

这份文档回答一个问题：**给定一个具体的资源与一组具体的数据，应该用哪个评估方法，为什么不是别的。**

它不回答「哪个模型最好」——本库没有做过全模型基准对比，任何排序都只能是「契合度」而不是「精度」。

## 1. 为什么需要规范

在这份规范之前，模型条目的描述长这样：

> JABBA：贝叶斯状态空间剩余产量模型，支持 Fox / Schaefer / Pella-Tomlinson、多 CPUE 序列。

这句话没有一处可以判断。它没说能回答什么科学问题（是「现在过捕了吗」还是「MSY 是多少」），
没说最少要什么数据（15 年渔获够不够），也没说什么情况下不该用（有多区域结构时怎么办）。
结果是选型只能靠「听说过谁用过」。

规范的做法是把描述拆成三个**封闭维度**，每个维度用受控术语表达，让「适合」变成可判断的命题。

## 2. 三个维度

### 维度一：科学问题（13 个，封闭集）

关键区分：**output ≠ question**。

「输出 B/Bmsy」是 output；「当前资源量相对参考点处于什么位置」是 question。
同一个 output 在不同问题下含义不同——LBSPR 输出的 SPR 和 SS3 输出的 B/Bmsy 都是「状态类」数字，
但一个是稳态比值、一个是绝对量的比值，阈值体系完全不同，混用会直接改变管理结论。

所以选型必须**先锁定问题**，再谈数据。13 个问题的完整定义见 `library/selection/dimensions.yaml`：

| 问题 id | 含义 | 常被误当成 |
|---|---|---|
| `status_vs_reference` | 相对参考点的位置（B/Bmsy、F/Fmsy、SPR） | 「所有评估模型都能答」 |
| `depletion_history` | 开发历程与耗竭轨迹 | 「有 B 序列就是有历史」 |
| `reference_points` | MSY/Bmsy/Fmsy 等参考点 | 「参考点是模型的附带输出」 |
| `fishing_mortality` | 捕捞死亡水平（绝对 F、F/M、Z） | 「Z 就是 F」 |
| `age_length_structure` | 队列强度、年龄/体长结构、选择性 | 「体长分布拟合就是年龄结构」 |
| `recruitment_environment` | 补充量变异与环境驱动 | 「有环境序列就能估环境效应」 |
| `spatial_distribution` | 空间分布与区域结构 | 「分区域统计就是空间模型」 |
| `index_standardization` | 丰度指数标准化 | 「标准化指数就是资源状态」 |
| `life_history_params` | 生长、死亡、成熟参数 | 「参数估计就是评估」 |
| `mse_evaluation` | 管理策略表现 | 「MSE 结果就是资源状态」 |
| `ecosystem_interactions` | 种间与生态系统效应 | 「多物种模型就是生态系统模型」 |
| `rapid_diagnosis` | 数据贫乏快速诊断 | 「粗略评估可以当精细评估用」 |
| `method_selection` | 方法选择建议 | 「决策工具能出数」 |

### 维度二：数据项（19 个，封闭集）

每一项都是「一种可判断有无的输入」，不是一句需求描述。
拆到这一层，才能用「手里有什么」去反查模型。

分四类看：

- **渔获与努力**：`catch_series`、`discard_data`、`spatial_effort`
- **组成与结构**：`length_composition`、`age_composition`、`catch_at_age`
- **丰度与补充**：`abundance_index`、`abundance_index_multi`、`absolute_abundance`、`recruitment_index`
- **生活史与先验**：`growth_params`、`natural_mortality`、`maturity_selectivity`、
  `stock_recruit_prior`、`depletion_prior`
- **其他**：`tagging_data`、`environmental_covariate`、`diet_composition`、`existing_assessment`

每项都带 `quality`（质量前提）。这一点比「有没有」更决定结论能否用：
体长组成有 5000 个样本但只量商品规格，比只有 200 个随机样本更糟。

### 维度三：适用范围（5 个刻画面）

| 刻画面 | 取值 | 为什么重要 |
|---|---|---|
| `stock_structure` | single / multi_area / multispecies | 结构假设决定数据门槛；声明多区域却没有空间数据，那是假设不是事实 |
| `taxa` | finfish / invertebrate / elasmobranch / mixed | 影响生活史假定（GMACS 用在鱼类上会把生长过程搞错） |
| `spatial` | implicit / explicit | implicit 不等于「空间无关」，只表示空间被压进一个平均状态 |
| `time_step` | annual / subannual / continuous | 时间语义错配是本库最常见的一类静默错误 |
| `equilibrium` | required / partial / not_required | 平衡假定的方法用在剧烈变化的资源上，结果会系统性偏移且不报错 |

外加两个自由文本字段，但它们是选型的**主力过滤器**：

- `typical_use`：典型场景（写机构、资源类型、数据档位，不写形容词）
- `not_suitable_for`：**明确不适用**。这一项必填且不能为空——说不清「什么时候别用」，就等于没有边界。

## 3. 文件分工

| 文件 | 角色 | 谁改 |
|---|---|---|
| `library/selection/dimensions.yaml` | 术语的**含义**（人读） | 人 |
| `schemas/selection_profile.schema.json` | 术语的**枚举**与纪律（机检） | 人 |
| `library/selection/profiles/*.yaml` | 43 条模型档案 | 人 |
| `docs/model-matrix.md` | 总表 | **工具生成，勿手改** |
| `tools/select_model.py` | 查询与判定 | 人 |
| `tools/check_registry.py` | 跨文件一致性校验 | 人 |

三方漂移（dimensions ↔ schema ↔ 档案）由 `check_registry.py` 报错。
这不是靠人眼对齐的约定，是会让 CI 失败的错误。

## 4. 判定规则（可复核）

工具给出**三档结论**，不打总分。总分一出现，「数据条件」就会悄悄变成「推荐结论」。

| 档位 | 条件 |
|---|---|
| **可以回答** | 所有 essential 数据齐备且年限达标，且所问问题在该模型里是 primary（未指定问题时只看数据是否齐备） |
| **有条件回答** | 问题只到 conditional（必须读它的 `condition`），或数据年限未达门槛 |
| **不可行** | 缺 essential 数据、类群/结构不匹配、角色越界、或该模型不回答所问问题 |

注意「缺推荐项」**不降级**：推荐项是锦上添花，缺了只让结论变弱。把缺推荐项也算作「有条件」，
会让一个直接回答问题的模型输给一个数据更全但只是勉强沾边的模型。

排序键四项，原样打印给用户复核：

1. **问题契合度**（primary 先于 conditional）
2. **证据等级**（high / medium / low）——指我们对档案的把握，不是模型精度
3. **可运行程度**（`runs_example` 先于 `not_tested`）
4. **缺推荐项数量**（少者优先）

刻意**不把「模型是否更准」放进排序键**：那需要基准测试，本库只在 SPiCT 上做过模拟-重估，
不足以给全库排序。把没做过的比较放进排序键，等于用排序伪装证据。

### 角色纪律（硬拦）

| role | 允许 | 理由 |
|---|---|---|
| `interface` | 不回答任何问题 | r4ss 是后处理层，选它等于选 SS3 |
| `data_source` | 只允许 `life_history_params` | FishBase 提供参数值，不提供状态 |
| `decision_support` | 只允许 `method_selection` | FishPath 输出建议，不输出数值 |
| `estimation_module` / `index_model` / `mse_toolkit` / `framework` | 不得把 `status_vs_reference` 标为 primary | 它们不是评估模型本体 |

这一条防的是「推荐一个后处理包去回答资源状态问题」这类越界。
越界推荐比不推荐更糟：用户会以为拿到了结论。

## 5. 选型流程

```
① 定问题        用户到底要回答什么？（不是「想做个评估」）
      ↓
② 盘数据        手里真有什么？每项带年限与质量前提
      ↓
③ 筛结构        单种还是多区域？鱼类还是甲壳类？要不要空间？
      ↓
④ 看成熟度      能跑吗？跑对过吗？L1/L2 到哪一步？
      ↓
⑤ 检验假定      数据齐 ≠ 假设成立，逐条过 assumptions
```

前四步可以交给工具，第五步不能。

```bash
# ① + ②
python tools/select_model.py --question status_vs_reference \
  --have catch_series:30,abundance_index:12

# 加范围约束
python tools/select_model.py --question status_vs_reference \
  --have catch_series:30,abundance_index:12 \
  --taxa finfish --structure single

# 只看能跑通的
python tools/select_model.py --question status_vs_reference \
  --have catch_series:30,abundance_index:12 --runnable

# ④ 看某个候选的完整档案（含假设清单与依据）
python tools/select_model.py --profile spict
```

## 6. 数据档位 → 方法族（决策阶梯）

这是最实用的部分：从「手里有什么」直接跳到「该看哪一族」。

| 数据档位 | 方法族 | 本库可跑 | 能回答到哪一步 | 关键限制 |
|---|---|---|---|---|
| 只有渔获，给不出任何先验 | CMSY++ / CMSY | ✗（JAGS 阻塞） | 状态档位、量级参考点 | 区间极宽，结论几乎由 r 先验决定 |
| 渔获 + 耗竭先验 + M 分布 + 成熟年龄 | **DB-SRA** / DCAC | ✓ dbsra（L1） | B/B0、MSY、OFL 与区间 | 先验即结论；接受准则有偏；区间不是置信区间 |
| 渔获 + 单一指数 | SPiCT / JABBA / ASPIC | ✓ spict（L1，区间校准未过） | B/Bmsy、F/Fmsy 轨迹 | q 恒定假定；指数平直则参考点不可识别；95% 区间在 15 年序列下只覆盖 65–86%、60 年下 78–92%，40 年且尺度已知时回到 87–96%（仍非 95%） |
| 渔获 + 单年体长 + 生活史 | LBSPR / LBB | ✓ lbspr（L2，但 F 剧变时失效） | SPR 或 B/BMSY 近似 | 平衡假定；Linf 偏差 10% 可翻转结论 |
| 渔获 + 多年体长 | TropFishR → LBB / SS-DL | ✗ | 参数 + 状态量级 | 体长模态识别不稳；Z≠F |
| 渔获 + 年龄组成 + 指数 | SS3 / SAM / WHAM / ASAP | ✓ sam（L1）、wham（L1） | 全套 + 诊断 | 配置成本与可识别性风险；**选择性设定是模型定义的一部分**，换了设定就是换了模型 |
| 上述 + 空间/标记 | MULTIFAN-CL / CASAL / Gadget | ✗ | 分区与移动 | 标记报告率假定；适配成本最高 |
| 只有调查数据（无渔获） | VAST / sdmTMB | ✗ | 标准化指数与分布 | **不是资源状态结论** |
| 已有评估，问策略 | openMSE / SSMSE / ss3sim | ✗ | 策略性能 | 结论是策略排序，不是状态 |
| 只问该走哪条路 | FishPath / FRDC Toolbox | ✗（纯文档） | 方法路线建议 | 不产生任何数值 |

「本库可跑」= `execution_status=runs_example`，**不是**「推荐」。目前 5 条可跑：spict、dbsra、
lbspr、sam、wham，覆盖「渔获+指北」「渔获+先验」「渔获+体长」「渔获+年龄+指数」四档；
其余仍是文档级。这个分布本身就是选型时要对用户说清的话：能跑的那几族之外的任何结论，
本库都没有实测支撑。

**同一档位上的两个实现要特别说明。** sam 与 wham 吃同一族数据（渔获 + 年龄组成 + 指数），
两者在各自官方示例上都复现成功，但**本库还没做过「同一份数据、两个实现」的对比**。
所以「换一个实现会不会换结论」这个问题现在没有答案——它不能由「两个都能跑」推出来。
选型时若两个都合格，正确的说法是「两条路都可行，本库无法据证据判定哪条更可靠」，
而不是按字母序、流行度或「更新」去选。

**「只有渔获」必须拆成两档，这不是文字游戏。** 2026-11-21 补进 DB-SRA 时实测发现：

- 字面意义上的「只有渔获」（catch_series 一项）——**没有任何方法族可用**。DB-SRA 也必须吃
  耗竭先验、M 分布与成熟年龄三项。所以 `select_model.py --have catch_series:30 --runnable`
  返回 0 个候选是正确答案，不是缺口。
- 「渔获 + 能给先验」——现在有 dbsra 可跑。此时要盯的不是数据量，而是先验的**可辩护性**：
  实测耗竭先验均值 0.10→0.40 时 OFL 中位数变 2.35 倍，而 M 与 agemat 的影响都小于 10%。

阶梯的重要性质：**向上走不是「更准」，是「更多假定 + 更多数据要求」**。
从 CMSY 换到 SS3，如果年龄数据质量不行，结论可能不如 CMSY 可靠——只是区间变窄了，而窄不等于对。

## 7. 三条不可推断原则

1. **能回答 ≠ 答得准**。`primary` 说的是「设计目的就是这个」，不是「结果可信」。
   可信度看 `registry` 的 `validation_status` 与档案里的 `caveats`。
2. **能跑 ≠ 该用**。`execution_status=runs_example` 只说明示例数据能跑通。
3. **数据齐 ≠ 假定成立**。这是最容易被跳过的一步，也是唯一一步工具不能代劳——
   `--profile` 末尾打印的 `assumptions` 清单必须逐条过。

## 8. 常见误用

| 误用 | 后果 | 正确做法 |
|---|---|---|
| 拿 LBSPR 的 SPR 当 B/Bmsy | 阈值体系错配，管理结论反向 | 只作相对判断，或改用 LBB/评估模型 |
| 拿 VAST 的标准化指数当资源状态 | 把「趋势」当「水平」 | 指数是评估的输入 |
| 用 SS3 跑只有渔获的资源 | 收敛但参数不可识别，结论荒谬 | 走数据贫乏阶梯（CMSY++ / DCAC） |
| 把 MSE 的策略排序当资源状态 | 答非所问 | MSE 回答「哪个策略更稳」 |
| 用 TropFishR 的 Z 当 F | 系统性高估捕捞压力 | Z = M + F，需独立 M |
| 忽略 `not_suitable_for` 直接比较候选 | 结构假设不匹配，数字不可比 | 先筛范围，再比数据 |

## 9. 新增或修改一条档案

1. 在 `library/selection/profiles/<group>.yaml` 里加一条，**13 个问题必须逐一表态**（含 `not_supported`）。
   留空会被下游读成「能答」，而「没说」与「能答」是两件事。
2. `provenance` 四档，其中 `tested_here` 是硬声明：
   - `tested_here` = 本项目实跑过并留证。必须能指到 `models/<id>/validation.yaml`，
     且 registry 里 `execution_status=runs_example`、`validation_status≠not_tested`。
     这条不是靠自觉——`check_registry.py` 会交叉核对，改档案自称会被拦下。
   - `documented` = 已核对官方文档但未实跑；`literature` = 论文级；`inferred` = 按方法族性质推断。
   三条由 schema 强制 `confidence=high` 只能是 `tested_here` 或 `documented`。
   这个区分不是形式主义：**读过文档不等于跑通过，跑通过也不等于文档读全**。
3. `not_suitable_for` 至少一条，写具体情形，不写「不适用」三个字。
4. `assumptions` 写必须人工检验的假定，不写众所周知的前提。
5. 跑 `python tools/check_registry.py`：
   - 它会核对档案与注册表的 `model_id` 集合是否完全相等（不多不少）；
   - 核对 13 个问题 id 是否齐全且不重复；
   - 核对角色纪律（接口不答问题、数据源只答参数、MSE 不提状态）；
   - 核对三方词表是否漂移。
6. 改了档案后重新生成总表：`python tools/select_model.py --markdown > docs/model-matrix.md`。

## 10. 命令速查

```bash
python tools/select_model.py --list questions        # 13 个问题
python tools/select_model.py --list data             # 19 个数据项
python tools/select_model.py --list models           # 43 个模型与角色
python tools/select_model.py --table                 # 43×13 全表（终端）
python tools/select_model.py --table --question mse_evaluation   # 单问题明细
python tools/select_model.py --profile ss3           # 单模型完整档案
python tools/select_model.py --question X --have Y:20 --json      # 机器可读
python tools/check_registry.py                       # 全库一致性校验
```

退出码：`0` 正常；`2` 文件或 schema 缺失；`3` 词表 id 不认识；`4` 无候选。
