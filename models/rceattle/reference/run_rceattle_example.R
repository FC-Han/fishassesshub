#!/usr/bin/env Rscript
# Rceattle 入口：白令海 3 种（BS2017SS）示例拟合 + 关键量抽取。
#
# 用法：Rscript run_rceattle_example.R <out_dir>
#
# 关于数据集命名的一个坑：包里的 `BS2017SS` 名字带 "SS"（single species），
# 但它的 nspp=3（Pollock / Cod / Arrowtooth flounder），是一份**多物种**数据
# （含摄食关系）。按名字判断物种数会错，必须读 data_list$spnames。
#
# 这个模型没有真值：它是评估模型，不是模拟器。可做的检查是
# 「能不能收敛」「多个物种/渔业的量级是否合理」「换初始化会不会换最优」。
# 真值回收要用它自己的正演器（estimateMode / 模拟模式），本轮没做。

# ---- locale 守卫（本机 R 常以 C locale 启动） ------------------------------
# 不设的话中文字符串会被当成单字节序列，jsonlite 写出来是乱码。
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(Rceattle)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "out/rceattle"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

data("BS2017SS", package = "Rceattle")
dl <- BS2017SS

meta <- list(
  dataset = "BS2017SS（白令海 Pollock / Cod / Arrowtooth flounder 三种）",
  nspp = dl$nspp,
  spnames = dl$spnames,
  styr = dl$styr, endyr = dl$endyr, projyr = dl$projyr,
  nfleets = dl$nfleets,
  nages = dl$nages, nlengths = dl$nlengths
)

t0 <- Sys.time()
fit <- try(fit_mod(
  data_list = dl, estimateMode = 0, niter = 3,
  fit_control = fit_control(getsd = FALSE, getJointPrecision = FALSE, verbose = 0)
), silent = TRUE)
secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)

if (inherits(fit, "try-error")) {
  payload <- list(generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
                  rceattle_version = as.character(packageVersion("Rceattle")),
                  meta = meta, ok = FALSE, error = as.character(fit)[1], seconds = secs)
  write_json(payload, file.path(out_dir, "rceattle_report.json"),
             auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")
  cat("FAILED:", as.character(fit)[1], "\n")
  quit(status = 1)
}

q <- fit$quantities
n_par <- if (!is.null(fit$opt$par)) length(fit$opt$par) else NA_integer_
yr <- meta$styr:meta$projyr
pick_year <- function(mat, year) {
  if (is.null(mat)) return(NULL)
  cn <- colnames(mat)
  if (!is.null(cn) && as.character(year) %in% cn) return(as.numeric(mat[, as.character(year)]))
  as.numeric(mat[, ncol(mat)])
}

## 收敛：不同版本字段位置不同，逐个试
conv <- NULL
for (f in c("convergence", "opt")) {
  v <- fit[[f]]
  if (!is.null(v)) {
    conv <- if (is.list(v)) list(code = v$convergence, message = v$message,
                                 objective = v$objective, n_par = length(v$par))
            else list(code = v)
    break
  }
}

by_spp <- lapply(seq_len(meta$nspp), function(i) {
  list(
    species = meta$spnames[i],
    B0 = if (!is.null(q$B0)) as.numeric(q$B0[i]) else NULL,
    SB0 = if (!is.null(q$SB0)) as.numeric(q$SB0[i]) else NULL,
    R0 = if (!is.null(q$R0)) as.numeric(q$R0[i]) else NULL,
    steepness = if (!is.null(q$steepness)) as.numeric(q$steepness[i]) else NULL,
    ssb_endyr = if (!is.null(q$ssb)) as.numeric(q$ssb[i, as.character(meta$endyr)]) else NULL,
    ssb_last = if (!is.null(q$ssb)) as.numeric(q$ssb[i, ncol(q$ssb)]) else NULL,
    ssb_depletion_endyr = if (!is.null(q$ssb_depletion)) as.numeric(q$ssb_depletion[i, as.character(meta$endyr)]) else NULL,
    ssb_depletion_last = if (!is.null(q$ssb_depletion)) as.numeric(q$ssb_depletion[i, ncol(q$ssb_depletion)]) else NULL,
    F_endyr = if (!is.null(q$F_spp)) as.numeric(q$F_spp[i, as.character(meta$endyr)]) else NULL,
    F_last = if (!is.null(q$F_spp)) as.numeric(q$F_spp[i, ncol(q$F_spp)]) else NULL
  )
})

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  rceattle_version = as.character(packageVersion("Rceattle")),
  meta = meta,
  ok = TRUE,
  seconds = secs,
  convergence = conv,
  objective = if (!is.null(fit$opt)) fit$opt$objective else NULL,
  by_species = by_spp,
  n_par = n_par,
  steepness_estimated = FALSE,
  quantities_available = sort(names(q)),
  truth_available = FALSE,
  note = paste(
    "没有真值：Rceattle 是评估模型，BS2017SS 是一份真实数据编成的示例，不是模拟产出。",
    "所以这里只能检查「收敛 + 量级合理 + 参数可解释」，不能检查「偏了多少」。",
    "要做真值回收必须用它自己的模拟模式（estimateMode 或正演再拟合），本轮未做。",
    "另外 steepness 三个物种都是 0.99：estimateMode=0 下它是初始化值不是估计值，",
    "所以不能把这个 0.99 当成「估出来的陡度」引用。"
  )
)
write_json(payload, file.path(out_dir, "rceattle_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

cat("\n=== Rceattle（BS2017SS）===\n")
cat(sprintf("物种：%s（nspp=%d）\n", paste(meta$spnames, collapse = " / "), meta$nspp))
cat(sprintf("年份 %d–%d（投影到 %d）｜ 用时 %.1f s ｜ 目标函数 %.2f ｜ 参数 %s 个\n",
            meta$styr, meta$endyr, meta$projyr, secs,
            if (is.null(fit$opt)) NA_real_ else fit$opt$objective,
            n_par))
cat(sprintf("%-20s %12s %12s %10s %10s %8s\n",
            "物种", "B0", "SSB(末)", "耗竭(末)", "F(末)", "steep"))
for (s in by_spp) {
  cat(sprintf("%-20s %12.4g %12.4g %10s %10s %8s\n",
              s$species, s$B0, s$ssb_endyr,
              if (is.null(s$ssb_depletion_endyr)) "—" else sprintf("%.3f", s$ssb_depletion_endyr),
              if (is.null(s$F_endyr)) "—" else sprintf("%.4f", s$F_endyr),
              if (is.null(s$steepness)) "—" else sprintf("%.2f", s$steepness)))
}
cat("\n产物：", file.path(out_dir, "rceattle_report.json"), "\n")
