#!/usr/bin/env Rscript
# =============================================================================
# 【已作废，保留作反面记录】2026-11-25 起由 om_harness.R 取代。
#
# 为什么保留：本文件生成的 12 例（其中 7 例 SSB 偏 1e4–1e10 倍）是「构造错配会让
# 收敛码与 Hessian 全部失效」这一现象的唯一原始记录（PLAN §5.4、model.yaml L05）。
# 为什么作废：那 7 例崩解已被查明来自五处构造错配（PLAN §6.2 D1–D5），修正后
# 同样的崩解一例都不再出现。**不要**再用本文件的数值下任何关于 SAM 的结论。
#
# 旧文件头的说明保留在下面，其中「权重必须传」一条已作废（D5）。
# =============================================================================
# SAM 独立正演：**可行性探针**（不是覆盖率实验）
#
# 这个脚本回答的问题只有一个：
#   「用自建年龄结构 OM 生成数据 → 喂给 sam.fit，点估计能不能收回真值？」
# 回答不了、也不许回答的问题是：
#   「区间覆盖多少」——覆盖率判据还没预注册，先看数值就等于先看答案。
#
# 用法：
#   Rscript probe_harness.R ident <out.json>     识别性扫描（本脚本的主体）
#   Rscript probe_harness.R p1    <out_dir>      构造缺陷 1：没有 surveys（会崩）
#   Rscript probe_harness.R p2    <out_dir>      构造缺陷 2：prop.m 无 dimnames（会崩）
#
# 三条已实测的构造约束（都写进 PLAN §5）：
#   * setup.sam.data() 在 surveys = NULL 时不会给提示，而是在末尾用未定义的
#     minWeek 报 "object 'minWeek' not found"——先建渔获再加调查这条路走不通。
#   * prop.m 缺省时 setup.sam.data 会造一个无 dimnames 的矩阵，其后的
#     cutY() 按 rownames 取子集，得到 0 行；TMB 随即以 Eigen 断言终止进程
#     （tryCatch 接不住）。必须显式给带 dimnames 的逐年逐龄矩阵。
#   * 观测权重缺省（NA）时，A_obs.cpp 把 sqrtW 置为 1，即对数尺度上 sd = 1，
#     par.logSdLogObs 只在 predVarObsLink >= 0 时才参与。要让估计器按
#     OM 的噪声水平拟合，必须通过 attr(m, "weight") = 1/sd^2 传入
#     （fixVarToWeight = 0 时 sd = 1/sqrt(weight)）。
#     这条不是「调参」，是把 OM 的观测假定如实告诉估计器。
# =============================================================================

suppressPackageStartupMessages({
  .libPaths(c(file.path(Sys.getenv("FAH_ROOT", Sys.getenv("FAH_ROOT", "G:/assess")), ".rlib"), .libPaths()))
  library(stockassessment)
})

args <- commandArgs(trailingOnly = TRUE)
case <- if (length(args) >= 1) args[[1]] else "ident"
out <- if (length(args) >= 2) args[[2]] else "."
if (case != "ident") dir.create(out, recursive = TRUE, showWarnings = FALSE)

# --- OM：与 SAM 结构不同的正演 -----------------------------------------------
# 差异点在「动力学」：逐年递推、plus group、Baranov 渔获、F 走独立轨迹。
# 相同点是「指标定义」：SSB = sum(N * mat * w)，Fbar = fbarRange 内 F 的均值。
# 定义必须相同，否则测出来的是「两边在算两个东西」（LBSPR 那边的原话）。
sim_om <- function(seed, Fbase, Fcv = 0.25, R0 = 1000, sigR = 0.5,
                   cv_catch = 0.1, cv_survey = 0.2, q1 = 0.3, q2 = 0.06,
                   cv_survey2 = 0.3, ny = 40, ages = 1:6, M = 0.2) {
  set.seed(seed)
  na <- length(ages)
  sel <- 1 / (1 + exp(-1.0 * (ages - 2.5)))
  sw  <- 0.01 * 100 * (1 - exp(-0.35 * ages))^3
  mat <- 1 / (1 + exp(-1.5 * (ages - 3.5)))
  # F 必须有年际变动：F 恒定会让 SAM 的 F 过程方差塌到 0，
  # 尺度方向随之变成平台，MLE 直接滑走（实测见 PLAN §5.4）。
  e <- rnorm(ny, 0, Fcv)
  cs <- cumsum(e) * 0.6
  Fy <- Fbase * exp(cs - mean(cs))
  R <- R0 * exp(rnorm(ny, 0, sigR))
  N <- matrix(0, ny, na); C <- matrix(0, ny, na)
  for (t in seq_len(ny)) {
    if (t == 1) {
      N[1, ] <- R[1] * exp(-M * (ages - 1))
    } else {
      Zp <- M + Fy[t - 1] * sel
      N[t, 1] <- R[t]
      N[t, 2:na] <- N[t - 1, 1:(na - 1)] * exp(-Zp[1:(na - 1)])
      N[t, na] <- N[t, na] + N[t - 1, na] * exp(-Zp[na])   # plus group
    }
    Z <- M + Fy[t] * sel
    C[t, ] <- N[t, ] * (Fy[t] * sel / Z) * (1 - exp(-Z))
  }
  list(N = N, C = C,
       Cobs = C * exp(matrix(rnorm(ny * na, 0, cv_catch), ny, na)),
       I1 = q1 * N * exp(matrix(rnorm(ny * na, 0, cv_survey), ny, na)),
       I2 = q2 * N * exp(matrix(rnorm(ny * na, 0, cv_survey2), ny, na)),
       ssb = as.numeric(N %*% (mat * sw)),
       fbar = Fy * mean(sel[5:6]),   # 与 conf$fbarRange = c(4,6) 对齐（年龄索引 4..6）
       sel = sel, sw = sw, mat = mat, M = M, ages = ages,
       cv_catch = cv_catch, cv_survey = cv_survey, cv_survey2 = cv_survey2)
}

mk_dat <- function(om, years = 1991:2030, two_surveys = TRUE) {
  ny <- length(years); na <- length(om$ages)
  dn <- list(as.character(years), as.character(om$ages))
  Cn <- om$Cobs; dimnames(Cn) <- dn
  attr(Cn, "weight") <- matrix(1 / om$cv_catch^2, ny, na)
  I1 <- om$I1; dimnames(I1) <- dn; attr(I1, "time") <- 0.5
  attr(I1, "weight") <- matrix(1 / om$cv_survey^2, ny, na)
  surveys <- list(s1 = I1)
  if (two_surveys) {
    I2 <- om$I2[, 2:na]; colnames(I2) <- as.character(om$ages)[2:na]
    rownames(I2) <- dn[[1]]; attr(I2, "time") <- 0.5
    attr(I2, "weight") <- matrix(1 / om$cv_survey2^2, ny, na - 1)
    surveys$s2 <- I2
  }
  sw <- matrix(rep(om$sw, each = ny), ny, na, dimnames = dn)
  mo <- matrix(rep(om$mat, each = ny), ny, na, dimnames = dn)
  nm <- matrix(rep(om$M, each = ny), ny, na, dimnames = dn)
  a3 <- function(x) array(x, dim = c(ny, na, 1),
                          dimnames = list(dn[[1]], dn[[2]], "1"))
  dat <- setup.sam.data(
    residual.fleets = Cn, surveys = surveys,
    prop.mature = mo, stock.mean.weight = sw,
    catch.mean.weight = a3(sw), dis.mean.weight = a3(sw), land.mean.weight = a3(sw),
    natural.mortality = nm, land.frac = a3(1), prop.f = a3(1),
    # prop.m 必须显式给（见文件头第 2 条）
    prop.m = matrix(1, ny, na, dimnames = dn))
  conf <- defcon(dat)
  conf$keyLogFsta[1, ] <- 0:(na - 1)      # 逐龄 F 时间序列
  conf$maxAgePlusGroup <- rep(0L, dat$noFleets)
  list(dat = dat, conf = conf)
}

write_probe <- function(recs, path, extra = list()) {
  obj <- list(
    probe = "sam_forward_harness_feasibility",
    package_version = as.character(packageVersion("stockassessment")),
    r_version = R.version.string,
    # 明确写下「本探针没有算覆盖率」，防止这份证据被当成校准结果引用
    coverage_computed = FALSE,
    cases = recs)
  obj <- c(obj, extra)
  jsonlite::write_json(obj, path, auto_unbox = TRUE, digits = NA,
                       pretty = TRUE, na = "null")
  cat("[done]", path, "\n")
}

# =============================================================================
# case = ident
# =============================================================================
if (case == "ident") {
  grid <- expand.grid(Fbase = c(0.30, 0.50, 0.70), two = c(TRUE, FALSE),
                      seed = c(11, 12), stringsAsFactors = FALSE)
  recs <- vector("list", nrow(grid))
  for (i in seq_len(nrow(grid))) {
    g <- grid[i, ]
    om <- sim_om(g$seed, g$Fbase)
    o <- mk_dat(om, two_surveys = g$two)
    par <- defpar(o$dat, o$conf)
    rec <- list(Fbase = g$Fbase, two_surveys = g$two, seed = g$seed,
                n_fleets = o$dat$noFleets, nobs = o$dat$nobs,
                weight_all_set = !anyNA(o$dat$weight))
    t0 <- Sys.time()
    fit <- tryCatch(sam.fit(o$dat, o$conf, par),
                    error = function(e) { rec$error <- conditionMessage(e); NULL })
    rec$elapsed_seconds <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 2)
    if (!is.null(fit)) {
      st <- ssbtable(fit); ft <- fbartable(fit)
      rec$convergence <- as.integer(fit$opt$convergence)
      rec$objective <- as.numeric(fit$opt$objective)
      rec$pd_hess <- isTRUE(tryCatch(fit$sdrep$pdHess, error = function(e) NA))
      rec$ssb_terminal_est <- as.numeric(tail(st[, "Estimate"], 1))
      rec$ssb_terminal_true <- as.numeric(tail(om$ssb, 1))
      rec$ssb_ratio <- rec$ssb_terminal_est / rec$ssb_terminal_true
      rec$fbar_terminal_est <- as.numeric(tail(ft[, "Estimate"], 1))
      rec$fbar_terminal_true <- as.numeric(tail(om$fbar, 1))
      rec$fbar_ratio <- rec$fbar_terminal_est / rec$fbar_terminal_true
      # 判据之外的观察：真值是否落在报出的区间里（单例，不作结论）
      rec$ssb_inside_ci <- rec$ssb_terminal_true >= tail(st[, "Low"], 1) &&
        rec$ssb_terminal_true <= tail(st[, "High"], 1)
    }
    recs[[i]] <- rec
    cat(sprintf("[ident] F=%.2f two=%s seed=%d : %s\n", g$Fbase, g$two, g$seed,
                if (is.null(rec$error)) sprintf("ratio %.3g (conv %d)", rec$ssb_ratio,
                                                rec$convergence) else paste("FAIL", rec$error)))
  }

  # 渔获观测的敏感性：整体翻倍，目标函数变多少？
  # 用固定参数（run = FALSE）评估，避免把优化路径的影响混进来。
  om <- sim_om(11, 0.50)
  o <- mk_dat(om, two_surveys = TRUE)
  par <- defpar(o$dat, o$conf)
  th <- unlist(par)
  f0 <- sam.fit(o$dat, o$conf, par, run = FALSE)
  obj0 <- as.numeric(f0$obj$fn(th))
  d2 <- o$dat; ci <- which(d2$aux[, "fleet"] == 1)
  d2$logobs[ci] <- d2$logobs[ci] + log(2)
  obj_catch <- as.numeric(sam.fit(d2, o$conf, par, run = FALSE)$obj$fn(th))
  d3 <- o$dat; si <- which(d3$aux[, "fleet"] == 2)
  d3$logobs[si] <- d3$logobs[si] + log(2)
  obj_surv <- as.numeric(sam.fit(d3, o$conf, par, run = FALSE)$obj$fn(th))

  extra <- list(
    objective_sensitivity = list(
      base = obj0,
      catch_doubled = obj_catch,
      catch_delta = obj_catch - obj0,
      catch_n_obs = length(ci),
      survey_doubled = obj_surv,
      survey_delta = obj_surv - obj0,
      survey_n_obs = length(si),
      note = paste("Same parameters, only observations shifted by log(2).",
                   "A near-zero catch delta means the catch observations carry",
                   "almost no information about scale in this configuration.")))
  write_probe(recs, out, extra)
  quit(save = "no", status = 0)
}

# =============================================================================
# case = p1 / p2：两个构造缺陷（预期以非零码退出）
# =============================================================================
om <- sim_om(11, 0.3)
ny <- 40; na <- length(om$ages); dn <- list(as.character(1991:2030), as.character(om$ages))
Cn <- om$Cobs; dimnames(Cn) <- dn
sw <- matrix(rep(om$sw, each = ny), ny, na, dimnames = dn)
mo <- matrix(rep(om$mat, each = ny), ny, na, dimnames = dn)
nm <- matrix(rep(om$M, each = ny), ny, na, dimnames = dn)
a3 <- function(x) array(x, dim = c(ny, na, 1), dimnames = list(dn[[1]], dn[[2]], "1"))

if (case == "p1") {
  cat("[p1] 只给渔获、不给调查：\n")
  d <- setup.sam.data(residual.fleets = Cn, prop.mature = mo, stock.mean.weight = sw,
                      catch.mean.weight = a3(sw), dis.mean.weight = a3(sw),
                      land.mean.weight = a3(sw), natural.mortality = nm,
                      land.frac = a3(1), prop.f = a3(1),
                      prop.m = matrix(1, ny, na, dimnames = dn))
  cat("[p1] 竟然成功了，未复现：", class(d), "\n")
  quit(save = "no", status = 0)
}

if (case == "p2") {
  cat("[p2] 不给 prop.m（dimnames 缺失）：\n")
  d <- setup.sam.data(residual.fleets = Cn, surveys = list(s1 = {
    x <- om$I1; dimnames(x) <- dn; attr(x, "time") <- 0.5; x
  }), prop.mature = mo, stock.mean.weight = sw,
    catch.mean.weight = a3(sw), dis.mean.weight = a3(sw), land.mean.weight = a3(sw),
    natural.mortality = nm, land.frac = a3(1), prop.f = a3(1))
  cat("[p2] propM 维度:", paste(dim(d$propM), collapse = "x"), "\n")
  conf <- defcon(d); par <- defpar(d, conf)
  fit <- sam.fit(d, conf, par)       # 预期：TMB/Eigen 断言，进程终止
  cat("[p2] 竟然拟合成功，未复现：", fit$opt$objective, "\n")
  quit(save = "no", status = 0)
}

stop("未知 case: ", case)
