#!/usr/bin/env Rscript
# =============================================================================
# 把 SPiCT 官方内置示例数据导出为适配器可读的 CSV。
#
# 为什么需要这一步：官方示例是 R 环境内的 list 对象（pol$albacore），
# 而适配器的输入是文件。不先把官方数据落成文件，「跑官方示例」就没有入口。
#
# 为什么默认输出到 runs/inputs/ 而不是仓库：
#   pol$albacore 是 spict 包内置的示例数据，原始权利人在 ICCAT 记录里、未逐条核。
#   把导出的 CSV 放进仓库就是再分发该数据，许可证台账因此停在 review_required，
#   而 review_required 直接顶住 agent_ready。输出到 runs/inputs/（.gitignore 覆盖）
#   后，仓库里不含第三方数据，数据来自用户自己装的包。
#
# 用法：
#   Rscript tools/export_official_example.R [输出目录]
# 默认输出到 runs/inputs/spict_official/
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[[1]] else "runs/inputs/spict_official"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

suppressPackageStartupMessages(library(spict))

data(pol, package = "spict", envir = environment())

alb <- pol$albacore
cat("pol$albacore 可用字段:\n")
print(names(alb))

# 字段名在不同版本间可能微调，这里按候选名匹配，匹配不到就明确报错。
pick <- function(obj, candidates, label) {
  for (name in candidates) {
    if (!is.null(obj[[name]])) {
      return(obj[[name]])
    }
  }
  stop(sprintf(
    "在 pol$albacore 中找不到 %s，候选名: %s。请用 names(pol$albacore) 核对后更新本脚本。",
    label, paste(candidates, collapse = ", ")
  ))
}

time <- pick(alb, c("timeC", "time"), "渔获时间 timeC")
obs_c <- pick(alb, c("obsC", "catch"), "渔获量 obsC")
flag_c <- if (!is.null(alb$obsCflag)) alb$obsCflag else rep(0L, length(time))

time_i <- pick(alb, c("timeI"), "指数时点 timeI")
obs_i <- pick(alb, c("obsI", "index"), "指数值 obsI")
flag_i <- if (!is.null(alb$obsIflag)) alb$obsIflag else rep(0L, length(time_i))

write.csv(
  data.frame(time = time, obsC = obs_c, flag = as.integer(flag_c)),
  file.path(out_dir, "catch.csv"), row.names = FALSE
)
write.csv(
  data.frame(time = time_i, obsI = obs_i, flag = as.integer(flag_i)),
  file.path(out_dir, "index.csv"), row.names = FALSE
)

cat("\n已导出:\n")
cat("  ", file.path(out_dir, "catch.csv"), sprintf("(%d 行)", length(time)), "\n")
cat("  ", file.path(out_dir, "index.csv"), sprintf("(%d 行)", length(time_i)), "\n")
cat("来源: spict 内置 pol$albacore（南大西洋长鳍金枪鱼），版本",
    as.character(utils::packageVersion("spict")), "\n")
