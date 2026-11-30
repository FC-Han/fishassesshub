#!/usr/bin/env Rscript
# CMSY 驱动层：把 CSV 变成官方算法能吃的向量，再把结果写成可核对的 JSON。
# ---------------------------------------------------------------------------
# 边界说明（为什么不是直接 source 官方脚本）：
#   CMSY_2019_9f.R 在顶层做了三件事，使它无法被 source：
#     1. rm(list=ls(all=FALSE))        —— 会清掉调用者的环境
#     2. setwd(rstudioapi::getActiveDocumentContext()$path) —— 依赖 RStudio，Rscript 下报错
#     3. 顶层直接跑 stocks 循环并开图形窗口 —— 没有图形设备就崩
#   所以这里只复用它的三个数学函数（cmsy_functions.R，逐字保留），驱动层自己写。
#
# 不做的一件事：官方第 352 行把渔获除以 1000（吨→千吨）。这里不除。
#   因为我们不知道用户给的渔获是什么单位，隐式换算会让 K 与 MSY 的单位说不清，
#   而这种错误不会报错、只会让 K 差三个数量级。保持输入单位，B/Bmsy、F/Fmsy
#   这类比值不受影响，绝对量则如实标出「沿用输入单位」。
#
# R 端只写 ASCII：中文经 jsonlite 会被转码两次（实测 "的" 变成 "g\u001a\u0004"），
#   所以所有说明文字留在 Python 侧，这里只出数值和字段名。
# ---------------------------------------------------------------------------

suppressPackageStartupMessages({
  library(jsonlite)
  library(foreach)
  library(mvtnorm)   # mvn() 里调 rmvnorm；官方脚本在顶层 library(mvtnorm)，我们不 source 顶层，得自己带上
})

here <- function() {
  a <- commandArgs(trailingOnly = FALSE)
  f <- sub("^--file=", "", a[grep("^--file=", a)])
  if (length(f) == 1) dirname(normalizePath(f)) else getwd()
}
source(file.path(here(), "cmsy_functions.R"))

args <- commandArgs(trailingOnly = TRUE)
get_arg <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[1]) else default
}

out_dir   <- normalizePath(get_arg("out"), mustWork = FALSE)
input_dir <- normalizePath(get_arg("input"), mustWork = FALSE)
cfg_path  <- get_arg("config")
seed      <- as.integer(get_arg("seed", "20260101"))
n_points  <- as.integer(get_arg("n", "5000"))
t0 <- Sys.time()

dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
cfg <- if (!is.null(cfg_path) && nzchar(cfg_path)) fromJSON(cfg_path) else list()

q <- function(x) if (is.null(x)) NULL else as.numeric(x)

# ---- 读数据 ---------------------------------------------------------------
cdat <- read.csv(file.path(input_dir, "catch.csv"), stringsAsFactors = FALSE)
if (!all(c("year", "catch") %in% names(cdat))) stop("catch.csv must have columns: year, catch")
cdat <- cdat[order(cdat$year), ]

yr     <- as.numeric(cdat$year)
ct_raw <- as.numeric(cdat$catch)
nyr    <- length(yr)

if (nyr < 5) stop("CMSY needs at least 5 years of catch")
if (any(diff(yr) != 1)) stop("years must be consecutive; CMSY steps year by year and will not detect gaps")
if (any(is.na(ct_raw))) stop("catch contains NA; missing catch is not zero catch")
if (all(ct_raw == 0)) stop("all catches are zero: no removals, K is undefined")

# ---- 分析期设定 -----------------------------------------------------------
start_yr <- if (!is.null(cfg$start_year)) as.integer(cfg$start_year) else min(yr)
end_yr   <- if (!is.null(cfg$end_year))   as.integer(cfg$end_year)   else max(yr)
keep <- yr >= start_yr & yr <= end_yr
if (!any(keep)) stop("start_year / end_year select no data")
yr <- yr[keep]; ct_raw <- ct_raw[keep]; nyr <- length(yr)

bw <- if (!is.null(cfg$bw)) as.numeric(cfg$bw) else 3

# 官方第 400 行：核平滑后的渔获用于计算，原始渔获用于画图和算 F
ct <- ksmooth(x = yr, y = ct_raw, kernel = "normal", n.points = nyr, bandwidth = bw)$y

sigR      <- if (!is.null(cfg$sigR))      as.numeric(cfg$sigR)      else 0.1
dataUncert <- if (!is.null(cfg$dataUncert)) as.numeric(cfg$dataUncert) else 0.3
ni        <- if (!is.null(cfg$ni))        as.integer(cfg$ni)       else 3

# ---- r 先验 ---------------------------------------------------------------
resilience <- if (!is.null(cfg$resilience)) as.character(cfg$resilience) else NA
expert_r   <- is.null(cfg$r_range) == FALSE

if (expert_r) {
  prior_r <- as.numeric(cfg$r_range)
  if (length(prior_r) != 2 || prior_r[1] >= prior_r[2]) stop("r_range must be c(low, high) with low < high")
} else {
  if (is.na(resilience)) stop("either resilience or r_range is required: r is not identifiable from catch alone")
  prior_r <- switch(resilience,
    "High"     = c(0.6, 1.5),
    "Medium"   = c(0.2, 0.8),
    "Low"      = c(0.05, 0.5),
    "Very low" = c(0.015, 0.1),
    stop("resilience must be one of: High, Medium, Low, Very low"))
}

# ---- biomass 窗口：官方默认规则（第 424-505 行） --------------------------
# 这些是启发式推断，不是用户输入。哪些用了默认必须记下来，
# 否则报告会把「程序猜的」写成「你指定的」。
defaulted <- list(startbio = TRUE, intbio = TRUE, endbio = TRUE)

min_yr_i <- which.min(ct[4:(length(ct) - 3)]) + 3
max_yr_i <- which.max(ct[4:(length(ct) - 3)]) + 3
min_ct   <- ct[min_yr_i]
max_ct   <- ct[max_yr_i]

if (!is.null(cfg$startbio)) {
  startbio <- as.numeric(cfg$startbio); defaulted$startbio <- FALSE
} else if (ct[1] < 0.1 * max_ct)  { startbio <- c(0.9, 1)
} else if (ct[1] < 0.25 * max_ct) { startbio <- c(0.8, 1)
} else if (ct[1] < 0.33 * max_ct) { startbio <- c(0.6, 1)
} else if (ct[1] < 0.66 * max_ct || start_yr <= 1960) { startbio <- c(0.4, 0.8)
} else { startbio <- c(0.2, 0.6) }

if (!is.null(cfg$int_yr) && !is.null(cfg$intbio)) {
  int_yr  <- as.integer(cfg$int_yr)
  intbio  <- as.numeric(cfg$intbio)
  defaulted$intbio <- FALSE
} else if (min(ct) / max(ct) > 0.6) {
  int_yr  <- as.integer(mean(c(start_yr, end_yr)))
  intbio  <- startbio
} else if (min_yr_i > max_yr_i) {
  int_yr  <- yr[min_yr_i - 1]
  if (startbio[1] >= 0.5 && (int_yr - start_yr) < (end_yr - int_yr) && (min_ct / max_ct) > 0.3) {
    intbio <- c(0.2, 0.6)
  } else intbio <- c(0.01, 0.4)
} else {
  int_yr <- yr[max_yr_i - 1]
  intbio <- if ((startbio[1] >= 0.5 && (int_yr - start_yr) < (end_yr - int_yr)) ||
                (((max_ct - min_ct) / max_ct) / (max_yr_i - min_yr_i) > 0.04)) c(0.5, 0.9)
            else if (ct[which(yr == int_yr) - 5] / max_ct < 0.33) c(0.4, 0.8) else c(0.2, 0.6)
}

if (!is.null(cfg$endbio)) {
  endbio <- as.numeric(cfg$endbio); defaulted$endbio <- FALSE
} else {
  rawct_ratio <- ct_raw[nyr] / max(ct)
  endbio <- if (ct[nyr] / max(ct) > 0.8) c(0.4, 0.8)
            else if (rawct_ratio < 0.5) c(0.01, 0.4) else c(0.2, 0.6)
  if (endbio[1] > intbio[1] && ct[nyr] <= 1.1 * ct[which(yr == int_yr)]) endbio <- intbio
  if (endbio[1] > intbio[1]) endbio <- intbio
  if (endbio[2] == 0.4) {
    endbio[2] <- if (rawct_ratio < 0.05) 0.1
                 else if (rawct_ratio < 0.15) 0.2
                 else if (rawct_ratio < 0.35) 0.3 else 0.4
  }
}

if (mean(endbio) <= 0.5) {
  prior_k <- c(2 * max(ct) / mean(prior_r), 6 * max(ct) / mean(prior_r))
} else {
  prior_k <- c(2 * max(ct) / mean(prior_r), 10 * max(ct) / mean(prior_r))
}

# ---- r-k 联合采样 ---------------------------------------------------------
# 官方的两个搜索函数并不自洽：SchaeferMC 的签名里没有 end.yr，
# 但函数体（以及它转交给 SchaeferParallelSearch 的第 15 个参数）直接用 end.yr，
# 靠的是脚本顶层的全局变量。同理 yr 也是全局的。所以这里必须按官方变量名赋值，
# 不能只用 end_yr ——否则 foreach worker 里会报 object 'end.yr' not found，
# 或者更糟：若环境里恰有同名变量，会静静地用错年份窗口。
end.yr <- end_yr

mean_log_r <- mean(log(prior_r)); sd_log_r <- (log(prior_r[2]) - log(prior_r[1])) / 4
mean_log_k <- mean(log(prior_k)); sd_log_k <- (log(prior_k[2]) - log(prior_k[1])) / 4

set.seed(seed)
mvn_log_rk <- mvn(n = n_points, mean.log.r = mean_log_r, sd.log.r = sd_log_r,
                  mean.log.k = mean_log_k, sd.log.k = sd_log_k)
ri1 <- exp(mvn_log_rk[, 1]); ki1 <- exp(mvn_log_rk[, 2])

# ---- 搜索 ----------------------------------------------------------------
cat("CMSY: n=", n_points, " years=", nyr, " r_prior=", prior_r, "\n", sep = "")

mdat_all <- matrix(data = numeric(), ncol = 2 + nyr + 1)
steps <- list()

MCA <- SchaeferMC(ri = ri1, ki = ki1, startbio = startbio, int.yr = int_yr, intbio = intbio,
                  endbio = endbio, sigR = sigR, pt = FALSE, duncert = dataUncert,
                  startbins = 10, ni = ni)
mdat_all <- rbind(mdat_all, MCA[[1]])
steps[[length(steps) + 1]] <- list(stage = "initial", n_points = n_points,
                                   viable = nrow(mdat_all))
n_viable_b  <- nrow(mdat_all)
n_viable_pt <- length(unique(mdat_all[, 1]))
cat("viable trajectories:", n_viable_b, " r-k pairs:", n_viable_pt, "\n")

# 官方第 700 行的重采样：可行解 <= 400 时加点重找。保留这个行为，
# 但记录下来——重采样次数越多，说明这组数据越难被 CMSY 的窗口约束住。
if (n_viable_b <= 400) {
  attempts <- 0
  while (n_viable_b <= 400 && attempts < 3) {
    attempts <- attempts + 1
    n_new <- n_points * attempts
    mvn_log_rk <- mvn(n = n_new, mean.log.r = mean_log_r, sd.log.r = sd_log_r,
                      mean.log.k = mean_log_k, sd.log.k = sd_log_k)
    ri1 <- exp(mvn_log_rk[, 1]); ki1 <- exp(mvn_log_rk[, 2])
    if (attempts == 2 && n_viable_b < 50) {
      dataUncert <- 2 * dataUncert; sigR <- 2 * sigR
      ct <- ksmooth(x = yr, y = ct_raw, kernel = "normal", n.points = nyr, bandwidth = 4)$y
    }
    MCA <- SchaeferMC(ri = ri1, ki = ki1, startbio = startbio, int.yr = int_yr, intbio = intbio,
                      endbio = endbio, sigR = sigR, pt = FALSE, duncert = dataUncert,
                      startbins = if (attempts == 2 && n_viable_b < 50) 20 else 10,
                      ni = if (attempts == 2 && n_viable_b < 50) 2 * ni else ni)
    mdat_all <- rbind(mdat_all, MCA[[1]])
    n_viable_b  <- nrow(mdat_all)
    n_viable_pt <- length(unique(mdat_all[, 1]))
    steps[[length(steps) + 1]] <- list(stage = paste0("resample_", attempts),
                                       n_points = n_new, viable = n_viable_b,
                                       dataUncert = dataUncert, sigR = sigR)
    cat("resample", attempts, ": viable", n_viable_b, "\n")
  }
}

if (n_viable_b < 5) stop("fewer than 5 viable trajectories: this catch series cannot constrain r-k under the given priors")

rv_all  <- mdat_all[, 1]
kv_all  <- mdat_all[, 2]
btv_all <- mdat_all[, 3:(2 + nyr + 1)]

# ---- 参考点（官方第 636-695 行） -----------------------------------------
# r 取可行解的第 75 百分位，k 取第 25 百分位：不是「最好的解」，
# 是官方定的规则，偏向「较低生产力」一侧。这一点必须在报告里说清。
unique_rk <- unique(mdat_all[, 1:2])
rs <- unique_rk[, 1]; ks <- unique_rk[, 2]

r_est <- as.numeric(quantile(rs, 0.75))
ucl_r <- as.numeric(quantile(rs, 0.9875))
lcl_r <- exp(log(r_est) - (log(ucl_r) - log(r_est)))
k_est <- as.numeric(quantile(ks, 0.25))
lcl_k <- as.numeric(quantile(ks, 0.0125))
ucl_k <- exp(log(k_est) + (log(k_est) - log(lcl_k)))

in_ci <- rs >= lcl_r & rs <= ucl_r & ks >= lcl_k & ks <= ucl_k
MSYs <- rs[in_ci] * ks[in_ci] / 4
MSY_est <- median(MSYs)
lcl_MSY <- as.numeric(quantile(MSYs, 0.025)); ucl_MSY <- as.numeric(quantile(MSYs, 0.975))

rem      <- which(in_ci)
rem_btv  <- mdat_all[rem, 3:(2 + nyr + 1), drop = FALSE]
med_btv  <- apply(rem_btv, 2, median)
lcl_btv  <- apply(rem_btv, 2, quantile, probs = 0.025)
ucl_btv  <- apply(rem_btv, 2, quantile, probs = 0.975)

# B/Bmsy：Schaefer 下 Bmsy = K/2，而 btv 存的是 B/K，所以 B/Bmsy = 2*btv
b_bmsy     <- 2 * med_btv[1:nyr]
b_bmsy_lcl <- 2 * as.numeric(lcl_btv[1:nyr])
b_bmsy_ucl <- 2 * as.numeric(ucl_btv[1:nyr])

f_series     <- ct_raw / (med_btv[1:nyr] * k_est)
fmsy_est     <- r_est / 2
f_fmsy       <- f_series / ifelse(med_btv[1:nyr] < 0.25, fmsy_est * 4 * med_btv[1:nyr], fmsy_est)
f_fmsy_lcl   <- (ct_raw / (ucl_btv[1:nyr] * k_est)) / ifelse(med_btv[1:nyr] < 0.25, fmsy_est * 4 * med_btv[1:nyr], fmsy_est)
f_fmsy_ucl   <- (ct_raw / (lcl_btv[1:nyr] * k_est)) / ifelse(med_btv[1:nyr] < 0.25, fmsy_est * 4 * med_btv[1:nyr], fmsy_est)

last <- nyr
dd <- function(m, lo, hi, unit, note = NULL) {
  list(median = as.numeric(m), p025 = as.numeric(lo), p975 = as.numeric(hi),
       unit = unit, note = note)
}

key <- list(
  `_meta` = list(
    n_points_requested = n_points,
    n_points_total = sum(vapply(steps, function(s) s$n_points, numeric(1))),
    n_viable_trajectories = n_viable_b,
    n_viable_rk_pairs = n_viable_pt,
    n_resample_steps = length(steps) - 1L,
    seed = seed,
    elapsed_seconds = as.numeric(difftime(Sys.time(), t0, units = "secs")),
    catch_unit = "as_supplied",
    unit_note = "K, Bmsy, MSY and F are in the units of the supplied catch; no rescaling applied",
    steps = steps
  ),
  r    = dd(r_est, lcl_r, ucl_r, "1/time",
            "75th percentile of viable r; CMSY uses this rule, not the mode"),
  K    = dd(k_est, lcl_k, ucl_k, "catch unit",
            "25th percentile of viable K"),
  MSY  = dd(MSY_est, lcl_MSY, ucl_MSY, "catch unit/time",
            "median of r*k/4 over viable pairs inside the r-k quantile bounds"),
  Bmsy = dd(k_est / 2, lcl_k / 2, ucl_k / 2, "catch unit", "K/2 under the Schaefer assumption"),
  Fmsy = dd(fmsy_est, lcl_r / 2, ucl_r / 2, "1/time", "r/2"),
  B_Bmsy = dd(b_bmsy[last], b_bmsy_lcl[last], b_bmsy_ucl[last], "ratio",
              "median trajectory divided by Bmsy; last year of the series"),
  F_Fmsy = dd(f_fmsy[last], f_fmsy_lcl[last], f_fmsy_ucl[last], "ratio",
              "last year of the series"),
  depletion_B_B0 = dd(med_btv[last], as.numeric(lcl_btv[last]), as.numeric(ucl_btv[last]), "ratio",
                      "B/K in the last year, not B/Bmsy"),
  trajectory = list(
    year = as.integer(yr),
    B_Bmsy = as.numeric(b_bmsy),
    B_Bmsy_p025 = b_bmsy_lcl,
    B_Bmsy_p975 = b_bmsy_ucl,
    B_over_K = as.numeric(med_btv[1:nyr]),
    F_Fmsy = as.numeric(f_fmsy),
    catch = as.numeric(ct_raw)
  )
)

diag <- list(
  elapsed_seconds = as.numeric(difftime(Sys.time(), t0, units = "secs")),
  warnings = character(0),
  priors_used = list(
    r = prior_r,
    r_source = if (expert_r) "supplied" else paste0("resilience:", resilience),
    k = prior_k,
    startbio = startbio, intbio = intbio, endbio = endbio, int_yr = as.integer(int_yr),
    startbio_defaulted = defaulted$startbio,
    intbio_defaulted = defaulted$intbio,
    endbio_defaulted = defaulted$endbio,
    sigR = sigR, dataUncert = dataUncert, bw = bw, ni = ni
  ),
  search = list(n_viable_trajectories = n_viable_b, n_viable_rk_pairs = n_viable_pt,
                steps = steps),
  rk_bounds = list(r = c(lcl_r, ucl_r), k = c(lcl_k, ucl_k)),
  n_years = nyr,
  year_range = c(min(yr), max(yr))
)

write_json(key,  file.path(out_dir, "key_quantities.json"), auto_unbox = TRUE, digits = 8, pretty = TRUE)
write_json(diag, file.path(out_dir, "diagnostics.json"),  auto_unbox = TRUE, digits = 8, pretty = TRUE)

traj <- data.frame(year = yr, catch = ct_raw, B_over_K = med_btv[1:nyr],
                   B_over_K_p025 = as.numeric(lcl_btv[1:nyr]),
                   B_over_K_p975 = as.numeric(ucl_btv[1:nyr]),
                   B_Bmsy = b_bmsy, F_Fmsy = f_fmsy)
write.csv(traj, file.path(out_dir, "trajectory.csv"), row.names = FALSE)

cat("done in", round(diag$elapsed_seconds, 1), "s; B/Bmsy last year =", round(b_bmsy[last], 3), "\n")
