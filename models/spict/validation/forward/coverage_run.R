#!/usr/bin/env Rscript
# 覆盖率试跑：按 PLAN §4 的判据，算终端年 B/Bmsy 与 F/Fmsy 的 95% 区间覆盖率。
#
# 为什么有两臂（q 自由 / q 钉真值）：
#   实测发现「渔获 + 单一比例指数」下 (r,K,q) 存在尺度退化——B→sB、K→sK、q→q/s、
#   F→F/s 会得到逐位相同的渔获与指数。q 自由时优化器落在这条脊的哪个点上不受数据
#   约束，于是点估计与区间都随初始值漂移。q 钉住后（FLAT rep1）r 回到 0.96×、K 回到
#   1.01×，证明模型与数据本身是自洽的。两臂并列，才能把「区间宽度」与「尺度不可识别」
#   分开——只报一臂会把后者记成前者的错。
#
# 区间取法：get.par("<log名>", exp = TRUE, CI = 0.95)。
#   CI 是**概率水平**（spict:::get.par 前两行：zscore <- qnorm(CI + (1-CI)/2)），
#   写 CI = TRUE 会得到 qnorm(1) = Inf。这一点在 2026-11-22 已经踩过一次。
#
# 收敛码为什么不作为筛选条件（2026-11-23 查明，证据见 evidence/forward_pilot/convergence_diag.csv）：
#   10/12 例报 convergence = 1 / "false convergence (8)"，但那是**目标函数被量化**，
#   不是模型错配。定量依据（convergence_probe.R）：
#     · 同一 rep 沿 logm ±k·1e-7 扫描，f 的偏离在 1e-4 量级随机跳动，
#       而该处二次项理论值 < 1e-8 —— f 在此尺度上是阶梯，不是光滑函数；
#     · 内层 maxit 1000→20000、inner.control$tol 1e-8→1e-14，噪声 sd 恒为 3.8e-5；
#     · 三种优化器（nlminb / BFGS / Nelder-Mead）给出的 par 在小数点后 8 位一致；
#     · 12/12 例 pdHess = TRUE，cov.fixed 的最小特征值 76–77（条件数约 24）。
#   所以门槛改用连续量：pdHess、梯度范数、cov.fixed 条件数、初值扰动下的 Δpar。
#   conv 码照旧记录在 CSV 里，只作描述。
#
# 一个必须写下来的坑：`fit.spict()` 的返回对象**没有 `$sdrep` 字段**，
# `is.null(f$sdrep)` 恒为 TRUE；Hessian 一直在 `f$pdHess` / `f$cov.fixed` / `f$value`。
# 用 `is.null(f$sdrep)` 判「有没有 Hessian」会得出「全都没有」的错误结论。
args <- commandArgs(trailingOnly = TRUE)
dir <- args[[1]]
qmode <- args[[2]]                    # "fixed" | "free"
sdfmode <- if (length(args) >= 3) args[[3]] else "1e-6"   # "free" | 数值字符串
# 第 4 个可选参数 "k/n"：只跑第 k 片（交错取样 i, i+n, i+2n…）。
# 为什么要分片：sdf 自由时单例拟合约 3–5 分钟（钉住时 18 秒），100 例串行要 8 小时。
# 交错而非连续切块，是为了让某片碰到慢样本时不至于整体拖尾。
partspec <- if (length(args) >= 4) args[[4]] else ""
suppressPackageStartupMessages(library(spict))
reps <- sort(list.dirs(dir, recursive = FALSE, full.names = TRUE))
if (nzchar(partspec)) {
  pv <- as.integer(strsplit(partspec, "/")[[1]])
  k <- pv[1]; np <- pv[2]
  stopifnot(k >= 1, k <= np, np >= 1)
  reps <- reps[((seq_along(reps) - 1) %% np) + 1 == k]
  cat(sprintf("分片 %d/%d：本轮跑 %d 例\n", k, np, length(reps)))
}

cover <- function(f, name, truth) {
  v <- get.par(name, f, exp = TRUE, CI = 0.95)
  i <- nrow(v)
  c(lo = as.numeric(v[i, "ll"]), est = as.numeric(v[i, "est"]), hi = as.numeric(v[i, "ul"]),
    inside = as.numeric(v[i, "ll"] <= truth && truth <= v[i, "ul"]))
}

rows <- list()
for (rd in reps) {
  catch <- read.csv(file.path(rd, "catch.csv")); index <- read.csv(file.path(rd, "index.csv"))
  tr <- jsonlite::fromJSON(file.path(rd, "truth.json"), simplifyVector = FALSE); p <- tr$params
  inp <- check.inp(list(timeC = catch$time, obsC = catch$obsC, dtc = 1,
                        timeI = index$time, obsI = index$obsI, dti = 1))
  inp$ini$logn <- log(2); inp$phases$logn <- -1
  # sdf 的设定必须与「F 是否变化」匹配，否则不是测区间，是测一个不存在真值的模型：
  #   F 恒定（FLAT / F_HI / F_CRASH）：真值 sdf = 0，用 log(1e-6) 近似零差，钉住是对的；
  #   F 剧变（RAMP / PULSE）：钉 1e-6 等于禁止 F 移动（40 年累积 σ≈4e-5），
  #     真值 0.2→1.6 的 8 倍涨幅根本不在可行域内，拟合必然崩到边界。
  #     2026-11-23 实测：RAMP 钉 1e-6 时覆盖率 0.000、B/Bmsy 偏差 +82%，
  #     这不是「区间不诚实」，是「模型被禁止描述数据」。该情景必须 sdfmode="free"。
  if (sdfmode == "free") {
    inp$phases$logsdf <- 1
  } else {
    inp$ini$logsdf <- log(as.numeric(sdfmode)); inp$phases$logsdf <- -1
  }
  inp$ini$logsdc <- log(1e-6); inp$phases$logsdc <- -1
  if (qmode == "fixed") { inp$ini$logq <- log(p$q); inp$phases$logq <- -1 }
  f <- tryCatch(suppressWarnings(spict::fit.spict(inp)), error = function(e) NULL)
  if (is.null(f)) { cat(sprintf("%-12s 拟合失败\n", basename(rd))); next }
  tb <- cover(f, "logBlBmsy", tr$terminal$B_over_Bmsy)
  tf <- cover(f, "logFlFmsy", tr$terminal$F_over_Fmsy)
  # cov.fixed = H⁻¹，其特征值即曲率的下界；条件数用来发现「平坦方向」
  ev <- tryCatch(eigen(f$cov.fixed, symmetric = TRUE, only.values = TRUE)$values,
                 error = function(e) NA_real_)
  rows[[length(rows) + 1]] <- data.frame(
    rep = basename(rd), obj = f$opt$objective, conv = f$opt$convergence,
    pdHess = f$pdHess,
    max_grad = if (is.null(f$gradient.fixed)) NA else max(abs(f$gradient.fixed)),
    cov_cond = if (length(ev) == length(f$opt$par)) max(ev) / min(ev) else NA_real_,
    B_true = tr$terminal$B_over_Bmsy, B_est = tb[["est"]], B_lo = tb[["lo"]], B_hi = tb[["hi"]],
    B_in = tb[["inside"]],
    F_true = tr$terminal$F_over_Fmsy, F_est = tf[["est"]], F_lo = tf[["lo"]], F_hi = tf[["hi"]],
    F_in = tf[["inside"]]
  )
  r <- rows[[length(rows)]]
  # pdHess = FALSE 时区间是 NA，必须显式写成 NOCALC，不能让 ifelse(NA==1,...) 打印 "NA"
  mark <- function(x) if (is.na(x)) "NOCALC" else if (x == 1) "IN " else "OUT"
  cat(sprintf("%-12s conv=%d pdHess=%-5s |g|=%.1e cond=%7.1f  B/Bmsy %5.2f [%5.2f,%5.2f] %s   F/Fmsy %5.2f [%5.2f,%5.2f] %s\n",
              r$rep, r$conv, as.character(r$pdHess), r$max_grad, r$cov_cond,
              r$B_true, r$B_lo, r$B_hi, mark(r$B_in),
              r$F_true, r$F_lo, r$F_hi, mark(r$F_in)))
}
tab <- do.call(rbind, rows)
# pdHess = FALSE 时 cov.fixed 非正定，get.par 给出的 ll/ul 是 NA，B_in 也随之 NA。
# 这些例既不能算「覆盖失败」也不能算「成功」——把它们计入分母会人为压低覆盖率，
# 计入分子会人为抬高。所以单独计数、从覆盖率分母里剔除，并单独报告剔除率
# （PULSE 实测 17/100，F 在后 10 年骤降，模型跟不上，Hessian 非正定）。
nb <- sum(!is.na(tab$B_in)); nf <- sum(!is.na(tab$F_in))
cat(sprintf("\n臂=%s（sdf=%s）  n=%d  可算区间 %d/%d\n", qmode, sdfmode, nrow(tab), nb, nrow(tab)))
cat(sprintf("B/Bmsy 覆盖率=%.3f（分母 %d）  F/Fmsy 覆盖率=%.3f（分母 %d）\n",
            mean(tab$B_in, na.rm = TRUE), nb, mean(tab$F_in, na.rm = TRUE), nf))
cat(sprintf("收敛码非零=%d；pdHess=TRUE 的 %d/%d（即 %d 例无法给出区间）\n",
            sum(tab$conv != 0), sum(tab$pdHess), nrow(tab), sum(!tab$pdHess)))
cat(sprintf("|g| 中位数=%.2e；cov 条件数 最大=%.1f\n",
            median(tab$max_grad, na.rm = TRUE), max(tab$cov_cond, na.rm = TRUE)))
cat(sprintf("相对偏差中位数: B/Bmsy %+.3f  F/Fmsy %+.3f\n",
            median(tab$B_est / tab$B_true - 1), median(tab$F_est / tab$F_true - 1)))
# 文件名要带上 sdf 设定，否则「钉 1e-6」与「自由」两批结果会互相覆盖
suffix <- if (sdfmode == "1e-6") qmode else sprintf("%s_sdf%s", qmode, sdfmode)
if (nzchar(partspec)) suffix <- sprintf("%s_part%s", suffix, gsub("/", "of", partspec))
write.csv(tab, file.path(dir, sprintf("coverage_%s.csv", suffix)), row.names = FALSE)
