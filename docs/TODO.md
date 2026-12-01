# 待办：已知未完成的事

最后核对：2026-12-01。这里只记**已经确认存在、但这一轮不处理**的问题，
每条都写清「为什么没做」和「做到什么算完成」。

**不在这份清单里的东西**：43 条登记里 9 条主动放弃的模型（`dropped`）不是待办——
它们是结论，理由与重启条件在 `registry/models.yaml` 的 `drop_reason` 里。

---

## A. 从「能跑」到「可信」：验证缺口

这是当前最大的缺口。`runs_example` 只证明「软件跑起来了、数字对得上官方产物」，
不证明「这个方法在这份数据上给出的结论可信」。

### A1. 34 项检查仍为 `pending`

全库 224 项检查里：**通过 174 / 待办 32 / 未通过 18**。

待办集中在三类，按影响面排序：

| 类别 | 涉及模型 | 缺什么 | 为什么要专门做 |
|---|---|---|---|
| 回溯一致性 `retrospective` | amak, casal, gmacs, … | 逐年剔末点重估，看参数是否单向漂移 | 这是「结论稳不稳」最便宜的一把尺子。缺它，报告里的趋势判断没有支撑。**asap 已完成**：5 层，SSB rho −0.0118、F rho +0.0222 |
| 真值回收 `truth_recovery` | asap, amak, cmsypp, mse 系 | 已知真值正演 → 反演 → 算回收误差 | 缺它就只能说「跑通了」，不能说「估得准」。ss3sim 已有单次实现，可复用其协议 |
| 区间校准 | aspic, sam, spict | 名义 95% 区间的实测覆盖率 | 有区间但没有覆盖率证据，等于给了个不能对外表述的误差范围 |

**完成标准**：任一模型的这两项要么有实测数字（哪怕是坏数字），要么在 `validation.yaml` 里
写明「不做，因为 X」。不允许长期停在 `pending`——`pending` 和「没查」在台账上看不出区别。

### A2. 18 项检查为 `fail`，其中 3 项是硬伤

完整列表可查：`python -c "…"` 见文末。挑三个说明性质：

- **`gmacs.hessian` 未通过**：去掉 `-nohess` 跑 30 分钟被 SIGTERM，没等到 Hessian 反演完成。
  影响：GMACS 的结论没有标准误，只能给点估计。要么加长超时跑到收敛，要么承认它只给点估计。
- **`spict.retrospective_acceptance` 未通过**：Mohn's rho −0.365，方向性回顾偏差明确。
  这不是 bug，是方法的已知行为，但意味着「越晚的评估越悲观」必须写进每一份引用。
- **`mizer.valid_params` 未通过**：官方示例参数集通不过 mizer 自己的 `validParams()`
  （Sprat 的 `erepro > 1`）。现在保留 FAIL 而不是抹掉——用演示参数出的结论必须标注。

### A3. 只有 1 条到 L2

43 条里 31 条是 L1（软件复现）、1 条是 L2（统计验证，`lbspr`）。
**这不是缺陷，是诚实的当前状态**：把一条模型推到 L2 需要正演-反演对照实验，成本远高于跑通示例。
但对外表述必须一直带着这个比例，否则「32 个模型跑通」会被读成「32 个模型可信」。

---

## B. 执行层遗留

### B1. `multifan_cl` 仍是 `blocked`

差 120 字节：预编译 `mfclo64.exe` 把 `ARRAY_MEMBLOCK_SIZE` 编成 25,000,000，
SKJ 完整评估需要 25,000,120。三条运行时规避全部实测无效（见 `models/multifan_cl/model.yaml` 的 `failure_modes`）。

**要做的**：在 Linux/MSYS2 下用 `ofp-sam-admb` + OpenBLAS + QD 重编译。
**2026-12-01 复核**：官方最新仍是 v2.2.7.6（2025-09-16），Windows 包没更新；源码里确实有
`mfcl_thrd_win64.mak`，但它写死了 MSVC 2019 + ADMB07 + QD 2.3.20 + OpenBLAS 0.2.19 的路径，
本机没有 MSVC，也没有那三套库。Linux 预编译包存在，但本机 WSL 被安全策略禁用（`wsl.exe`
在黑名单里），不能作为重编译环境。**触发条件**：真碰到金枪鱼类的评估需求，或有了可用的
Linux/MSYS2 环境（且允许装 ofp-sam-admb）。

### B2. `gadget3` 只到「框架能算」，没有可估模型

**2026-12-01 已修**：`hist_*` 全 0 的根因有两条——
① `parameter_template` 是命名 list 不是 data.frame，旧写法 `params$value[grep(...)] <- x`
等于往 NULL 里写，参数一个都没改到；② `hist_*` 来自 `g3a_report_history()`，
`g3a_report_detail()` 只给 `dstart_*` 与 `detail_*`。
修完 `probe_min.R` 实测 `hist_fish__num` 全非零、首年末各龄数量随龄递减。

**仍未解决的**：没有官方可估示例。gadget3 是框架不是模型，要跑就得替调用方决定
时间步长、生长、成熟、M、补充、选择性与观测。所以它仍记 `blocked`，不记 `runs_example`。
**触发条件**：需要复现某个具体的 Gadget 3 应用案例（有完整的 action 列表与参数）。

---

## C. 环境与可移植性

### C1. 只在 Windows x64 上验证过

`ss3_win.exe`、ASPIC 自安装包、Rtools 都是 Windows 特有的。
Linux/macOS 上能跑多少，**没有测过，不做承诺**。

**要做的**：至少在 Linux 上把 CSV 路径（cmsy/dbsra/spict）跑通一次，再决定是否写进文档。

### C2. R 依赖只覆盖 CSV 路径

`tools/install_r_deps.R` 装的是跑 CSV 流水线需要的 9 个包。
另外 29 个模型各自的 R 包（`JABBA`、`r4ss`、`ss3sim`、`R2jags`、`MSEtool`、`FLCore`…）
当年是逐个手工装的，没有统一脚本，也没有 lock 文件。

**影响**：C 档（复现官方示例）在别人机器上装不齐。
**要做的**：给每个模型加 `requirements` 声明，或按档位拆成 `install_r_deps.R --tier {core,models,all}`。

### C3. `external/` 无法自动重建

`external/` 现在 1.97 GB（ADMB 283 MB、MFCL、cmsyPlusPlus、SS3、VAST…），
每个子目录怎么来的、版本是什么，只散落在各模型的 `notes` 与 `docs/download-checklist.md` 里。

**要做的**：一份 `external/manifest.yaml`（名字 / 来源 URL / sha256 / 解包后布局），
加一个 `tools/fetch_external.py` 按 manifest 重建。这样「换台机器」才不靠人记忆。

### C4. 路径仍以 `G:/assess` 作兜底默认

参考脚本里的项目路径已统一改成 `file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ...)`：
走适配器时 `FAH_ROOT` 会被自动注入，没问题；**手工单独跑 R 脚本时**没设 `FAH_ROOT` 就会落到 `G:/assess`。

**要做的**：兜底值改为「从脚本自身位置往上推三层」，彻底去掉盘符假设。
**为什么没做**：22 个脚本各写一套推导容易漂，值得单独抽一个 `models/_shared/root.R`，
但那要改所有 `source()` 的相对路径，风险大于收益，等有第二个使用者时再做。

---

## D. 工程卫生

### D1. 产物目录无清理机制

`out/` 1.9 GB、`web/runs/` 198 MB、`runs/` 29 MB，都是历史运行累积。
报告与产物同目录（有意为之，便于整体拷贝），但没有「保留最近 N 次」的策略。

**要做的**：`tools/prune.py --keep-days 30`，或在 `--out` 里写一个 `.keep` 策略。

### D2. 调试脚本与散落文件未清理

`.scratch/`（50+ 个 `sam_dbg*.R`）、根目录的 `fmin.log`、`ss3_win.log`、`Rplots.pdf`、
`sam_forward.json`、`sporc_report.json`、`vast_report.json`。
已加入 `.gitignore`，没有删——它们是当时的排错痕迹，删了不可恢复。

### D3. 没有 CI

638 项测试只能手动跑。四条自检（`check_registry` / `license_audit` / `kb --audit` / `unittest`）
很适合做成 push 时自动跑。

**要做的**：GitHub Actions，一个 job 装 Python 依赖跑测试与三条校验；
R 相关的测试在缺少 `.rlib` 时应当 skip 而不是 fail（现在已有这个行为）。

### D4. 网页只驱动 5 个模型

能真跑的是 `spict dbsra cmsy ss3 aspic`，其余 27 个跑通的模型给可复制命令。
**为什么这样划**：网页跑长任务要处理并发、超时、中断，先把 5 条最短路径做扎实。
**要做的**：把 `script_adapter` 那批（jabba/cmsypp/lbb/ss3sim）接进网页的任务队列。

### D5. 多智能体未接真实 LLM

`agent/` 的五角色（Intake → DataSteward → Selector → Runner → Reporter）以规则引擎为主路径，
LLM 是可选项、本机无密钥。**这是有意的**：任何角色不许产数字，规则引擎保证同一输入同一分支。
**要做的**：只在「理解用户那句话」这一步接 LLM（把口语拆成 `--question` 与数据项），
其余保持确定性。接入前需要一份 ≥20 条的评测集，覆盖提示注入与超范围请求。

---

## 附：把上面这些数字重新算一遍

```bash
# 检查项分布
python - <<'EOF'
import glob, yaml
from collections import Counter
v, detail = Counter(), []
for f in glob.glob('models/*/validation.yaml'):
    d = yaml.safe_load(open(f, encoding='utf-8'))
    for c in d.get('checks') or []:
        s = c.get('verdict') or c.get('status')
        v[s] += 1
        if s != 'pass':
            detail.append(f"{d.get('model_id')}/{c.get('check_id')}  {s}")
print(dict(v))
print("\n".join(detail))
EOF

python tools/kb.py --audit
```
