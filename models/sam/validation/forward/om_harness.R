#!/usr/bin/env Rscript
# =============================================================================
# SAM 独立正演：OM + 数据构造 + 拟合
#
# 这个脚本的前身（probe_harness.R）在 12 例上只收回 5 例真值，最差偏 1e10 倍。
# 定位后发现不是 SAM 的问题——用 nscod 的 MLE 参数做自模拟再重估，SAM 能收回
# 自己（末 SSB 比 0.98 / 0.81 / 0.89）。问题在构造，共五处错配，全部在下面修正：
#
#   D1  prop.f 与 SSB 的定义时点
#       SAM 的 SSB 在产卵时刻计算，已扣掉从年初到产卵的那段死亡。原先 OM 用
#       年初 N 算真值、却给 prop.f = 1（捕捞全在产卵前），偏差恰为 exp(-M)。
#       实测验证：SSB 估计/真值 = 0.8187 = exp(-0.2)，与 M = 0.2 精确吻合。
#       修正：prop.f = 0（捕捞在产卵后），真值用 (N * exp(-M)) %*% (mat * sw)。
#
#   D2  调查的取样时间
#       SAM 的预测指数是 q * N * exp(-Z * sampleTime)。原先把调查记在 time = 0
#       却按 q * N 生成，等于告诉估计器「调查在年中、但数据是年初的」。
#       修正：survey1 记 time = 0 且按 q * N 生成；survey2 记 time = 0.5 且按
#       q * N * exp(-0.5 Z) 生成。
#
#   D3  plus group
#       OM 在末龄累积，模型 conf$maxAgePlusGroup 必须同步为 1；且覆盖末龄的
#       调查要与 catch 同配置（SAM 会直接报断言）。原先两边不一致，末龄动力学
#       各算各的。
#
#   D4  估计器的参数化比 OM 冗余
#       defcon 默认给每个调查龄一个 q、一个 sd，还给 F 过程估年龄间相关系数
#       rho。OM 里两个调查都是常数 q、F 偏差在年龄间独立，于是 rho 被推到 1
#       的边界，Hessian 非正定（实测 6 例里 4 例 pdHess = FALSE）。
#       修正：survey 的 keyLogFpar / keyVarObs 都收成单一参数，corFlag = 0。
#
#   D5  观测权重不是「设定 sd」
#       传 weight = 1/sd^2 时，残差被 sqrt(1/weight) 缩放；但协方差矩阵仍由
#       exp(logSdLogObs) 决定，两者相乘才是有效 sd。实测 weight = 100 时残差
#       sd = 0.117，而 exp(logSdLogObs) = 1.147 仍被乘进去 —— 有效 sd 是
#       1.147 * 0.1，不是 0.1。原先既传 weight 又让 logSdLogObs 自由，
#       等于把观测噪声放到约 sd = 1 的量级，渔获的**水平**信息因此被稀释。
#       修正：不传 weight，让 logSdLogObs 自己估（与 nscod 官方配置一致；
#       实测收到 0.226，OM 真值 0.15）。
#
# 另外一条是「怎么评估」的教训，不是构造：
#   * 目标函数必须在**拟合点**上比较。在 defpar 处把渔获整体乘 2，目标函数只
#     动 −1.7；在拟合点是 +258.4。原先据此写下「渔获不携带水平信息」的结论，
#     是在错误的点上测出来的，已撤回（PLAN §5.5）。
#
# 用法：
#   Rscript om_harness.R recovery <out.json>          点估计恢复（前置门）
#   Rscript om_harness.R coverage <out.json> [k/n]    区间覆盖率（可分片）
# =============================================================================

suppressPackageStartupMessages({
  .libPaths(c(file.path(Sys.getenv("FAH_ROOT", Sys.getenv("FAH_ROOT", "G:/assess")), ".rlib"), .libPaths()))
  library(stockassessment)
})
if (!requireNamespace("jsonlite", quietly = TRUE)) stop("需要 jsonlite")

args <- commandArgs(trailingOnly = TRUE)
mode <- if (length(args) >= 1) args[[1]] else "recovery"
outfile <- if (length(args) >= 2) args[[2]] else "sam_forward.json"
part <- if (length(args) >= 3) args[[3]] else ""

YEARS <- 1991:2030
AGES <- 1:6
NATM <- 0.2   # 名字不能与 sim_om 的形参同名，否则默认值会自引用

# --- 静默执行：sam.fit 会往 stdout 打迭代，往 stderr 打警告 --------------------
quietly <- function(expr) {
  con <- file(tempfile(), open = "wt")
  sink(con, type = "output"); sink(con, type = "message")
  on.exit({ sink(type = "message"); sink(type = "output"); close(con) }, add = TRUE)
  force(expr)
}

# --- OM ----------------------------------------------------------------------
# 逐年递推 + plus group + Baranov 渔获 + 生存过程噪声 + 年龄间独立的 F 偏差。
# 与 SAM 相同的是指标定义（SSB 在产卵时刻、Fbar 在 fbarRange 内取均值），
# 不同的是动力学实现——这是「独立正演」的意义所在。
sim_om <- function(seed, Fbase, Fcv = 0.5, R0 = 2000, sigR = 0.6,
                   cv_catch = 0.15, cv_survey = 0.2, cv_survey2 = 0.3,
                   q1 = 0.3, q2 = 0.1, sd_Fage = 0.1, sd_proc = 0.12,
                   ny = length(YEARS), ages = AGES, M = NATM) {
  set.seed(seed)
  na <- length(ages)
  sel <- 1 / (1 + exp(-1.2 * (ages - 3)))
  sw  <- 0.01 * 100 * (1 - exp(-0.35 * ages))^3
  mat <- 1 / (1 + exp(-1.5 * (ages - 3.5)))

  e  <- rnorm(ny, 0, Fcv); cs <- cumsum(e) * 0.5
  Fy <- Fbase * exp(cs - mean(cs))
  # F 的偏差在年龄间独立：若完全由 sel 决定，SAM 会把年龄间相关系数推到 1
  Fmat <- Fy * t(matrix(rep(sel, ny), na, ny)) * exp(matrix(rnorm(ny * na, 0, sd_Fage), ny, na))
  eps <- matrix(rnorm(ny * na, 0, sd_proc), ny, na)
  R <- R0 * exp(rnorm(ny, 0, sigR))

  N <- matrix(0, ny, na); C <- matrix(0, ny, na); I1 <- matrix(0, ny, na); I2 <- matrix(0, ny, na)
  for (t in seq_len(ny)) {
    if (t == 1) {
      N[1, ] <- R[1] * exp(-M * (ages - 1))
      N[1, na] <- N[1, na] / (1 - exp(-M))          # plus group 的平衡态
    } else {
      S <- exp(-(M + Fmat[t - 1, ]) - eps[t - 1, ])
      N[t, 1] <- R[t]
      N[t, 2:na] <- N[t - 1, 1:(na - 1)] * S[1:(na - 1)]
      N[t, na] <- N[t, na] + N[t - 1, na] * S[na]
    }
    Z <- M + Fmat[t, ]
    C[t, ] <- N[t, ] * (Fmat[t, ] / Z) * (1 - exp(-Z))
    I1[t, ] <- q1 * N[t, ]                         # sampleTime = 0
    I2[t, ] <- q2 * N[t, ] * exp(-Z * 0.5)         # sampleTime = 0.5
  }
  list(N = N, C = C, Fmat = Fmat, sel = sel, sw = sw, mat = mat, M = M, ages = ages,
       Cobs = C * exp(matrix(rnorm(ny * na, 0, cv_catch), ny, na)),
       I1 = I1 * exp(matrix(rnorm(ny * na, 0, cv_survey), ny, na)),
       I2 = I2 * exp(matrix(rnorm(ny * na, 0, cv_survey2), ny, na)),
       # D1：产卵时刻的 SSB（已扣一段自然死亡）
       ssb = as.numeric((N * exp(-M)) %*% (mat * sw)),
       fbar = rowMeans(Fmat[, 4:6]),
       cv_catch = cv_catch, cv_survey = cv_survey, cv_survey2 = cv_survey2)
}

mk_dat <- function(om, years = YEARS) {
  ny <- length(years); na <- length(om$ages)
  dn <- list(as.character(years), as.character(om$ages))
  Cn <- om$Cobs; dimnames(Cn) <- dn
  I1 <- om$I1; dimnames(I1) <- dn; attr(I1, "time") <- 0
  I2 <- om$I2[, 1:(na - 1)]; colnames(I2) <- as.character(om$ages)[1:(na - 1)]
  rownames(I2) <- dn[[1]]; attr(I2, "time") <- 0.5
  sw <- matrix(rep(om$sw, each = ny), ny, na, dimnames = dn)
  mo <- matrix(rep(om$mat, each = ny), ny, na, dimnames = dn)
  nm <- matrix(rep(om$M, each = ny), ny, na, dimnames = dn)
  a3 <- function(x) array(x, dim = c(ny, na, 1), dimnames = list(dn[[1]], dn[[2]], "1"))
  dat <- setup.sam.data(
    residual.fleets = Cn, surveys = list(s1 = I1, s2 = I2),
    prop.mature = mo, stock.mean.weight = sw,
    catch.mean.weight = a3(sw), dis.mean.weight = a3(sw), land.mean.weight = a3(sw),
    natural.mortality = nm, land.frac = a3(1), prop.f = a3(0),   # D1
    prop.m = matrix(1, ny, na, dimnames = dn))
  conf <- defcon(dat)
  conf$keyLogFsta[1, ] <- 0:(na - 1)          # 逐龄 F
  conf$keyVarF[1, ]    <- c(0, 1, 1, 1, 1, 1)
  conf$corFlag         <- 0L                  # D4：F 偏差年龄间独立
  conf$maxAgePlusGroup <- c(1L, 1L, 0L)       # D3
  conf$keyLogFpar[2, ] <- 0                   # D4：调查单一 q
  conf$keyLogFpar[3, ] <- c(1, 1, 1, 1, 1, -1)
  conf$keyVarObs[2, ]  <- 0                   # D4：调查单一 sd
  conf$keyVarObs[3, ]  <- c(1, 1, 1, 1, 1, -1)
  list(dat = dat, conf = conf)
}

fit_one <- function(seed, Fbase, with_coverage = FALSE) {
  om <- sim_om(seed, Fbase)
  o  <- mk_dat(om)
  fit <- tryCatch(quietly(sam.fit(o$dat, o$conf, defpar(o$dat, o$conf))),
                  error = function(e) e)
  # 不写耗时：仓库约定结果文件不含时间戳/耗时等易变字段（见 test_sam_validation.py），
  # 否则同一输入两次运行的证据无法逐字节比对。
  rec <- list(seed = seed, Fbase = Fbase,
              nobs = o$dat$nobs, no_fleets = o$dat$noFleets)
  if (inherits(fit, "error")) { rec$error <- conditionMessage(fit); return(rec) }

  rec$convergence <- as.integer(fit$opt$convergence)
  rec$pd_hess <- isTRUE(tryCatch(fit$sdrep$pdHess, error = function(e) NA))
  rec$objective <- as.numeric(fit$opt$objective)
  rec$max_grad <- tryCatch(as.numeric(max(abs(fit$sdrep$gradient.fixed))),
                           error = function(e) NA_real_)

  # SAM 报的区间就是 log 尺度上的 y ± 2 sd（tables.R::tableit.sam），
  # 名义覆盖 = P(|Z| <= 2) = 0.9545。
  grab <- function(what) {
    idx <- names(fit$sdrep$value) == what
    list(log = as.numeric(fit$sdrep$value[idx]), sd = as.numeric(fit$sdrep$sd[idx]))
  }
  s <- grab("logssb"); f <- grab("logfbar")
  ny <- length(YEARS)
  rec$ssb_terminal <- list(est = exp(s$log[ny]), sd_log = s$sd[ny], true = om$ssb[ny])
  rec$fbar_terminal <- list(est = exp(f$log[ny]), sd_log = f$sd[ny], true = om$fbar[ny])
  rec$ssb_ratio  <- rec$ssb_terminal$est / rec$ssb_terminal$true
  rec$fbar_ratio <- rec$fbar_terminal$est / rec$fbar_terminal$true
  # 覆盖率只在 coverage 模式下记录：门只看点估计，不许顺手把区间判定也塞进来，
  # 否则「探针」和「实验」的证据就分不开了（旧探针正是靠 coverage_computed=FALSE 守这条）。
  if (with_coverage) {
    rec$ssb_covered  <- abs(s$log[ny] - log(om$ssb[ny])) <= 2 * s$sd[ny]
    rec$fbar_covered <- abs(f$log[ny] - log(om$fbar[ny])) <= 2 * f$sd[ny]
  }
  rec
}

write_json <- function(obj, path) {
  jsonlite::write_json(obj, path, auto_unbox = TRUE, digits = NA,
                       pretty = TRUE, na = "null")
  cat("[done]", path, "\n")
}

# =============================================================================
# 只有直接 Rscript 执行时才跑驱动；被 source() 时只提供函数
is_main <- local({
  a <- commandArgs(FALSE)
  f <- sub("^--file=", "", grep("^--file=", a, value = TRUE))
  length(f) == 1L && basename(f) == "om_harness.R"
})
if (is_main) {

if (mode == "recovery") {
  grid <- expand.grid(Fbase = c(0.20, 0.40, 0.70), seed = c(1, 2), stringsAsFactors = FALSE)
  recs <- lapply(seq_len(nrow(grid)), function(i) fit_one(grid$seed[i], grid$Fbase[i]))
  for (r in recs) {
    cat(sprintf("[recovery] F=%.2f seed=%d : %s\n", r$Fbase, r$seed,
                if (is.null(r$error)) sprintf("SSB %.3f Fbar %.3f pd=%s conv=%d",
                                              r$ssb_ratio, r$fbar_ratio,
                                              r$pd_hess, r$convergence)
                else paste("FAIL", r$error)))
  }
  write_json(list(mode = "recovery", package_version = as.character(packageVersion("stockassessment")),
                  r_version = R.version.string, cases = recs), outfile)
  quit(save = "no", status = 0)
}

if (mode == "coverage") {
  scenarios <- c(0.20, 0.50, 0.80)
  nrep <- 100L
  jobs <- do.call(rbind, lapply(seq_along(scenarios), function(i)
    data.frame(Fbase = scenarios[i], rep = seq_len(nrep), seed = 1000L * i + seq_len(nrep))))
  if (nzchar(part)) {                       # 交错分片，避免按情景切分
    pv <- as.integer(strsplit(part, "/")[[1]]); k <- pv[1]; np <- pv[2]
    jobs <- jobs[((seq_len(nrow(jobs)) - 1) %% np) + 1 == k, , drop = FALSE]
  }
  recs <- vector("list", nrow(jobs))
  for (i in seq_len(nrow(jobs))) {
    recs[[i]] <- fit_one(jobs$seed[i], jobs$Fbase[i], with_coverage = TRUE)
    r <- recs[[i]]
    cat(sprintf("[cov] %d/%d F=%.2f rep=%d seed=%d : %s\n", i, nrow(jobs), r$Fbase,
                jobs$rep[i], r$seed,
                if (is.null(r$error)) sprintf("SSB %.3f covered=%s pd=%s",
                                              r$ssb_ratio, r$ssb_covered, r$pd_hess)
                else paste("FAIL", r$error)))
    if (i %% 10 == 0) write_json(list(mode = "coverage", part = part,
                                      scenarios = scenarios, nrep = nrep,
                                      complete = FALSE, cases = recs[seq_len(i)]), outfile)
  }
  write_json(list(mode = "coverage", part = part, scenarios = scenarios, nrep = nrep,
                  complete = TRUE, cases = recs), outfile)
  quit(save = "no", status = 0)
}

stop("未知 mode: ", mode)
}  # end if (is_main)
