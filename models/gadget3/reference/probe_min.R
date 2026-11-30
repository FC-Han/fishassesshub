.libPaths(c(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"), .libPaths()))
suppressPackageStartupMessages(library(gadget3))

# 最小单种群模型：时间 + 生长 + 自然死亡 + 初始条件 + 补充 + 年龄推进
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
  g3a_report_detail(actions = NULL),   # 占位：实际下面重建
  NULL
)
# g3a_report_detail 需要完整 actions，重建一次
actions <- list(
  g3a_time(2000L, 2010L, step_lengths = c(3L, 3L, 3L, 3L)),
  g3a_growmature(fish, g3a_grow_impl_bbinom(maxlengthgroupgrowth = 4L)),
  g3a_naturalmortality(fish),
  g3a_initialconditions_normalcv(fish),
  g3a_renewal_normalcv(fish, run_step = 2),
  g3a_age(fish),
  NULL
)
actions <- c(actions, list(g3a_report_detail(actions)))

model_fn <- g3_to_r(actions)
params <- attr(model_fn, "parameter_template")
cat("参数个数:", nrow(params), "\n")
cat("参数名（前 20）:\n"); print(head(rownames(params), 20))

# 用默认值 + 一点调整，让初始量级不至于 0
params$value[grep("init.scalar", rownames(params))] <- 1e5
params$value[grep("init\\.[0-9]+$", rownames(params))] <- 1e5
params$value[grep("\\.M\\.", rownames(params))] <- 0.2
params$value[rownames(params) == "fish.Linf"] <- 100
params$value[rownames(params) == "fish.K"] <- 0.2
params$value[rownames(params) == "fish.lencv"] <- 0.1

out <- model_fn(params)
cat("返回值类:", class(out), " 长度:", length(out), "\n")
cat("前几个输出名:\n"); print(head(names(out), 30))
if (!is.null(names(out))) {
  keep <- grepl("^fish__(num|wgt)|^detail", names(out))
  cat("命中的输出名:\n"); print(head(names(out)[keep], 20))
}
