# 2026-12-08 · 把「别人怎么装」写准，顺手改掉推文里的一个千倍错

今天两件事，都是「给别人看的东西」：`docs/setup.md` 的安装指导，和那篇推文。

起因是问了一句「其他用户照着装，装得起来吗」。查下来不是「不够详细」，是**有四处写着
的东西已经和代码不一样了**——别人照着核对，会以为自己装坏了。

---

## 1. `docs/setup.md`：把期望输出全部对齐实测

| 位置 | 原来写的 | 实测 |
|---|---|---|
| §7.1 选型结果 | `可以回答 0 · 有条件 1 · 不可行 42` | `不可行 31` |
| §7.1 补齐条件 | `aspic` / `dbsra` / `cmsy` | `aspic` / `dbsra` / `ss3`（cmsy 在没给 `--resilience` 时不出现） |
| §9 全量测试 | `665 项，约 1 分钟` | `1208 条通过 / 1 条跳过`（加守卫后 1209，现在 1212），9.6–12 分钟 |
| §0 C 档 | 「哪 34 个模型」 | 与台账不一致，改成「哪些模型还差外部程序」，不再写数 |

`不可行 42 → 31` 这一条最要命：文档给的是「期望输出」，别人照着核，对不上就会去查环境。
现在改成「别把 31 当验收标准，要核的是形状」，并把这条理由写进正文——数字会随台账长，
形状不会。

### 新增的四块

**TL;DR 四条命令**（文首）。原来第一屏是「你要哪一档」的表格，读者要滚到第 7 节才知道
第一条命令是什么。现在开头就能复制：

```bash
git clone https://github.com/FC-Han/fishassesshub.git assess && cd assess
python -m pip install -r requirements.txt
Rscript tools/install_r_deps.R
python assess.py --catch data/catch_ices.csv --resilience Low --out out/demo
```

**多解释器陷阱**（§1）。本机同时有 Anaconda 3.12.7 与 PATH 上的 3.13.14。
`pip install` 装进前者、`python assess.py` 用后者，报错是
`ModuleNotFoundError: No module named 'yaml'`——看着像依赖没装，实际是装错了地方。
这是「别人装不起来」里最常见、又最难自查的一类，给了两条确认命令。

**磁盘与「不装也能先看」**（§0、§2）。`.rlib` 1.3 GB、`external` 2.2 GB、`out/` 3.8 GB
（都是本机实测）。先说清体积，再给两个不装就能打开的入口：`docs/article/wechat.html`
和 `agent/reports/demo-success.html`。

**验收拆成两层**（§9）。原来只有台账自检加全量测试，四条全绿——但**R 没装好也会全绿**，
因为跑模型的用例在缺二进制时是 skip。现在加了 §9.2：真跑一次 cmsy，退出码 0 且打出
`B/Bmsy at last year = 0.794` 才算齐。这条走纯 R，过了就说明 `Rscript`、`.rlib`、
`jsonlite`、适配器、报告链路全通。

### 修掉的错

- §4 自查命令原来硬编码 `G:/assess/.rlib`，换成 `file.path(getwd(), ".rlib")`，
  在仓库根目录直接跑，不用改路径。
- §4 包表漏了 `remotes`（装 spict/r4ss 全靠它），补上；顺手删了一段重复的
  「脚本会写 install-log.json」。
- §5 标题原为「外部二进制（只影响 C 档）」，但表里 `jabba`/`lbb` 是能吃用户数据的
  （走工作台时要 JAGS），不是 C 档。改成「只有部分模型要」，并写明 A 档只用到前两行。
- §7.3 `start` 是 cmd 语法，补了 Git Bash 的 `explorer`。
- `tools/install_r_deps.R` 头部用法只写了 `[--source]`，漏了 `--with-ss3`（脚本里
  第 4b 节是支持的）。补上，否则读源码的人会以为装不了 r4ss。

---

## 2. 推文：一处千倍错，一处让读者卡住的空白

### 千倍错

原稿第四节写「MSY 15.5 万吨，Bmsy 406 万吨」。报告里的数是 `154,630` 和 `4,058,744`，
没有单位。翻 `models/cmsypp/reference/CMSY++16.R` 第 449 行才看清：

```r
ct.raw <- as.numeric(...)/1000  ## assumes that catch is given in tonnes, transforms to '000 tonnes
```

CMSY++ 官方脚本内部把吨折成千吨，所以那两个数是**千吨**：154,630 千吨 = 一亿五千万出头。
按吨读，小一千倍。而且物理上也不成立——`data/catch.csv` 年均渔获 1.58 亿吨，
MSY 不可能只有 15 万吨。

同一个库还有反向的例子：`models/cmsy/reference/cmsy_run.R` 第 11 行明写
「官方第 352 行把渔获除以 1000，这里不除」。两个模型、两种口径，卡片上都不标单位。

改法是照实说，并且把「我读错了」写进去：

> 这两个绝对量得补一句单位，我自己第一遍就读错了：报告里 MSY 只写 `154,630`，没标单位。
> 翻 CMSY++ 的官方脚本才知道它内部把吨折成千吨……按吨读会小一千倍，而报告不会因此报错，
> 数字长得一样老实。这条我也记在自己账上了：绝对量该在卡片上带单位。

这条已经记成 `docs/TODO.md` 的 D6，不是嘴上说说。

### 让读者卡住的空白

原稿第七节只有四条命令，然后一句「装起来有点麻烦，R 包和 Python 依赖都得齐」。读者想试，
第一步就停在这儿。现在补成：三条安装命令 → 一条验证 → 五条用法，并写清卡点就三个
（Python、R、Rtools），其余一路回车。最后给「不想装也能先看」。

### 顺手补的一句

末尾「配图说明」指向 `agent/reports/20261207-113329-cmsypp.html`，但 `agent/reports/`
在 `.gitignore` 里，clone 下来根本没有那份文件。补了一句说明 + 复现路径。

---

## 3. 顺手挖出的真 bug：`format: uri` 一直在裸奔

跑全量测试时红了一条：

```
FAIL: test_status_annotation_inside_docs_rejected
AssertionError: [] is not true : 网址后面跟中文标注不可能被当成 URI，必须报错
```

第一反应是「我改文档弄坏了测试」——但这次只改了 md/html 与一行 R 注释，碰不到 schema。
查下去发现是环境：

```bash
python -c "import jsonschema; print('uri' in jsonschema.FormatChecker().checkers)"
# False
```

jsonschema 4.26 的 uri checker 先找 `rfc3987`、再找 `rfc3986-validator`，
**两个都没有时不报错，只是少一个 checker**。于是 `format: uri` 退回成纯注解：

- `tools/check_registry.py` 的链接纪律（`sources.docs` 不许写「（未通读）」）静默失效；
- 那条用例变成「测空气」，红的信息还长得像「测试写错了」。

`requirements.txt` 原来只钉了 `pyyaml` + `jsonschema`，干净环境装完必然踩这个坑。
Anaconda 那套是 jsonschema 4.23.0，uri checker 内联实现，所以之前一直是绿的——
**换一个解释器跑测试就红，这正是「别人装不起来」的典型形态**。

修了三处：

1. `requirements.txt` 加 `rfc3986-validator==0.1.1`，并写清为什么不能省；
2. `tests/test_model_schema_gate.py` 加 `test_format_checker_actually_has_uri`，
   守的不是某条规则，是「校验器在场」这件事本身；
3. `docs/setup.md` §3 加第二条验证命令与坑说明，故障表加一行。

新用例在旧状态下确实会红（卸载 `rfc3986-validator` 后跑）：

```
AssertionError: 'uri' not found in {...} : FormatChecker 缺 uri：装 requirements.txt 里的
rfc3986-validator，否则 format 校验静默失效
```

装回后 20 条全绿，`check_registry.py` 也回到「通过」。

---

## 4. 核对过的数字（都没改，因为都对）

推文里的统计与 `registry/` 台账、截图逐个对过：

- 32 个条目、25 个能吃用户数据、22 个可引用、3 个跑通但这份数据撑不住
- 31 条 L1 / 1 条 L2、许可 22 条能说清
- 第一节「cmsy / cmsypp / dbsra 能跑」与 `run-candidates.png` 一致
- 第三节的自动修复日志（`'low'` 被 argparse 拒 → 改 `Low` 重跑）与
  `run-report.png` 里「按执行智能体的判断重试，改动：{'resilience': 'Low'}」一致

---

## 5. 验证方式

```bash
python assess.py --catch data/catch.csv --dry-run          # 实测输出，已抄进 §7.1
python assess.py --catch data/catch_ices.csv --resilience Low --out /tmp/x   # 14.7 秒，0.794
python tools/check_registry.py                             # 通过
python tools/license_audit.py check                        # 通过
python tools/kb.py --audit                                 # 32 条全一致
python -c "import jsonschema; print('uri' in jsonschema.FormatChecker().checkers)"   # True
Rscript -e '.libPaths(file.path(getwd(), ".rlib")); cat(as.character(packageVersion("spict")), "\n")'
                                                           # 1.3.9
python -m unittest discover -s tests -p "test_*.py"        # 1212 通过 / 1 跳过（总数 1213）
```

（全量从 1208 条变 1209 条通过：新增那条 format checker 守卫。）

---

## 7. 同日下午：推文重写，`--list` 修掉

用户看完第一版推文的反馈很直接：**全文都在讲一个例子，能力一条没写**。
具体点了四样：支持哪些模型、能自动清洗数据、按数据类别与需求选模型、多智能体架构。
回头读那版，确实是这样——六节里有四节在复述「我回了一个『低』，然后它换了 cmsypp」，
读者读完知道这个例子发生了什么，不知道这东西能干什么。

### 重写后的骨架

| 节 | 讲什么 | 例子占多少 |
|---|---|---|
| 一 | 32 条登记、25 个能吃你的数据、按七类数据形态分、25/25 真跑过 | 一张模型库截图 |
| 二 | 自动清洗：编码/结构/值/顺序四件事 + 三条边界 | 无 |
| 三 | 选型三层：认形态 → 认需求（13 个问题/19 个数据项）→ 三档判定 | 一段 `--dry-run` 真输出 |
| 四 | 八个智能体分工表 + 两条硬约束 + 审核规则 | 无 |
| 五 | 真跑一次（原来的主体，压成一节） | 四张截图 |
| 六 | 四条硬边界 + 自动修复的边界 | 无 |
| 七 | 安装与命令 | 无 |

例子从「全文」压到「一节」，而且只当证据用：`run-report.png` 证明数出得来、
`run-caveats.png` 证明限制是自动算的、`run-choice.png` 证明换模型写了理由。

### 顺手统一了一处数字矛盾

推文原写「22 个的数能引用，3 个撑不住」。查 `docs/2026-12-04-model-coverage.md`：
那一轮最终是 **23 可用 / 2 不可用**（初版 20/5，第二次 22/3，第三次 23/2）。
推文停在第二轮。同一份文档第 189 行还留着「3 个」，`agent/README.md` 更是初版的
「20 通过 / 5 不可引用」——三处不一致。全部改成 23 / 2。

### `--list` 不让人先编一个 `--catch`

写第三节时想引一段真实的选型输出，顺手敲 `python assess.py --list questions`，得到：

```
assess.py: error: the following arguments are required: --catch
```

README 与推文都写着这条命令。原因是 `--catch` 被写成 argparse 的 `required=True`，
而词表分支在 `parse_args` 之后才走——参数校验先于分支。读者看到的是「命令不存在」。

修法：`--catch` 从 `required` 改成在 `main` 里判，`--list` 分支提前返回。
两种失败都退 2、都打 usage，与原来一致。新增 `tests/test_assess_list_cli.py` 三条：
`--list questions`、`--list data` 不带 catch 能跑；真要评估时不给 catch 仍退 2。
把 `required=True` 临时改回去实测，两条红——不是「写了测试但测空气」。

### 数字

全量 **1213 tests / 1212 passed / 1 skipped**（比上午多 3 条，就是上面那组）。
推文里原来引用的「1209 条测试」也同步成 1212。

---

## 6. 还没做的

- **绝对量带单位**（D6）：`key_quantities` 加 `unit`，卡片上标出来。今天只记账，没动代码。
- **`external/` 自动重建**（C3）：换机器唯一的硬门槛，仍未做。
- `docs/download-checklist.md` 是 2026-11-29 的历史快照，里面「43 个条目」与现在的
  32 条台账不是一套口径。按约定历史快照不回溯改，但新读者容易误读——在 setup.md
  引用它时已改成「哪些模型还差外部程序」，不再写数。
