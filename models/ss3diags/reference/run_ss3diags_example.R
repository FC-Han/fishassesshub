#!/usr/bin/env Rscript
# ss3diags 入口：在 SS3 模型目录上跑诊断检验，输出结构化结论。
#
# 用法：Rscript run_ss3diags_example.R <ss3_dir> <out_dir>
#
# 为什么需要这个模型：r4ss 给的是「读数」，ss3diags 给的是「判据」——
# 残差游程检验、RMSE、hindcast 偏差、Kobe 图。这些是 SS3 评估能不能被采信的门槛。
#
# 本轮实测的三件事（都写进了 validation.yaml）：
#   1) SSrunstest / SSrmse 在 ss3sim 产出的 EM 目录上跑通；
#   2) SSsettingsBratioF 失败：它要求 replist$F_report_basis 是字符串，
#      而 ss3sim 生成的模型该字段不是——这是输入口径不匹配，不是算法问题；
#   3) SShcbias / SSplotRetro 需要回顾性剥离（retro peels），
#      要先用 r4ss::SS_doRetro 跑 5 次剥离（每次约 2.4 分钟），本轮没跑。

# ---- locale 守卫 -----------------------------------------------------------
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(r4ss)
  library(ss3diags)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) stop("用法: run_ss3diags_example.R <ss3_dir> <out_dir>")
ss3_dir <- normalizePath(args[1], mustWork = TRUE)
out_dir <- args[2]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

message("[ss3diags] SS_output(", ss3_dir, ")")
rep <- SS_output(dir = ss3_dir, verbose = FALSE, printstats = FALSE,
                 hidewarn = TRUE, NoCompOK = TRUE)

run_check <- function(tag, expr) {
  t0 <- Sys.time()
  v <- try(eval(expr), silent = TRUE)
  list(id = tag,
       ok = !inherits(v, "try-error"),
       seconds = round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 2),
       error = if (inherits(v, "try-error")) as.character(v)[1] else NULL)
}

out <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  ss3diags_version = as.character(packageVersion("ss3diags")),
  r4ss_version = as.character(packageVersion("r4ss")),
  ss3_dir = ss3_dir,
  checks = list()
)

## 1) 残差游程检验（CPUE 指数）
message("[ss3diags] SSrunstest(cpue)")
# SSrunstest 直接返回 data.frame（不是 list$RunsTest——第一版写成 $RunsTest 得到空表）
runs <- NULL
r1 <- run_check("SSrunstest_cpue", quote(SSrunstest(rep, quants = "cpue", verbose = FALSE)))
if (isTRUE(r1$ok)) {
  runs <- try(SSrunstest(rep, quants = "cpue", verbose = FALSE), silent = TRUE)
  if (!inherits(runs, "try-error") && is.data.frame(runs)) {
    r1$table <- runs
    r1$summary <- list(n_index = nrow(runs),
                       n_passed = sum(grepl("Passed", runs$test, ignore.case = TRUE)))
  }
}
out$checks$runs_test <- r1

## 2) RMSE（分 CPUE 与体长组成）
for (q in c("cpue", "len")) {
  message("[ss3diags] SSrmse(", q, ")")
  r <- run_check(paste0("SSrmse_", q), quote(SSrmse(rep, quants = q)))
  if (isTRUE(r$ok)) {
    v <- try(SSrmse(rep, quants = q), silent = TRUE)
    if (!inherits(v, "try-error") && !is.null(v$RMSE)) {
      r$table <- as.data.frame(v$RMSE)
      r$summary <- list(max_rmse_perc = max(v$RMSE$RMSE.perc, na.rm = TRUE),
                        n_obs = sum(v$RMSE$Nobs))
    }
  }
  out$checks[[paste0("rmse_", q)]] <- r
}

## 3) Bratio/F 设定检查（预期失败，见文件头第 2 条）
message("[ss3diags] SSsettingsBratioF()")
out$checks$settings_bratio_f <- run_check("SSsettingsBratioF",
                                           quote(SSsettingsBratioF(rep, verbose = FALSE)))

## 4) hindcast 偏差（需要 retro peels，本轮不跑，只登记前提）
out$checks$hindcast_bias <- list(
  id = "SShcbias", ok = FALSE, skipped = TRUE,
  reason = paste("需要回顾性剥离目录（retro peels）。",
                 "先用 r4ss::SS_doRetro() 跑 5 次剥离，每次约 2.4 分钟；本轮未做。")
)

## 5) headline：把「判断能不能采信这份评估」的判据挑出来。
## 不挑的话上层会扁平化整份 JSON，checks.*.id / checks.*.error 这些簿记字段
## 会跟真正的结果混在一起——「游程检验过了几个指数」被埋在一堆 id 中间。
## 注意这些是**诊断量**，不是资源状态：它们回答「这份 SS3 输出站不站得住」，
## 不回答「资源有多少」。所以 data_entry 里标 result_kind=data_query。
hl <- list()
mk <- function(label, label_zh, v, unit) {
  if (is.null(v) || length(v) == 0 || !is.finite(suppressWarnings(as.numeric(v)))) return(NULL)
  list(label = label, label_zh = label_zh, value = as.numeric(v),
       lo = NA_real_, hi = NA_real_, unit = unit)
}
rt <- out$checks$runs_test$summary
if (!is.null(rt)) {
  hl <- c(hl, Filter(Negate(is.null), list(
    mk("runs_test_passed", paste0("残差游程检验通过指数数（共 ", rt$n_index, " 条）"),
       rt$n_passed, "条")
  )))
}
rc <- out$checks$rmse_cpue$summary
if (!is.null(rc)) {
  hl <- c(hl, Filter(Negate(is.null), list(
    mk("rmse_cpue_max_perc", "CPUE 拟合 RMSE 最大（百分比）", rc$max_rmse_perc, "%")
  )))
}
rl <- out$checks$rmse_len$summary
if (!is.null(rl)) {
  hl <- c(hl, Filter(Negate(is.null), list(
    mk("rmse_len_max_perc", "体长组成拟合 RMSE 最大（百分比）", rl$max_rmse_perc, "%")
  )))
}
out$headline <- hl

write_json(out, file.path(out_dir, "ss3diags_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

cat("\n=== ss3diags ===\n")
for (nm in names(out$checks)) {
  c_ <- out$checks[[nm]]
  if (isTRUE(c_$skipped)) { cat(sprintf("%-18s SKIP  %s\n", nm, c_$reason)); next }
  cat(sprintf("%-18s %s  %.2fs%s\n", nm,
              if (isTRUE(c_$ok)) "ok  " else "FAIL",
              c_$seconds,
              if (!is.null(c_$error)) paste0("  ", substr(c_$error, 1, 90)) else ""))
}
if (!is.null(out$checks$runs_test$table)) {
  cat("\n游程检验：\n"); print(out$checks$runs_test$table)
}
cat("\n产物：", file.path(out_dir, "ss3diags_report.json"), "\n")
