#!/usr/bin/env Rscript
# gadget3 最小单种群模型：验证「框架能组起来 + 状态序列非零」。
#
# 这里不是官方示例，只是把官方 vignette（introduction-single-stock）里
# 最小的那段结构单独跑一遍。2026-12-01 修掉了两个让 hist_* 全 0 的写法问题：
#   1. `attr(fn, "parameter_template")` 是**命名 list**，不是 data.frame。
#      原来的 `params$value[grep(...)] <- ...` 在 list 上等于往 NULL 里写，
#      参数一个都没改到，模型自然全 0。正确写法是 `params[["fish.init.1"]] <- 10`
#      或 `params$fish.init.1 <- 10`（$ 对 list 也成立）。
#   2. `hist_*` 来自 `g3a_report_history(actions)`，不是 `g3a_report_detail()`。
#      后者给的是 `dstart_*` 与 `detail_*`，名字里没有 hist。
#
# 仍然不把 gadget3 记为 runs_example：官方 vignette 是一段结构演示，
# 没有「估一个模型、给一组结论量」的动作。框架能算 ≠ 有一个可评估的模型。

.libPaths(c(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"), .libPaths()))
suppressPackageStartupMessages(library(gadget3))

fish <- g3_stock("fish", seq(10, 100, 10)) |>
  g3s_livesonareas(g3_areas("IXa")) |>
  g3s_age(1L, 5L)

actions <- list(
  g3a_time(2000L, 2010L, step_lengths = c(3L, 3L, 3L, 3L)),
  g3a_growmature(fish, g3a_grow_impl_bbinom(maxlengthgroupgrowth = 4L)),
  g3a_naturalmortality(fish),
  g3a_initialconditions_normalcv(fish),
  g3a_renewal_normalcv(fish, run_step = 2),
  g3a_age(fish),
  NULL
)
actions <- c(actions, list(g3a_report_history(actions)))

model_fn <- g3_to_r(actions)
params <- attr(model_fn, "parameter_template")

# 取值照官方 vignette 的量级：初始 10、M 0.15、Linf 取最大体长。
params$fish.init.scalar <- 10
for (n in grep("^fish\\.init\\.[0-9]+$", names(params), value = TRUE)) params[[n]] <- 10
for (n in grep("^fish\\.M\\.[0-9]+$", names(params), value = TRUE)) params[[n]] <- 0.15
for (n in grep("^fish\\.rec\\.[0-9]{4}$", names(params), value = TRUE)) params[[n]] <- 1e-4
params$fish.rec.scalar <- 1
params$fish.rec.proj <- 0.002
params$fish.Linf <- 100
params$fish.K <- 0.3
params$fish.t0 <- -0.8
params$fish.lencv <- 0.1
params$fish.walpha <- 0.01
params$fish.wbeta <- 3
params$init.F <- 0.5
params$recage <- 0
params$report_detail <- 1

out <- model_fn(params)
hist_num <- attr(out, "hist_fish__num")
hist_wgt <- attr(out, "hist_fish__wgt")

if (is.null(hist_num) || is.null(hist_wgt)) {
  stop("没有 hist_* 输出：检查是否漏了 g3a_report_history(actions)")
}
if (sum(hist_num, na.rm = TRUE) <= 0) {
  stop("hist_fish__num 全为 0：参数名可能没对上 parameter_template")
}
if (sum(hist_wgt, na.rm = TRUE) <= 0) {
  stop("hist_fish__wgt 全为 0：walpha / wbeta 没设或长度组为空")
}

cat("nll =", attr(out, "nll"), "\n")
cat("hist_fish__num: dim =", paste(dim(hist_num), collapse = "x"),
    " sum =", signif(sum(hist_num, na.rm = TRUE), 6),
    " max =", signif(max(hist_num, na.rm = TRUE), 6), "\n")
cat("hist_fish__wgt: dim =", paste(dim(hist_wgt), collapse = "x"),
    " sum =", signif(sum(hist_wgt, na.rm = TRUE), 6),
    " max =", signif(max(hist_wgt, na.rm = TRUE), 6), "\n")
cat("首年末（2000-04）各龄数量：\n")
print(apply(hist_num[, , , "2000-04", drop = FALSE], 3, sum, na.rm = TRUE))
