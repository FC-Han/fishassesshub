# 多智能体层

一句话：**说人话 + 给一个文件夹 → 自己找数据 → 体检 → 选模型 → 跑 → 出报表**，每一步都能复核。

```bash
python -m agent.chat                                   # 交互
python -m agent.chat "支持哪些模型"                     # 单问
python -m agent.chat --catch c.csv "看看状态"           # 带文件
python -m agent.chat --data-dir "D:\项目\蓝鳕" "看看状态"  # 只给文件夹，它自己找
python -m agent.chat --serve --port 8765               # 网页（http://127.0.0.1:8765）
python -m agent.chat --llm-check                       # 实测大模型连通性
python -m agent.chat --trace                           # 查最近几轮留痕
```

## 为什么分成角色，而不是一个大模型演六个

单个大模型「演」也能跑通演示，但出错时你分不清是哪一步想歪了。
这里每个角色都有确定性实现，LLM 只是可选增强，且**不允许产生任何数字**：

| 角色 | 干什么 | 不能干什么 |
|---|---|---|
| 接待 Intake | 把人话转成参数（问题 id、模型名、目录、恢复力档…） | 不猜数据、不选模型 |
| 数据侦察 DataScout | 扫目录，按表头判断哪张是渔获、哪张是指数 | 不改名、不移动、不按文件名想象内容 |
| 数据管家 DataSteward | 体检 CSV，列缺什么 | 不替用户补值、不猜年份 |
| 选型 Selector | 按数据挑模型，说清排除理由 | 不因为「想让它跑」而放宽条件 |
| 执行 Runner | 调 adapter / 脚本，取报告 | 不改模型输出 |
| 汇报 Reporter | 组措辞、写 HTML | 不产生新数字 |

## 数据侦察：给一个文件夹就够

真实情况不是 `catch.csv` + `index.csv`，是「我数据都在 `D:\项目\蓝鳕`，你自己看」，
里面可能混着「2023年渔获.xlsx」「cpue汇总.csv」「底拖调查.csv」「旧版/」。

`agent/scout.py` 做的事：递归扫（跳过 `.git` / `node_modules` / `external`）→
读每个文件前 96 KB → 找含 `year/年份/年度` 的表头行（跳过注释行）→
按列名判角色（`catch/landings/渔获/产量` vs `cpue/index/指数/丰度`）→
给出年份跨度、行数、缺年提示、表头预览。

判据不另写一套，直接复用 `core/data_probe` 的列别名表——否则
「侦察说这是渔获、体检说读不出 year」这种打架会变成最难查的 bug。

**三条纪律**：

1. **只读**。不改名、不移动、不删除、不往候选目录写东西。测试 `test_scan_is_read_only`
   比对扫描前后的字节与 mtime。
2. **只报看到的**。列名、行数、年份都是真读出来的；读不出来就写读不出来。
3. **拿不准就不猜**。分不清是渔获还是指数 → `timeseries` + 低分 + 写明原因；
   多个同样像渔获的文件 → **停下来问**，不挑一个看起来顺眼的顶上去。

第 3 条是刻意的：挑错会得到一份「看着合理但用错数据」的报告，比停下来问一句糟得多。
所以会出现这样的对话：

```
你：数据在 D:\项目\蓝鳕，看看资源状态

它：看了 D:\项目\蓝鳕：扫了 6 个文件。找到 6 个像数据的表。
    有 3 个文件都像渔获（catch.csv、ss3\catch.csv、catch_ices.csv）。
    我不替你挑——挑错会得到一份用错数据的报告。回一句「用 <上面某个路径>」就行。

你：用 catch_ices.csv

它：数据本身够用，cmsy 就能跑，但缺一项只有你能定的输入：恢复力档位…
```

也可以一句话说完：`--data-dir D:\蓝鳕 "用 catch_ices.csv，恢复力中等"`。
同名文件靠**相对路径**区分（`catch.csv` vs `ss3\catch.csv`），否则「用哪个」这句话没法说。

## 三条必须守住的界线

**1. `ok` 与 `usable` 是两件事**

```
ok=true  usable=true   跑通且诊断通过 → 数可以引用
ok=true  usable=false  跑通但诊断不合格 → 数不能引用，只是「模型产出了东西」
ok=false              没跑起来
```

实测踩过：aspic 在一份示例数据上 `error code=31`、index R²=−0.066、
contrast=0.0004、参数贴边，四项诊断全不过，流程却报「成功」并列出 `B/Bmsy=1.999`。
那个数没有任何意义，但排版上完全像一条结论。现在诊断不过时**整块不摆数**。

**2. `repro_only` 模型不接受用户数据**

32 个跑通的模型里只有 9 个能吃用户数据形态，其余跑的是包内示例。
把后者说成「能分析你的数据」，产出的每个数都是假的。这类请求直接拒绝并说明原因。

**3. 缺先验就问你，不替你猜**

只有渔获、没有指数时，CMSY 缺的只是一个恢复力档位。这时不该说「做不了」，
也不该拿默认值顶上——默认值会一路传进结论，而用户永远不知道自己没提供这项信息。

「恢复力低」和「恢复力很低」是两个档（Low / Very low）。副词不能写成可选，
否则所有「恢复力低」都会升格成 Very low，r 被系统性压低。

## 参数不串味

`assess.py` 只认一组固定的模型参数。`data_dir` 是给侦察角色的，如果留在
`ask.params` 里被透传，argparse 会以**退出码 2 退出、stdout 为空**——上层只看到
「退出码 2:」，看起来像模型跑失败，实际是参数没被认识。实测踩过一次。

两道防线，都锁在测试里：
- `orchestrator` 在解析后立刻把非评估参数清掉，并在 `steps` 里记一笔；
- `tools.ASSESS_FLAGS` 白名单在拼命令行时再挡一次。

## 能力口径只有一个真相源

「目录说能吃 CSV 的模型」必须等于「真能调起的模型」。两者一旦分家，
会出现最难受的一种 bug：两处都「有依据」，唯独跟事实不符。

```python
tools.csv_capable()        # 从 assess.py 的 CSV_MODELS 推导，不手写
tools.other_data_capable() # 体长组成 / SS3 目录 / 生态配置
```

`tests/test_agent.py` 里守着这条：`csv_capable ⊆ schedulable`，两个口径不重叠。

## 留痕：每个数都能追到出处

每轮对话（包括「为什么没跑」）都写一份 `agent/traces/*.json`：

```
用户原话 → 接待怎么理解的（含 confidence/rationale）→ 侦察看到哪些文件、为什么那样分类
→ 体检原始 findings → 选型选了谁、排除了谁 → 执行耗时/诊断 → 回复与报表路径
→ 这一轮 LLM 有没有参与、用的哪个模型
```

不记：api_key（任何形式、含片段）。测试 `test_no_credential_in_trace` 守着。

`python -m agent.chat --trace` 列最近几轮；网页上每轮卡片底部有「本轮追溯」。

## LLM：默认 DeepSeek，接不上就退回规则

```bash
set DEEPSEEK_API_KEY=sk-xxxx      # 推荐：凭据不落盘
python -m agent.chat --llm-check  # 真发一次请求，不是看配置对不对
```

也可以用 `config/llm.json`（已被 `.gitignore` 忽略），或 `key_file` 指向别处已有的
`.env` 而不复制凭据。换别家改 `base_url` / `model` 即可，任何 OpenAI 兼容接口都行。

**LLM 的边界只有两处，且都不产数字**：

| 位置 | 允许 | 不允许 |
|---|---|---|
| 接待 `Intake` | 规则没命中时把口语解析成 `{kind, model_id, question}` | 抽参数（参数只走正则，抽不到就空着） |
| 侦察 `scout.llm_rank` | 在**已扫出的文件名**里排序、标角色 | 新增文件名、编造列名或数值 |

没 key 时整条链路照常工作，只是「理解口语」和「候选排序」退回规则。
所有数字本来就由 `assess.py` 跑模型得出，所以结论不受影响。

这样设计不是保守，是必要：一个「没 key 就退化成聊天玩具」的 agent，
在真实环境里等于不存在。

## 结构

```
agent/
  contracts.py     角色间传什么（Ask / DataReport / Choice / Outcome / Turn）
  tools.py         确定性工具（catalog / probe / select / run）
  scout.py         目录侦察（只读，扫文件、判角色、给置信度）
  trace.py         留痕（每轮 JSON，可查询、不含凭据）
  llm.py           可选 LLM（DeepSeek 预设，无 key 时整条链路照常工作）
  orchestrator.py  六个角色 + 编排 + 会话记忆
  report_writer.py HTML 报表
  chat.py          CLI + HTTP + 追溯查询
  static/chat.html 网页端（对话、侦察卡片、步骤时间线）
  traces/          留痕产物（不入库）
```

模型怎么被调用由 `registry/executables.yaml` 决定，不在这里写死。
那份清单记录每个模型的入口脚本、参数形态（`outdir` / `cwd` / `prefix_outdir`）、
产物文件名、是否吃用户数据。
