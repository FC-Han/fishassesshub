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

# 官方文档入口已实测可达，一步写进台账（不给 --docs-verified 会被拒）
python tools/new_model.py mymodel --docs "https://…/manual" --docs-verified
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

**关于「占位」的三个选择，都是有意的：**

- 状态一律写「没跑过」：`execution_status: not_tested`、`license_status: unknown`、
  `source_status: unverified`。脚手架不知道的事就不写。
- 唯一的例外是文档入口：`--docs` 必须配 `--docs-verified` 才收（纪律一：
  `unverified` 的条目不许带任何 URL）。给了这一对就同时写 `source_status: verified`
  与 `version_pin.accessed_on`，并落 `docs_read: false`——**入口找到不等于正文读过**。
  真读完、能引用了，删掉那一行才算「读过」。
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
  docs: "https://..."                        # 官方文档；随包分发的就写相对路径
  docs_read: false                           # 只在「有入口但正文没读」时写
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

`docs` 这一格只放**定位**，不放**状态**：

- 手册是随包分发的（PDF、R 包里的 vignette），直接写仓库内相对路径，例如
  `models/cmsypp/reference/CMSYUserGuideMarch2021.pdf`。别为了凑成 URI 编一个
  `file:` 前缀，也别指 `external/`——那目录在 `.gitignore` 里，换台机器路径就断，
  而台账照样绿灯。
- 入口找到了、正文没读，另写 `docs_read: false`。**省略即视为读过。** 标了 false 之后，
  任何「文档里说…」的引用都不成立，只能写「入口在此，内容待核」。
- 不要把状态混进 `docs` 字符串（`https://…（未通读）`、`xxx.pdf（随包分发）`）：
  `format: uri-reference` 会直接拒绝。这不是格式洁癖——机器读不懂那句中文，
  人扫一眼却会当成「已核」，两种读者得到两个结论。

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

### 2.4 路径 C：脚本模型怎么吃用户数据（`data_entry`）

上面两条路都假设「输入就是渔获 CSV」。但本库 32 条里大多数是 **R 包 / 官方脚本**，
它们要的输入各不相同：体长频率、年龄组成、SS3 模型目录、物种名。
`assess.py` 的 catch/index bundle 表达不了这些格式，硬塞进去只会逼着脚本去猜。

所以给脚本模型另开一个入口，manifest 里写 `data_entry`：

```yaml
  - model_id: lbb
    kind: script
    entry: models/lbb/reference/run_lbb_example.R     # 默认入口：跑官方示例
    arg_style: outdir
    data_input: []                                     # 示例入口不吃数据
    repro_only: true
    data_entry:                                        # ← 用户数据入口
      script: models/lbb/reference/run_lbb_from_csv.R
      arg_style: csv_plus_outdir                       # <输入.csv> <输出目录> [--k=v …]
      report: lbb_report.json
      data_input: [length_composition]
      columns: [year, length, count]                   # 写给人看：它要什么列
```

调度时：**给了用户数据就走 `data_entry`，没给仍走 `entry` 跑示例**。
两个入口共用同一份算法，只有「数据从哪来」不同。

驱动的三条纪律：

1. **脚本自己读数据、自己装配模型输入。** 不要让 python 侧替它拼模型格式——
   那等于把「LBB 的 ID 表有 20 列」这种知识复制到两个地方，改一处忘一处。
   `arg_style: csv_plus_outdir` 只负责把「用户 CSV 路径 + 输出目录」传进去，
   额外的开关用 `--key=value`（`_run_via_script` 统一按这个形式拼）。
2. **在报告里写 `headline`。** 形如
   `[{"label": "B/Bmsy", "label_zh": "状态比值", "value": 0.4, "lo": 0.21, "hi": 0.56}]`。
   不写的话上层只能把整个 JSON 扁平化，`stock`、`unit_in`、`n_records` 这些元信息
   会跟结论量一起摆到第一屏。写了就以后者为准。
3. **失败也要写一份报告再退出。** 退出码非 0 时上层只看到「以退出码 1 结束」，
   而真正的原因（缺列、年份不可用、参数越界）都在 stdout 里，没人读得到。

两个踩过的坑，接新模型前先看：

- **单位换算必须显式记录。** LBB 的长度频率表要求 mm、ID 表要求 cm。用户给 cm 时脚本
  乘 10，同时把 `unit_in` / `converted_to_mm` 写进报告。搞反了 Linf 会差 10 倍，
  而模型照样「跑出结果」——这种错只能靠报告里的记录被人看出来。
- **参数别用空格传。** `--index path` 会被多数驱动脚本的 `grep("^--index=")` 漏掉，
  脚本拿不到值就报「缺指数」，看起来像数据问题。统一 `--index=path`。
- **输入不一定叫 catch / data_dir。** ADMB 与 CASAL2 这一族（asap / amak / gmacs /
  casal）吃的是模型自己的输入文件，脚本里的旗标也各叫各的（`--dat` / `--dir` /
  `--model-dir`）。这时在 `data_entry` 里写 `input_arg`，由 `_run_via_script`
  把用户路径拼成 `--dat=<绝对路径>` 送进去：

  ```yaml
  data_entry:
    script: models/asap/reference/run_asap_example.py
    arg_style: outdir
    input_kind: path            # file / directory / path（单文件或目录都行）
    input_arg: --dat            # 用户路径走这个旗标
    result_kind: stock_assessment
  ```

  两条通道（`prefix_outdir` 的位置参数 / `input_arg` 的旗标）至少要有一条，
  否则目录会被静默丢掉，脚本退回跑自己的示例——`tests/test_script_data_entry.py`
  钉着这条。另外别忘在 `shaper.FIT_TABLE` 里登记形态；目录类的用
  `markers: [gmacs.dat]` 说明「哪些关键文件算这个模型的输入」，匹配不上就不给。


自检：`python -m unittest tests.test_script_data_entry`。
它会检查每个 `data_entry.script` 是否存在、`arg_style` 是否合法、`data_input` 是否为空，
以及「`csv_capable()` 里列出的 adapter 是否真在 `assess.py` 的 CSV 入口里」——
最后这条防的是「台账说能跑、实际返回 skipped」。

#### 2.4.1 让网页也能调用：`param_ui` + `input_kind`

只写 `data_entry` 还不够。命令行能跑 ≠ 网页能跑，中间差两样东西：

```yaml
    data_entry:
      script: models/lbspr/reference/run_lbsp_from_csv.py
      arg_style: csv_plus_outdir
      input_kind: directory        # 输入是「一整个目录」（SS3 输出 / ICES .dat 集）
      param_ui:                    # 必填项与单位：前端照着画、后端照着校验
        - {arg: --linf, zh: 渐近体长 Linf, unit: 同体长单位, type: number, example: 100, required: true}
        - {arg: --mk,   zh: M/K 比,                          type: number, example: 1.5, required: true}
        - {arg: --unit, zh: 体长单位, type: choice, choices: [cm, mm], example: cm}
```

- **`param_ui` 是唯一一份参数声明。** 前端用它渲染输入框，`tools.required_params()`
  用它判「缺什么」，`allowed_params()` 用它扩展白名单。写在这一处，三处自动一致；
  另抄一份的下场是「表单画了、填了、被白名单丢了」——报告里用的是脚本默认值，
  而报告本身看不出这一点。
- **`required: true` 要有理由。** 只标「不给就一定错」的。给 Linf 一个默认值等于
  替用户假设一个种群，SPR 会随它明显移动；这类参数宁可拦住，也不许兜底。
- **`input_kind: directory`** 影响三处：接待层把目录直接交给模型（而不是进去找
  catch.csv）、`Runner.execute` 把路径放进 `data_dir` 而不是 `catch`、
  前端提示「用数据文件夹，不用选文件」。
- **`query_args`**（如 fishbase 的 `species`）用于「输入是一个查询串」的模型，
  同样要配 `param_ui` 与 `required: true`——否则脚本会静默退回它自带的示例物种。

自检：`python -m unittest tests.test_frontend_entry`。四条关键断言：

1. 点名体长模型 + 体长表 → 走 `run_one`，**不进渔获体检、不做 `year,catch` 改写**；
2. 模型参数能一路到执行器（不是被接待层收走）；
3. 目录类模型拿到 `data_dir`，渔获 CSV 模型拿不到；
4. `param_ui` 里的每个字段都在执行层白名单里。

### 2.5 路径 D：已经有 adapter 的模型，怎么接入口

`lbspr` / `rpath` / `sam` / `wham` 这四条一度是「适配器已就绪，入口待接」：
`adapters/*_adapter.py` 写好了、校验规则成套、L2 也过了，但 `assess.py` 的
CSV 入口只认渔获+指数，不认它们的输入形态，于是能力清单上看着有、真调返回 skipped。

接法不是改 `assess.py`，而是给它们也加 `data_entry`——`kind` 仍写 `adapter`：

```yaml
  - model_id: sam
    kind: adapter
    entry: adapters/sam_adapter.py
    data_input: [catch_at_age, age_composition, abundance_index]
    repro_only: false
    input_kind: directory            # 吃目录，不是单张表
    data_entry:
      script: models/sam/reference/run_sam_from_dat.py
      arg_style: prefix_outdir       # <输入目录> <输出目录>
      report: sam_report.json
      data_input: [catch_at_age, age_composition]
      data_zh: "ICES .dat 文件集（cn/cw/lf/sw/mo/nm/pf/pm/vb/survey）"
      optional_args: [--fbar-lo, --fbar-hi, --cor-flag, --stock]
```

调度层按「有没有给用户数据」分流：给了数据且 `data_entry.script` 存在 → 走驱动脚本；
没给 → 仍走 `assess.py`。分流条件写在 `agent/tools.py: run()` 里，一句就够：

```python
if ex.get("kind") == "adapter" and not (de.get("script") and (catch or index or data_dir)):
    return _run_via_cli(...)      # 没数据：走原来的 CSV 入口
return _run_via_script(...)       # 有数据：走驱动脚本
```

四条纪律：

1. **不替模型发明中间格式。** `sam` 要一整套 ICES `.dat`、`wham` 要 ASAP3 `.dat`、
   `rpath` 要 Ecopath 规格。给它们造一套「CSV → .dat」的翻译层，等于让人在两处维护
   同一份含义；而**转换错时它们不会报错**——sam 会把缺项当成「没有这条 fleet」，
   照常收敛，给出少了几路数据的评估。让用户交原生输入，是唯一不会静默失真的路径。
2. **`optional_args` 必须写全。** 这是脚本参数的白名单来源。
   本轮的真实 bug：`lbb` 声明了 `--linf` / `--years`，但 `_run_via_script` 只按
   `ASSESS_FLAGS`（assess.py 的 argparse 名单）过滤，用户给的 `--linf=23` 被**静默丢弃**，
   脚本改用自己估的 Linf 照常跑完——产出一份「看着正常、其实是另一组参数」的报告。
   现在白名单 = `ASSESS_FLAGS` ∪ 本模型 `data_entry.optional_args`。
3. **`result_kind` 只在模型真的不是资源评估时才写。** `rpath` 声明
   `ecosystem_model`：它是稳态质量平衡，没有 B/Bmsy、没有时间维度。
   不写就会按默认值标成「资源评估」，系统总生物量会被当成单种群资源量引用。
4. **能不能算，先问网格。** `lbspr` 本轮踩了两次「跑成功但算错」：
   只用观测到的体长档建网格 → SPR 0.68（官方 0.44）；网格截到 Linf → 0.54。
   完整网格 `[0, max(最大观测, Linf·(1+3·CVLinf))]` 才对，且逐年与官方参考值逐位一致
   （`0.437238776510891`）。这类错不会报错，只能靠「先钉死约定再跑」防住。

驱动脚本的公共簿记（参数解析、报告落盘、失败也要留产物）抽在
`core/entry_driver.py`，新写一个 `run_*_from_*.py` 直接复用，别各抄一份。

两种不那么像「CSV 进、JSON 出」的入口，也在这套机制里：

- **输入是「逐年平均体长」而不是频率矩阵**（`mlz`）。同一份渔业报表，有的给
  体长频率、有的只给逐年平均体长；后者 LBB/LBSPR 都吃不了。`mlz` 的
  `data_entry` 声明 `columns: [year, mean_length, sample_size, cpue]`，
  缺的 Linf/K/t0/M 用 `optional_args` 走参数——**缺了就直接拒绝**，不填默认值。
- **输入是一个查询串**（`fishbase_fishlife` 要物种名）。这类不伪造文件，
  在 `data_entry` 里写 `query_args: [species]`：

  ```yaml
      data_entry:
        script: models/fishbase_fishlife/reference/run_fishbase_example.R
        arg_style: outdir          # 位置参数只有输出目录，物种名走 --species=
        query_args: [species]
        optional_args: [--species]
        result_kind: data_query    # 产物是「可当先验的参数」，不是资源状态
  ```

  三个连带改动缺一不可，少一个都会静默退回示例：
  1. `_argv` 的**所有**风格都要拼 `extra_args`（原先只有 `csv_plus_outdir` 拼，
     其余风格把它丢了 → `--species=` 永远送不到，脚本返回默认的 Gadus morhua）；
  2. `given` 的判定要包含查询串，否则会被判成「没给数据」而拒绝；
  3. `ScriptAdapter.run()` 的入口切换条件要认 `extra_args`，否则永远走示例入口。

自检：`tests/test_script_data_entry.py` 里的
`test_previously_unwired_adapters_now_take_user_data`（不能回到「待接」）、
`test_allowed_params_include_declared_optional_args`（不许再静默丢参数）、
`test_directory_entries_use_prefix_outdir`（吃目录的必须用 `prefix_outdir`）。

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
