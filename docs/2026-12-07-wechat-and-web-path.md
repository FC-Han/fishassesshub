# 推文重写，以及网页上传路径上翻出来的四个 bug

2026-12-07。为写公众号推文去网页工作台真跑一轮，结果一路翻出四个缺陷，
外加一个没定位的。

## 一、起因

推文要"运行的真实的图"，不能再用 `make_figs.py` 画卡片。于是起服务、
上传 `data/catch.csv`、在网页里问一句"这份渔获，看看这个渔业现在什么状态"。
第一次就崩了。

## 二、`files["attach"]` 是列表，却被当成单个路径

**症状**：网页上传后发问，立即回「内部异常，已中止」，
`TypeError: argument should be a str or an os.PathLike object where __fspath__
returns a str, not 'list'`。

**根因**：`chat._upload` 把拖进来的每一张都挂到 `files["attach"] = [p1, p2…]`，
而 `runtime._normalize` 和 `_execute` 都按「attach 是单个路径」写：
`attach[0]` 拿到的是整个列表，`Path(list)` 直接抛。

命令行那条路从来只有单附件，所以一直没暴露。

**修**：新增 `_attach_paths()` 摊平成路径列表。判据是「上传路径不崩」。

测试：`tests/test_attach_list.py::AttachListTest`（3 项）。旧代码两条红。

## 三、同一份表传两次，就成了「你换了数据」

**症状**：第二轮回一个「低」，它没有接着 cmsy 跑，而是重新选到 dbsra，
再要五个先验——用户已经说清的那件事又被问一遍。

**根因**：两处叠加。

1. `runtime._recall` 拿两个 `files` 字典整体比对。网页那条路的是
   `{"catch": p, "attach": [p]}`，会话存上一轮时只留角色键变成 `{"catch": p}`，
   两边永远不等，于是每一句追问都被判成「新数据」。
2. 就算形状一样也不行：`chat._save_one` 按「时间戳目录 + 原文件名」落盘，
   同一份表第二次上传就是另一条路径。

**修**：`_same_data()` 只比角色键，附件按集合比（两边都有附件才算换了）；
`_save_one` 改成按内容哈希建目录，同内容复用同一路径。

测试：`SameDataTest`（4 项）、`SaveOneTest`（2 项）。

**副作用（好的那种）**：`agent/uploads/` 不再按上传轮次堆同名 `catch.csv`。

## 四、附件里的主表被当成年龄组成表

**症状**：报告里多出一条 `normalize_failed`——「年龄组成表需要「年龄 + 数量」两列。
表头是：`['year','catch']`」。用户看着自己那张干净的渔获表被说成整理失败。

**根因**：`_normalize` 的 plan 里，comp 取 `attach[0]`。而 `attach` 装的是**全部**
附件，主表也在里面。

**修**：新增 `_comp_path()`，从附件里排除已经认成 catch / index 的那张。

测试：`test_attach_holding_the_main_table_is_not_treated_as_composition`。
这条测试的输出与线上报错原文一致，是照着真实症状写的。

## 五、「用内置默认值」被当成值传给了脚本

**症状**：cmsy 退出码 5，重试一次还是 5。

**根因**：执行智能体重试时把 `startbio/intbio/endbio` 显式传成 `"defaulted"`。
本意是「走脚本内置默认」，落到命令行上是 `--startbio defaulted`，argparse 拒收。

**修**：`repair.normalize_params` 增加占位词拦截（`_PLACEHOLDER`），
命中就丢掉这一项、记一条 `param_placeholder`，让脚本自己用默认值。
同时在 `runtime._execute` 补上这道闸门——它原来只有老的单体入口有，
多智能体这条路压根没走参数归一。

测试：`tests/test_repair.py::ParamPlaceholderTest`（4 项）、
`tests/test_agent_runtime_guards.py::ParamGateBeforeRunTest`（用 git stash 验过旧代码会红）。

## 六、错误信息是空的

**症状**：`退出码 5: ` 后面什么都没有，`agent_stdout.log` 也是空的。
执行智能体连续三次都说「我无法判断成因」。

**修**：子进程零输出且非零退出时，错误信息写明「没有任何输出」并指出命令记在哪；
每轮落 `cli_argv.txt`（实际命令）与 `cli_env.txt`（executable / cwd / pid / 线程 /
returncode / 耗时）。

测试：`tests/test_cli_failure_report.py`（4 项）。

## 七、没定位的那一个

即便上面五处都修了，网页服务里跑 cmsy 仍然 **0.03 秒、退出码 5、零输出**；
同一条命令在终端里跑 80 秒正常出结果。

已逐条排除：`PYTHONPATH` 里的 `sitecustomize.py` shim（从子进程环境剥掉后仍复现）、
线程环境（另起 `ThreadingHTTPServer` 在请求线程里调 `tools.run`，79 秒成功）、
输出目录在项目内（终端里写同一目录正常）、参数与数据（终端复现成功）。

完整取证与下一步写在 `docs/TODO.md` 的 C5。**没有把它写成已修复**：
剥掉 `PYTHONPATH` 是因为它本就不该传下去，不是因为它是这个问题的原因。

## 八、推文重写

`docs/article/wechat.md`，排版预览 `docs/article/wechat.html`。

- 主题从「参数推断」换成「一句话跑完，然后判断这数能不能用」——这一轮真实的
  运行过程本身就覆盖了认表、选型、追问、自修复、换模型、可引用性判定。
- 配图全部换成真跑截图，来自 `web` / `agent.chat` 两个服务与真实报表：
  `run-candidates`（上传后立刻列出谁能跑）、`run-ask`（追问恢复力档位）、
  `run-report`（结论概览）、`run-caveats`（请先看这几条）、
  `run-choice`（选中与被排除）、`run-catalog`（模型库统计）。
  `make_figs.py` 与那批 `fig-*.png` 不再被这份稿子引用。
- 第三节用终端日志代码块而不是截图：那轮的自修复过程（`low` → `Low`、诊断不过、
  换 cmsypp）在日志里是一行一行的时间线，代码块比缩小的截图可读。
- 语言按「人说话」改：删掉过半的破折号与并列排比，把「三个刻意的选择」这类
  元叙述整段去掉，换成具体的数字、文件名、报错原文。
