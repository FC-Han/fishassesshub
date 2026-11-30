#!/usr/bin/env Rscript
# 把 fishmethods::cowcod 导出成 catch.csv。
#
# 为什么需要这一步：dbsra_run.R 的官方路径直接从 fishmethods 包里读数据
# （`data(cowcod, package="fishmethods")`），数据只存在于包安装状态里。
# 那样「跑的是哪份渔获史」就无法被审计，也无法脱离 R 复查。
# 导出成文件后，输入成为仓库里的证据，与产物同级。
#
# 用法：Rscript tools/export_dbsra_official_data.R [输出目录]
# 默认写到 models/dbsra/reference/official_example/catch.csv

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "models/dbsra/reference/official_example"

if (!requireNamespace("fishmethods", quietly = TRUE)) {
  stop("fishmethods 未安装：Rscript tools/install_r_deps.R", call. = FALSE)
}
suppressPackageStartupMessages(library(fishmethods))
data(cowcod, package = "fishmethods", envir = environment())

dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)
out <- file.path(out_dir, "catch.csv")
write.csv(
  data.frame(year = as.integer(cowcod$year), catch = as.numeric(cowcod$catch)),
  out, row.names = FALSE, quote = FALSE
)

cat(sprintf("已导出 %s：%d 年（%d-%d），catch 最大 %.2f\n",
            out, nrow(cowcod), min(cowcod$year), max(cowcod$year), max(cowcod$catch)))
cat(sprintf("包版本：%s\n", as.character(packageVersion("fishmethods"))))
