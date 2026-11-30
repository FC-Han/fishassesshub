## ss3sim 1.24.0（GitHub 新版，非 CRAN 的 1.0.3）最小示例
## ---------------------------------------------------------------------------
## 为什么用 GitHub 版：CRAN 只到 1.0.3（配套 SS 3.24），本机 SS 二进制是 3.30.x，
## 而且 1.0.3 依赖的 r4ss 旧接口与 r4ss 1.45 已经不兼容（"undefined columns selected"）。
## 1.24.0 把 API 整个换了：不再用 case_folder/scenarios，改用一张 simdf 描述场景。
##
## 这一步只验「框架能起起来」：生成默认场景表 → 跑 1 个 iteration。
## 如果能跑出 OM/EM 目录并落盘 SS 输出，ss3sim 就从「不可用」变成「可做正演」，
## 那对本库其它模型的 L2（真值回收）是基础设施级的价值。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages(library(ss3sim))

ss3_bin <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "SS3")
Sys.setenv(PATH = paste(ss3_bin, Sys.getenv("PATH"), sep = .Platform$path.sep))

## 输出目录：argv[1] 优先（自动调度会传本次专用的 run_dir），缺省退回固定探测目录。
## ss3sim 会在工作目录下建 om/ em/ 等子树，所以「工作目录」就是「输出目录」，
## 两者不能拆开 —— 拆了的结果是产物散在两个地方，取报告的人只看到一半。
work <- local({
  a <- commandArgs(trailingOnly = TRUE)
  if (length(a) >= 1 && nzchar(a[[1]])) a[[1]] else file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "ss3sim_work2")
})
work <- normalizePath(work, winslash = "/", mustWork = FALSE)
dir.create(work, showWarnings = FALSE, recursive = TRUE)
setwd(work)

simdf <- setup_scenarios_defaults()

t0 <- Sys.time()
res <- try(
  run_ss3sim(iterations = 1, simdf = simdf, parallel = FALSE),
  silent = TRUE
)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

report <- list(
  example = "ss3sim 1.24.0 setup_scenarios_defaults() + run_ss3sim(iterations = 1)",
  package_version = as.character(packageVersion("ss3sim")),
  source = "GitHub master（CRAN 只到 1.0.3，与 SS 3.30 不兼容）",
  ss3_bin = ss3_bin,
  elapsed_sec = round(elapsed, 1),
  ok = !inherits(res, "try-error")
)

if (inherits(res, "try-error")) {
  report$error <- conditionMessage(attr(res, "condition"))
  cat("FAILED:", report$error, "\n")
} else {
  files <- list.files(".", recursive = TRUE)
  report$n_files <- length(files)
  report$key_files <- head(files[grepl("Report|ss_summary|Report.sso|om\\.ctl|em\\.ctl", files)], 12)
  cat("ok, elapsed", round(elapsed, 1), "s, files:", length(files), "\n")
  cat(paste(head(files, 12), collapse = "\n"), "\n")
}

jsonlite::write_json(report, "ss3sim_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 6, na = "null")
cat("done\n")
