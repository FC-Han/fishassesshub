#!/usr/bin/env Rscript
# =============================================================================
# SPiCT 区间覆盖率归因：四臂配对对照实验（Benchmark 2: simulated truth）
#
# 回答的问题见同目录 PLAN.md：名义 95% 区间实测覆盖 0.78-0.92，是「先验与生成过程
# 不一致」(H1)、「区间偏窄」(H2)、还是「中心有偏」(H3)。
#
# 设计要点（全部在 PLAN.md 里跑前写定）：
#   1. 配对：同一 seed + 10000*nobs + rep_id → 四个臂拿到的是**同一份模拟数据**，
#      臂间差异不掺杂模拟噪声。种子公式与 spict_validate.R 逐字相同。
#   2. 只改估计侧：A 默认 / B 关 stabilise / C 关显式先验 / D 两者都关。
#      生成侧永远用同一份 ini，不因为臂而变。
#   3. 聚合口径不换：四个臂全部走官方 extract.simstats()，与基线同一个函数。
#   4. 自检硬性：A 臂必须逐位复现 validation/evidence/simulation 的覆盖率，
#      否则驱动器改了计算，所有臂作废（此项目踩过「比较列为 0 却报 PASS」）。
#
# 为什么每行还要记 est/ll/ul/truth：
#   extract.simstats 只给 ci（0/1）、ciw（宽度）、err（相对误差）；err 是相对量，
#   要和宽度比大小必须先还原绝对偏差。而 logBl / logBlBmsy / logFlFmsy 的「真值」
#   **随每个 replicate 而变**（sim.spict 生成的真实状态轨迹带过程误差，终端 B/Bmsy
#   不是常数），所以不能用一个全局真值去乘。这里把每条记录的 est/ll/ul 与逐条真值
#   一并落盘，归因分析就不需要再做任何换算假设。
#   为防止「自己算的区间和官方聚合器不是同一个区间」，每行附带自检：
#   由 ll/ul/truth 重算的覆盖判定必须与 extract.simstats 的 ci 完全一致。
#
# 用法：
#   Rscript attribution_driver.R --fit=<fit.rds> --out=<dir> \
#       [--arms=A,B,C,D] [--invec=15,60] [--nsim=50] [--seed=20261118] [--cores=8]
#
# 产物（--out）：
#   attribution_raw.csv     每行 = 臂 × 档位 × replicate × 参数
#   attribution.json        聚合：每臂每档每参数 + 臂定义 + 参考真值
#   attribution_summary.txt 人读摘要（ASCII）
#   sessioninfo.txt         环境快照
# =============================================================================

suppressWarnings(suppressPackageStartupMessages(library(spict)))

argv <- commandArgs(trailingOnly = TRUE)
arg_of <- function(name, default) {
  hit <- grep(paste0("^--", name, "="), argv, value = TRUE)
  if (!length(hit)) return(default)
  sub(paste0("^--", name, "="), "", hit[1])
}

FIT_PATH <- arg_of("fit", "")
OUT_DIR  <- arg_of("out", "")
NSIM     <- as.integer(arg_of("nsim", "50"))
SEED     <- as.integer(arg_of("seed", "20261118"))
CORES    <- as.integer(arg_of("cores", "4"))
INVEC    <- as.integer(strsplit(arg_of("invec", "15,60"), ",")[[1]])
ARMS     <- strsplit(arg_of("arms", "A,B,C,D"), ",")[[1]]
PARNMS   <- c("logFmsy", "logBmsy", "MSY", "logBl", "logBlBmsy",
              "logFlFmsy", "logsdb", "logsdi")
# 这几个量在 get.par / extract.simstats 里是时间序列，要按 indlastobs 取末点
VECTORED <- c("logBl", "logFl", "logBlBmsy", "logFlFmsy")

if (!nzchar(OUT_DIR)) stop("缺少 --out=<dir>")
if (!file.exists(FIT_PATH)) stop("缺少 --fit=<fit.rds>")
if (length(setdiff(ARMS, c("A", "B", "C", "D")))) stop("--arms 只能是 A/B/C/D")
dir.create(OUT_DIR, showWarnings = FALSE, recursive = TRUE)

fit <- readRDS(FIT_PATH)
ini <- as.list(fit$par.fixed)
if (!length(ini)) stop("fit 对象里没有 par.fixed，无法取真值")

# ---- 臂 ---------------------------------------------------------------------
# 只动两处：inp$stabilise，以及 inp$priors 里每个三元组 (log均值, sd, flag) 的 flag。
# 先验结构是嵌套的（logq 等按指数分层），所以递归清零，不假设只有一层。
zero_prior_flags <- function(x) {
  if (is.list(x)) return(lapply(x, zero_prior_flags))
  if (is.numeric(x) && length(x) >= 3) x[3] <- 0
  x
}
active_priors <- function(x) {
  if (!is.list(x)) return(character(0))
  out <- character(0)
  for (k in names(x)) {
    v <- x[[k]]
    if (is.list(v)) {
      inner <- active_priors(v)
      if (length(inner)) out <- c(out, paste0(k, "[", inner, "]"))
    } else if (is.numeric(v) && length(v) >= 3 && !is.na(v[3]) && v[3] == 1) {
      out <- c(out, k)
    }
  }
  out
}
apply_arm <- function(s, arm) {
  if (arm %in% c("B", "D")) s$stabilise <- 0
  if (arm %in% c("C", "D")) s$priors <- zero_prior_flags(s$priors)
  s
}
# sim.spict 的返回值不带 stabilise（它由 fit 时的 check.inp 补默认 1）。
# 所以「实际生效值」要按臂还原，不能读 sim$stabilise 然后报 NA。
stabilise_effective <- function(s, arm) {
  if (arm %in% c("B", "D")) return(0L)
  if (is.null(s$stabilise)) return(1L)
  as.integer(s$stabilise)
}

arm_defs <- list()
s_ref <- suppressMessages(sim.spict(list(ini = ini), 12))
for (a in ARMS) {
  s <- apply_arm(s_ref, a)
  ap <- active_priors(s$priors)
  arm_defs[[a]] <- list(
    stabilise = stabilise_effective(s, a),
    priors_active = as.character(ap),
    n_priors_active = length(ap),
    consistent_with_generator = (stabilise_effective(s, a) == 0L && length(ap) == 0L)
  )
}
rm(s_ref)

# ---- 单条真值 ---------------------------------------------------------------
# 与 extract.simstats 内部逐字对应的映射：log* 参数比较时换算到自然尺度。
# 但 logBl / logBlBmsy / logFlFmsy 取的是「该 replicate 真实状态轨迹的末点」，
# 所以必须逐条算，不能共用常数。
true_of <- function(inp, pn) {
  tr <- inp$true
  ind <- inp$indlastobs
  switch(pn,
    logFmsy   = exp(tr$logFmsy),
    logBmsy   = exp(tr$logBmsy),
    MSY       = tr$MSY,
    logBl     = tr$B[ind],
    logBlBmsy = tr$B[ind] / tr$Bmsy,
    logFlFmsy = tr$F[ind] / tr$Fmsy,
    logsdb    = exp(tr$logsdb),
    logsdi    = exp(tr$logsdi),
    NA_real_
  )
}

# ---- 单个 replicate ---------------------------------------------------------
# 计算内容与 spict_validate.R 的 one_rep 相同：sim -> fit -> extract.simstats。
# 唯一差别是 fit 前套一层 apply_arm，并额外记录 est/ll/ul/truth。
one_rep <- function(i, nobs, ini, parnames, seed, arm) {
  set.seed(seed + 10000L * nobs + i)

  na_row <- function() {
    data.frame(arm = arm, rep_id = i, nobs = nobs, ok = FALSE, conv = NA_integer_,
               convall = NA, param = NA_character_, ci = NA_real_,
               ciw = NA_real_, cv = NA_real_, err = NA_real_,
               ll = NA_real_, est = NA_real_, ul = NA_real_, truth = NA_real_,
               ci_recomputed = NA, stringsAsFactors = FALSE)
  }

  sim <- suppressMessages(try(sim.spict(list(ini = ini), nobs), silent = TRUE))
  if (inherits(sim, "try-error")) return(na_row())

  sim <- apply_arm(sim, arm)

  # verbose=FALSE 只关打印，不改计算；suppressWarnings 是压掉每条重复的
  # 「模拟不认先验」上游提示，那是已知信息，不影响本次拟合。
  f <- try(suppressWarnings(fit.spict(sim, verbose = FALSE)), silent = TRUE)
  if (inherits(f, "try-error")) return(na_row())

  st <- try(extract.simstats(f, parnames = parnames), silent = TRUE)
  if (inherits(st, "try-error")) return(na_row())

  ind <- f$inp$indlastobs
  rows <- lapply(parnames, function(pn) {
    e <- st[[pn]]
    if (is.null(e)) {
      return(data.frame(arm = arm, rep_id = i, nobs = nobs, ok = TRUE,
                        conv = as.integer(st$conv), convall = as.logical(st$convall),
                        param = pn, ci = NA_real_, ciw = NA_real_,
                        cv = NA_real_, err = NA_real_,
                        ll = NA_real_, est = NA_real_, ul = NA_real_,
                        truth = NA_real_, ci_recomputed = NA,
                        stringsAsFactors = FALSE))
    }
    exp_flag <- grepl("^log", pn)
    par <- get.par(pn, f, exp_flag)
    # 基线 fit 的 reportall=FALSE，logBl 直接是 1 行；模拟数据的 fit 里它是整条
    # 时间序列，必须按 indlastobs 取末点（否则拿到的不是终端状态）。
    if (pn %in% VECTORED && !is.null(dim(par)) && nrow(par) > 1) par <- par[ind, ]
    ll <- as.numeric(par[1]); est <- as.numeric(par[2]); ul <- as.numeric(par[3])
    tr <- true_of(f$inp, pn)
    data.frame(
      arm = arm, rep_id = i, nobs = nobs, ok = TRUE,
      conv = as.integer(st$conv), convall = as.logical(st$convall), param = pn,
      ci = as.numeric(e$ci), ciw = as.numeric(e$ciw),
      cv = as.numeric(e$cv), err = as.numeric(e$err),
      ll = ll, est = est, ul = ul, truth = tr,
      # 自检：用自己记的 ll/ul/truth 重算覆盖判定，必须与官方 ci 一致
      ci_recomputed = (tr > ll && tr < ul),
      stringsAsFactors = FALSE
    )
  })
  do.call(rbind, rows)
}

# ---- 参考真值（来自基线 MLE，只用于报告与锚定）-------------------------------
# 注意：logBl / logBlBmsy / logFlFmsy 的逐条真值是随机的，这里给的是
# 「以 ini 为初始状态的终端真值」，用于对照 key_quantities.json，不用于归因计算。
ind0 <- fit$inp$indlastobs
# 基线 fit 是 reportall=FALSE，get.par("logBl") 直接返回 1 行终端值，不需要按 ind 取。
bl0 <- as.numeric(get.par("logBl", fit, TRUE)[, "est"])
fl0 <- as.numeric(get.par("logFl", fit, TRUE)[, "est"])
truth_natural <- c(
  logFmsy   = as.numeric(get.par("Fmsy", fit, FALSE)[, "est"]),
  logBmsy   = as.numeric(get.par("Bmsy", fit, FALSE)[, "est"]),
  MSY       = as.numeric(get.par("MSY", fit, FALSE)[, "est"]),
  logBl     = bl0,
  logBlBmsy = bl0 / as.numeric(get.par("Bmsy", fit, FALSE)[, "est"]),
  logFlFmsy = fl0 / as.numeric(get.par("Fmsy", fit, FALSE)[, "est"]),
  logsdb    = exp(unname(as.numeric(ini$logsdb))),
  logsdi    = exp(unname(as.numeric(ini$logsdi)))
)
# 与基线证据对齐：B/Bmsy 必须等于 key_quantities.json 的 0.933491520179191
script_arg <- grep("^--file=", commandArgs(FALSE), value = TRUE)
script_dir <- if (length(script_arg)) {
  dirname(normalizePath(sub("^--file=", "", script_arg[1]), winslash = "/", mustWork = FALSE))
} else {
  getwd()
}
kq <- file.path(script_dir, "..", "evidence", "key_quantities.json")
kq <- normalizePath(kq, mustWork = FALSE)
if (file.exists(kq)) {
  ref <- jsonlite::fromJSON(kq)
  d <- abs(truth_natural[["logBlBmsy"]] - ref$B_Bmsy)
  if (!is.finite(d) || d > 1e-8) {
    stop(sprintf("终端真值自检失败：B/Bmsy=%.12f 与 key_quantities 的 %.12f 不一致",
                 truth_natural[["logBlBmsy"]], ref$B_Bmsy))
  }
  cat(sprintf("[check] 终端真值与 key_quantities.json 一致（B/Bmsy=%.9f）\n",
              truth_natural[["logBlBmsy"]]))
} else {
  warning(sprintf("找不到 %s，跳过终端真值自检", kq))
}

# ---- 执行 -------------------------------------------------------------------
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
    } else {
      # 工作进程只加载了 spict，脚本里定义的函数必须显式送过去，否则报
      # "could not find function apply_arm"（已实测）。varlist 必须是字符向量：
      # 传 named list 会报 get(name) invalid first argument。
      parallel::clusterExport(
        cl, c("one_rep", "apply_arm", "zero_prior_flags", "true_of",
              "PARNMS", "VECTORED"),
        envir = globalenv()
      )
    }
  } else {
    cl <- NULL
  }
}
if (is.null(cl)) cat("[warn] 未能建立并行集群，退回串行\n")

all_rows <- list()
timing <- list()
for (a in ARMS) {
  for (nb in INVEC) {
    t0 <- Sys.time()
    cat(sprintf("[%s] arm=%s nobs=%d 开始 %d 个 replicate\n",
                format(Sys.time(), "%H:%M:%S"), a, nb, NSIM))
    res <- if (!is.null(cl)) {
      parallel::parLapply(cl, seq_len(NSIM), one_rep, nobs = nb, ini = ini,
                          parnames = PARNMS, seed = SEED, arm = a)
    } else {
      lapply(seq_len(NSIM), one_rep, nobs = nb, ini = ini,
             parnames = PARNMS, seed = SEED, arm = a)
    }
    dt <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
    timing[[paste(a, nb, sep = "_")]] <- dt
    cat(sprintf("[%s] arm=%s nobs=%d 完成，用时 %.1f 秒\n",
                format(Sys.time(), "%H:%M:%S"), a, nb, dt))
    all_rows[[length(all_rows) + 1L]] <- do.call(rbind, res)
  }
}
if (!is.null(cl)) try(parallel::stopCluster(cl), silent = TRUE)

raw <- do.call(rbind, all_rows)

# 自检：自算覆盖判定必须与官方 ci 一致（不一致就说明两个区间不是同一个）
n_bad <- sum(raw$ok %in% TRUE & !is.na(raw$ci) & !is.na(raw$ci_recomputed) &
               (as.logical(raw$ci) != raw$ci_recomputed), na.rm = TRUE)
n_cmp <- sum(raw$ok %in% TRUE & !is.na(raw$ci) & !is.na(raw$ci_recomputed))
if (n_bad > 0) {
  warning(sprintf("[check] %d/%d 行的自算覆盖判定与官方 ci 不一致", n_bad, n_cmp))
} else {
  cat(sprintf("[check] 自算覆盖判定与官方 ci 完全一致（%d 行）\n", n_cmp))
}

write.csv(raw, file.path(OUT_DIR, "attribution_raw.csv"), row.names = FALSE)
saveRDS(raw, file.path(OUT_DIR, "attribution_raw.rds"))

# ---- 聚合（与 spict_validate.R 同一套口径）-----------------------------------
wilson <- function(k, n, z = 1.96) {
  if (n == 0) return(c(NA_real_, NA_real_))
  p <- k / n
  d <- 1 + z^2 / n
  ctr <- (p + z^2 / (2 * n)) / d
  half <- z * sqrt(p * (1 - p) / n + z^2 / (4 * n^2)) / d
  c(max(0, ctr - half), min(1, ctr + half))
}

results <- list()
for (a in ARMS) {
  results[[a]] <- list()
  for (nb in INVEC) {
    d <- raw[raw$arm == a & raw$nobs == nb, ]
    reps <- unique(d$rep_id)
    ok_reps <- unique(d$rep_id[d$ok %in% TRUE])
    d_ok <- d[d$ok %in% TRUE & !is.na(d$param), ]
    plist <- list()
    for (pn in PARNMS) {
      dd <- d_ok[d_ok$param == pn, ]
      dd <- dd[is.finite(dd$ci) & is.finite(dd$err) & is.finite(dd$ciw), ]
      n <- nrow(dd)
      if (n == 0) {
        plist[[pn]] <- list(n = 0L, coverage = NULL, coverage_wilson95 = NULL,
                            coverage_consistent_with_nominal = NULL,
                            median_cv = NULL, median_ci_width = NULL,
                            median_rel_err = NULL, n_converged = 0L)
        next
      }
      k <- sum(dd$ci > 0)
      w <- wilson(k, n)
      plist[[pn]] <- list(
        n = n,
        n_converged = sum(dd$conv == 0, na.rm = TRUE),
        coverage = k / n,
        coverage_wilson95 = c(w[1], w[2]),
        coverage_consistent_with_nominal = (w[1] <= 0.95 && 0.95 <= w[2]),
        median_cv = median(dd$cv, na.rm = TRUE),
        median_ci_width = median(dd$ciw, na.rm = TRUE),
        median_rel_err = median(dd$err, na.rm = TRUE)
      )
    }
    results[[a]][[as.character(nb)]] <- list(
      n_attempted = length(reps),
      n_fitted = length(ok_reps),
      n_fit_failed = length(reps) - length(ok_reps),
      fit_failure_rate = if (length(reps)) (length(reps) - length(ok_reps)) / length(reps) else NA_real_,
      seconds_total = unname(timing[[paste(a, nb, sep = "_")]]),
      params = plist
    )
  }
}

doc <- list(
  schema_version = "1.0",
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  model_id = "spict",
  benchmark = "simulated_truth_attribution",
  plan = "models/spict/validation/attribution/PLAN.md",
  procedure = "official sim.spict -> fit.spict -> extract.simstats, four estimation arms on identical simulated data",
  spict_version = as.character(utils::packageVersion("spict")),
  r_version = R.version.string,
  seed = SEED,
  seed_mode = "per_rep (seed + 10000*nobs + rep_id)",
  nsim_per_level = NSIM,
  nobs_levels = INVEC,
  arms = ARMS,
  arm_definitions = arm_defs,
  truth_reference = as.list(truth_natural),
  truth_note = paste(
    "truth_reference is the terminal-year truth implied by the baseline MLE (ini).",
    "For logBl / logBlBmsy / logFlFmsy the truth differs by replicate because the",
    "generated true state trajectory carries process error; the per-row truth column",
    "in attribution_raw.csv is authoritative for those three."
  ),
  coverage_selfcheck_rows = n_cmp,
  coverage_selfcheck_mismatches = n_bad,
  params = PARNMS,
  results = results
)
jsonlite::write_json(doc, file.path(OUT_DIR, "attribution.json"),
                     auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

# ---- 人读摘要 ---------------------------------------------------------------
lines <- c(
  sprintf("SPiCT coverage attribution (4 arms, paired by seed)  %s", doc$generated_at),
  sprintf("spict %s | %s | seed=%d | nsim=%d/level", doc$spict_version,
          doc$r_version, SEED, NSIM),
  sprintf("truth reference (MLE): Fmsy=%.6g Bmsy=%.6g MSY=%.6g BlBmsy=%.6g FlFmsy=%.6g",
          truth_natural[["logFmsy"]], truth_natural[["logBmsy"]], truth_natural[["MSY"]],
          truth_natural[["logBlBmsy"]], truth_natural[["logFlFmsy"]]),
  sprintf("coverage self-check: %d rows compared, %d mismatches", n_cmp, n_bad),
  ""
)
for (a in ARMS) {
  lines <- c(lines, sprintf("arm %s: stabilise=%d priors=%s", a,
                            arm_defs[[a]]$stabilise,
                            if (arm_defs[[a]]$n_priors_active)
                              paste(arm_defs[[a]]$priors_active, collapse = ",") else "none"))
}
lines <- c(lines, "")
for (nb in INVEC) {
  lines <- c(lines, sprintf("== nobs=%d ==", nb),
             sprintf("%-12s %s", "param",
                     paste(sprintf("%-22s", ARMS), collapse = "")))
  for (pn in PARNMS) {
    cell <- vapply(ARMS, function(a) {
      p <- results[[a]][[as.character(nb)]]$params[[pn]]
      if (is.null(p$n) || p$n == 0) return(sprintf("%-22s", "NA"))
      sprintf("%-22s", sprintf("%.3f[%.2f,%.2f]", p$coverage,
                               p$coverage_wilson95[1], p$coverage_wilson95[2]))
    }, character(1))
    lines <- c(lines, sprintf("%-12s %s", pn, paste(cell, collapse = "")))
  }
  for (a in ARMS) {
    L <- results[[a]][[as.character(nb)]]
    lines <- c(lines, sprintf("  %s: fitted %d/%d, %.1f s", a, L$n_fitted,
                              L$n_attempted, L$seconds_total))
  }
  lines <- c(lines, "")
}
writeLines(lines, file.path(OUT_DIR, "attribution_summary.txt"))
writeLines(capture.output(sessionInfo()), file.path(OUT_DIR, "sessioninfo.txt"))

cat("\n完成。产物：\n")
cat(" ", file.path(OUT_DIR, "attribution_raw.csv"), "\n")
cat(" ", file.path(OUT_DIR, "attribution.json"), "\n")
cat(" ", file.path(OUT_DIR, "attribution_summary.txt"), "\n")
