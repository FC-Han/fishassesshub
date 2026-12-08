# 命令行全参数

日期：2026-12-07　对象：`assess.py`、`agent/chat.py`

两条入口：确定性流水线 `python assess.py ...`，与对话式工作台 `python -m agent.chat ...`。
`--help` 永远是最新的；这份清单补的是「这个参数在什么情况下该动」。

```text
--catch PATH        渔获 CSV（必需）
--index PATH        指数 CSV
--age-csv PATH      年龄组成长表 CSV：year,age,count[,nsamp]（SS3 必需）
--agemat N          成熟年龄（DB-SRA 必填）
--depletion A,B     耗竭率先验区间，如 0.2,0.7
--m-prior M,S       M 先验：中位数,对数标准差，如 0.25,0.4
--resilience LEVEL  恢复力档位：High/Medium/Low/Very low（CMSY 必填）
--r-range A,B       专家给定的 r 区间，如 0.2,0.8（CMSY，与 --resilience 二选一）
--startbio A,B      起始生物量窗口 B/K，如 0.4,0.8（CMSY，可选）
--endbio A,B        末端生物量窗口 B/K，如 0.2,0.6（CMSY，可选）
--npoints N         CMSY 抽样点数，默认 5000
--question Q        要回答的问题，默认 status_vs_reference
--out DIR           输出目录，默认 out/
--model ID          强制指定模型，跳过自动选型
--dry-run           只体检 + 选型，不跑模型
--timeout SEC       模型墙钟上限，默认 900
--reuse             复用同一输入的历史运行
--nsims N           DB-SRA 模拟次数，默认 2000
--seed N            随机种子，默认固定以保证可复现
```

对话入口（`python -m agent.chat`）另有几个和网页同义的开关：

```text
--sweep KEY=LO:HI   敏感性扫描，如 --sweep dep=0.3:0.7 / --sweep resilience=High,Low
                    可给两次（两个参数做笛卡尔积）；要配合 --model 用
--sweep-max N       扫描组数上限，默认 12（超了报错让你收窄，不静默截断）
--data-dir DIR      给一个文件夹，让智能体自己进去找数据
--clean             只整理数据格式，不评估
--serve             起网页工作台
--trace [PATH]      看留痕：不给值列最近几轮，给路径看那一轮的全部细节
```

## 判断「这台机器现在还能不能跑」

```bash
python tools/probe_models.py --fast      # 约 50 秒，真跑 4 个模型
```

覆盖四个「用户数据」族各一条：`cmsy`（渔获序列）、`lbspr`（体长频率）、
`asap`（年龄结构）、`rpath`（食物网）。四条全 `跑通` 且退出码 0，说明
解释器、R、`external/` 里的可执行文件、数据读写都还齐。有一条失败会打印它的
`error` 并返回 1。

不给参数是跑全部 25 条（约 20 分钟）；`--list` 只列用例；`--help` 看分组。
`geo` 族（`sdmtmb` 87 秒、`vast` 276 秒）刻意不在 `--fast` 里——把它塞进来
这个开关就变成 6 分钟，没人会在改完代码后跑一遍。

## 相关

- 退出码与它们为什么分开：`README.md` 的「退出码」
- 每个参数的语义来源：`registry/executables.yaml`（模型专属参数不在这里另写一份）
- 网页上的对应物：`README.md` 的「网页工作台」一节
