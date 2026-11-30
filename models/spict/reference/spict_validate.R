#!/usr/bin/env Rscript
# =============================================================================
# SPiCT 模拟-重估校准验证（Benchmark 2: simulated truth）
#
# 目的：回答一个软件复现回答不了的问题——在已知真值的种群上，SPiCT 的
#       估计量和 95% 区间是否准。这是 validation.yaml 里 statistical_validation
#       一项的执行体。
#
# 与官方 validate.spict() 的关系（重要）：
#   本脚本不重新实现任何统计逻辑，只调用官方的三个函数：
#       sim.spict()        生成已知真值的模拟数据
#       fit.spict()        重新估计
#       extract.simstats() 计算 ci / ciw / cv / err
#   官方 validate.spict() 的循环体（见其源码 fun()）做的就是这三步。
#   加并行只是把 lapply 换成 parLapply，不改变计算内容。
#   等价性由 scripts/check_validate_equivalence.R 逐位比对证明，不靠声称。
#
# 真值从哪来：
#   ini = 该数据集真实拟合的 MLE（fit$par.fixed）。因此这是参数自助法
#   （parametric bootstrap）：在「模型正确、参数等于当前估计」这一前提下检验
#   估计量的抽样分布。它不回答「真实资源是否等于这个 MLE」——那是另一件事。
#
# 已知局限（会在产物里如实写出）：
#   1. 模拟不承认 stabilise 与默认先验（spict 自己的提示），故不是纯频率学
#      校准检验；估计侧有先验、生成侧没有。
#   2. nobs=240 档在本机单次超过 15 分钟，未纳入；排除理由与实测耗时写进产物。
#
# 用法：
#   Rscript spict_validate.R --fit=<fit.rds> --out=<dir> [--nsim=50]
#                            [--invec=15,60] [--seed=20261118] [--cores=4]
#                            [--seed-mode=per_rep|stream]
#   只改聚合口径、不重新拟合：
#   Rscript spict_validate.R --from-raw=<dir>/validation_raw.rds --out=<dir>
#                            （真值取自同目录已有的 validation.json，或另给 --fit）
#   回填耗时（上一版 JSON 已写成 null 时）：--seconds=35.9,992
# 产物（--out 目录）：
#   validation_raw.csv    每个 replicate × 每个参数的明细（15 位有效数字）
#   validation_raw.rds    同上，供逐位比对用（避免十进制往返污染）
#   validation.json       聚合指标（ASCII，供程序读取）
#   validation_summary.txt 人读摘要
#   sessioninfo.txt       环境快照
# =============================================================================

suppressWarnings(suppressPackageStartupMessages(library(spict)))

# ---- 参数解析 ---------------------------------------------------------------
argv <- commandArgs(trailingOnly = TRUE)
arg_of <- function(name, default) {
  hit <- grep(paste0("^--", name, "="), argv, value = TRUE)
  if (!length(hit)) return(default)
  sub(paste0("^--", name, "="), "", hit[1])
}

FIT_PATH  <- arg_of("fit", "")
OUT_DIR   <- arg_of("out", "")
NSIM      <- as.integer(arg_of("nsim", "50"))
SEED      <- as.integer(arg_of("seed", "20261118"))
CORES     <- as.integer(arg_of("cores", "4"))
SEED_MODE <- arg_of("seed-mode", "per_rep")
INVEC     <- as.integer(strsplit(arg_of("invec", "15,60"), ",")[[1]])
FROM_RAW  <- arg_of("from-raw", "")
PARNMS    <- c("logFmsy", "logBmsy", "MSY", "logBl", "logBlBmsy",
               "logFlFmsy", "logsdb", "logsdi")

if (!nzchar(OUT_DIR)) stop("缺少 --out=<dir>")
dir.create(OUT_DIR, showWarnings = FALSE, recursive = TRUE)
if (!nzchar(FROM_RAW)) {
  if (!nzchar(FIT_PATH) || !file.exists(FIT_PATH)) stop("缺少 --fit=<fit.rds>")
  if (!SEED_MODE %in% c("per_rep", "stream")) stop("--seed-mode 只能是 per_rep 或 stream")
  if (SEED_MODE == "stream" && CORES > 1) stop("stream 种子模式依赖顺序消耗随机数，不能并行")
}

# ---- 真值 -------------------------------------------------------------------
# 两种来源：正常模式从 fit.rds 取 MLE；--from-raw 重算聚合时沿用上次写下的真值，
# 避免「只改聚合口径」也要重新拟合 17 分钟。
fit <- NULL
ini <- NULL
prev_doc <- NULL
prev_levels <- NULL
if (file.exists(FIT_PATH)) {
  fit <- readRDS(FIT_PATH)
  ini <- as.list(fit$par.fixed)
  if (!length(ini)) stop("fit 对象里没有 par.fixed，无法取真值")
} else if (nzchar(FROM_RAW)) {
  prev <- file.path(OUT_DIR, "validation.json")
  if (!file.exists(prev)) stop("--from-raw 模式需要 --fit，或已有 validation.json 提供真值")
  prev_doc <- jsonlite::fromJSON(prev, simplifyVector = TRUE)
  # levels 在 simplifyVector=TRUE 下会被压成 data.frame，取不回逐档耗时，
  # 所以单独按原样再解析一次。只用于回填 provenance，不参与任何计算。
  prev_levels <- jsonlite::fromJSON(prev, simplifyVector = FALSE)$levels
  truth <- prev_doc$truth
  cat("[from-raw] 真值与运行元信息取自现有 validation.json\n")
} else {
  stop("缺少 --fit=<fit.rds>")
}

if (!is.null(fit)) {
  num <- function(p) as.numeric(get.par(p, fit, exp = FALSE)[, "est"])
  truth <- list(
    r     = num("r"),
    K     = num("K"),
    # q 在 ini 里是 logq，必须取指数；直接写 ini$logq 会把 log 值当成 q 报出去
    q     = exp(unname(as.numeric(ini$logq[1]))),
    Fmsy  = num("Fmsy"),
    Bmsy  = num("Bmsy"),
    MSY   = num("MSY"),
    logsdb = unname(as.numeric(ini$logsdb)),
    logsdi = unname(as.numeric(ini$logsdi))
  )
  if (!is.finite(truth$q)) stop("无法从 ini$logq 得到 q，真值不可用")
}

# 官方对「模拟不认先验」的提示，只捕获一次写进产物，避免每个 replicate 刷屏
caveat_msgs <- character(0)
if (!is.null(ini)) {
  caveat_msgs <- capture.output(
    suppressWarnings(sim.spict(list(ini = ini), nobs = 20)),
    type = "message"
  )
  caveat_msgs <- unique(caveat_msgs[nzchar(caveat_msgs)])
}

# ---- 单个 replicate ---------------------------------------------------------
# 计算内容与官方 validate.spict() 的 fun() 完全一致：sim → fit → extract.simstats。
one_rep <- function(i, nobs, ini, parnames, seed, seed_mode) {
  if (seed_mode == "per_rep") set.seed(seed + 10000L * nobs + i)

  sim <- suppressMessages(try(sim.spict(list(ini = ini), nobs), silent = TRUE))
  if (inherits(sim, "try-error")) {
    return(data.frame(rep_id = i, nobs = nobs, ok = FALSE, conv = NA_integer_,
                      convall = NA, param = NA_character_, ci = NA_real_,
                      ciw = NA_real_, cv = NA_real_, err = NA_real_,
                      stringsAsFactors = FALSE))
  }

  rep <- invisible(capture.output(
    f <- try(fit.spict(sim), silent = TRUE),
    file = nullfile()
  ))
  if (inherits(f, "try-error")) {
    return(data.frame(rep_id = i, nobs = nobs, ok = FALSE, conv = NA_integer_,
                      convall = NA, param = NA_character_, ci = NA_real_,
                      ciw = NA_real_, cv = NA_real_, err = NA_real_,
                      stringsAsFactors = FALSE))
  }

  s <- try(extract.simstats(f, parnames = parnames), silent = TRUE)
  if (inherits(s, "try-error")) {
    return(data.frame(rep_id = i, nobs = nobs, ok = FALSE, conv = NA_integer_,
                      convall = NA, param = NA_character_, ci = NA_real_,
                      ciw = NA_real_, cv = NA_real_, err = NA_real_,
                      stringsAsFactors = FALSE))
  }

  rows <- do.call(rbind, lapply(parnames, function(pn) {
    e <- s[[pn]]
    if (is.null(e)) {
      return(data.frame(rep_id = i, nobs = nobs, ok = TRUE,
                        conv = as.integer(s$conv), convall = as.logical(s$convall),
                        param = pn, ci = NA_real_, ciw = NA_real_,
                        cv = NA_real_, err = NA_real_, stringsAsFactors = FALSE))
    }
    data.frame(
      rep_id = i, nobs = nobs, ok = TRUE,
      conv = as.integer(s$conv), convall = as.logical(s$convall),
      param = pn,
      ci = as.numeric(e$ci), ciw = as.numeric(e$ciw),
      cv = as.numeric(e$cv), err = as.numeric(e$err),
      stringsAsFactors = FALSE
    )
  }))
  rows
}

# ---- 执行（或从已有明细重算聚合）--------------------------------------------
nsim_by_level <- NULL
t_start <- Sys.time()

if (nzchar(FROM_RAW)) {
  raw <- readRDS(FROM_RAW)
  INVEC <- sort(unique(as.integer(raw$nobs)))
  timing <- vapply(INVEC, function(nb) {
    lv <- if (!is.null(prev_levels)) prev_levels[[as.character(nb)]] else NULL
    st <- if (is.null(lv)) NULL else lv$seconds_total
    if (is.null(st) || !length(st)) NA_real_ else as.numeric(st[[1]])
  }, numeric(1))
  # 上一版 JSON 若已把耗时写成 null，允许从运行日志回填，避免为了几个秒数重跑 17 分钟
  manual_secs <- arg_of("seconds", "")
  if (nzchar(manual_secs)) {
    v <- suppressWarnings(as.numeric(strsplit(manual_secs, ",")[[1]]))
    if (length(v) == length(INVEC) && all(is.finite(v))) {
      timing <- v
      cat("[from-raw] 耗时按 --seconds 回填（取自原始运行日志）\n")
    } else {
      warning("--seconds 与档位数不匹配，忽略")
    }
  }
  nsim_by_level <- as.integer(max(table(raw$nobs, raw$param)))
  cat(sprintf("[from-raw] 读取 %s；档位 %s；每档明细 %d 条\n",
              FROM_RAW, paste(INVEC, collapse = ","), nsim_by_level))
} else {

cl <- NULL
if (CORES > 1) {
  cl <- try(parallel::makePSOCKcluster(min(CORES, max(1, parallel::detectCores() - 1)),
                                       outfile = ""), silent = TRUE)
  if (!inherits(cl, "try-error")) {
    ok <- try(parallel::clusterEvalQ(cl, {
      suppressWarnings(suppressPackageStartupMessages(library(spict)))
      TRUE
    }), silent = TRUE)
    if (inherits(ok, "try-error") || !isTRUE(ok[[1]])) {
      try(parallel::stopCluster(cl), silent = TRUE); cl <- NULL
    }
  } else {
    cl <- NULL
  }
}
if (is.null(cl)) cat("[warn] 未能建立并行集群，退回串行\n")

if (SEED_MODE == "stream") set.seed(SEED)

t_start <- Sys.time()
all_rows <- list()
timing <- numeric(0)

for (nb in INVEC) {
  t0 <- Sys.time()
  cat(sprintf("[%s] nobs=%d 开始 %d 个 replicate\n", format(Sys.time(), "%H:%M:%S"), nb, NSIM))
  if (!is.null(cl)) {
    res <- parallel::parLapply(cl, seq_len(NSIM), one_rep, nobs = nb, ini = ini,
                               parnames = PARNMS, seed = SEED, seed_mode = SEED_MODE)
  } else {
    res <- lapply(seq_len(NSIM), one_rep, nobs = nb, ini = ini,
                  parnames = PARNMS, seed = SEED, seed_mode = SEED_MODE)
  }
  dt <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
  timing <- c(timing, dt)
  cat(sprintf("[%s] nobs=%d 完成，用时 %.1f 秒\n",
              format(Sys.time(), "%H:%M:%S"), nb, dt))
  all_rows[[length(all_rows) + 1L]] <- do.call(rbind, res)
}
if (!is.null(cl)) try(parallel::stopCluster(cl), silent = TRUE)

raw <- do.call(rbind, all_rows)
write.csv(raw, file.path(OUT_DIR, "validation_raw.csv"), row.names = FALSE)
# 同时落一份 RDS：CSV 只保留 15 位有效数字，逐位比对会被十进制往返污染
saveRDS(raw, file.path(OUT_DIR, "validation_raw.rds"))
cat(sprintf("拟合总用时 %.1f 分钟\n",
            as.numeric(difftime(Sys.time(), t_start, units = "mins"))))
}

# ---- 聚合 -------------------------------------------------------------------
# Wilson 区间：小样本下比正态近似可靠，用来判断覆盖率与名义 0.95 是否相容。
wilson <- function(k, n, z = 1.96) {
  if (n == 0) return(c(NA_real_, NA_real_))
  p <- k / n
  d <- 1 + z^2 / n
  ctr <- (p + z^2 / (2 * n)) / d
  half <- z * sqrt(p * (1 - p) / n + z^2 / (4 * n^2)) / d
  c(max(0, ctr - half), min(1, ctr + half))
}

levels_out <- list()
for (nb in INVEC) {
  d <- raw[raw$nobs == nb, ]
  reps <- unique(d$rep_id)
  n_att <- length(reps)
  ok_reps <- unique(d$rep_id[d$ok %in% TRUE])
  d_ok <- d[d$ok %in% TRUE & !is.na(d$param), ]

  plist <- list()
  for (pn in PARNMS) {
    dd <- d_ok[d_ok$param == pn & is.finite(d_ok$ci) & is.finite(d_ok$err), ]
    n <- nrow(dd)
    if (n == 0) {
      plist[[pn]] <- list(n = 0L, coverage = NULL, coverage_wilson95 = NULL,
                          coverage_consistent_with_nominal = NULL,
                          median_cv = NULL, median_ci_width = NULL,
                          median_rel_err = NULL, mean_rel_err = NULL,
                          rel_err_q05 = NULL, rel_err_q95 = NULL,
                          empirical_rel_sd = NULL, sd_ratio_vs_reported_cv = NULL,
                          n_pathological = 0L)
      next
    }
    k <- sum(dd$ci > 0)
    w <- wilson(k, n)
    emp_sd <- stats::sd(dd$err)
    mcv <- median(dd$cv, na.rm = TRUE)
    plist[[pn]] <- list(
      n = n,
      coverage = k / n,
      coverage_wilson95 = c(w[1], w[2]),
      # 判定口径：名义 95% 区间的覆盖率，其 Wilson 区间是否包含 0.95。
      # 这不是项目自定的阈值，而是 95% 区间本身的定义。
      coverage_consistent_with_nominal = (w[1] <= 0.95 && 0.95 <= w[2]),
      median_cv = mcv,
      median_ci_width = median(dd$ciw, na.rm = TRUE),
      median_rel_err = median(dd$err, na.rm = TRUE),
      mean_rel_err = mean(dd$err, na.rm = TRUE),
      rel_err_q05 = unname(quantile(dd$err, 0.05, na.rm = TRUE)),
      rel_err_q95 = unname(quantile(dd$err, 0.95, na.rm = TRUE)),
      # 下面是描述性指标，不参与判定：
      #   empirical_rel_sd = 相对误差的实证标准差；
      #   sd_ratio = 实证标准差 / 模型报告的 cv。>1 说明区间偏窄，<1 说明偏宽。
      #   重尾下这两个数不稳，只用来看量级，不能当结论。
      empirical_rel_sd = if (is.finite(emp_sd)) emp_sd else NULL,
      sd_ratio_vs_reported_cv = if (is.finite(emp_sd) && is.finite(mcv) && mcv > 0) emp_sd / mcv else NULL,
      n_pathological = sum(abs(dd$err) > 1, na.rm = TRUE)
    )
  }

  levels_out[[as.character(nb)]] <- list(
    n_attempted = n_att,
    n_fitted = length(ok_reps),
    n_fit_failed = n_att - length(ok_reps),
    fit_failure_rate = if (n_att) (n_att - length(ok_reps)) / n_att else NA_real_,
    seconds_total = unname(timing[which(INVEC == nb)]),
    params = plist
  )
}

summary_obj <- list(
  schema_version = "1.1",
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  model_id = "spict",
  benchmark = "simulated_truth",
  procedure = "official sim.spict -> fit.spict -> extract.simstats (same calls as validate.spict)",
  spict_version = as.character(utils::packageVersion("spict")),
  r_version = R.version.string,
  seed = if (is.null(prev_doc)) SEED else prev_doc$seed,
  seed_mode = if (is.null(prev_doc)) SEED_MODE else prev_doc$seed_mode,
  cores = if (nzchar(arg_of("cores", "")) || is.null(prev_doc)) CORES else prev_doc$cores,
  aggregated_from_raw = nzchar(FROM_RAW),
  nsim_per_level = if (is.null(nsim_by_level)) NSIM else nsim_by_level,
  nobs_levels = INVEC,
  excluded_levels = list(list(
    nobs = 240,
    reason = paste(
      "nobs=240 未纳入：本机单独计时，nobs=15 为 2.0 秒，nobs=240 单次超过 14 分钟",
      "（15+240 合计探测在 900 秒超时被终止，扣掉 15 档的 2 秒即可推出 >898 秒）。",
      "纳入它会把一次完整验证推到数小时，因此明确排除并记录，而不是悄悄少跑一档。"
    )
  )),
  truth_source = "MLE of the official pol$albacore fit (fit$par.fixed)",
  truth = truth,
  params = PARNMS,
  levels = levels_out,
  caveats = c(
    "Parametric bootstrap: truth = current MLE. It tests the estimator's sampling distribution, not whether the MLE equals reality.",
    if (length(caveat_msgs)) caveat_msgs else "none"
  )
)

jsonlite::write_json(summary_obj, file.path(OUT_DIR, "validation.json"),
                     auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

# ---- 人读摘要（ASCII，避免 Windows 中文乱码）--------------------------------
lines <- c(
  sprintf("SPiCT simulation-reestimation validation  %s", summary_obj$generated_at),
  sprintf("spict %s | %s | seed=%d (%s) | nsim=%s per level | cores=%s",
          summary_obj$spict_version, summary_obj$r_version, summary_obj$seed,
          summary_obj$seed_mode,
          if (is.null(nsim_by_level)) as.character(NSIM) else as.character(nsim_by_level),
          as.character(summary_obj$cores)),
  sprintf("truth (MLE): r=%.6g K=%.6g Fmsy=%.6g Bmsy=%.6g MSY=%.6g",
          truth$r, truth$K, truth$Fmsy, truth$Bmsy, truth$MSY),
  ""
)
for (nb in names(levels_out)) {
  L <- levels_out[[nb]]
  lines <- c(lines,
    sprintf("== nobs=%s ==  fitted %d/%d (failed %d)  %.1f s",
            nb, L$n_fitted, L$n_attempted, L$n_fit_failed, L$seconds_total),
    sprintf("%-12s %5s %9s %20s %10s %10s %10s", "param", "n", "coverage",
            "wilson95", "med_cv", "med_ciw", "med_err"))
  for (pn in names(L$params)) {
    p <- L$params[[pn]]
    if (is.null(p$n) || p$n == 0) {
      lines <- c(lines, sprintf("%-12s %5d %9s %20s %10s %10s %10s",
                                pn, 0, "NA", "NA", "NA", "NA", "NA"))
      next
    }
    lines <- c(lines, sprintf("%-12s %5d %9.3f [%.3f,%.3f] %10.3f %10.3g %+10.3f",
                              pn, p$n, p$coverage, p$coverage_wilson95[1],
                              p$coverage_wilson95[2], p$median_cv,
                              p$median_ci_width, p$median_rel_err))
  }
  lines <- c(lines, "")
}
if (length(caveat_msgs)) {
  lines <- c(lines, "caveats:", paste0("  - ", caveat_msgs))
}
writeLines(lines, file.path(OUT_DIR, "validation_summary.txt"))

writeLines(capture.output(sessionInfo()), file.path(OUT_DIR, "sessioninfo.txt"))

cat("\n完成。产物：\n")
cat(" ", file.path(OUT_DIR, "validation_raw.csv"), "\n")
cat(" ", file.path(OUT_DIR, "validation.json"), "\n")
cat(" ", file.path(OUT_DIR, "validation_summary.txt"), "\n")
cat(sprintf("总用时 %.1f 分钟\n", as.numeric(difftime(Sys.time(), t_start, units = "mins"))))
