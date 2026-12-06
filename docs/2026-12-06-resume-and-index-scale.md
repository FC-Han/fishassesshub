# 追问不换模型、基准年不溢出、指数口径真正落地

日期：2026-12-06 晚　对象：`agent/agents/runtime.py`、`agent/agents/base.py`、
`models/ss3/reference/ss3_years.py`、`models/sporc/reference/run_sporc_from_csv.R`、
`registry/executables.yaml`、`registry/input_contracts.yaml`

上一轮收尾时留了三件。这轮三件都做完了，其中第一件是用户能当场撞上的。

先把上一轮的一处归因改掉：**2037 不是「选型选到了 ss3」的错**。
上一份文档把「卡在 `forecast.ss` 的 `Bmark_years` 含 2037」当成选型误判的
证据之一。选型确实错了，但 ss3 自己也有 bug——把选型修好、让它正经选一次
ss3，它照样会卡在同一个地方。见第二节。

## 一、追问轮会把用户刚答完的模型换掉

### 症状

同一段对话跑两次，一次 `sporc → 补参数 → sporc`，另一次
`sporc → 补参数 → spict → 换 jabba`。用户刚回答的那个参数，跟着被换掉的
模型一起作废了。

### 根因：三道门槛叠起来，把「答参数」这条路径整个关掉了

旧代码里只有一条路径会打「续跑」标记：

```python
if prior.ask and not prior.outcome:      # ← 上一轮问过、且还没跑出结果
    ...
    st.data["_resumed"] = True
```

另外三道门各自都能把它挡在外面：

1. **`_recall` 分支从不打标记。** 上一轮只要已经跑出过结果（`prior.outcome`
   非空），用户这一轮就落到 `_recall`。而 `_recall` 接数据、接选型、接结果，
   唯独不设 `_resumed`。于是 `_select` 的守卫读不到任何东西。
2. **`_FOLLOWUP_RE` 只认「问结果」的词。** 正则里是
   `报告|存档|导出|为什么|结果|结论|…`。实测四种最典型的参数回答：

   | 用户的话 | 命中旧门槛 |
   |---|---|
   | `0.3` | False |
   | `用 100 厘米` | False |
   | `M 给 0.2` | False |
   | `低` | False |
   | `为什么这个数低` | True |

   也就是说，只有「问结果」能续跑，「答参数」一次都进不去。
3. **标记藏在 `st.data` 里。** 数据智能体整段替换 `st.data` 时它会一起消失。
   这不是这次的主因，但它让这个标记本来就不可靠。

### 修法：按「上一轮在等什么」判断，而不是按这句话像什么

新增 `State.resumed` / `State.resume_kind` 两个字段（不塞 data 字典），
由 `_resume_kind(prior, text)` 统一判定，返回 `"param"` / `"recall"` / `""`：

- 用户明确说「换 / 改用 / 试试 / 另一个」→ 返回 `""`，是**新任务**，
  不能把「我换个模型试试」吃掉；
- 上一轮 `param_plan["ask"]` 非空，或 `prior.ask` 非空，且这句话不像在问结果
  → `"param"`。这是最可靠的信号：**那份清单是系统自己写的，不是猜用户措辞**；
- 命中 `_FOLLOWUP_RE` → `"recall"`。

`_select` 的守卫改成读字段：

```python
if st.resumed and (st.selection or {}).get("model_id"):
    st.note("选型", "skip", "这一轮只是在补上一轮的信息…")
    return
```

另外补一条：这一轮带的文件与上一轮**不同**时不算续跑（新数据＝新任务）。
但同一个路径重复传（前端每轮都把已上传的路径带上）仍算续跑——否则前端一
改传参习惯，这个守卫就白做了。

### 复现方式

用旧版源码跑判据，四种参数回答全部判 False；旧版 `_recall` 的函数体里
搜不到任何续跑标记；旧版 `_select` 读的是
`(st.data or {}).get("_resumed")`。三条合起来，结论是**只要上一轮有结果，
补参数必然重选模型**——这解释了为什么实测两次一次对一次错：对的那次走的是
`resume_ask`（上一轮没结果）。

测试：`tests/test_agent_runtime_guards.py::ResumeKeepsModelTest` 七条，含
「明确要换模型不被吃掉」「换文件算新任务」「同一文件重复传仍续跑」。

## 二、`Bmark_years` 的 2037 不是模板写死的，是映射推出去的

### 症状

ss3 在自检阶段报 `forecast.ss Bmark_years 含窗口外年份 2037`，而数据只到 2020。

### 根因

模板 `models/ss3/examples/model_files/simple` 的年份窗口是 **1971–2001（31 年）**，
`Bmark_years` 那一行是：

```
 2001 2001 2001 2001 2001 2001 1971 2001 1971 2001
```

用户数据是 **2007–2020（14 年）**。`ss3_years._fix_semantic_years` 的映射是

```python
str(new.start + (v - old.start)) if old.start <= v <= old.end else t
```

按 **start** 偏移：`2001 → 2007 + 30 = 2037`。新窗口只有 14 年，右端直接
溢出 17 年。而 `else t` 只保住「本来就在旧窗口外」的值，管不了「映射之后
跑出去的」，于是 2037 原样留在文件里，交给 SS3 自检去 fatal。

同一类错在 recdev 那两行已经修过（注释写着「直接锚到窗口两端，而不是
old+偏移」），`Bmark_years` 没跟着改。

### 修法

1. `retarget` 的通用行首替换**跳过** `Bmark_years` 下面那行：它是「整行绝对
   年份」，先让行首规则改掉第一个值，后面再想夹回窗口就分不清「模板本来写的
   未来年」和「映射溢出的年」了。保留原始值才能一次算对。
2. `_fix_semantic_years` 按**对**处理：逐个映射后 `clamp` 到 `[new.start, new.end]`，
   再保证每对 `(beg, end)` 不倒挂（退化成单年合法）。

三种窗口实测：

| 目标窗口 | `Bmark_years` | `audit` |
|---|---|---|
| 1971–2001（原窗口） | `2001 … 1971 2001` | 通过（**无回归**） |
| 2007–2020（短窗口） | `2020 ×6, 2007, 2020, 2007, 2020` | 通过 |
| 1990–2019 | `2019 ×6, 1990, 2019, 1990, 2019` | 通过 |

### 为什么上一轮没测出来

既有用例 `test_forecast_bmark_all_ten_years_moved` 用的是 **1990–2020**
（30 年，只比模板短 1 年）：`2001 → 2020`，刚好不溢出。**边界从来没被测到。**

新增两条：短窗口必须通过 `audit`，以及每对不许倒挂。

## 三、`--index-scale` 落到 sporc 上，外加一道量纲护栏

### 症状

用户在对话里说「指数是相对 CPUE」，参数层能抽成 `index_scale=relative`，
但 **只有 rceattle 声明了这个参数**。sporc 的 `allowed_params` 里没有它，
于是这句话被静默丢掉，模型按默认的 `est_all`（q 自由）跑。

### 为什么这一项重要，以及为什么不能只做「接上」

SPoRC 把指数当**生物量**（`srv_idx_type="biom"`，单位 kt）。`q` 固定为 1
只在「指数本来就是 kt」时成立。同一份数据（BS2017SS Pollock 39 年）实测：

| 口径 | 末期 SSB | 耗竭率 | 指数对数残差 | 判定 |
|---|---|---|---|---|
| `absolute`（q=1） | 3.076e+06 kt | 0.210 | 0.85 | 不可引用 |
| `relative`（q 估） | 2570 kt | 0.191 | 0.35 | 可引用 |

**吨数差 1200 倍，耗竭率只差 0.02。** 这是最危险的一类错：趋势看着对，
吨数全错，而模型自检只会说「指数没被拟合上」，指不到「你的指数是尾数不是吨」。

所以除了接上，还要在脚本里加一道**量纲护栏**：`absolute` 时比较指数中位数与
年渔获中位数（kt），比值超过 100 倍或低于 1/100 就判不可引用，并写清楚
「这个比值说明它更像个体数；若确实是个体数请改用 relative，若真是生物量
请先换算成 kt」。这份数据算出 4003 倍。

### 改动面（四处，缺一处就静默失效）

1. `registry/executables.yaml`：sporc 的 `optional_args` 与 `param_ui` 加
   `--index-scale`（`zh` 就是「指数是绝对丰度还是相对 CPUE」，参数智能体靠它
   把用户原话对上 `choices`）。
2. `registry/input_contracts.yaml`：sporc 加 `index_scale_choice: true`，
   让契约层 C15/C16 在**跑之前**就问。实测三条：未声明 → C15、
   `relative` → C16、`absolute` → 都不响。
3. `run_sporc_from_csv.R`：`--index-scale` 走 `.kv_map` →
   `SPORC_INDEX_SCALE`，`absolute → srv_q_spec="fix"`、`relative → "est_all"`；
   中文别名（绝对/绝对丰度/相对/相对CPUE）与原 `SPORC_SRV_Q` 调试通道都保留
   （命令行 > 环境变量 > 默认）；结果登记进 `assumptions` 且 `source=user`。
4. `allowed_params` 白名单由 `param_ui` 自动生成，不用手改——但**必须跑一次
   `test_param_wiring`**，因为它会在「声明了却没接到脚本」时红。

第 3、4 两步之间实际红过一次：只加了 `optional_args`、没进 `.kv_map`，
`DeclaredArgsReachTheScriptTest` 当场报
`sporc: --index-scale 声明了但 .kv_map 里没有`。这类「界面上能填、脚本收不到」
的错已经是第三次了，测试守得住。

### 一个非预期的坑

R 的顶层 `if/else` **不能跨行**：

```r
x <- if (a) "1"
     else if (b) "2"      # ← Error: unexpected 'else'
```

换行处表达式被判成完整语句，下一行的 `else` 就没有可接的 `if`。必须写成一行，
或整段塞进括号里。这不是逻辑错误，是语法，但报错位置在几百行之外。

## 这轮之后还剩什么

三件待办清空。目前没有阻塞项。仍然挂着的两个已知限制（都不是 bug，是边界）：

- **sporc 的 `absolute` 在这份数据上不可用**，不是实现问题，是指数本身是尾数。
  换了真正的生物量指数它才有意义。
- **`M`、`L∞`、数据权重仍是文献先验**，报告把它们列进敏感性，不列进「估计值」。

全量测试见文末记录。
