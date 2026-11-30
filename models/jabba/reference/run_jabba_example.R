# JABBA 官方示例跑通 + 与已知真值对照 + 先验杠杆量化
#
# 数据集：JABBA 包内 pol.sim（模拟狭鳕，数据年 1970–2015，真值 refpts 与逐年状态随包分发）
# 两件事：
#   1) 这个包在本机能不能跑、跑多久、诊断量是否可读
#   2) 结论对先验有多敏感 —— 这是选型时真正要问的问题
#
# 先验纪律：主案例（base）用 JABBA 默认 r.prior=c(0.2, 0.5)（中位 0.2、CV 0.5），
# 不拿真值 Fmsy=0.189 → Schaefer 下 r=0.378 去调。K 不设先验（K.prior=NULL）。
# 第二个案例（tight）故意把先验放到真值附近，用来量「先验能带走多少结论」，
# 它**不是**「更好的估计」，是杠杆的度量。
#
# 输出对象结构（v3.x 实测，别按文档猜）：
#   jabba$pars      matrix，行 K/r/q/psi/sigma2/tau2/m，列 Median/LCI/UCI/Geweke.p/Heidel.p
#   jabba$timeseries array [年, c(mu,lci,uci), c(B,F,BBmsy,FFmsy,BB0,procB,SPt)]
#   jabba$refpts    data.frame，列 k/bmsy/fmsy/msy（另有 quant="logse" 行）
# 对象名是 jabba 不是 fit；timeseries 是三维数组不是 data.frame。

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(JABBA)
  library(jsonlite)
})

## 输出目录：argv[1] 优先（自动调度会传一个本次专用的 run_dir），
## 没传就退回原来的固定探测目录 —— 手工跑和调度跑共用同一份代码。
## 不传时仍写 jabba_probe，是刻意的：旧证据文件都在那儿，改默认会让人找不到。
out_dir <- local({
  a <- commandArgs(trailingOnly = TRUE)
  if (length(a) >= 1 && nzchar(a[[1]])) a[[1]] else file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "jabba_probe")
})
out_dir <- normalizePath(out_dir, winslash = "/", mustWork = FALSE)
dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

data(pol.sim)
truth <- pol.sim$refpts          # Fmsy / Bmsy / MSY
truth_ts <- pol.sim$truth        # year / SB_SBmsy / F_Fmsy / catch（年份 1–130，数据只覆盖 70–115）
rel <- function(e, t) (e - t) / t

run_case <- function(tag, r_prior, seed) {
  set.seed(seed)
  t0 <- Sys.time()
  jb <- build_jabba(
    catch = pol.sim$catch, cpue = pol.sim$cpue, se = pol.sim$se,
    assessment = "pollack_sim", scenario = tag,
    model.type = "Schaefer",
    r.prior = r_prior, K.prior = NULL,
    Plim = 0.1, psi.prior = c(0.9, 0.25),
    sigma.est = TRUE, sigma.proc = TRUE,
    projection = FALSE
  )
  fit <- fit_jabba(jb, ni = 8000, nt = 2, nb = 2000,
                   save.trj = TRUE, save.jabba = TRUE, output.dir = out_dir)
  elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

  par <- function(nm, col = "Median") as.numeric(fit$pars[nm, col])
  rp <- fit$refpts
  hat <- rp[rp$quant == "hat", ]
  ts <- fit$timeseries
  last <- dim(ts)[1]
  yr_last <- as.integer(dimnames(ts)[[1]][last])
  bbmsy <- as.numeric(ts[, "mu", "BBmsy"])
  ffmsy <- as.numeric(ts[, "mu", "FFmsy"])
  tr <- truth_ts[truth_ts$year == yr_last, ]

  list(
    case = tag,
    priors = list(r_prior = r_prior, K_prior = "NULL (estimated)"),
    elapsed_sec = round(elapsed, 1),
    estimates = list(
      K = round(par("K"), 1), K_lci = round(par("K", "LCI"), 1), K_uci = round(par("K", "UCI"), 1),
      r = round(par("r"), 4), r_lci = round(par("r", "LCI"), 4), r_uci = round(par("r", "UCI"), 4),
      q = round(par("q"), 4), psi = round(par("psi"), 3),
      MSY = round(as.numeric(hat$msy), 2), Bmsy = round(as.numeric(hat$bmsy), 2),
      Fmsy = round(as.numeric(hat$fmsy), 4)
    ),
    convergence = list(
      Geweke_p = round(as.numeric(fit$pars[, "Geweke.p"]), 3),
      Heidel_p = round(as.numeric(fit$pars[, "Heidel.p"]), 3),
      all_geweke_pass = all(as.numeric(fit$pars[, "Geweke.p"]) > 0.05, na.rm = TRUE)
    ),
    status = list(
      last_year = yr_last,
      BBmsy = round(bbmsy[last], 3), FFmsy = round(ffmsy[last], 3),
      BBmsy_true = round(tr$SB_SBmsy, 3), FFmsy_true = round(tr$F_Fmsy, 3),
      BBmsy_rel_err = round(rel(bbmsy[last], tr$SB_SBmsy), 4),
      FFmsy_rel_err = round(rel(ffmsy[last], tr$F_Fmsy), 4)
    ),
    rel_error = list(
      MSY = round(rel(as.numeric(hat$msy), truth[["MSY"]]), 4),
      Bmsy = round(rel(as.numeric(hat$bmsy), truth[["Bmsy"]]), 4),
      Fmsy = round(rel(as.numeric(hat$fmsy), truth[["Fmsy"]]), 4),
      # K 无直接真值：Schaefer 下 Bmsy=K/2，用 2·Bmsy_true 反推作量级对照
      K_vs_implied = round(rel(par("K"), 2 * truth[["Bmsy"]]), 4)
    )
  )
}

base  <- run_case("base",  c(0.2, 0.5), 20261129)   # 默认先验
tight <- run_case("tight", c(0.38, 0.2), 20261129)  # 先验贴真值，仅用于量杠杆

report <- list(
  model = "JABBA",
  version = as.character(packageVersion("JABBA")),
  dataset = "pol.sim（JABBA 包内模拟狭鳕，数据年 1970–2015，真值随包分发）",
  jags = list(jags_home = Sys.getenv("JAGS_HOME"),
              rjags = as.character(packageVersion("rjags"))),
  mcmc = list(ni = 8000, nt = 2, nb = 2000),
  truth = as.list(truth),
  cases = list(base, tight),
  prior_leverage = list(
    MSY_pct = round(100 * rel(tight$estimates$MSY, base$estimates$MSY), 1),
    Bmsy_pct = round(100 * rel(tight$estimates$Bmsy, base$estimates$Bmsy), 1),
    Fmsy_pct = round(100 * rel(tight$estimates$Fmsy, base$estimates$Fmsy), 1),
    BBmsy_pct = round(100 * rel(tight$status$BBmsy, base$status$BBmsy), 1),
    note = "Relative change of tight vs base only measures prior leverage; tight is NOT the better estimate (its prior comes from truth)."

  )
)
# 写 UTF-8 字节，不用 write_json：jsonlite 在中文 Windows 上会按本地编码（GBK）落盘，
# 下游按 UTF-8 读就变成乱码（实测一次：note 字段整段损坏）。
# toJSON 返回的是 UTF-8 标记串，writeLines(useBytes=TRUE) 才能保住字节。
con <- file(file.path(out_dir, "jabba_report.json"), open = "wb")
writeLines(enc2utf8(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = 6)),
           con, useBytes = TRUE)
close(con)

show <- function(x) {
  cat(sprintf("\n[%s] r.prior=c(%s)  %.1f 秒\n", x$case,
              paste(x$priors$r_prior, collapse = ","), x$elapsed_sec))
  cat(sprintf("  K=%.0f r=%.3f  MSY=%.1f (%+.1f%%)  Bmsy=%.1f (%+.1f%%)  Fmsy=%.3f (%+.1f%%)\n",
              x$estimates$K, x$estimates$r,
              x$estimates$MSY, 100 * x$rel_error$MSY,
              x$estimates$Bmsy, 100 * x$rel_error$Bmsy,
              x$estimates$Fmsy, 100 * x$rel_error$Fmsy))
  cat(sprintf("  B/Bmsy=%.3f (真值 %.3f, %+.1f%%)  F/Fmsy=%.3f (真值 %.3f, %+.1f%%)\n",
              x$status$BBmsy, x$status$BBmsy_true, 100 * x$status$BBmsy_rel_err,
              x$status$FFmsy, x$status$FFmsy_true, 100 * x$status$FFmsy_rel_err))
  cat(sprintf("  Geweke 全部 >0.05: %s\n", x$convergence$all_geweke_pass))
}

cat("==== JABBA（真值 Fmsy=0.1893  Bmsy=236.0  MSY=47.66）====")
show(base); show(tight)
cat(sprintf("\n先验杠杆（tight 相对 base）：MSY %+.1f%%  Bmsy %+.1f%%  Fmsy %+.1f%%  B/Bmsy %+.1f%%\n",
            report$prior_leverage$MSY_pct, report$prior_leverage$Bmsy_pct,
            report$prior_leverage$Fmsy_pct, report$prior_leverage$BBmsy_pct))
