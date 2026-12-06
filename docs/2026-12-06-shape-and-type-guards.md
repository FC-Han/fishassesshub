# 三件待办的修法，外加两件顺带发现的

日期：2026-12-06　对象：`agent/needs.py`、`agent/agents/roles.py`、`agent/agents/runtime.py`、
`agent/tools.py`、`agent/preprocess.py`、`assess.py`

上一轮留了三件「还没做」，加上这轮动手时撞见的两件。五件都先有实测证据再改。

## 一、选型把「总量渔获 + 年龄组成」判成 `catch_at_age`

### 根因有三层，不是一处

1. **一张表被算成两个数据项，而且判据用错了。** `needs.SHAPE_ITEMS` 里
   `CATCH_AT_AGE: ("catch_at_age", "age_composition")` —— 注释写着「同一份数据
   的两种用途（总量 vs 结构）」。第一版修法是「这批里已有总量渔获就降级」，
   一跑全量就红了三条：`year,age,catch`（值列叫 catch，是真的年龄别渔获）
   也被降级成组成，xsa 明明吃得了却被判「缺 catch_at_age」。

   **判据应该是值列叫什么，不是这批有没有总量**：
   - `year,age,catch` → 渔获按年龄分解（xsa 要的就是它，同时也当组成用）
   - `year,age,n` / `count` → 采样计数，只是结构，不是渔获量

   拿 n 当年龄别渔获递进 VPA，绝对量级会差几个数量级，**而且不会报错**：
   模型照样收敛，只是一份与用户数据无关的评估。
2. **候选没有过形态门。** 检索按「要哪些数据项」匹配，ss3 要 age_composition、
   用户正好有一张，于是它进了候选，还被选中——可它要的是一个装着
   `starter.ss / forecast.ss` 的**目录**。跑到一半才失败
   （实测卡在 `forecast.ss` 的 `Bmark_years` 含窗口外年份 2037）。
3. **数据智能体按「能力高低」排序形态。** 它看到 `year,age,<值>` 就判
   `catch_at_age`（更高阶的能力），提示词写「注意区分」挡不住这种偏好。

### 改法：四层各管一段

| 层 | 文件 | 做什么 |
|---|---|---|
| 清点 | `needs.classify` | `_age_items` 读表头值列：叫 catch 就两用，叫 n/count 就只当组成 |
| 候选 | `roles.Selector.prompt` | 用 `tools.form_compatible` 把「要目录」的模型从候选里剔掉，并写明剔了谁、为什么 |
| 兜底 | `runtime._select` | 选中的模型若形态不匹配，拒绝并记录（候选为空时前一道门不生效，需要这一层） |
| 判定 | `runtime._settle_shape` | 数据智能体判成 `catch_at_age` 而清点说只有 `age_composition` 时，改判并留痕 |

`tools.form_compatible` 是新函数：`input_form(ex) == "directory"` 的模型，
只有真给了目录才算兼容。

### 实测

同一批脏表（渔获 14 年 + 相对 CPUE + 年龄组成 `year,age,count`）：

| | 选型 | 结果 |
|---|---|---|
| 改前 | ss3 | 跑到 `forecast.ss` 的 Bmark_years 含 2037，连续三次卡在同一处 |
| 改后 | sporc | 跑通；缺 L∞/K/M 时如实问，补上后可判可用 |

补参数之后再跑，sporc 跑出可用结论（这份数据下 6.3 秒）。

清点层的对照（`tests/artifacts` 的两份真实 fixture）：

| 三张表 | xsa | rceattle / sporc |
|---|---|---|
| catch + index + `year,age,catch` | ready | ready（有 advisory，排序让位） |
| catch + index + `year,age,n` | 缺 catch_at_age | ready |

## 二、`--agemat` 是整数，而成熟年龄 4.5 龄是常见值

走命令行的模型（ss3 这类 `kind: adapter` 且无 `data_entry` 的）没有 `param_ui`，
参数智能体不知道「这个槽位要整数」，于是把 4.5 传进来撞 argparse。
上一轮修了「错误信息读 stderr」，能看到 `invalid int value: '4.5'` 了，
但那仍然是**事后**才说，且没说 4.5 本身是个合理的生物值。

改法：把 `assess.py` 的 argparse 抽成 `build_parser()`（原来内联在 `main()` 里），
`tools._cli_type_guard` 读它的 `type` 做启动前校验。类型只有一份来源，
不在两边各写一遍。

```
ss3 的 --agemat 要整数，你给了 4.5。这个参数在模型里是年龄组索引，
不是成熟年龄——两者差 0.5 龄会让整组选择性问题错位一格。
如果 4.5 确实是成熟年龄，按年龄组取整用 4 或 5，并在报告里注明用的是哪个口径。
```

## 三、宽表组成表

`year,1,2,3…`（年份为行、年龄为列）是年鉴导出的常见形状。以前报
「需要年龄+数量两列」——用户手里那张表其实完整，只是年龄写在列头上。

改法：`_wide_age_cols` 认列头是 1–2 位纯数字（可带「龄 / 岁 / age」后缀）
且 ≤40 的列，`_age_wide` 熔成长表。实测：

```
编码识别为 gb18030，已转成 UTF-8
按列头熔成「年份-年龄-数量」长表：4 个年龄列（1–4）
原表从新到旧排列，已按年份升序重排
```

**比例宽表不换算。** 行内合计约 1 说明这是组成比例，而模型拿它当计数用
（样本量决定每个年龄组的分量）。乘多少是业务口径，猜错整条曲线权重都错。
所以明确拒绝：

> 这张组成表是**比例**（每行合计约 1），不是计数。模型用样本量算每个年龄组的
> 分量，比例要先乘上一个样本量，而那是业务口径——我不替你选。

同一张表里比例与计数混用时同样拒绝，理由是不能一起换算。

## 四、顺带：一句口语顶掉了文件路径

复现：`params={"index": "相对CPUE"}` → 拼出 `--index=相对CPUE` → 真正的
指数路径被覆盖 → `cannot open file '相对CPUE'`。用户看到的是文件系统故障，
实际是**参数名撞了文件槽位**。来源是用户说「指数是相对 CPUE」，参数智能体
把这句话塞进了 `index`。

改法：`tools.PATH_KEYS`（catch / index / comp / csv / data_dir / file / input /
attach / out / outdir）在 `allowed_params` 里直接排除。路径只从 `run()` 的形参
进来——它们在 `optional_args` 里出现只是为了说明「这个模型吃这个文件」。

**连带删掉 rceattle / sporc 表单里的 `--comp` 输入框。** 那个文本框填了不生效
（路径被 PATH_KEYS 剔除），而文件本来就走上传区、由 needs 清点成
age_composition。留一个填了没用的框，比没有这个框更糟。
`test_every_form_field_is_accepted_by_executor` 正是靠这条断言发现它的——
它守的是「界面上能填的，executor 必须收得到」。

## 五、还没做的

1. **选型在追问轮会重选模型。** 实测同一段对话两次跑：一次
   `sporc → 补参数 → sporc`，另一次 `sporc → 补参数 → spict → 换 jabba`。
   用户刚回答了 sporc 的问题，模型却换了。`_resumed` 只在「补上一轮问的参数」
   时生效，但规划器这一轮仍会派一次 data + selector。
2. **ss3 adapter 的模板年份窗口。** `forecast.ss` 的 `Bmark_years` 含 2037，
   超出数据窗口，自检不通过。这是 adapter 生成模板时的年份没跟着数据走，
   与选型无关，但会让「选对模型」之后的下一步仍失败。
3. **「指数是相对 CPUE」没有落到 `index_scale`。** rceattle 有这个参数、
   sporc 没有。现在这句话被丢掉（不再污染路径），但没有被用起来。
