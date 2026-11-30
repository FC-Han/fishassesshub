#!/usr/bin/env Rscript
# =============================================================================
# SAM 回顾性偏差（Mohn's rho）与 OSA 残差结构
#
# 用法：Rscript models/sam/validation/retro_osa.R [out_dir]
#   默认 out_dir = models/sam/validation/evidence/retro_osa
#
# 为什么单独一个脚本而不并进 reference/sam_fit.R：
#   1. `retro()` 要重跑 N 次拟合（本处 5 次 peel，实测 14.7 秒），比单次拟合贵 4 倍，
#      不该挂在日常适配器路径上；
#   2. `mohn()` 只接受 `retro()` 产出的 `samset`，不接受单个 sam 对象
#      （sam_fit.R 头部事实 c 已记录），所以两件事必须绑在一起做；
#   3. 判据要跑前写死并让脚本自己下结论——脚本不过就 exit 3，不靠人对着数字看。
#
# 判据（跑前定，依据见 PLAN_retro_osa.md）：
#   A 回顾性：|Mohn's rho| <= 0.20，三个量（R / SSB / Fbar）都要满足
#   B 残差  ：每个 fleet 都满足
#              |mean| / (sd/sqrt(n)) < 2      —— 无系统性偏移
#              0.7 <= sd <= 1.5               —— 尺度与理论值 1 一致
#              |lag-1 自相关| < 0.4           —— 无强序列相关
#              Ljung-Box(lag=5) p > 0.01      —— 无显著自相关
#
# 产物：
#   retro_osa.json    Mohn's rho、逐 fleet 残差统计、逐条判据的通过与否、总体判定
#   mohn_detail.csv   每个 peel 年与全长的 R/SSB/Fbar，便于复核 rho 的算法
#   osa_residuals.csv 569 条 OSA 残差（year/fleet/age/observation/residual）
#   r_run.log         R 的完整输出（retro 与 residuals 都会打大量内容）
#
# 三条实测确认的事实（stockassessment 0.12.1 / TMB 1.9.25 / R 4.6.1）：
#   a) `retro(fit, year = n)` 的标量 n 表示「做 n 期 peel」，内部取 my:(my-n+1)；
#      ncores 默认 detectCores()，本脚本固定 4，避免把 12 核占满影响并行跑别的任务。
#   b) `mohn(samset)` 返回具名数值向量，名字形如 "R(age 1)"、"SSB"、"Fbar(2-4)"。
#   c) `residuals(fit)` 返回 `samres` 对象，字段是 year/fleet/age/observation/nll/
#      grad/mean/residual，长度等于观测数（本例 569）；残差已标准化（实测总体 sd 1.0016）。
#      该函数会在 stdout 打印 569 行倒计数，必须全程 sink。
# =============================================================================

suppressPackageStartupMessages(library(stockassessment))

args <- commandArgs(trailingOnly = TRUE)
root <- function() {
  # 脚本自身路径上溯四级（models/sam/validation/retro_osa.R -> 仓库根）。
  # 不用 getwd()：适配器/CI 会把 cwd 设为运行目录，届时相对路径全部失效。
  a <- grep("^--file=", commandArgs(FALSE), value = TRUE)
  if (!length(a)) return(getwd())
  f <- normalizePath(sub("^--file=", "", a[1]), winslash = "/", mustWork = FALSE)
  dirname(dirname(dirname(dirname(f))))
}
out_dir <- if (length(args) >= 1 && nzchar(args[[1]])) args[[1]] else
  file.path(root(), "models", "sam", "validation", "evidence", "retro_osa")
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

# --- 判据（写死；改动必须同时改 PLAN_retro_osa.md 并说明理由）----------------
MOHN_MAX  <- 0.20    # ICES 回顾性诊断的常用经验阈值区间是 0.15–0.20，此处取宽端
T_MAX     <- 2.0     # |mean|/(sd/sqrt(n)) 的两倍标准误
SD_RANGE  <- c(0.7, 1.5)
LAG1_MAX  <- 0.4
BOX_LAG   <- 5
BOX_P_MIN <- 0.01
RETRO_N   <- 5
NCORES    <- 4

say <- function(...) cat(..., "\n", sep = "")

con <- file(file.path(out_dir, "r_run.log"), open = "wt")
sink(con); sink(con, type = "message")
log_closed <- FALSE
close_log <- function() {
  if (!log_closed) {
    try(sink(), silent = TRUE); try(sink(type = "message"), silent = TRUE)
    try(close(con), silent = TRUE)
    log_closed <<- TRUE
  }
}
on.exit(close_log(), add = TRUE)

# --- 1. 官方示例 -------------------------------------------------------------
data(nscodData, envir = environment())
data(nscodConf, envir = environment())
data(nscodParameters, envir = environment())
t0 <- Sys.time()
fit <- sam.fit(nscodData, nscodConf, nscodParameters)
fit_secs <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

# 收敛与 Hessian：回顾性的结论只有在全长拟合本来就成立时才值得解释
opt <- fit$opt
conv <- if (!is.null(opt$convergence)) as.integer(opt$convergence) else NA_integer_
# 梯度在 sdrep 里，不在 opt 里：opt 只有 par/objective/convergence/iterations/
# evaluations/message/he/nlminb_convergence；opt$grad 是 NULL（第一版据此打印 NA）。
max_grad <- if (!is.null(fit$sdrep$gradient.fixed)) max(abs(fit$sdrep$gradient.fixed)) else NA_real_
pdhess <- isTRUE(fit$sdrep$pdHess)

# --- 2. 回顾性 ---------------------------------------------------------------
t1 <- Sys.time()
retro_fits <- retro(fit, year = RETRO_N, ncores = NCORES)
retro_secs <- as.numeric(difftime(Sys.time(), t1, units = "secs"))
rho <- mohn(retro_fits)

# rho 的独立重算。mohn.samset 的算法是（源码 stockassessment:::mohn.samset）：
#   对每一轮 peel，取该轮**最后一年**（lag=0）的 R/SSB/Fbar，与全长拟合同年的值作相对差，
#   再对所有 peel 取平均。注意比的是「该轮末年」，不是「各轮共有的年份」——
#   我第一版按共有年份写，得到的是另一个量。
# 这里逐轮重算并存 CSV，并把重算结果与 mohn() 对比：不一致就说明我对它的理解错了，
# 那比不看源码直接相信它更危险。
panel <- function(f) {
  tb <- cbind(rectable(f)[, 1], ssbtable(f)[, 1], fbartable(f)[, 1])
  colnames(tb) <- c("R", "SSB", "Fbar")
  rownames(tb) <- rownames(rectable(f))
  tb
}
panel_full <- panel(fit)
detail <- do.call(rbind, lapply(seq_along(retro_fits), function(k) {
  pf <- panel(retro_fits[[k]])
  y <- rownames(pf)[nrow(pf)]
  data.frame(peel_end = as.integer(y),
             R = pf[y, "R"], SSB = pf[y, "SSB"], Fbar = pf[y, "Fbar"],
             R_ref = panel_full[y, "R"], SSB_ref = panel_full[y, "SSB"],
             Fbar_ref = panel_full[y, "Fbar"])
}))
detail$rho_R <- (detail$R - detail$R_ref) / detail$R_ref
detail$rho_SSB <- (detail$SSB - detail$SSB_ref) / detail$SSB_ref
detail$rho_Fbar <- (detail$Fbar - detail$Fbar_ref) / detail$Fbar_ref
write.csv(detail, file.path(out_dir, "mohn_detail.csv"), row.names = FALSE)

# 自检：重算的 rho 必须与 mohn() 的输出一致（容差 1e-8）。mohn 的输出顺序是 R/SSB/Fbar。
rho_recomputed <- c(R = mean(detail$rho_R), SSB = mean(detail$rho_SSB),
                    Fbar = mean(detail$rho_Fbar))
rho_diff <- max(abs(as.numeric(rho) - as.numeric(unname(rho_recomputed))))
if (!is.finite(rho_diff) || rho_diff > 1e-8) {
  stop(sprintf(paste0("mohn() 与逐轮重算不一致（max|diff| = %.3g），",
                      "说明对 mohn 算法的理解错了，先查源码再跑"), rho_diff))
}

# --- 3. OSA 残差 -------------------------------------------------------------
res <- residuals(fit)
osa <- data.frame(year = res$year, fleet = res$fleet, age = res$age,
                  observation = res$observation, residual = as.numeric(res$residual))
write.csv(osa, file.path(out_dir, "osa_residuals.csv"), row.names = FALSE)

fleet_stats <- lapply(sort(unique(osa$fleet)), function(f) {
  x <- osa$residual[osa$fleet == f]
  n <- length(x)
  m <- mean(x); s <- sd(x)
  tstat <- abs(m / (s / sqrt(n)))
  r1 <- if (n > 2) cor(x[-1], x[-length(x)]) else NA_real_
  bp <- tryCatch(Box.test(x, lag = BOX_LAG, type = "Ljung-Box")$p.value,
                 error = function(e) NA_real_)
  list(fleet = f, n = n, mean = m, sd = s, t_abs = tstat, lag1 = r1, box_p = bp,
       pass = isTRUE(tstat < T_MAX) && isTRUE(s >= SD_RANGE[1]) &&
              isTRUE(s <= SD_RANGE[2]) && isTRUE(abs(r1) < LAG1_MAX) &&
              isTRUE(bp > BOX_P_MIN))
})

# --- 4. 判定 ----------------------------------------------------------------
mohn_pass <- all(abs(rho) <= MOHN_MAX)
osa_pass <- all(vapply(fleet_stats, function(s) s$pass, logical(1)))

# JSON 手写：不能上 jsonlite 的中文（LC_CTYPE=C 下会写成控制字符，2026-11-23 踩过），
# 所以这里所有字符串一律 ASCII，中文只走 stdout。
rj <- function(x, digits = 6) {
  if (is.na(x)) "null" else if (!is.finite(x)) sprintf("\"%s\"", if (x > 0) "Inf" else "-Inf")
  else formatC(round(x, digits), format = "f", digits = digits)
}
bj <- function(x) if (isTRUE(x)) "true" else "false"
fs_json <- paste(vapply(fleet_stats, function(s) sprintf(
  '    {"fleet": %d, "n": %d, "mean": %s, "sd": %s, "t_abs": %s, "lag1": %s, "box_p": %s, "pass": %s}',
  s$fleet, s$n, rj(s$mean), rj(s$sd), rj(s$t_abs), rj(s$lag1), rj(s$box_p), bj(s$pass)),
  character(1)), collapse = ",\n")
rho_json <- paste(sprintf('    "%s": %s', gsub('"', "'", names(rho)), vapply(rho, rj, character(1), digits = 6)),
                  collapse = ",\n")

json <- sprintf('{
  "check": "retrospective_and_osa",
  "dataset": "stockassessment::nscodData (North Sea cod, package built-in example)",
  "package_version": "%s",
  "settings": {"retro_peel_years": %d, "ncores": %d, "mohn_max": %s,
               "t_max": %s, "sd_range": [%s, %s], "lag1_max": %s,
               "box_lag": %d, "box_p_min": %s},
  "fit": {"convergence": %s, "max_abs_gradient": %s, "pdHess": %s,
          "fit_secs": %s, "retro_secs": %s},
  "mohn_rho": {
%s
  },
  "mohn_recompute_max_abs_diff": %s,
  "mohn_pass": %s,
  "osa": [
%s
  ],
  "osa_pass": %s,
  "status": "%s",
  "note": "Criteria were fixed before running; see PLAN_retro_osa.md."
}
',
  as.character(packageVersion("stockassessment")), RETRO_N, NCORES,
  rj(MOHN_MAX), rj(T_MAX), rj(SD_RANGE[1]), rj(SD_RANGE[2]), rj(LAG1_MAX),
  BOX_LAG, rj(BOX_P_MIN),
  if (is.na(conv)) "null" else as.character(conv), rj(max_grad), bj(pdhess),
  rj(fit_secs, 2), rj(retro_secs, 2),
  rho_json, rj(rho_diff, 12), bj(mohn_pass), fs_json, bj(osa_pass),
  if (mohn_pass && osa_pass) "pass" else "fail")

writeLines(json, file.path(out_dir, "retro_osa.json"), useBytes = TRUE)

# --- 5. 控制台汇总 ------------------------------------------------------------
close_log()

say("=== SAM 回顾性 + OSA（官方示例 nscodData）===")
say(sprintf("全长拟合 %.1fs：conv=%s  max|grad|=%.2e  pdHess=%s",
            fit_secs, if (is.na(conv)) "NA" else conv, max_grad, pdhess))
say(sprintf("retro(%d 期 peel) %.1fs", RETRO_N, retro_secs))
say("")
say(sprintf("mohn() 与逐轮重算的一致性：max|diff| = %.2e", rho_diff))
say("Mohn's rho（门槛 |rho| <= ", MOHN_MAX, "）")
for (i in seq_along(rho)) {
  say(sprintf("  %-12s %+.4f  %s", names(rho)[i], rho[i],
              if (abs(rho[i]) <= MOHN_MAX) "OK" else "FAIL"))
}
say(sprintf("  → %s", if (mohn_pass) "PASS" else "FAIL"))
say("")
say("OSA 残差（按 fleet）")
for (s in fleet_stats) {
  say(sprintf("  fleet %d: n=%3d mean=%+.4f sd=%.3f |t|=%4.2f lag1=%+.3f Box p=%.4f  %s",
              s$fleet, s$n, s$mean, s$sd, s$t_abs, s$lag1, s$box_p,
              if (s$pass) "OK" else "FAIL"))
}
say(sprintf("  → %s", if (osa_pass) "PASS" else "FAIL"))
say("")
say(sprintf("总体判定：%s", if (mohn_pass && osa_pass) "PASS" else "FAIL"))
say("产物：", out_dir)

if (!(mohn_pass && osa_pass)) quit(status = 3L)
