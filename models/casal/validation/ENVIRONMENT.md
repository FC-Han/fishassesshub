# CASAL2 环境锁

本文件是 `models/casal/validation.yaml` 里 `environment.lockfile` 指向的对象。
它不是依赖清单（CASAL2 是单文件二进制，没有包依赖），而是「这次运行的到底是哪个可执行文件」
的锚点——换一个 casal2.exe 就有可能是另一组数，而那件事在结果里看不出来。

| 项 | 值 |
|---|---|
| 运行日期 | 2026-11-29 |
| 操作系统 | Windows 11 (10.0.22621)，x64 |
| 二进制 | `casal2.exe`（官方 `Casal2_Win64.zip` 内），版本 v26.06 |
| 二进制 sha256 | `0ddb52442eb2d14a184c8f0b2dd2c369167f8bd66f0ec9c66a0b5ee90111df7a` |
| 发布包 | `casal/Casal2_Win64.zip`，sha256 `3816bec1c3522ed72088fa7c7eb2f5d77861a374fc3fd5f74b115a6ced2cee9b` |
| 运行方式 | `casal2.exe -E MPD_run.dat`，cwd = 解压后的 `Examples/Simple` 副本 |
| 运行耗时 | 3.7 秒（单次） |
| R / Python 依赖 | 无（脚本只用 Python 标准库，且不做数值计算，只解析输出文本） |

## 为什么单列一个文件而不是写进 YAML

`version_pin.commit` 记的是 `file-sha256:0ddb…`，与这里的二进制哈希是同一个值。
单列文件是为了让「跑之前该核什么」这件事有独立落点：任何复跑都应先
`sha256sum casal2.exe` 与之比对，再谈结果能不能对上。

## 已知与本机无关的环境事实

- 官方 `Casal2_Win64.zip` 里的 `Examples/Simple/config/estimation.csl2` 有上下界笔误
  （lower 1e5 > upper 1e4），v26.06 会在解析期直接拒绝。脚本 `patch_bounds()` 修复并记录进产物
  的 `patches` 字段——这是**发布包的问题**，换机器也一样，不属于环境差异。
