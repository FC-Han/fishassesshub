# 多智能体层

一句话：**说人话 + 给数据 → 体检 → 选模型 → 跑 → 出报表**，每一步都能复核。

```bash
python -m agent.chat                            # 交互
python -m agent.chat "支持哪些模型"              # 单问
python -m agent.chat --catch c.csv "看看状态"    # 带数据
python -m agent.chat --serve --port 8765        # 网页
```

## 为什么要分成五个角色

单个大模型「演」五个角色也能跑通演示，但出错时你分不清是哪一步想歪了。
这里每个角色都有确定性实现，LLM 只是可选增强，且**不允许产生任何数字**：

| 角色 | 干什么 | 不能干什么 |
|---|---|---|
| 接待 Intake | 把人话转成参数（问题 id、模型名、恢复力档…） | 不猜数据、不选模型 |
| 数据管家 DataSteward | 体检 CSV，列缺什么 | 不替用户补值、不猜年份 |
| 选型 Selector | 按数据挑模型，说清排除理由 | 不因为「想让它跑」而放宽条件 |
| 执行 Runner | 调 adapter / 脚本，取报告 | 不改模型输出 |
| 汇报 Reporter | 组措辞、写 HTML | 不产生新数字 |

## 三个必须守住的界线

**1. `ok` 与 `usable` 是两件事**

```
ok=true  usable=true   跑通且诊断通过 → 数可以引用
ok=true  usable=false  跑通但诊断不合格 → 数不能引用，只是「模型产出了东西」
ok=false              没跑起来
```

这不是洁癖。实测踩过：aspic 在一份示例数据上 `error code=31`、index R²=−0.066、
contrast=0.0004、参数贴边，四项诊断全不过，流程却报「成功」并列出 `B/Bmsy=1.999`。
那个数没有任何意义，但排版上完全像一条结论。现在诊断不过时**整块不摆数**。

**2. `repro_only` 模型不接受用户数据**

29 个跑通的模型里只有 5 个能吃「渔获 CSV」，其余 20 个跑的是包内示例数据。
把后者说成「能分析你的数据」，产出的每个数都是假的。这类请求直接拒绝并说明原因，
不静默忽略。

**3. 缺先验就问你，不替你猜**

只有渔获、没有指数时，CMSY 缺的只是一个恢复力档位。这时不该说「做不了」，
也不该拿默认值顶上——默认值会一路传进结论，而用户永远不知道自己没提供这项信息。
所以：报「只差一项」，等你一句话。

「恢复力低」和「恢复力很低」是两个档（Low / Very low）。副词不能写成可选，
否则所有「恢复力低」都会升格成 Very low，r 被系统性压低。

## 能力口径只有一个真相源

「目录说能吃 CSV 的模型」必须等于「真能调起的模型」。两者一旦分家，
会出现最难受的一种 bug：两处都「有依据」，唯独跟事实不符。

```python
tools.csv_capable()        # 从 assess.py 的 CSV_MODELS 推导，不手写
tools.other_data_capable() # 体长组成 / SS3 目录 / 生态配置
```

`tests/test_agent.py` 里守着这条：`csv_capable ⊆ schedulable`，两个口径不重叠。

## 结构

```
agent/
  contracts.py     角色间传什么（Ask / DataReport / Choice / Outcome / Turn）
  tools.py         确定性工具（catalog / probe / select / run）
  llm.py           可选 LLM，没 key 时整条链路照常工作
  orchestrator.py  五个角色 + 编排 + 会话记忆
  report_writer.py HTML 报表
  chat.py          CLI + HTTP
  static/chat.html 网页端
```

模型怎么被调用由 `registry/executables.yaml` 决定，不在这里写死。
那份清单记录每个模型的入口脚本、参数形态（`outdir` / `cwd` / `prefix_outdir`）、
产物文件名、是否吃用户数据。

## 没有 LLM 也能用

本机当前没有任何可用的 API key，规则引擎是主路径。配置了就用（`config/llm.json`
或 `FISHASSESS_LLM_*` 环境变量），LLM 只负责理解口语和组织措辞。

这样设计不是保守，是必要：一个「没 key 就退化成聊天玩具」的 agent，
在真实环境里等于不存在。
