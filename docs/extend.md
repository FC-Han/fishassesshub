# 加一个模型

这份文档只回答一件事：**想把这个库没有的模型接进来，要动哪些文件、按什么顺序、哪里会拦住你。**

先给结论：加一个模型有两种规模，差别在「它要不要吃用户的数据」。

| | 只复现官方示例（repro） | 能吃用户渔获 CSV（csv） |
|---|---|---|
| 典型例子 | 绝大多数评估模型 | `spict` `dbsra` `cmsy` `ss3` `aspic` |
| 要写的代码 | 一个复现脚本 | 一个适配器 + 一个插件文件 |
| 要改的核心文件 | **零** | **零** |
| 工作量 | 半天到一天（摸清官方示例最费时） | 一两天（适配器契约最费时） |
| 它能给用户什么 | 证明「本库跑得通这个模型」 | 对你这份数据给出结论 |

两条路都不需要改 `assess.py`。2026-12-01 之前需要——那时 `CSV_MODELS` 是个字面集合，
`execute()` 里五连 `if`，加第六个模型要改三处、漏一处不报错只静默不一致。
现在模型自己声明自己，主程序只查表。

---

## 0. 一条命令把骨架铺好

```bash
# 只复现官方示例
python tools/new_model.py mymodel --name "My Model" --name-zh "我的模型" \
    --family surplus_production --engine "R + TMB" --kind repro

# 能吃用户渔获 CSV
python tools/new_model.py mymodel --kind csv --needs catch_series,abundance_index
```

它会：

1. 写 `models/mymodel/model.yaml` —— 深描层档案
2. 写 `models/mymodel/validation.yaml` —— 验证计划（一条 `pending` 的官方示例检查）
3. 写 `models/mymodel/reference/run_mymodel_example.py` 或 `models/mymodel/csv_model.py` —— 入口骨架
4. 往 `registry/models.yaml` 的 `models:` 列表插一条登记
5. 往 `library/selection/profiles/<family>.yaml` 插一份占位档案（13 个问题全 `not_supported`）
6. 跑一遍 `tools/check_registry.py`，把还差什么列出来

`--dry-run` 只看它打算写什么。`--family` 决定档案进哪一册（对应关系见
`tools/new_model.py` 的 `FAMILY_PROFILE`）。

**关于「占位」的两个选择，都是有意的：**

- 状态一律写「没跑过」：`execution_status: not_tested`、`license_status: unknown`、
  `source_status: unverified`。脚手架不知道的事就不写。
- csv 插件 `ready=False`。它不进 `CSV_MODELS`，选型器不会推荐它。
  一个只会返回「尚未实现」的入口如果能被选中，用户看到的是**「这个模型坏了」**，
  而不是「还没接完」——这两句话对信任的伤害完全不同。

所以：**新加的模型不会立刻出现在任何推荐里。** 要它被推荐，先有实测证据。

---

## 1. 路径 A：只有官方示例（repro）

### 1.1 填来源与版本

`models/mymodel/model.yaml`：

```yaml
sources:
  repo: "https://github.com/xxx/yyy"        # 官方组织或作者本人名下
  docs: "https://..."                        # 官方文档或手册
  website: null
  license_evidence: "library/licenses.yaml#mymodel"

version_pin:
  package_version: "1.2.3"
  commit: "0c750002a4f8..."                  # 只要声明跑通过就必须有值
  accessed_on: "2026-12-01"
```

`source_status` 从 `unverified` 改成 `verified` 的条件只有一个：**你实际访问过那个地址，
且它确实是官方入口**。核不到就留 `null`、保持 `unverified`——写一个猜的 URL 比留空坏得多，
因为下一个人会以为有人核过。

许可要单独在 `library/licenses.yaml` 里加一条，`license_status` 才有依据可挂。
`license_status: clear` 必须有 `license_evidence`，否则 `check_registry` 直接报错。

### 1.2 写复现脚本

`models/mymodel/reference/run_mymodel_example.py`（或 `.R`）。规矩就四条：

1. **只用官方发布的示例数据。** 不接受自造数据；仓库内放不下就写清楚下载方式。
2. **随机性必须固定种子**，且种子走参数，不藏在代码里。
3. **产物落 JSON**，字段名就是报告里要引用的名字。
4. **跑不通就让它跑不通。** 不要 catch 掉异常换个「差不多」的数交差——
   这个库最怕的不是跑不出来的模型，是跑出来了但数不对的模型。

### 1.3 把状态一起推进

跑通之后，**三处必须同时改**：

```
registry/models.yaml        execution_status: runs_example
                            validation_status: l1_software_repro
models/mymodel/model.yaml   同上两行（check_registry 会逐字比对）
models/mymodel/validation.yaml
                            overall_status: l1_software_repro
                            那条 official_example 检查 status: pass + evidence: <产物路径>
```

还可以把实测值填进 `validation.yaml` 的 `reference_example.expected`——
那才是「一致」的定义：不写期望值，「跑通了」就等于「进程没崩」，什么也证明不了。

执行契约（`registry/executables.yaml`）这时候加：

```yaml
  - model_id: mymodel
    kind: script
    entry: "models/mymodel/reference/run_mymodel_example.py"
    data_input: []
    repro_only: true
    pool: manual
```

---

## 2. 路径 B：能吃用户数据（csv）

这条路多两样东西：**适配器**和**插件**。两者分工严格：

- 适配器（`adapters/mymodel_adapter.py`）：怎么跑一个外部程序 / 包，怎么把产物读成结构化结果。
  契约见 `adapters/script_adapter.py` 与 `core/assessment_adapter.py` 的基类。
- 插件（`models/mymodel/csv_model.py`）：这份数据能不能喂给它、怎么把命令行参数拼成输入。

### 2.1 插件契约（三条，不多）

```python
def run(bundle: data_probe.DataBundle, opts: argparse.Namespace) -> dict[str, Any]:
```

1. **签名固定。** `opts` 是 `assess.py` 的 argparse 命名空间，只读，不许改。
2. **不许抛异常，只许返回。** 输入不满足就返回
   `{"status": "skipped", "model_id": ..., "reason": "缺什么，怎么补"}`。
   一个模型吃不下这份数据，不该把整批评估拖断。
3. **不许自己解析数据。** 数据由 `core.data_probe` 读完再交给你。两套列名判据迟早打架，
   而且「哪个文件是渔获」这种判断已经在 `agent/scout.py` 里做过一次了。

骨架里已经写好了 `register(...)` 的位置。把 `ready=False` 改成 `True` 之前，
它不会进 `CSV_MODELS`——这是最后一道闸。

### 2.2 `required_items` 用选型词表

`required_items=("catch_series", "abundance_index")` 里的 id 来自
`library/selection/dimensions.yaml` 的 `data_items`，**不是自造的词**。

理由：选型器说「这份数据有 catch_series」，插件也说 `required_items=("catch_series",)`，
两边才对得上。各写各的会出现「选型推荐了、执行说缺数据」这种自相矛盾的报告。

### 2.3 最后加执行契约

```yaml
  - model_id: mymodel
    kind: adapter
    entry: "models/mymodel/csv_model.py"
    data_input: ["catch_series", "abundance_index"]
    repro_only: false
    pool: auto          # 想让它进自动调度就写 auto
```

`pool: auto` 意味着**智能体会自己选它跑你的数据**。只在它确实适合自动跑时才写。

---

## 3. 五本账，谁跟谁必须同答

| 文件 | 回答什么 | 谁在读 |
|---|---|---|
| `registry/models.yaml` | 这个模型是什么、到哪一步 | 智能体、网页、知识库 |
| `models/<id>/model.yaml` | 同上，深描层（含失败模式、已知限制） | 复核的人 |
| `models/<id>/validation.yaml` | 凭什么说它可信 | 复核的人、`kb.py` |
| `library/selection/profiles/*.yaml` | 它能回答什么问题、要什么数据 | 选型器（**唯一来源**） |
| `registry/executables.yaml` | 怎么跑、吃什么数据、能不能自动调度 | 适配器调度、网页 |

前两本的 `batch / source_status / license_status / documentation_status /
execution_status / validation_status / agent_ready` 七个字段**必须逐字相同**，
`check_registry` 会比对。看起来啰嗦，但两份拷贝一旦漂移，「这个模型到哪一步了」
就取决于你打开哪份文件——对下游智能体来说，这种不确定比字段缺失危险得多。

---

## 4. 自检与常见错误

```bash
python tools/check_registry.py          # schema、词表、跨文件一致性、证据存在性
python tools/license_audit.py check     # 许可台账与 registry 是否一致
python tools/kb.py --audit              # 选型档案与注册表是否覆盖一致
python -m unittest discover -s tests    # 全部单测
```

真的踩过的坑，按「症状 → 原因」排：

| 症状 | 原因 |
|---|---|
| `expected <block end>, but found '-'` | 插入的 YAML 块缩进和同列表已有条目不一致。`new_model.py` 写完会重新解析一遍，解析不过就回滚——这条就是它拦下来的 |
| 注册表里找不到新模型，但文件里明明有 | 块被插到了 `models:` 之后的另一个列表里（`candidate_watchlist:`）。必须插在 `models:` 列表末尾，不是文件末尾 |
| 网页说能跑，命令行报 argparse 错 | 某一层还在复述「哪些模型能吃 CSV」。现在只有一处：`core.csv_registry.ids()`。发现第二处就删掉它 |
| 报告写着 B/Bmsy，但它跑的是包内示例 | `execution_status` 写了 `runs_example` 而 `data_input` 为空。catalog 会把它算成 `repro_only`，报告必须标注「软件复现」 |
| `check_registry` 崩在一段 traceback | 那是校验器自己的 bug，不是你的。请修校验器（历史上真有过：模型包存在但注册表没登记时 `reg.get` 会 AttributeError） |

---

## 5. 这个设计不做什么

- **不动态加载任意代码。** 插件来自 `models/*/csv_model.py`，是仓库内的文件，跟其它代码一样过 review。
  不是为了跑第三方脚本设计的。
- **不让 LLM 决定「哪个模型能跑」。** 可用性由注册表与插件共同回答，是可枚举的事实，
  不是生成出来的判断。
- **不为「先把数量做上去」开绿灯。** 一个条目从 `not_tested` 走到 `runs_example`
  必须有产物、有脚本、有期望值。凑数进来的条目会让整张表失去可读性——
  2026-12-01 把 11 条永远跑不了的条目移进 `registry/archive/dropped.yaml`，就是这条的代价。
