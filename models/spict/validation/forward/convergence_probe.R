#!/usr/bin/env Rscript
# 收敛码诊断：`opt$convergence = 1` 到底是模型错配、迭代用尽，还是数值分辨率不够。
#
# 2026-11-23 的结论与证据（本脚本就是把它变成可复现的东西）：
#   1. 不是模型错配——同一份数据的解析 Hessian 正定，条件数约 24；
#   2. 不是迭代用尽——内层 maxit 从 1000 提到 50000，噪声与参数逐位不变；
#   3. 是**目标函数被量化**：Laplace 近似要内层优化 1314 维随机效应，
#      外层看到的 f 在 1e-7 尺度上有约 1e-4 的跳变（sd≈3.4e-5），
#      而剩余可改善量（乐观上界 gᵀg/2λmin）只有 6.6e-5，比噪声还小。
#      nlminb 报 "false convergence (8)" 是对这一情形的**正确**行为。
#
# 一个必须写下来的坑：`fit.spict()` 的返回对象里**没有 `$sdrep` 字段**，
# `is.null(f$sdrep)` 恒为 TRUE。Hessian 一直都在（`f$value`/`f$sd` 即 sdreport 内容），
# 要 pdHess 得自己 `TMB::sdreport(f$obj)`。用 `is.null(f$sdrep)` 判断「有没有 Hessian」
# 会得出「所有拟合都没有 Hessian」的错误结论——检查项存在 ≠ 检查有效。
#
# 用法: Rscript convergence_probe.R <情景目录> [输出csv]
args <- commandArgs(trailingOnly = TRUE)
dir <- args[[1]]
out <- if (length(args) >= 2) args[[2]] else file.path(dir, "convergence_diag.csv")
suppressPackageStartupMessages(library(spict))
reps <- sort(list.dirs(dir, recursive = FALSE, full.names = TRUE))
reps <- reps[file.exists(file.path(reps, "truth.json"))]

prep <- function(rd, shift) {
  catch <- read.csv(file.path(rd, "catch.csv")); index <- read.csv(file.path(rd, "index.csv"))
  tr <- jsonlite::fromJSON(file.path(rd, "truth.json"), simplifyVector = FALSE)
  inp <- check.inp(list(timeC = catch$time, obsC = catch$obsC, dtc = 1,
                        timeI = index$time, obsI = index$obsI, dti = 1))
  inp$ini$logn <- log(2);      inp$phases$logn <- -1
  inp$ini$logsdf <- log(1e-6); inp$phases$logsdf <- -1
  inp$ini$logsdc <- log(1e-6); inp$phases$logsdc <- -1
  inp$ini$logq <- log(tr$params$q); inp$phases$logq <- -1
  # 第二次拟合从偏移初值出发，检验「结果是否依赖起点」
  inp$ini$logm <- inp$ini$logm + shift
  inp$ini$logK <- inp$ini$logK + shift
  list(inp = inp, tr = tr)
}

# 目标函数的跳变量：沿 logm 走 ±k·1e-7 看 f 偏离，理论二次项此时应 < 1e-8
noise_sd <- function(obj, par0) {
  base <- obj$fn(par0)
  v <- sapply(-6:6, function(k) { e <- numeric(length(par0)); e[1] <- k * 1e-7; obj$fn(par0 + e) - base })
  sd(v)
}

rows <- list()
for (rd in reps) {
  rep_id <- basename(rd)
  a <- prep(rd, 0); b <- prep(rd, 0.05)
  fa <- tryCatch(suppressWarnings(spict::fit.spict(a$inp)), error = function(e) NULL)
  fb <- tryCatch(suppressWarnings(spict::fit.spict(b$inp)), error = function(e) NULL)
  if (is.null(fa)) { cat(sprintf("%-12s 第一次拟合失败\n", rep_id)); next }
  pa <- fa$opt$par
  sdr <- tryCatch(TMB::sdreport(fa$obj), error = function(e) NULL)
  H <- tryCatch(optimHess(pa, fa$obj$fn, fa$obj$gr), error = function(e) NULL)
  lam <- if (is.null(H)) NA else min(abs(eigen(H, symmetric = TRUE, only.values = TRUE)$values))
  g <- fa$obj$gr(pa)
  gain <- sum(g^2) / (2 * lam)          # 乐观上界：沿最速下降还能降多少
  nz <- noise_sd(fa$obj, pa)
  dpar <- if (is.null(fb)) NA else max(abs(fb$opt$par - pa))
  dobj <- if (is.null(fb)) NA else abs(fb$opt$objective - fa$opt$objective)
  rows[[length(rows) + 1]] <- data.frame(
    rep = rep_id,
    conv = fa$opt$convergence,
    conv_restart = if (is.null(fb)) NA else fb$opt$convergence,
    obj = fa$opt$objective,
    pdHess = if (is.null(sdr)) NA else sdr$pdHess,
    max_grad = max(abs(g)),
    lambda_min = lam,
    gain_upper = gain,
    noise_sd = nz,
    gain_over_noise = gain / nz,
    max_dpar_restart = dpar,
    abs_dobj_restart = dobj,
    n_obs = sum(!is.na(fa$inp$obsC)) + sum(!is.na(fa$inp$obsI))
  )
  r <- rows[[length(rows)]]
  cat(sprintf("%-12s conv=%d(重启 %s) pdHess=%-5s max|g|=%.2e λmin=%.1f 增益/噪声=%.2f Δpar=%.1e Δobj=%.1e\n",
              r$rep, r$conv, ifelse(is.na(r$conv_restart), "失败", r$conv_restart),
              as.character(r$pdHess), r$max_grad, r$lambda_min, r$gain_over_noise,
              r$max_dpar_restart, r$abs_dobj_restart))
}
tab <- do.call(rbind, rows)
write.csv(tab, out, row.names = FALSE)
cat(sprintf("\n%d 例：conv=0 的 %d 例，conv≠0 的 %d 例；pdHess 全部为 TRUE？ %s\n",
            nrow(tab), sum(tab$conv == 0), sum(tab$conv != 0), all(tab$pdHess)))
cat(sprintf("增益/噪声 的中位数 = %.2f（<1 即优化器无法分辨剩余改善）\n", median(tab$gain_over_noise)))
cat(sprintf("两次拟合 max|Δpar| 的最大值 = %.2e；|Δobj| 的最大值 = %.2e\n",
            max(tab$max_dpar_restart, na.rm = TRUE), max(tab$abs_dobj_restart, na.rm = TRUE)))

# ---- 自动判定：三条全过才允许「收敛码不作门槛」 ----
# 阈值是预注册的（写在本脚本里，不随结果调整）：
#   · Δpar < 1e-2：初值挪动 0.05 后参数位移不到 1%（估计的标准误约 0.1 量级）
#   · Δobj < 1e-3：目标函数位移小于对数似然的可报告精度
# 若哪天换了数据或模型，这两条不再成立，说明 conv 码真的携带信息，那时必须回头重审。
ok_hess <- all(tab$pdHess)
ok_par  <- max(tab$max_dpar_restart, na.rm = TRUE) < 1e-2
ok_obj  <- max(tab$abs_dobj_restart, na.rm = TRUE) < 1e-3
cat(sprintf("判定：pdHess 全 TRUE=%s；Δpar<1e-2=%s；Δobj<1e-3=%s → %s\n",
            ok_hess, ok_par, ok_obj,
            ifelse(ok_hess && ok_par && ok_obj,
                   "收敛码不携带区间可用性信息，可不用作筛选条件",
                   "不成立，收敛码必须继续当门槛")))
cat("写出: ", out, "\n", sep = "")
if (!(ok_hess && ok_par && ok_obj)) quit(status = 3)
