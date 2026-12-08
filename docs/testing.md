# 测试：怎么跑，每个文件守一边

日期：2026-12-07

```bash
python -m unittest discover -s tests -p "test_*.py"
```

1209 条，约 10 分钟（实测 9.6–12 分钟，看机器负载）。含真跑 R/ADMB 模型的集成测试；
只跑纯逻辑部分用 `-k` 挑子模块会快很多。
其中 1 条是 `AGENT_E2E`，需要真 LLM 才跑，平时计为 skipped——所以 `pytest` 看到的是
`1209 passed / 1 skipped`。下面每个文件守一边：

- `tests/test_assess_cli.py` — **链路层**的六种静默走偏：年限按跨度算而非按观测算、缺失值被当 0、倒序没纠正、报告只服务一个模型、没值的地方印 0、运行目录用相对路径被拼两次
- `tests/test_explain.py` — **解释层**的四种「说得比算得还确定」：区间跨过 1.0 却给出方向判断、B/B0 被套上 B/Bmsy 的分级、先验驱动被说成数据满足、推导值没标成推导值
- `tests/test_wham_official.py` 等 — **模型层**的复现与上游比对
- `tests/test_agent_scan.py` — **旧编排层（--rules 模式）**：扫描只读（前后字节与 mtime 不变）、多个同分候选不自动挑、给侦察角色的 `data_dir` 不许透传给 `assess.py`、留痕里不许出现凭据
- `tests/test_agent_planner.py` — **计划层**：执行步不因「只出计划」被删、mark 不许新增步骤、
  没走到的步骤必须写明为什么
- `tests/test_agent_preprocess.py` — **预处理层**：GBK/千分位/倒序/xlsx 都要修对，
  同年多行必须拦下而不是求和，原文件字节不变
- `tests/test_agent_detail.py` — **追问层**：没跑过就直说、诊断没过不摆数、
  「跑一下 spict」不许被当成问参数
- `tests/test_agent_critic.py` — **纠错层**：诊断没过必须判 block、只跑示例不许说成资源状态、
  没执行模型时不许出「未发现问题」、区间跨一个数量级要点名、两轮结论方向相反要提示
- `tests/test_script_data_entry.py` — **接入层**：每个 `data_entry.script` 必须存在、
  `arg_style` 合法、`--key=value` 传参不丢；`csv_capable()` 里列出的 adapter
  必须真在 `assess.py` 的 CSV 入口里（防「台账说能跑、实际 skipped」）
- `tests/test_frontend_entry.py` — **网页入口层**：点名体长模型不许被渔获体检拦、
  模型参数要一路到执行器（不被接待层收走）、目录类模型拿到 `data_dir` 而渔获模型
  拿不到、`param_ui` 里每个字段都必须在执行层白名单里
- `tests/test_csv_plugins.py` — **扩展层**：插件放进去就会被发现、占位插件不进调度、
  一个插件写崩不连累其余模型、脚手架插 YAML 要插对列表（插错回滚而不是留半截）
- `tests/test_drop_decision.py`、`tests/test_kb_display.py` — **台账层**：放弃一个模型必须留下理由与重启条件（且双向绑死，理由不许挂在别的状态上）；知识库那四张展示表必须覆盖全部分桶，档位表各列之和要等于该档总数
- `tests/test_doc_counts.py` — **文档层**：`TODO.md` / `ROADMAP.md` 里的「通过/待办/未通过」必须等于台账重算的结果；A1 点名的待办、A2 点名的欠账必须**恰好**覆盖（不多不少）；「4 项 fail 是结论」这句话本身也要被台账支撑。它防的是最没人管的一类走偏：**代码没变、文档里的数字过期了**，于是读者对「还缺多少」的印象是错的。刻意不查按日期定格的历史快照（`v0.1-status.md`、`2026-*-*.md`），那些数字是证据，改掉就看不出变化

## 为什么按「守什么」分组，而不是按文件名长短

每一条用例对应一种**静默走偏**——不报错、结果看着正常、但结论已经换了一个的那种。
红灯只说明「某处守不住了」，所以分组写的是它守的那个面，而不是它属于哪个模块。

## 环境依赖与跳过

缺 R / 缺 ASPIC / 缺示例数据 / 缺 playwright 的用例会 `SkipTest` 并写明补法，
不当成失败。理由与 `test_e2e_frontend.py` 顶部那段注释一致：环境没备齐时红灯会失去含义，
真有 bug 的时候没人分得清。
