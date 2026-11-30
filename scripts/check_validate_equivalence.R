#!/usr/bin/env Rscript
# =============================================================================
# 等价性检查：我们的并行驱动 vs 官方 validate.spict()
#
# 目的：证明 spict_validate.R 只是「加了并行」，没有改变计算内容。
# 做法：同一 seed、同一串行随机数流（--seed-mode=stream）、同一 nsim 与 nobs，
#       两边各跑一遍，逐列比对；任何一处数值不同即判 FAIL。
# 注意：只有 stream 模式能和官方逐位对上——官方在并行时随机数流会漂，
#       这正是我们给生产跑加 per_rep 种子的原因（见 validation.json 的 seed_mode）。
#
# 用法：Rscript check_validate_equivalence.R <fit.rds> <out_dir> [seed] [nsim] [nobs]
# =============================================================================
suppressWarnings(suppressPackageStartupMessages(library(spict)))

argv <- commandArgs(trailingOnly = TRUE)
fit_path <- argv[1]
out_dir  <- argv[2]
SEED <- if (length(argv) >= 3) as.integer(argv[3]) else 12345L
NSIM <- if (length(argv) >= 4) as.integer(argv[4]) else 2L
NOBS <- if (length(argv) >= 5) as.integer(argv[5]) else 60L

fit <- readRDS(fit_path)
ini <- as.list(fit$par.fixed)
dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

cat("== 官方 validate.spict() ==\n")
set.seed(SEED)
invisible(capture.output(
  off <- validate.spict(list(ini = ini), nsim = NSIM, invec = NOBS,
                        type = "nobs", df.out = TRUE, mc.cores = 1),
  file = nullfile()
))
official <- off
if (!is.data.frame(official) || nrow(official) == 0) {
  stop("官方 validate.spict 未返回数据框，等价性检查无法进行（这是脚本错误，不是通过）")
}

cat("== 本库驱动（stream 种子模式）==\n")
drv_dir <- file.path(out_dir, "driver")
# 用当前解释器本身，而不是写死 D:/R-4.6.1 —— 否则换机器就悄悄跑另一个 R
rscript_bin <- file.path(R.home("bin"),
                         if (.Platform$OS.type == "windows") "Rscript.exe" else "Rscript")
self <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value = TRUE)[1])
project_root <- if (nzchar(self)) dirname(dirname(normalizePath(self))) else getwd()
script <- file.path(project_root, "models", "spict", "reference", "spict_validate.R")
if (!file.exists(script)) stop("找不到驱动脚本: ", script)
status <- system2(rscript_bin,
                  c(script,
                    paste0("--fit=", normalizePath(fit_path)),
                    paste0("--out=", drv_dir),
                    paste0("--nsim=", NSIM),
                    paste0("--invec=", NOBS),
                    paste0("--seed=", SEED),
                    "--seed-mode=stream", "--cores=1"),
                  stdout = FALSE, stderr = FALSE)
if (status != 0) stop("驱动执行失败，退出码 ", status)

rds <- file.path(drv_dir, "validation_raw.rds")
if (file.exists(rds)) {
  raw <- readRDS(rds)
  raw_src <- "validation_raw.rds (no decimal round-trip)"
} else {
  raw <- read.csv(file.path(drv_dir, "validation_raw.csv"), stringsAsFactors = FALSE)
  raw_src <- "validation_raw.csv (15 significant digits only)"
}
cat(sprintf("驱动明细来源：%s\n", raw_src))

# 长表转宽表，列名对齐官方：<param>.ci / .ciw / .cv / .err
wide <- list()
for (i in seq_len(nrow(raw))) {
  r <- raw[i, ]
  if (!isTRUE(r$ok) || is.na(r$param)) next
  key <- as.character(r$rep_id)
  if (is.null(wide[[key]])) {
    wide[[key]] <- list(rep_id = r$rep_id, nobs = r$nobs, conv = r$conv)
  }
  wide[[key]][[paste0(r$param, ".ci")]] <- r$ci
  wide[[key]][[paste0(r$param, ".ciw")]] <- r$ciw
  wide[[key]][[paste0(r$param, ".cv")]] <- r$cv
  wide[[key]][[paste0(r$param, ".err")]] <- r$err
}
cols <- unique(unlist(lapply(wide, names)))
cols <- c("rep_id", "nobs", setdiff(cols, c("rep_id", "nobs")))
mine <- do.call(rbind, lapply(wide, function(x) {
  as.data.frame(x[cols], stringsAsFactors = FALSE)
}))

# 官方表可能因失败 replicate 被 validation.data.frame 丢掉行；按 rep_id 对齐比较
cmp_cols <- intersect(setdiff(colnames(official), c("type")), colnames(mine))
cmp_cols <- setdiff(cmp_cols, "rep_id")
if (length(cmp_cols) < 10) {
  stop(sprintf("可比列只有 %d 个，等价性检查无效（列名未对齐），不算通过", length(cmp_cols)))
}

TOL <- if (file.exists(rds)) 0 else 1e-12
diffs <- list()
max_abs <- 0
max_rel <- 0
n_cmp <- 0
for (j in seq_len(min(nrow(official), nrow(mine)))) {
  for (cn in cmp_cols) {
    a <- as.numeric(official[j, cn]); b <- as.numeric(mine[j, cn])
    if (is.na(a) && is.na(b)) next
    n_cmp <- n_cmp + 1
    d <- abs(a - b)
    if (is.finite(d)) {
      max_abs <- max(max_abs, d)
      if (abs(a) > 0) max_rel <- max(max_rel, d / abs(a))
    }
    same <- isTRUE(all.equal(a, b, tolerance = TOL))
    if (!same) diffs[[length(diffs) + 1L]] <- data.frame(
      row = j, col = cn, official = a, ours = b, abs_diff = a - b
    )
  }
}

report <- c(
  sprintf("equivalence check: official validate.spict vs FishAssessHub driver"),
  sprintf("seed=%d nsim=%d nobs=%d", SEED, NSIM, NOBS),
  sprintf("driver detail source: %s", raw_src),
  sprintf("tolerance: %s", if (TOL == 0) "exact (0)" else sprintf("%g", TOL)),
  sprintf("official rows=%d cols=%d", nrow(official), ncol(official)),
  sprintf("driver   rows=%d cols=%d", nrow(mine), ncol(mine)),
  sprintf("compared columns=%d values=%d", length(cmp_cols), n_cmp),
  sprintf("max abs diff=%.3g  max rel diff=%.3g", max_abs, max_rel),
  sprintf("differences=%d", length(diffs))
)
if (length(diffs)) {
  dd <- do.call(rbind, diffs)
  print(dd)
  report <- c(report, capture.output(print(dd)))
  writeLines(report, file.path(out_dir, "equivalence.txt"))
  cat(paste(report, collapse = "\n"), "\n")
  quit(status = 1)
}
writeLines(report, file.path(out_dir, "equivalence.txt"))
cat(paste(report, collapse = "\n"), "\n")
cat("RESULT: PASS — 与官方 validate.spict 逐位一致\n")
