# 年龄组成表：能力早就有，只是没人接

日期：2026-12-06　对象：`agent/preprocess.py`、`agent/agents/runtime.py`、`agent/tools.py`

上一轮把「不规则渔获/指数表」接上了自动整理，并写下一条判断：
年龄组成表**先不接**，理由是「它在不同模型里的形态不同（长表/年龄矩阵），
整理错方向比不整理更糟，得先按模型声明分流」。

这一轮核对发现这条理由站不住，而且代价比预想的大。

## 一、理由为什么不成立

1. 吃组成表的两个脚本声明的是同一个东西：`year, age, n`
   （`models/rceattle/reference/run_rceattle_from_csv.R`、
   `models/sporc/reference/run_sporc_from_csv.R` 第 9 行注释与 `pick()` 都是这套）。
   没有「形态不同」这回事。
2. `preprocess.py` 里 `role="age"` 的分支**早就写好了**：`AGE_ALIASES`、
   `COUNT_ALIASES`、`_age_long`（宽表转长表）、按年份+年龄排序、
   「同一年多年龄不算重复」的例外、`_selfcheck` 的产物复核，一应俱全。
3. 唯一没做的是 `AgentRuntime._normalize` 里那个循环：

```python
for role in ("catch", "index"):     # comp 从来不在里面
```

于是「有能力、没接上」的老毛病又出现一次。这和 `.kv_map` 漏一行、
`_HEADER_NOISE` 定义了不用、`files["attach"]` 与 `files["comp"]` 两条路不一致
是同一类：**声明与实现之间断了一节，而且断的地方不报错**。

## 二、代价有多大（实测，不是估计）

同一份数据（`out/selftest`），只差一张整理好的组成表：

| | 组合 | 末期耗竭率 | 可用 |
|---|---|---|---|
| 无组成 | FishedNonEquilibrium | 0.209 | 否 |
| 无组成 | OffsetEquilibrium | 0.221 | 否 |
| 无组成 | NonEquilibrium | 0.299 | 否 |
| 有组成 | FishedNonEquilibrium | 0.232 | **是** |
| 有组成 | OffsetEquilibrium | 0.227 | 否（21 个 F 贴界） |
| 有组成 | NonEquilibrium | — | 否（未收敛） |

无组成时三条 `why_not` 的第一句都是同一句：

> 没有提供年龄组成：选择性只能固定成假设曲线，同期渔获与资源量分不开。

给了组成表之后，FishedNonEquilibrium 的 `why_not` 为空、`usable=true`。
也就是说：**用户手里那张表，是「能引用」与「不能引用」的分界**，
而系统以前把它扔掉了（`_normalize` 不处理 → 原脏表进 R → `pick()` 找不到列
→ `if (!nrow(comp_tab)) comp_tab <- NULL` 静默退回「没有组成」）。

### 但它没有让点估计更准

给了组成表，末期耗竭率还是 0.232，与真值 0.127 仍差 82%。
这不是没修好，是两件不同的事：

- `--selftest=8`（OM=EM 闭环）早就测过：8 次重估 0.159–0.320，均值偏离 −1.9%，
  单次跨度 71%。估计器没有系统偏，这份数据的精度就是 ±71%。
- 组成表解决的是**识别性**（选择性可估 → 渔获与资源量能分开），
  不是**分辨率**（±71%）。后者只能靠更多/更准的数据。

所以措辞要严格：组成表让结论**从不可引用变成可引用**，没有让数字更接近真值。

## 三、连带发现的两个断点

### 1. `_run_via_cli` 一个文件参数都不带

`tools.run(comp=...)` 收下了，`_run_via_script` 也拼了 `--comp`，
但走 `assess.py` 命令行的模型（ss3 这类 `kind: adapter` 且无 `data_entry` 的）
走的是另一个函数，那个函数只拼 `--catch / --index`：

```python
argv = [... "--catch", str(catch), "--model", model_id, ...]
if index: argv += ["--index", str(index)]
# comp 从来没有出现在这里
```

实测症状：ss3 拿到整理好的组成表，入口照样报「它缺：年龄组成」。
用户看到的是「我给了，你说我没给」。修法是拼 `--age-csv`（`assess.py` 的正式参数，
它同时把 `have["age_composition"]` 置上，选型器才知道这份数据撑得起年龄结构模型）。

修完实测：ss3 从「缺年龄组成跑不了」变成「跑完，诊断判不可用」（80 秒）。

### 2. argparse 的报错写在 stderr，而错误信息只读 stdout

`_run_via_cli` 失败时的取值是 `(proc.stdout or "").strip().splitlines()[-6:]`。
argparse 的红字全在 stderr，于是用户看到的是：

```
退出码 2:
```

后面一片空白——一次真实的参数写错（把 int 型 `--agemat` 传成 `4.5`），
被呈现成一次不明原因的崩溃。现在两个流都读，并优先挑出含 `error:` 的那一行：

```
退出码 2: assess.py: error: argument --agemat: invalid int value: '4.5'
```

## 四、改了哪四处

1. `agent/agents/runtime.py::_normalize`：循环改成 `(key, src, role)` 三元组，
   加上 `comp → role="age"`。附理由写在代码里，免得下次又被当成「待补的 TODO」。
2. `agent/preprocess.py::model_ready`：`role="age"` 不走 `data_probe`——
   那两套检查是给「年份-数值」序列用的（缺渔获会报 `E_NO_CATCH`），
   拿它判组成表会把健康的表也判不合格，于是每次重写一遍。
   组成表只问模型真正在意的事：表头有没有 `year / age` 和一个数量列。
3. `agent/agents/runtime.py::_execute`：`comp` 取「整理产物优先于原附件」。
   原来是 `attach[0]` 优先，等于整理完又用回脏表。
4. `agent/tools.py::_run_via_cli`：接 `comp` 拼 `--age-csv`（params 里已有则跳过，
   不拼两次）；失败信息合并 stdout/stderr 并优先取含 `error:` 的行。

测试：`tests/test_agent_runtime_guards.py` 新增 3 项（脏表被整理、标准表不动、
宽表明确报缺什么）；`tests/test_param_wiring.py` 新增 3 项（`--age-csv` 送到、
不重复拼、stderr 也当原因）。

## 五、还没做的

1. **选型把「总量渔获 + 年龄组成」认成 `catch_at_age`。** 给了组成表之后，
   数据形态被判成 `catch_at_age`，于是选 ss3——而 ss3 要的是「逐年逐龄渔获」，
   不是「总量渔获 + 组成」。实测两轮都落到 ss3 再失败。
   这是**形态定义**的问题：`catch_series + age_composition` 不等于 `catch_at_age`。
2. **`agemat` 类型与生物值冲突。** `assess.py` 里 `--agemat` 是 `int`，
   而成熟年龄 4.5 龄是常见值（rceattle 的 `a50_mat` 就写 4.5）。
   走 CLI 的模型没有 `param_ui`，参数智能体不知道这条约束，只能撞上去再退回。
   现在至少撞了能看见原因；更好的做法是按 argparse 的类型在拼参前校验一次，
   给出「这里要整数，你给了 4.5」而不是让 argparse 去拒绝。
3. **宽表（年份为行、年龄为列）不支持自动转换。** 现在明确报「需要年龄+数量两列」，
   不静默。年鉴导出的组成表常是宽表，要做就得先定「列头是年龄还是年龄组」。
