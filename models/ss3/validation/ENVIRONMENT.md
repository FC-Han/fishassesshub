# SS3 环境锁

`models/ss3/validation.yaml` 的 `environment.lockfile` 指向本文件。

| 项 | 值 |
|---|---|
| 运行日期 | 2026-11-28（原跑）／2026-11-29（重跑对照、数据往返） |
| 操作系统 | Windows 11 (10.0.22621) x64 |
| 二进制 | `models/ss3/bin/ss3_win.exe`，v3.30.26.00（safe 版） |
| 二进制 sha256 | `cd3ceb357b309fc380c44fa99e96a8e95007d6a348eed7a9cb827755fb6eaeab` |
| 另一二进制 | `ss3_opt_win.exe`（优化版），sha256 `6c6475dcdc63420a8a712b5ce9f67d7a0a0ebe489d2fc289adb09feb8e22afe9`，本轮未用 |
| 读取工具 | R 4.6.1 + r4ss（私有库 `G:/assess/.rlib`） |
| 模型配置 | `models/ss3/examples/model_files/simple`（官方示例：1971–2001，31 年渔获 + 9 个指数 + 31 年年龄组成） |
| 单次耗时 | 52 秒（原跑）／42 秒（重跑） |
| 收敛 | 54 个参数，最大梯度 1.77e-05，Hessian 正定，0 个参数贴界 |

## 版本必须记两处

`version_pin.commit` 记的是 SS3 **源码**提交（`94cea415…`），而实际执行的是**这个 exe**。
两者不是同一件事：源码能编译出不同优化级别的二进制，而 `ss3_win.exe`（safe）与
`ss3_opt_win.exe`（-O3）在浮点求和顺序上就可能不同。本库用 safe 版，
这一点必须写在环境锁里，否则「同一 commit 为什么结果不同」会查不出来。

另有一处容易混：ss3sim 包内**自带**一份 `ss3.exe`（v3.30.24.2，sha256 `772e9579…`），
它不读 PATH。所以「本机的 SS3 版本」在 ss3 与 ss3sim 两个模型里不是同一个 ——
见 `models/ss3sim/model.yaml#version_pin.companion_files`。

## 已知的输出层噪声（不是模型差异）

`Report.sso` 的 `Growth_Parameters` 表里，`natM_amin` 与 `natM_max` 两列写的是
**未初始化内存**，值在 1e-311 附近，每次运行内容不同（实测 1.4251e-311 vs 1.3033e-311）。
连带影响：`Report.sso` 的 sha256 每次都不一样，文本 diff 总有 8 行差异。

因此本库比对 SS3 运行结果时不用 sha256 / diff，用
`models/ss3/reference/compare_rerun.py`：它跳过时间戳与墙钟耗时行，
把 denormal 区（< 1e-300）的值归为未初始化内存单独归类，
其余数值按 rtol=1e-10 / atol=1e-12 判定。
