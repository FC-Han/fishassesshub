#!/usr/bin/env Rscript
# LBSPR 批量拟合驱动：读 forward_model.py 生成的用例，逐例拟合，写结果。
#
# 为什么在同一个 R 会话里循环，而不是每例起一个 Rscript：
# 1200 例 × (启动 + 加载包) 约 1 小时，循环只要几分钟。这里只做「喂数据 → 取结果」，
# 不做任何验证判断；判定在 Python 侧按 PLAN.md 的预注册判据做。
#
# 用法：
#   Rscript fit_cases.R <cases.json> <results.json> [起始例 结束例]

suppressPackageStartupMessages({
  library(jsonlite)
  library(LBSPR)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) {
  cat("用法: Rscript fit_cases.R <cases.json> <results.json> [from] [to]\n", file = stderr())
  quit(status = 2)
}
in_path <- args[1]
out_path <- args[2]
from <- if (length(args) >= 3) as.integer(args[3]) else 1L
to <- if (length(args) >= 4) as.integer(args[4]) else NA_integer_

doc <- fromJSON(in_path, simplifyVector = FALSE)
cases <- doc$cases
if (is.na(to)) to <- length(cases)
if (from < 1 || to > length(cases) || from > to) {
  cat("索引越界：from=", from, " to=", to, " n=", length(cases), "\n", file = stderr())
  quit(status = 2)
}

p <- doc$meta$params
# 起始值取仿真真值附近：这是**对估计器有利**的设置，若仍估不准，
# 不能归因于起点差。
start_sl50 <- 50
start_sl95 <- 64

results <- vector("list", to - from + 1)
t0 <- Sys.time()

for (i in from:to) {
  cs <- cases[[i]]
  counts <- as.numeric(unlist(cs$counts))
  bins <- as.numeric(unlist(cs$bins))

  rec <- list(
    case_id = cs$case_id,
    scenario = cs$scenario,
    arm = cs$arm,
    rep = as.integer(cs$rep),
    truth_spr = as.numeric(cs$truth_spr),
    truth_fm = as.numeric(cs$truth_fm),
    ok = FALSE,
    error = NA_character_,
    spr = NA_real_,
    fm = NA_real_,
    sl50 = NA_real_,
    sl95 = NA_real_,
    nll = NA_real_,
    var_spr = NA_real_
  )

  res <- tryCatch({
    P <- new("LB_pars", verbose = FALSE)
    P@Species <- "forward-sim"
    P@Linf <- as.numeric(p$linf)
    P@MK <- as.numeric(p$mk)
    P@L50 <- as.numeric(p$mat_l50)
    P@L95 <- as.numeric(p$mat_l95)
    P@BinWidth <- as.numeric(p$bin_width)
    P@L_units <- "mm"
    P@SL50 <- start_sl50
    P@SL95 <- start_sl95

    L <- new("LB_lengths", LB_pars = P, dataType = "freq", verbose = FALSE)
    L@LMids <- bins
    L@LData <- matrix(counts, ncol = 1)
    L@Years <- 1
    L@NYears <- 1

    fit <- LBSPRfit(P, L, verbose = FALSE)
    list(spr = as.numeric(fit@SPR[1]), fm = as.numeric(fit@FM[1]),
         sl50 = as.numeric(fit@SL50[1]), sl95 = as.numeric(fit@SL95[1]),
         nll = as.numeric(fit@NLL[1]),
         var_spr = as.numeric(fit@Vars[1, "SPR"]))
  }, error = function(e) conditionMessage(e))

  if (is.character(res)) {
    rec$error <- res
  } else {
    rec$ok <- TRUE
    rec$spr <- res$spr
    rec$fm <- res$fm
    rec$sl50 <- res$sl50
    rec$sl95 <- res$sl95
    rec$nll <- res$nll
    rec$var_spr <- res$var_spr
  }
  results[[i - from + 1]] <- rec

  if ((i - from + 1) %% 200 == 0) {
    el <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
    cat(sprintf("  %d/%d 例，%.1f 秒\n", i - from + 1, to - from + 1, el), file = stderr())
  }
}

writeLines(toJSON(list(results = results, n = length(results)),
                  digits = NA, auto_unbox = TRUE, na = "null"), out_path)
cat(sprintf("完成 %d 例，用时 %.1f 秒\n", length(results),
            as.numeric(difftime(Sys.time(), t0, units = "secs"))), file = stderr())
