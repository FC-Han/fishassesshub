# 模型库网页界面

一个本地 Web 界面，把仓库里散在四处的东西放到同一屏：**43 个模型条目、13 个科学问题、
19 项数据要求、逐条验证检查项、以及真正能跑起来的那条流水线**。

```
python web/server.py --open        # 默认 http://127.0.0.1:8848
```

没有第三方依赖（不用 Flask，不用 CDN）。标准库 `http.server` + 原生 HTML/CSS/JS，
断网、只装了本仓库的机器上双击即可跑。

---

## 五个页面

| 页面 | 它回答什么 |
|---|---|
| **概览** | 43 个条目里有多少能跑、多少只是登记过、许可与验证各到什么程度 |
| **模型库** | 每个模型能答什么问题（13×N 能力矩阵）、要什么数据、假定与已知的坑、检查项过没过、命令怎么敲 |
| **选型** | 给定「要回答的问题 + 手里的数据」，三档结论：可以回答 / 有条件 / 不可行，每条排除写具体原因 |
| **运行台** | 贴 CSV → 体检 → 选型 → 跑 → 出报告，日志实时刷 |
| **结果** | 网页跑出来的运行 + 仓库里 `out/*/assessment.json` 的历史记录，可直接看报告 |

---

## 能跑什么，不能跑什么

这是本界面最需要说清的一件事。**43 个条目里，网页能直接跑的是 5 个**：

```
spict   dbsra   cmsy   ss3   aspic
```

理由是它们都吃同一套输入（渔获 CSV + 可选指数 CSV），并且有适配器与 `assess.py`
这条确定性流水线作为入口。其余条目的状态如实标在卡片上：

- **命令行可跑**（17 个）：跑通过官方示例，入口在 `models/<id>/reference/`，
  但脚本的输入是各自的配置文件（`.dat`、`.csl2`、`datras` 之类），不是一张 CSV。
  页面的模型详情里给出**可复制的命令**，复制到终端即可。
- **未实测**：只有来源与许可登记，没有在本机跑过。卡片上是灰点，不给「跑」按钮。
- **受阻**：装不上或跑不动，原因记在注册表 notes 里。

不做「所有模型一键跑」的假按钮：那些脚本会把结果写回 `models/*/validation/evidence/`，
那是审计证据，从网页触发去覆盖它，等于让演示污染证据。

---

## 边界与安全

- 子进程只有一条入口：`assess.py`。参数全部过白名单（`web/runner.py:build_argv`）。
- 上传的 CSV 只落在 `web/runs/<id>/input/`，文件名固定，不接受用户提供的文件名。
- `/report/<kind>/<id>` 与 `/api/example/<name>` 都做 id 白名单，挡掉 `../`。
- 每次运行一个目录，日志原样落盘，不做二次解释。

## 状态怎么定的

```
pending → running → ok | failed | skipped | cancelled
```

| 状态 | 依据 |
|---|---|
| `ok` | 子进程退出码 0 **且** `assessment.json` 里 `executed.status == ok` |
| `skipped` | 退出码 3：数据体检没过。这是正常的「不合格」，不是故障 |
| `failed` | 退出码 2/4/5，或参数被 argparse 拒掉（日志里出现 `usage:`） |
| `cancelled` | 用户点了取消 |

退出码 2 有两个含义（assess.py 定义的环境未就绪 / argparse 的参数错误），
所以额外看日志里有没有 `usage: assess.py`，两者对用户的意义完全不同。

「当前走到第几步」是从日志里 `[n/4]` 进度标记读的——只用于显示，不参与状态判定，
结论仍然只从 `assessment.json` 读。

---

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/overview` | 统计、族分布、最近运行、环境 |
| GET | `/api/catalog` | 模型列表（瘦身版）+ 词表 |
| GET | `/api/model/<id>` | 单模型全量（profile 全文、检查项、命令、文档） |
| POST | `/api/select` | `{questions:[], have:{item:years}}` → 三档 |
| POST | `/api/run` | `{catch, index?, age_csv?, model, ...}` → 启动，返回 run 元数据 |
| GET | `/api/run/<id>` | 状态 + 日志尾部 + 摘要 |
| POST | `/api/run/<id>/cancel` | 结束整棵进程树 |
| GET | `/api/runs` · `/api/history` | 网页运行 / 仓库历史 |
| GET | `/api/health` | Rscript 与私有库 |
| GET | `/report/<web\|repo>/<id>` | 报告 HTML |

`/api/catalog` 返回的是**瘦身版**：去掉 profile 里的 caveats / assumptions / scope 全文
（它们占整个响应的 63%），详情接口再给。列表保留 `notes`，因为搜索要命中里面那些实测数字。

---

## 代码结构

```
web/
  catalog.py    装配：registry + profiles + dimensions + validation + catalog.yaml
  runner.py     运行：参数白名单、子进程、状态机、日志尾部
  server.py     路由：JSON API + 静态文件 + 报告
  static/
    index.html  骨架（侧栏 / 顶栏 / 抽屉 / toast）
    app.css     双主题（深色默认，跟随系统，可手动切）
    app.js      五个视图，零依赖，hash 路由
  examples/     内置示例 CSV（ICES 安康鱼真实渔获、ss3sim 模拟场景）
  runs/         每次运行的产物（输入、日志、assessment.html）
```

## 测试

```
python -m unittest tests.test_web -v      # 27 项
```

测的不是像素，是三条会悄悄坏掉的东西：网页与 `assess.py` 的「能跑清单」是否还是同一份、
表单参数是否真的过白名单、列表接口是否还在吐不该吐的东西。
真正的端到端（起服务、传 CSV、跑 R）不在单测里跑——它要几分钟，跑不动的人会把它注释掉。
