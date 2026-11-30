#!/usr/bin/env Rscript
# =============================================================================
# SPiCT 官方示例拟合脚本（FishAssessHub 适配器调用入口）
#
# 用法：Rscript spict_fit.R <in_dir> <out_dir>
#   in_dir/catch.csv : 列 time, obsC, flag
#   in_dir/index.csv : 列 time, obsI, flag
# 产物（out_dir）：summary.txt / params.csv / sd.csv / key_quantities.json
#                   diagnostics.json（官方验收清单 7 条逐条判定）
#                   osa_residuals.csv / retrospective.csv / fit.rds / r_run.log
#                  失败时另有 error.txt
#
# 设计约束：
#   1. 不修改模型本身。只做「读数据 → 构造 inp → 调官方 fit.spict → 存产物」。
#   2. 任何单点失败都不静默：错误写 error.txt 并以非零码退出，Python 侧据此分类。
#   3. 每个字段独立容错：取不到写 null 并记录原因，不因单字段失败丢掉全部结果。
#
# 四个已实测确认的 SPiCT 取值规则（对应 spict 1.3.9 / 0c7500）：
#   a) get.par(parname, fit, exp = FALSE) 的 est 才是摘要里的自然尺度值。
#      exp = TRUE 会再取一次指数（r 由 0.2556 变成 1.2912），对参考点是错的。
#   b) get.par 的 CI 参数是**概率水平**（默认 0.95），不是开关。传 CI = TRUE 会被当成
#      CI = 1，于是 zscore = qnorm(1 + 0/2) = Inf，ll/ul 必然是 ±Inf；传 CI = FALSE
#      会被当成 0，zscore = qnorm(0.5) = 0，区间宽度恒为 0。两者都不是「SPiCT 不给区间」。
#      依据 spict:::get.par 源码前四行：
#          if (CI > 1 || CI < 0) stop(...)
#          zscore <- qnorm(CI + (1 - CI)/2)
#      正确写法是 CI = 0.95，此时 ll/ul 是 delta 法在 log 尺度上算出的有限区间。
#      （2026-11-22 更正：此前本脚本按 CI = TRUE 试过、得到 ±Inf，就写成了
#        「get.par 的 ll/ul 不可用」并输出 ci_available = FALSE。那是参数类型用错，
#        不是包的限制。同一仓库的 spict:::extract.simstats 用的是默认 CI = 0.95，
#        所以仿真实验一直算得出覆盖率，只有本脚本算不出——两者长期不一致，原因就在这里。）
#   c) fit$inp$time 会延伸到最后渔获区间之后（本示例到 1991），
#      而「当前状态」是渔获区间末端前一个欧拉步（1989.9375）。
#      直接取末行会把 B 少算约 4%（54.31 vs 56.70），比例指标随之失真。
#   d) fit$inp$dtc 是逐渔获观测的向量，不是标量。max(timeC) + dtc 会触发循环补齐，
#      在 dtc 恒为 1 时碰巧正确，不等间隔数据下会静默算错终端时点。
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) {
  stop("用法: Rscript spict_fit.R <in_dir> <out_dir>")
}
in_dir <- args[[1]]
out_dir <- args[[2]]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

con <- file(file.path(out_dir, "r_run.log"), open = "wt")
sink(con, split = TRUE)
sink(con, type = "message")
on.exit({
  sink(type = "message")
  sink()
  close(con)
}, add = TRUE)

fail <- function(msg) {
  writeLines(as.character(msg), file.path(out_dir, "error.txt"))
  quit(status = 2, save = "no")
}

# Windows 上 R 的 native encoding 是 CP936，而本脚本文件是 UTF-8。脚本里的中文字符串
# 读进来时 Encoding() 是 "unknown"，jsonlite 会把它当成 CP936 再转一次 UTF-8——双重
# 转换，中文变成控制字符（实测 "的" → "g\u001a\u0004"）。cat() 直接写字节，所以终端里
# 看起来完全正常，只有经过 jsonlite 的字符串会坏，而且不报错。
# 修法：写 JSON 前把字符串显式标记为 UTF-8，jsonlite 就不会再转。
# 结构必须保持：data.frame 不能当 list 展开（会丢 class 和列语义）。
mark_utf8 <- function(x) {
  if (is.character(x)) {
    Encoding(x) <- "UTF-8"
    return(x)
  }
  if (is.data.frame(x)) {
    for (nm in names(x)) {
      if (is.character(x[[nm]])) Encoding(x[[nm]]) <- "UTF-8"
    }
    return(x)
  }
  if (is.list(x)) {
    nms <- names(x)
    out <- lapply(x, mark_utf8)
    names(out) <- nms
    return(out)
  }
  x
}

suppressPackageStartupMessages({
  library(spict)
})
if (!requireNamespace("jsonlite", quietly = TRUE)) {
  fail("R 包 jsonlite 未安装，无法导出 key_quantities.json")
}

cat("R version:", R.version.string, "\n")
cat("spict version:", as.character(utils::packageVersion("spict")), "\n")

catch <- tryCatch(
  read.csv(file.path(in_dir, "catch.csv"), stringsAsFactors = FALSE),
  error = function(e) fail(paste("读取 catch.csv 失败:", conditionMessage(e)))
)
index <- tryCatch(
  read.csv(file.path(in_dir, "index.csv"), stringsAsFactors = FALSE),
  error = function(e) fail(paste("读取 index.csv 失败:", conditionMessage(e)))
)

# 时间语义：timeC 为区间左端点（区间 [timeC, timeC+dtc)），timeI 为观测时点。
inp <- list(
  timeC = as.numeric(catch$time),
  obsC = as.numeric(catch$obsC),
  obsCflag = as.integer(catch$flag),
  timeI = as.numeric(index$time),
  obsI = as.numeric(index$obsI),
  obsIflag = as.integer(index$flag),
  dtc = 1,
  dti = 1
)

inp <- tryCatch(
  check.inp(inp),
  error = function(e) fail(paste("check.inp 拒绝输入:", conditionMessage(e)))
)

fit <- tryCatch(
  fit.spict(inp),
  error = function(e) fail(paste("fit.spict 执行失败:", conditionMessage(e)))
)

capture.output(summary(fit), file = file.path(out_dir, "summary.txt"))

# ---- 参数表 ---------------------------------------------------------------
# 注意：TMB 拟合对象里没有 fit$par，参数在 fit$par.fixed（具名向量）。
# 用 fit$par 会静默得到 numeric(0) —— 不报错，只写出一张只有表头的 CSV。
pars <- tryCatch({
  p <- exp(fit$par.fixed)
  data.frame(parameter = names(p), estimate = as.numeric(p), stringsAsFactors = FALSE)
}, error = function(e) {
  cat("参数提取失败:", conditionMessage(e), "\n")
  data.frame(parameter = character(0), estimate = numeric(0))
})
write.csv(pars, file.path(out_dir, "params.csv"), row.names = FALSE)

# 原始标准差槽位：不猜内部命名，原样导出，交给 Python 侧按名匹配。
sd_tbl <- tryCatch({
  if (is.null(fit$sd)) {
    data.frame(par = character(0), sd = numeric(0), stringsAsFactors = FALSE)
  } else {
    data.frame(par = names(fit$sd), sd = as.numeric(fit$sd), stringsAsFactors = FALSE)
  }
}, error = function(e) {
  data.frame(par = character(0), sd = numeric(0), stringsAsFactors = FALSE)
})
write.csv(sd_tbl, file.path(out_dir, "sd.csv"), row.names = FALSE)

warn_msgs <- character(0)

# ---- 取值工具 -------------------------------------------------------------
# 参考点 / 标量参数：exp = FALSE 才是自然尺度（见文件头规则 a）
par_est <- function(name) {
  tryCatch({
    v <- get.par(name, fit, exp = FALSE)
    if (!is.matrix(v)) stop("返回类型不是矩阵: ", paste(class(v), collapse = "/"))
    x <- as.numeric(v[1, "est"])
    if (!is.finite(x)) stop("取到的值非有限（该名称在此拟合中不可用）")
    x
  }, error = function(e) {
    warn_msgs <<- c(warn_msgs, paste0("get.par(", name, "): ", conditionMessage(e)))
    NA_real_
  })
}

# 区间：CI 是概率水平（见文件头规则 b）。
#
# 取值模式只有一种是对的：**用 log 名 + exp = TRUE**。
#   logr / logK / logq / logBmsy / logFmsy / logMSY / logBlBmsy / logFlFmsy
#   get.par("logr", fit, exp = TRUE, CI = 0.95) -> ll/est/ul 全在自然尺度、全为正。
# 两种看起来合理、实际都错的写法（实测过，都不会报错）：
#   * 用裸名 exp = TRUE：会对已经不在对数尺度上的量再取一次指数，
#     r 的点估计 0.2556 变成 1.2912，区间跟着错位；
#   * 用裸名 exp = FALSE：ll/ul 是对称 ±1.96·sd，正值量会得到负下界
#     （实测 Fmsy 下界 −0.237、Bmsy 下界 −22.59），区间失去物理意义。
# 这里的 assert 不是防御性代码，是唯一能自动发现上述两种错法的东西。
CI_LEVEL <- 0.95
par_ci <- function(name) {
  tryCatch({
    v <- get.par(name, fit, exp = TRUE, CI = CI_LEVEL)
    if (!is.matrix(v)) stop("返回类型不是矩阵")
    lo <- as.numeric(v[1, "ll"])
    hi <- as.numeric(v[1, "ul"])
    if (!is.finite(lo) || !is.finite(hi)) stop("区间非有限")
    c(lo, hi)
  }, error = function(e) {
    warn_msgs <<- c(warn_msgs, paste0("CI(", name, "): ", conditionMessage(e)))
    c(NA_real_, NA_real_)
  })
}

# 把点估计与区间打包；区间不含点估计时记一条 warning（尺度用错的第一征兆）。
with_ci <- function(value, logname) {
  ci <- par_ci(logname)
  if (!is.na(value) && is.finite(ci[[1]]) && is.finite(ci[[2]]) &&
      !(ci[[1]] <= value && value <= ci[[2]])) {
    warn_msgs <<- c(warn_msgs, sprintf(
      "CI(%s): 区间 [%.4g, %.4g] 不含点估计 %.4g，尺度可能用错", logname, ci[[1]], ci[[2]], value))
  }
  list(value = value, lower = ci[[1]], upper = ci[[2]], source = logname)
}

# 末期状态行号：渔获区间末端之前最后一个欧拉步（见文件头规则 c）
state_index <- function(fit) {
  tt <- fit$inp$time
  # inp$dtc 是「每个渔获观测一个」的向量（本示例长 23），不是标量。
  # 直接 max(timeC) + dtc 会触发 R 的循环补齐：本示例 dtc 恒为 1 所以碰巧算对，
  # 换成不等间隔数据就会静默算错终端时点。必须显式取最后一个区间自己的宽度。
  last_c <- which.max(fit$inp$timeC)
  t_end <- fit$inp$timeC[last_c] + as.numeric(fit$inp$dtc[last_c])
  idx <- which(tt < t_end - 1e-9)
  if (!length(idx)) length(tt) else max(idx)
}

state_at <- function(name) {
  tryCatch({
    v <- get.par(name, fit, exp = FALSE)
    if (!is.matrix(v)) stop("返回类型不是矩阵")
    i <- state_index(fit)
    if (i > nrow(v)) stop("状态行号越界")
    exp(as.numeric(v[i, "est"]))
  }, error = function(e) {
    warn_msgs <<- c(warn_msgs, paste0("state(", name, "): ", conditionMessage(e)))
    NA_real_
  })
}

num_or_na <- function(x) {
  if (is.null(x) || length(x) == 0) return(NA_real_)
  as.numeric(x)[1]
}

Bmsy <- par_est("Bmsy")
Fmsy <- par_est("Fmsy")
MSY <- par_est("MSY")
B_last <- state_at("logB")
F_last <- state_at("logF")

i_state <- state_index(fit)
state_time <- as.numeric(fit$inp$time[i_state])

B_Bmsy <- if (is.finite(B_last) && is.finite(Bmsy) && Bmsy > 0) B_last / Bmsy else NA_real_
F_Fmsy <- if (is.finite(F_last) && is.finite(Fmsy) && Fmsy > 0) F_last / Fmsy else NA_real_

# 提交号：remotes 安装时写进 DESCRIPTION 的 RemoteSha
pd <- tryCatch(utils::packageDescription("spict"), error = function(e) list())
commit <- pd[["RemoteSha"]]
if (is.null(commit)) commit <- pd[["GithubSHA1"]]
if (is.null(commit)) commit <- NA_character_

key <- list(
  convergence = as.integer(num_or_na(fit$opt$convergence)),
  pdHess = isTRUE(fit$pdHess),
  sd_finite = isTRUE(all(is.finite(fit$sd))),
  nobs_catch = as.integer(num_or_na(fit$inp$nobsC)),
  nobs_index = as.integer(num_or_na(fit$inp$nobsI)),
  # 注意：这是 fit$value（TMB 目标函数值），与 summary.txt 里的
  # "Objective function at optimum" 差一个常数，两者不可直接比较。
  objective_tmb = num_or_na(fit$value),
  msytype = as.character(fit$inp$msytype),
  state_time = state_time,
  B_last = B_last,
  F_last = F_last,
  B_Bmsy = B_Bmsy,
  F_Fmsy = F_Fmsy,
  MSY = MSY,
  Fmsy = Fmsy,
  Bmsy = Bmsy,
  r = par_est("r"),
  K = par_est("K"),
  q = par_est("q"),
  ci_available = TRUE,
  ci_level = CI_LEVEL,
  # 方法名保持纯 ASCII：R 4.6.1 在 Windows 上 native encoding 是 CP936，
  # 中文经 jsonlite 会双重转码成控制字符（见上方 mark_utf8 的注释）。
  # mark_utf8 能兜住，但兜住不如不冒这个险——这一条是技术术语，英文更准确。
  ci_method = "get.par(..., exp=TRUE, CI=0.95) on log scale; delta method",
  ci_note = paste(
    "名义 95% 区间，方法为 delta 法；实测覆盖率不是 0.95（见 model.yaml#L03 与",
    "validation.yaml#simulation_interval_calibration），不得表述为「95% 置信」。",
    "r/K/q 的区间可能极宽——渔获 + 单一比例指数下 (r, K, q) 存在近似不可识别的尺度脊，",
    "这是模型性质，不是取值错误；B/Bmsy 与 F/Fmsy 走 logBlBmsy/logFlFmsy，区间较稳定。"
  ),
  ci = list(
    B_Bmsy = with_ci(B_Bmsy, "logBlBmsy"),
    F_Fmsy = with_ci(F_Fmsy, "logFlFmsy"),
    MSY = with_ci(MSY, "logMSY"),
    Fmsy = with_ci(Fmsy, "logFmsy"),
    Bmsy = with_ci(Bmsy, "logBmsy"),
    r = with_ci(par_est("r"), "logr"),
    K = with_ci(par_est("K"), "logK"),
    q = with_ci(par_est("q"), "logq")
  ),
  spict_version = as.character(utils::packageVersion("spict")),
  spict_commit = commit,
  r_version = as.character(getRversion()),
  warnings = warn_msgs
)

# digits = NA 表示保留全部有效位。默认只写 4 位小数，
# 会让「可重复性容差 1e-6」变成在截断值之间比大小，形同虚设。
jsonlite::write_json(mark_utf8(key), file.path(out_dir, "key_quantities.json"),
                     auto_unbox = TRUE, pretty = TRUE, na = "null", digits = NA)

cat("\n--- 关键量 ---\n")
cat("state_time:", state_time, "  B_last:", B_last, "  Bmsy:", Bmsy, "  B/Bmsy:", B_Bmsy, "\n")
cat("F_last:", F_last, "  Fmsy:", Fmsy, "  F/Fmsy:", F_Fmsy, "\n")

# =============================================================================
# 诊断：spict 官方验收清单（7 条）逐条机检
#
# 判据原文来自包内自带的 spict_guidelines.md：
#   "Checklist for the acceptance of a SPiCT assessment"
#   1) 收敛 fit$opt$convergence == 0
#   2) 方差参数有限 all(is.finite(fit$sd))
#   3) OSA 残差无违例：bias/acf/normality 的 p 值均 > 0.05
#   4) 回顾性一致：B/Bmsy 与 F/Fmsy 不应有系统性高估/低估
#   5) 生产曲线不过度偏斜：Bmsy/K 在 0.1–0.9 之间（calc.bmsyk）
#   6) 不确定性不过大：B/Bmsy 与 F/Fmsy 的区间跨度不超过 1 个数量级（calc.om）
#   7) 初值不影响估计（check.ini）
#
# 取不到证据的条目一律写 null + reason。绝不因为「跑完了」就默认写 true。
# =============================================================================

n_retro <- suppressWarnings(as.integer(Sys.getenv("FISHASSESS_RETRO_YEARS", "3")))
if (is.na(n_retro) || n_retro < 1L) n_retro <- 3L
n_ini <- suppressWarnings(as.integer(Sys.getenv("FISHASSESS_INI_TRIALS", "5")))
if (is.na(n_ini) || n_ini < 2L) n_ini <- 5L
ini_seed <- 20260101L

diag_msgs <- character(0)
note <- function(...) diag_msgs <<- c(diag_msgs, paste0(...))

verdict <- function(pass, value = NA, criterion = NA_character_, reason = NA_character_) {
  list(pass = pass, value = value, criterion = criterion, reason = reason)
}

# ---- 1) 收敛 / 2) 有限标准差 ----
conv_val <- as.integer(num_or_na(fit$opt$convergence))
v_convergence <- verdict(
  pass = identical(conv_val, 0L),
  value = conv_val,
  criterion = "fit$opt$convergence == 0",
  reason = if (is.null(fit$opt$message)) NA_character_ else as.character(fit$opt$message)
)
v_sd <- verdict(
  pass = isTRUE(all(is.finite(fit$sd))),
  value = sum(!is.finite(fit$sd)),
  criterion = "all(is.finite(fit$sd))",
  reason = if (isTRUE(all(is.finite(fit$sd)))) NA_character_ else "non-finite standard errors present"
)

# ---- 3) OSA 残差 ----
osa_obj <- tryCatch(calc.osa.resid(fit), error = function(e) e)
osa_available <- !inherits(osa_obj, "error")
osa_json <- list()
osa_rows <- list()
osa_p <- numeric(0)

if (osa_available) {
  # diagn 的键名形如 shapiroC.p / biasI1.p：测试名 + 序列前缀 + ".p"
  pull_tests <- function(prefix) {
    out <- vapply(c("shapiro", "bias", "acf", "LBox"), function(t) {
      v <- osa_obj$diagn[[paste0(t, prefix, ".p")]]
      if (is.null(v)) NA_real_ else as.numeric(v)
    }, numeric(1))
    names(out) <- c("shapiro_normality", "bias", "acf", "lbox")
    out
  }

  add_series <- function(label, df, prefix) {
    if (is.null(df) || !is.data.frame(df) || nrow(df) == 0L) return(invisible(NULL))
    pv <- pull_tests(prefix)
    finite_p <- pv[is.finite(pv)]
    ok <- if (!length(finite_p)) NA else all(finite_p > 0.05)
    osa_p <<- c(osa_p, finite_p)
    osa_json[[label]] <<- list(
      n = nrow(df),
      scale = "log",
      mean_residual = mean(df$residual),
      sd_residual = if (nrow(df) > 1L) stats::sd(df$residual) else NA_real_,
      tests = as.list(pv),
      min_p = if (!length(finite_p)) NA_real_ else min(finite_p),
      pass = ok
    )
    osa_rows[[length(osa_rows) + 1L]] <<- data.frame(
      series = label,
      row = seq_len(nrow(df)),
      observation = as.numeric(df$observation),
      fitted_mean = as.numeric(df$mean),
      residual = as.numeric(df$residual),
      stringsAsFactors = FALSE
    )
    invisible(NULL)
  }

  add_series("catch", osa_obj$osarC, "C")
  if (length(osa_obj$osarI)) {
    for (i in seq_along(osa_obj$osarI)) {
      add_series(paste0("index", i), osa_obj$osarI[[i]], paste0("I", i))
    }
  }
}

v_osa <- verdict(
  pass = if (!osa_available) NA else if (!length(osa_p)) NA else all(osa_p > 0.05),
  value = if (!length(osa_p)) NA else min(osa_p),
  criterion = "all bias/acf/normality p-values > 0.05 (guideline item 3)",
  reason = if (!osa_available) {
    paste("calc.osa.resid failed:", conditionMessage(osa_obj))
  } else if (!length(osa_p)) {
    "no p-values available"
  } else {
    NA_character_
  }
)

# ---- 4) 回顾性 ----
retro_obj <- tryCatch(retro(fit, nretroyear = n_retro, reduce_output_size = TRUE),
                      error = function(e) e)
retro_available <- !inherits(retro_obj, "error")
mohn <- NULL
retro_rows <- list()
ci_rows <- list()
consistent_bias <- NA
ci_inside_pass <- NA
v_retro <- verdict(NA, NA, "no systematic under-/overestimation of B/Bmsy or F/Fmsy (guideline item 4)",
                   "retrospective analysis not completed")

# 单次退一年后的终端状态（terminal-time 口径，与 mohns_rho 的年均口径不同，只作补充）
peak_state <- function(f) {
  i <- state_index(f)
  list(
    time = as.numeric(f$inp$time[i]),
    B = exp(as.numeric(get.par("logB", f, exp = FALSE)[i, "est"])),
    F = exp(as.numeric(get.par("logF", f, exp = FALSE)[i, "est"])),
    Bmsy = as.numeric(get.par("Bmsy", f, exp = FALSE)[1, "est"]),
    Fmsy = as.numeric(get.par("Fmsy", f, exp = FALSE)[1, "est"])
  )
}

# 指南第 4 条 (b)：回溯轨迹是否落在基线运行的区间内。
#
# 为什么可以做这件事了：此前脚本写「只有终端年区间（calc.om），没有逐年 CI 序列」，
# 据此把 (b) 记为 NOT EVALUATED。查 spict:::get.par 后发现那是 CI 参数用错——
# CI 是概率水平（CI=TRUE → 1 → qnorm(1)=Inf），不是布尔开关。用 CI=0.95 时
# get.par("logB", fit, exp=TRUE) 返回 **385 行 × (ll, est, ul, sd, cv)**，
# 行名就是时间轴，即 Euler 步级的逐年区间。逐年 CI 一直是可得的。
#
# 判据（预注册，写在这里而不是看结果后补）：
#   (b) 通过 ⟺ 每一个收敛的 peel，其 B 轨迹落在基线 95% 区间内的时点比例 ≥ 0.85。
# 为什么是 0.85 而不是 0.95：基线与 peel 是两个不同的拟合，不是「同一模型的重复抽样」，
# 名义 95% 区间的覆盖率语义不完全适用；0.85 允许末端那几年（信息最少、最容易越界）
# 出现少量越界。这个门槛与本项目正演复核 PLAN 第 4 节用的 0.85 一致，不是另立一套。
CI_INSIDE_MIN_SHARE <- 0.85

ci_inside <- function(base_fit, peel_fit, alpha = 0.95) {
  vb <- tryCatch(get.par("logB", base_fit, exp = TRUE, CI = alpha), error = function(e) NULL)
  vp <- tryCatch(get.par("logB", peel_fit, exp = TRUE, CI = alpha), error = function(e) NULL)
  if (is.null(vb) || is.null(vp)) return(NULL)
  tb <- as.numeric(rownames(vb))
  tp <- as.numeric(rownames(vp))
  if (is.null(tb) || is.null(tp)) return(NULL)
  # 按时间值配对，不按行号。peel 少了尾部若干年，行号会整体错位，
  # 那会让「落在区间内」这个判断变成「两条错开的轨迹比大小」。
  idx <- match(round(tp, 6), round(tb, 6))
  keep <- !is.na(idx)
  if (!any(keep)) return(NULL)
  est <- vp[keep, "est"]
  lo <- vb[idx[keep], "ll"]
  hi <- vb[idx[keep], "ul"]
  inside <- is.finite(est) & is.finite(lo) & is.finite(hi) & est >= lo & est <= hi
  widest <- which.max(ifelse(inside, 0, abs(est - (lo + hi) / 2)))
  list(
    n = sum(keep),
    share = mean(inside),
    outside_at = if (any(!inside)) tp[keep][widest] else NA_real_,
    max_outside_dev = if (any(!inside)) abs(est[widest] - (lo[widest] + hi[widest]) / 2) else 0
  )
}


if (retro_available) {
  mohn <- tryCatch(mohns_rho(retro_obj, what = c("BBmsy", "FFmsy")),
                   error = function(e) e)
  mohn_ok <- !inherits(mohn, "error")

  base_fit <- retro_obj$retro[[1]]
  peels <- names(retro_obj$retro)[-1]
  for (nm in peels) {
    fk <- retro_obj$retro[[nm]]
    if (!identical(as.integer(num_or_na(fk$opt$convergence)), 0L)) {
      note("retro peel ", nm, " did not converge; excluded per guideline")
      next
    }
    sk <- tryCatch(peak_state(fk), error = function(e) NULL)
    if (is.null(sk)) next
    ib <- which(abs(base_fit$inp$time - sk$time) < 1e-6)
    if (!length(ib)) next
    ib <- ib[1]
    bb <- exp(as.numeric(get.par("logB", base_fit, exp = FALSE)[ib, "est"]))
    bf <- exp(as.numeric(get.par("logF", base_fit, exp = FALSE)[ib, "est"]))
    Bmsy_b <- as.numeric(get.par("Bmsy", base_fit, exp = FALSE)[1, "est"])
    Fmsy_b <- as.numeric(get.par("Fmsy", base_fit, exp = FALSE)[1, "est"])
    retro_rows[[length(retro_rows) + 1L]] <- data.frame(
      peel = nm,
      time = sk$time,
      B_retro = sk$B, B_base = bb, bias_B = (sk$B - bb) / bb,
      BBmsy_retro = sk$B / sk$Bmsy, BBmsy_base = bb / Bmsy_b,
      bias_BBmsy = (sk$B / sk$Bmsy - bb / Bmsy_b) / (bb / Bmsy_b),
      FFmsy_retro = sk$F / sk$Fmsy, FFmsy_base = bf / Fmsy_b,
      bias_FFmsy = (sk$F / sk$Fmsy - bf / Fmsy_b) / (bf / Fmsy_b),
      stringsAsFactors = FALSE
    )

    # 指南第 4 条 (b)：整个 B 轨迹是否落在基线区间内（不只是终端时点）
    ci <- ci_inside(base_fit, fk)
    if (!is.null(ci)) {
      ci_rows[[length(ci_rows) + 1L]] <- data.frame(
        peel = nm, n = ci$n, share = ci$share,
        outside_at = ci$outside_at,
        stringsAsFactors = FALSE
      )
    }
  }

  if (mohn_ok && length(retro_rows)) {
    tab <- do.call(rbind, retro_rows)
    # 指南只说「不应有系统性高估/低估」，未给数值阈值。
    # 这里不发明阈值：判定依据是各 peel 的偏差方向是否一致。
    consistent <- (all(tab$bias_BBmsy > 0) || all(tab$bias_BBmsy < 0)) ||
      (all(tab$bias_FFmsy > 0) || all(tab$bias_FFmsy < 0))
    consistent_bias <- consistent

    # (b) 的判定：所有收敛 peel 的 share 都要 ≥ 门槛。
    # 少一个 peel 没算出来（ci_rows 为空）就记 NA，不当作通过——
    # 「没测到」和「测了通过」必须区分，否则一项做不成的检查会静默变成绿灯。
    if (length(ci_rows)) {
      ci_tab <- do.call(rbind, ci_rows)
      b_pass <- all(ci_tab$share >= CI_INSIDE_MIN_SHARE)
      b_desc <- sprintf(
        "share inside baseline 95%% CI: %s (min allowed %.2f, n=%d Euler steps)",
        paste(sprintf("%s=%.3f", ci_tab$peel, ci_tab$share), collapse = ", "),
        CI_INSIDE_MIN_SHARE, ci_tab$n[1]
      )
    } else {
      b_pass <- NA
      b_desc <- "(b) could not be computed: no peel produced a matched B trajectory"
    }
    ci_inside_pass <- b_pass

    v_retro <- verdict(
      # (a) 和 (b) 都要过。**不能因为补上了 (b) 就把原来的 FAIL 洗成 PASS**——
      # 这正是「新增检查反而让结论变松」的典型路径，所以写成 && 而不是 ||
      pass = !consistent && isTRUE(b_pass),
      value = as.numeric(mohn[["BBmsy"]]),
      criterion = paste(
        "guideline item 4 has two sub-tests:",
        "(a) no consistent direction of under-/overestimation;",
        sprintf("(b) every peel's B trajectory lies inside the base-run 95%% CI for >= %.2f of time points.", CI_INSIDE_MIN_SHARE)
      ),
      reason = if (is.na(b_pass)) {
        sprintf("(a) %s. %s", if (consistent) "FAIL" else "PASS", b_desc)
      } else if (consistent || !b_pass) {
        sprintf("(a) %s, Mohn's rho(B/Bmsy)=%.3f, rho(F/Fmsy)=%.3f. (b) %s: %s.",
                if (consistent) "FAIL: consistent direction across peels" else "PASS",
                mohn[["BBmsy"]], mohn[["FFmsy"]],
                if (b_pass) "PASS" else "FAIL", b_desc)
      } else {
        sprintf("(a) PASS: bias directions differ across peels. (b) PASS: %s.", b_desc)
      }
    )
  }
}

retro_json <- list(
  available = retro_available,
  n_peels = n_retro,
  peels_used = length(retro_rows),
  mohn_rho = if (!is.null(mohn) && !inherits(mohn, "error")) as.list(mohn) else NULL,
  method = "spict::mohns_rho(annual mean over final year)",
  per_peel_method = "terminal-time relative bias (supplementary, not mohns_rho)",
  per_peel = if (length(retro_rows)) lapply(retro_rows, function(d) as.list(d[1, ])) else list(),
  pass = v_retro$pass,
  criterion = v_retro$criterion,
  consistent_bias_detected = consistent_bias,
  inside_base_ci = ci_inside_pass,
  inside_base_ci_min_share = CI_INSIDE_MIN_SHARE,
  inside_base_ci_per_peel = if (length(ci_rows)) do.call(rbind, ci_rows) else NULL,
  inside_base_ci_note = paste(
    "computed from get.par('logB', fit, exp=TRUE, CI=0.95),",
    "which returns one row per Euler step (not per year);",
    "peel and baseline rows are matched by time value, not by row index."
  ),
  reason = if (!retro_available) paste("retro failed:", conditionMessage(retro_obj)) else v_retro$reason
)

# ---- 5) 生产曲线 Bmsy/K ----
bmsyk <- tryCatch(as.numeric(calc.bmsyk(fit)), error = function(e) e)
v_bmsyk <- verdict(
  pass = if (inherits(bmsyk, "error")) NA else (length(bmsyk) && is.finite(bmsyk[1]) &&
                                                  bmsyk[1] >= 0.1 && bmsyk[1] <= 0.9),
  value = if (inherits(bmsyk, "error")) NA else bmsyk[1],
  criterion = "0.1 <= Bmsy/K <= 0.9 (guideline item 5)",
  reason = if (inherits(bmsyk, "error")) conditionMessage(bmsyk) else NA_character_
)

# ---- 6) 不确定性（区间跨几个数量级） ----
# calc.om 返回的是 matrix（行名 B/Bmsy、F/Fmsy，列名 lower/est/upper/CI range/order magnitude），
# 不是 data.frame。按 data.frame 处理会静默拿到 NA。
om <- tryCatch(calc.om(fit), error = function(e) e)
om_mat <- if (inherits(om, "error")) NULL else tryCatch(as.matrix(om), error = function(e) NULL)
om_ok <- !is.null(om_mat) && "order magnitude" %in% colnames(om_mat)
om_val <- if (om_ok) max(as.numeric(om_mat[, "order magnitude"]), na.rm = TRUE) else NA_real_
v_om <- verdict(
  pass = if (is.na(om_val)) NA else om_val <= 1,
  value = om_val,
  criterion = "B/Bmsy and F/Fmsy CI spans <= 1 order of magnitude (guideline item 6)",
  reason = if (om_ok) NA_character_ else {
    if (inherits(om, "error")) conditionMessage(om) else "calc.om returned unexpected structure"
  }
)

# ---- 7) 初值敏感性 ----
set.seed(ini_seed)  # 固定种子：check.ini 随机取初值，不固定则诊断结论每次不同
ini_obj <- tryCatch(check.ini(fit, ntrials = n_ini), error = function(e) e)
ini_res <- if (inherits(ini_obj, "error")) NULL else ini_obj$check.ini$resmat
ini_ok <- !is.null(ini_res)
v_ini <- verdict(NA, NA, "estimates identical across initial values (guideline item 7)",
                 "check.ini not completed")

if (ini_ok) {
  mat <- as.matrix(ini_res)[, setdiff(colnames(as.matrix(ini_res)), "Distance"), drop = FALSE]
  # 以基线的绝对值为尺度做相对偏差；基线接近 0 的列退化为绝对差
  base_row <- mat[1, ]
  denom <- ifelse(abs(base_row) > 1e-12, abs(base_row), 1)
  rel <- sweep(mat, 2, denom, "/") -
    sweep(matrix(base_row, nrow(mat), length(base_row), byrow = TRUE), 2, denom, "/")
  max_dev <- max(abs(rel), na.rm = TRUE)
  v_ini <- verdict(
    pass = is.finite(max_dev) && max_dev <= 0.01,
    value = max_dev,
    criterion = "max relative deviation from baseline estimates <= 1% (guideline item 7 only says 'the same'; 1% is a tight machine-checkable band, stated as our choice)",
    reason = NA_character_
  )
}

# ---- 汇总 ----
items <- list(
  convergence = v_convergence,
  sd_finite = v_sd,
  osa_residuals = v_osa,
  retrospective = v_retro,
  production_curve = v_bmsyk,
  uncertainty = v_om,
  initial_values = v_ini
)
failed <- names(Filter(function(x) isFALSE(x$pass), items))
unknown <- names(Filter(function(x) is.na(x$pass), items))

diag <- list(
  schema_version = "2.0",
  checklist_source = "spict_guidelines.md :: Checklist for the acceptance of a SPiCT assessment",
  checklist_url = "https://github.com/DTUAqua/spict/raw/master/spict/inst/doc/spict_guidelines.pdf",
  spict_version = as.character(utils::packageVersion("spict")),
  spict_commit = commit,
  items = items,
  osa_series = osa_json,
  retrospective = retro_json,
  convergence_ok = isTRUE(v_convergence$pass),
  pdHess = isTRUE(fit$pdHess),
  sd_finite = isTRUE(v_sd$pass),
  failed_items = as.list(failed),
  unknown_items = as.list(unknown),
  usable = length(failed) == 0L && length(unknown) == 0L,
  settings = list(n_retro = n_retro, n_ini = n_ini, ini_seed = ini_seed),
  notes = as.list(diag_msgs),
  note = paste(
    "usable=TRUE means the 7 machine checks of the official spict acceptance checklist were passed.",
    "It does NOT mean the assessment is scientifically correct: the checklist is a screen, not a proof."
  )
)

jsonlite::write_json(mark_utf8(diag), file.path(out_dir, "diagnostics.json"),
                     auto_unbox = TRUE, pretty = TRUE, na = "null", digits = NA)

if (length(osa_rows)) {
  write.csv(do.call(rbind, osa_rows), file.path(out_dir, "osa_residuals.csv"), row.names = FALSE)
}
if (length(retro_rows)) {
  write.csv(do.call(rbind, retro_rows), file.path(out_dir, "retrospective.csv"), row.names = FALSE)
}

saveRDS(fit, file.path(out_dir, "fit.rds"))

cat("\n--- 验收清单 ---\n")
for (nm in names(items)) {
  it <- items[[nm]]
  cat(sprintf("%-16s %s\n", nm, if (is.na(it$pass)) "NA" else if (it$pass) "pass" else "FAIL"))
}
cat("usable:", diag$usable, " failed:", paste(failed, collapse = ","), "\n")
cat("完成：产物已写入", out_dir, "\n")
