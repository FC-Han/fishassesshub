#!/usr/bin/env Rscript
# TropFishR 入口：用包里带**文档化真值**的合成数据集，做生长参数与死亡率的回收检验。
#
# 用法：Rscript run_tropfishr_example.R <out_dir> [--fast]
#
# 为什么用 synLFQ4 / synLFQ5 而不是自造数据：
#   本库已经有一个自造 LF 的脚本（elefan_probe.R），每年只有一个样本，
#   ELEFAN 没有模态位移可追，结果同时贴 Linf 与 K 的下界——那是数据的问题，
#   不是模型的问题。换成 TropFishR 自己的教程数据集，真值写在帮助文档里，
#   复盘才有意义：
#     synLFQ4: Linf=80, K=0.5, C=0.75, ts=0.5, t_anchor=0.25, M=0.5, F(=harvest)=0.5
#     synLFQ5: 同上但 C=0（无季节性振荡），用作对照
#
# 两个要点写在这里，因为它们决定结论怎么读：
#   1) ELEFAN 的响应面只认 K 与 Linf 的乘积组合（phi' = log10(K)+log10(Linf)），
#      沿脊线是平的。默认配置会一路滑到网格边界。所以逐个参数比较**没有意义**，
#      有意义的是 phi'，以及「有没有贴边界」这件事本身。
#   2) ELEFAN_GA（遗传算法）在这个数据集上不贴边界，因此它是可用的那个变体。

# ---- locale 守卫（本机 R 常以 C locale 启动，见下方注释） -------------------
# 现象：Git Bash 下 Rscript 启动时报 "Setting LC_CTYPE=C.UTF-8 failed"，回落到 C locale。
# 后果：源文件里的中文字面量被当成「一堆单字节字符」（nchar("按体长") 返回 15 而不是 5），
#       console 打印看着正常（字节原样输出），但 jsonlite 写 JSON 时会把它们转义成乱码。
# 修法：显式把 LC_CTYPE 设成 UTF-8。必须放在 library() 之前，否则字符串已被按字节解读。
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(TropFishR)
  library(GA)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1 && !grepl("^--", args[1])) args[1] else "out/tropfishr"
fast <- "--fast" %in% args
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

TRUE_PAR <- list(Linf = 80, K = 0.5, C = 0.75, ts = 0.5, t_anchor = 0.25, M = 0.5, F = 0.5)
phi <- function(Linf, K) log10(Linf) + log10(K)
TRUE_PHI <- phi(TRUE_PAR$Linf, TRUE_PAR$K)

rel <- function(est, tru) if (is.na(est)) NA_real_ else est / tru - 1
fmt <- function(x) if (is.na(x)) "  NA  " else sprintf("%+.1f%%", 100 * x)

# 网格边界：贴边就是贴边，如实记下来
GRID <- list(Linf = c(40, 160), K = c(0.05, 1.5), t_anchor = c(0, 1))
at_bound <- function(v, rng, tol = 1e-6) {
  !is.na(v) && (abs(v - rng[1]) < tol || abs(v - rng[2]) < tol)
}

data(synLFQ4); lfq4 <- synLFQ4
data(synLFQ5); lfq5 <- synLFQ5

prep <- function(x) lfqRestructure(x, MA = 11, addl.sqrt = TRUE)

## ---- 1) 标准 ELEFAN：预期贴边界，用来暴露识别性问题 ---------------------
run_elefan <- function(lfq, tag) {
  d <- prep(lfq)
  t0 <- Sys.time()
  f <- try(ELEFAN(d, MA = 11, method = "optimise",
                  Linf_range = GRID$Linf, K_range = seq(GRID$K[1], GRID$K[2], 0.05),
                  plot = FALSE, hide.progressbar = TRUE), silent = TRUE)
  secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)
  if (inherits(f, "try-error")) {
    return(list(case = tag, algorithm = "ELEFAN", ok = FALSE,
                error = as.character(f)[1], seconds = secs))
  }
  p <- unlist(f$par)
  list(case = tag, algorithm = "ELEFAN", ok = TRUE, seconds = secs,
       Linf = unname(p["Linf"]), K = unname(p["K"]),
       t_anchor = unname(p["t_anchor"]), C = unname(p["C"]), ts = unname(p["ts"]),
       phi = phi(p["Linf"], p["K"]),
       at_boundary = list(Linf = at_bound(p["Linf"], GRID$Linf),
                          K = at_bound(p["K"], GRID$K),
                          t_anchor = at_bound(p["t_anchor"], GRID$t_anchor)))
}

## ---- 2) ELEFAN_GA：不贴边界的那个 --------------------------------------
run_ga <- function(lfq, tag, seasonal, pop = NULL, iter = NULL) {
  d <- prep(lfq)
  ps <- if (!is.null(pop)) pop else if (fast) 20 else 40
  mi <- if (!is.null(iter)) iter else if (fast) 30 else 60
  t0 <- Sys.time()
  g <- try(ELEFAN_GA(
    d,
    low_par = list(Linf = GRID$Linf[1], K = GRID$K[1], t_anchor = GRID$t_anchor[1]),
    up_par  = list(Linf = GRID$Linf[2], K = GRID$K[2], t_anchor = GRID$t_anchor[2]),
    seasonalised = seasonal,
    popSize = ps,
    maxiter = mi,
    MA = 11, seed = 1, plot = FALSE, monitor = FALSE
  ), silent = TRUE)
  secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)
  if (inherits(g, "try-error")) {
    return(list(case = tag, algorithm = "ELEFAN_GA", ok = FALSE,
                error = as.character(g)[1], seconds = secs))
  }
  p <- unlist(g$par)
  out <- list(case = tag, algorithm = "ELEFAN_GA", seasonalised = seasonal,
              gauges = list(popSize = ps, maxiter = mi, seed = 1),
              ok = TRUE, seconds = secs,
              Linf = unname(p["Linf"]), K = unname(p["K"]),
              t_anchor = unname(p["t_anchor"]),
              phi = phi(p["Linf"], p["K"]),
              at_boundary = list(Linf = at_bound(p["Linf"], GRID$Linf),
                                 K = at_bound(p["K"], GRID$K)))
  if (seasonal && !is.null(p["C"])) {
    out$C <- unname(p["C"]); out$ts <- unname(p["ts"])
  }
  # catchCurve 需要完整的 ELEFAN 结果对象（它要 midLengths / catch / par），
  # 只给 $par 会报 `object 'classes' not found`。这个对象不进 JSON。
  out$fit <- g
  out
}

## ---- 3) 死亡率：Z 从下降支，M 用经验式，F = Z - M ----------------------
# 两个坑写在这里，因为都不是「代码写错了」而是 API 语义：
#   1) catchCurve 不接受「按取样次数排的矩阵」，要么给 catch_columns，要么给聚合向量。
#      synLFQ4 全程恒定 F（harvest=0.5），所以按体长聚合（rowSums）是对的。
#   2) M_empirical 的形参是 K_l（体长轴 K），不是 K。传 K= 会报
#      "argument 3 matches multiple formal arguments"——它会去同时匹配 K_l 和 K_w。
run_mortality <- function(lfq, ga) {
  if (!isTRUE(ga$ok)) return(NULL)
  d <- prep(lfq)
  g <- ga$fit
  g$catch <- setNames(as.numeric(rowSums(g$catch)), as.character(g$midLengths))
  t0 <- Sys.time()
  zz <- try(catchCurve(g, catch_columns = NA, plot = FALSE,
                       auto = TRUE, cumulative = FALSE), silent = TRUE)
  secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 2)
  if (inherits(zz, "try-error")) {
    return(list(ok = FALSE, error = as.character(zz)[1], seconds = secs))
  }
  Z <- unname(zz$Z)
  # Then_growth 需要 K_l（不是 K），水温用 20 ℃ 占位——
  # 合成数据没有给生成温度，这个值必须写进结论，不能当已知条件。
  M <- try(M_empirical(Linf = ga$Linf, K_l = ga$K, temp = 20,
                       method = "Then_growth"), silent = TRUE)
  # M_empirical 返回 1×1 matrix；不拍平的话 JSON 里会变成 [[0.663]] 这种嵌套数组
  M <- if (inherits(M, "try-error")) NA_real_ else as.numeric(M)[1]
  list(ok = TRUE, Z = Z, Z_se = unname(zz$se), M_then = M,
       F_derived = Z - M, temp_assumed_C = 20, seconds = secs,
       # reg_int 是「起止索引」(如 9..55)，不是点数；先前用 length() 会恒得 2。
       # 真实点数应看回归实际用了多少行。
       n_points = if (!is.null(zz$linear_mod)) nrow(zz$linear_mod$model) else NULL,
       reg_range = if (!is.null(zz$reg_int)) as.integer(zz$reg_int) else NULL,
       r_squared = if (!is.null(zz$linear_mod)) unname(summary(zz$linear_mod)$r.squared) else NULL,
       method = "catchCurve(auto=TRUE) on rowSums(length-aggregated catch) + M_empirical(Then_growth, temp=20)")
}

## ---- 执行 ---------------------------------------------------------------
cases <- list()
message("[TropFishR] 1/5 ELEFAN on synLFQ4")
cases[["elefan_lfq4"]] <- run_elefan(lfq4, "synLFQ4")
message("[TropFishR] 2/5 ELEFAN_GA on synLFQ4（主设置）")
ga4 <- run_ga(lfq4, "synLFQ4", seasonal = FALSE)
cases[["ga_lfq4"]] <- ga4
message("[TropFishR] 3/5 ELEFAN_GA on synLFQ4（小种群，看收敛敏感度）")
ga4s <- run_ga(lfq4, "synLFQ4", seasonal = FALSE, pop = 20, iter = 30)
cases[["ga_lfq4_small"]] <- ga4s
message("[TropFishR] 4/5 ELEFAN_GA on synLFQ5 (无季节性)")
ga5 <- run_ga(lfq5, "synLFQ5", seasonal = FALSE)
cases[["ga_lfq5"]] <- ga5
message("[TropFishR] 5/5 死亡率（用 synLFQ4 的主设置结果）")
mort <- run_mortality(lfq4, ga4)

## ---- 对照真值 -----------------------------------------------------------
recovery <- list()
for (nm in names(cases)) {
  c_ <- cases[[nm]]
  if (!isTRUE(c_$ok)) next
  recovery[[nm]] <- list(
    Linf = list(est = c_$Linf, truth = TRUE_PAR$Linf, rel = rel(c_$Linf, TRUE_PAR$Linf)),
    K    = list(est = c_$K,    truth = TRUE_PAR$K,    rel = rel(c_$K, TRUE_PAR$K)),
    phi  = list(est = c_$phi,  truth = TRUE_PHI,      rel = rel(c_$phi, TRUE_PHI)),
    t_anchor = list(est = c_$t_anchor, truth = TRUE_PAR$t_anchor,
                    rel = rel(c_$t_anchor, TRUE_PAR$t_anchor))
  )
}
if (!is.null(mort) && isTRUE(mort$ok)) {
  recovery$mortality <- list(
    Z = list(est = mort$Z, truth = TRUE_PAR$M + TRUE_PAR$F, rel = rel(mort$Z, TRUE_PAR$M + TRUE_PAR$F)),
    M = list(est = mort$M_then, truth = TRUE_PAR$M, rel = rel(mort$M_then, TRUE_PAR$M)),
    F = list(est = mort$F_derived, truth = TRUE_PAR$F, rel = rel(mort$F_derived, TRUE_PAR$F))
  )
}

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  tropfishr_version = as.character(packageVersion("TropFishR")),
  ga_version = as.character(packageVersion("GA")),
  datasets = list(
    synLFQ4 = list(n_samples = length(synLFQ4$dates),
                   span = paste(format(min(synLFQ4$dates)), format(max(synLFQ4$dates)), sep = ".."),
                   true = TRUE_PAR),
    synLFQ5 = list(n_samples = length(synLFQ5$dates), true = modifyList(TRUE_PAR, list(C = 0)))
  ),
  true_phi = TRUE_PHI,
  grid = GRID,
  cases = cases,
  mortality = mort,
  recovery = recovery
)
# fit 是给 catchCurve 用的内部结构，不进 JSON
for (k in names(payload$cases)) payload$cases[[k]]$fit <- NULL
write_json(payload, file.path(out_dir, "tropfishr_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

## ---- 控制台 -------------------------------------------------------------
cat("\n=== TropFishR 回收（真值 Linf=80, K=0.5, phi'=",
    sprintf("%.4f", TRUE_PHI), ", M=0.5, F=0.5）===\n", sep = "")
cat(sprintf("%-12s %-11s %9s %9s %8s %8s %s\n",
            "case", "algo", "Linf", "K", "phi'", "rel(phi)", "贴边界"))
for (nm in names(cases)) {
  c_ <- cases[[nm]]
  if (!isTRUE(c_$ok)) { cat(sprintf("%-12s %-11s FAILED %s\n", nm, c_$algorithm, c_$error)); next }
  bd <- names(which(unlist(c_$at_boundary)))
  cat(sprintf("%-12s %-11s %9.2f %9.4f %8.4f %8s %s\n",
              nm, c_$algorithm, c_$Linf, c_$K, c_$phi,
              fmt(rel(c_$phi, TRUE_PHI)),
              if (length(bd)) paste(bd, collapse = ",") else "—"))
}
if (!is.null(mort) && isTRUE(mort$ok)) {
  cat(sprintf("\n死亡率：Z=%.3f (真值 1.0, %s)  M=%.3f (真值 0.5, %s)  F=Z−M=%.3f (真值 0.5, %s)\n",
              mort$Z, fmt(rel(mort$Z, 1.0)),
              mort$M_then, fmt(rel(mort$M_then, TRUE_PAR$M)),
              mort$F_derived, fmt(rel(mort$F_derived, TRUE_PAR$F))))
  cat(sprintf("  注意 M 用的是 Then_growth + 假定水温 %g ℃——合成数据没给生成温度，这个值不是已知量。\n",
              mort$temp_assumed_C))
}
cat("\n产物：", file.path(out_dir, "tropfishr_report.json"), "\n")
