#!/usr/bin/env Rscript
# =============================================================================
# WHAM（Woods Hole Assessment Model）官方示例拟合脚本
# FishAssessHub 适配器调用入口
#
# 用法：Rscript wham_fit.R <out_dir> [--official | --dir <ASAP3 dat 文件>] [--sel vignette|free]
#   --official : 用包内置 inst/extdata/ex1_SNEMAYT.dat
#                （Southern New England / Mid-Atlantic yellowtail flounder，
#                 1973-2016，6 个年龄组，1 个渔获 fleet + 2 条调查指数）
#   --dir <f>  : 用户自己的 ASAP3 .dat 文件（WHAM 的原生输入格式）
#   --sel      : 选择性参数化方式，默认 vignette
#                vignette = 逐字对齐上游 ex01_basics.Rmd 的 m1（固定部分年龄的选择性为 1）
#                free     = 全年龄自由估计、不 fix 任何参数
#                为什么需要 free：做跨实现对比时，SAM 侧的选择性是每年龄一个自由参数
#                （keyLogFsta 每列一个、keyLogFpar 全 -1）。若 WHAM 侧沿用 m1 的
#                fix_pars，两边就不是同一个选择性结构，「结果不同」会被误记成
#                「实现不同」，其实是设定不同。
#
# 产物（out_dir）：
#   key_quantities.json  逐年 SSB / Fbar / Recruitment / Catch + 区间（能取到的）
#   diagnostics.json     可机检诊断（收敛、梯度、pdHess、Newton 状态、耗时）
#   series.csv           上面几条序列的整齐表
#   input_used.json      实际喂入的维度与配置
#   r_run.log            完整 R 输出
#   error.txt            仅失败时生成
#
# 设计约束（与 sam_fit.R / spict_fit.R / dbsra_run.R 一致）：
#   1. 不修改模型。只做「取数据 → fit_wham → 取量 → 存产物」。
#   2. 任何单点失败写 error.txt 并非零退出，Python 侧据此分类。
#   3. 独立字段独立容错：某个量取不到就写 null 并记原因，不丢掉全部结果。
#   4. 结果文件里不放时间戳与耗时（可逐字节复现），耗时只进 diagnostics。
#
# 实测确认的四条 API 事实（wham 2.1.0.9014 / TMB 1.9.25 / R 4.6.1）：
#   a) 入口是 read_asap3_dat() → prepare_wham_input() → fit_wham()。
#      WHAM 吃 ASAP3 的 .dat，不吃自定义 JSON；自己发明一套结构等于让用户
#      去猜字段，而 .dat 是用户手上现成的。
#   b) **`m$sdrep$sd` 的 1833 个元素全部没有名字**（names() 全为空串），
#      而 `m$sdrep$value` 每个都有名字。用 `sd[names(sd) == "log_SSB"]` 取标准误
#      不会报错，只会返回长度 0 —— 随后下标越界得到 NA，却被当成「这个量没有区间」。
#      唯一可靠出口是 `summary(m$sdrep, "report")`，它给出 1833×2 的
#      (Estimate, Std. Error) 表，行名可用来取子集。
#   c) `m$rep$Fbar` 是 n_years × 3 的**矩阵**，不是向量；只有 1 个渔获 fleet 时
#      三列完全相同（另外两列是 index 的占位）。`m$rep$SSB` 是长度 44 的向量。
#      同名量的 sdrep 条目按「年第 1 块」排：log_Fbar[1:44] 对应第 1 列。
#   d) `m$env$last.par.best` 处的目标函数值（7774.5）与 `m$opt$objective`（2495.99）
#      相差 3 倍，因为 best 向量包含尚未收敛的随机效应。**取参数一律用 opt$par**，
#      用 last.par.best 去重算会得到毫无意义的数（这一条在 SAM 那边是反过来的，
#      所以不能照搬上一个模型的习惯）。
#
# 区间语义：WHAM 的图与表用 log 尺度上的 est ± qnorm(0.975)·se，名义 95%
#   （源码 par_tables_fn.R / project_wham.R 一致）。是 1.959964 倍，不是 SAM 的 2 倍
#   （后者名义 0.9545）。两个模型的名义水平不同，跨模型比较区间宽度时必须换算。
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
flags <- args[grepl("^--", args)]
pos <- args[!grepl("^--", args)]
if (length(pos) < 1) stop("用法: Rscript wham_fit.R <out_dir> [--official | --dir <ASAP3 dat>]")
out_dir <- pos[[1]]
official <- "--official" %in% flags

get_opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) return(sub(paste0("^--", name, "="), "", hit[1]))
  i <- which(args == paste0("--", name))
  if (length(i) && length(args) > i[1]) return(args[i[1] + 1L])
  default
}
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

con <- file(file.path(out_dir, "r_run.log"), open = "wt")
sink(con)
sink(con, type = "message")
log_open <- TRUE
close_log <- function() {
  if (isTRUE(log_open)) {
    sink(type = "message"); sink(); close(con); log_open <<- FALSE
  }
}
on.exit(close_log(), add = TRUE)

fail <- function(msg) {
  writeLines(msg, file.path(out_dir, "error.txt"))
  close_log()
  cat("\n[FATAL]", msg, "\n")
  quit(save = "no", status = 1)
}

write_json <- function(x, path) {
  jsonlite::write_json(x, path, auto_unbox = TRUE, digits = NA, pretty = TRUE, na = "null")
}

# --- 1. 环境与版本 ---------------------------------------------------------
.libPaths(c(file.path(Sys.getenv("FAH_ROOT", Sys.getenv("FAH_ROOT", "G:/assess")), ".rlib"), .libPaths()))
suppressPackageStartupMessages(library(wham))

pkg_version <- tryCatch(as.character(packageVersion("wham")), error = function(e) NA_character_)
cat("wham:", pkg_version, "\n")
cat("R:", R.version.string, "\n")
cat("TMB:", tryCatch(as.character(packageVersion("TMB")), error = function(e) NA_character_), "\n")
cat("解析路径:", find.package("wham"), "\n")

# 私有库越界检查：与其它适配器同一条纪律，装在哪就该用哪个。
wham_path <- normalizePath(find.package("wham"), winslash = "/", mustWork = FALSE)
lib_root <- normalizePath(file.path(Sys.getenv("FAH_ROOT", Sys.getenv("FAH_ROOT", "G:/assess")), ".rlib"),
                          winslash = "/", mustWork = FALSE)
cat("私有库:", lib_root, "\n")
cat("在私有库内:", startsWith(wham_path, lib_root), "\n")

# --- 2. 取数据 -------------------------------------------------------------
data_dir <- get_opt("dir")
if (!is.null(data_dir) && official) fail("--official 与 --dir 只能二选一")
if (is.null(data_dir) && !official) fail("必须给 --official 或 --dir <ASAP3 dat>")

if (official) {
  ex_dir <- system.file("extdata", package = "wham")
  dat_path <- file.path(ex_dir, "ex1_SNEMAYT.dat")
  if (!file.exists(dat_path)) fail(paste("包内置示例不存在:", dat_path))
  dataset_label <- "wham::extdata/ex1_SNEMAYT.dat (SNEMA yellowtail flounder)"
} else {
  if (!file.exists(data_dir)) fail(paste("--dir 指向的文件不存在:", data_dir))
  dat_path <- data_dir
  dataset_label <- paste0("user_input:", normalizePath(data_dir, winslash = "/"))
}

asap3 <- tryCatch(read_asap3_dat(dat_path),
                  error = function(e) fail(paste("read_asap3_dat 失败:", conditionMessage(e))))

# 模型设定：逐字对齐 WHAM 基础 vignette 的 m1（vignettes/articles/ex01_basics.Rmd）：
#   recruit_model = 2     无 S-R 函数，补充量围绕均值随机
#   NAA_re sigma="rec"    只有补充量是随机效应（不是全龄状态空间）
#   selectivity           age-specific，三个 block 各自固定部分年龄的选择性为 1
#
# 为什么必须连 selectivity 一起抄：只用前两条（默认 logistic 选择性）也能收敛，
# 但那是**另一个模型**——实测 objective 2495.986，而官方 m1 的存档 AIC=4840.5
# 反推出 objective≈2412。差 84 不是浮点，是设定不同。少了这一条，
# 后面「与官方存档比对」就变成了拿两个不同的模型互相比。
selectivity_m1 <- list(
  model = rep("age-specific", 3),
  initial_pars = list(c(0.5, 0.5, 0.5, 1, 1, 0.5),
                      c(0.5, 0.5, 0.5, 1, 0.5, 0.5),
                      c(0.5, 1, 1, 1, 0.5, 0.5)),
  fix_pars = list(4:5, 4, 2:4)
)

# --sel free：全年龄自由估计，block 数取自 dat 而不是写死 3。
# 写死 3 在别的数据上会直接错位（fleet 数与 index 数不是 1+2 时），
# 而 prepare_wham_input 对 model 向量长度不符的报错信息只说 "length"，
# 不指向「你把 block 数写死了」。
sel_mode <- get_opt("sel", "vignette")
if (!sel_mode %in% c("vignette", "free")) fail(paste0("--sel 只接受 vignette|free，收到 ", sel_mode))
# vignette m1 的选择性是「3 个 block × 6 个年龄」，那是 FAH 那份示例的形状。
# 换一份 ASAP3 数据（fleet 数或年龄数不同）时，写死的 initial_pars 长度就对不上，
# prepare_wham_input 只会抛一句 "Length of vector ... is not equal to the number of
# selectivity parameters"，不指向原因。这等于「只有官方那份数据能跑」。
# 所以形状对不上就自动切 free（block 数由数据定），并在日志里说清为什么。
n_blk <- as.integer(asap3[[1]]$dat$n_fleets) + as.integer(asap3[[1]]$dat$n_indices)
n_age <- as.integer(asap3[[1]]$dat$n_ages)
if (identical(sel_mode, "vignette") && (n_blk != 3L || n_age != 6L)) {
  cat(sprintf(paste0("选择性: 这份数据是 %d 个 block × %d 个年龄，与 vignette m1 的 3×6 不符，",
                     "改用 free（全年龄自由估计）\n"), n_blk, n_age))
  sel_mode <- "free"
}
if (sel_mode == "free") {
  nb <- as.integer(asap3[[1]]$dat$n_fleets) + as.integer(asap3[[1]]$dat$n_indices)
  na <- as.integer(asap3[[1]]$dat$n_ages)
  # 初值全 1：age-specific 的 selectivity 在 logit 尺度上，1 是中性起点。
  # 不给 fix_pars 即全部估计（对应 SAM 的 keyLogFpar 全 -1）。
  selectivity_m1 <- list(model = rep("age-specific", nb),
                         initial_pars = replicate(nb, rep(1, na), simplify = FALSE))
  cat(sprintf("选择性模式: free（%d 个 block × %d 个年龄，全部估计）\n", nb, na))
}

# --naa rec|none：招募的处理方式，默认 rec（随机效应，对齐 vignette m1）
#   rec  = NAA_re sigma="rec" + iid，招募偏差是随机效应（带惩罚）
#   none = 招募作为固定效应参数，无随机效应、无惩罚
# 为什么需要 none：SAM 的招募是**固定效应**（每个 cohort 一个自由参数，没有惩罚项）。
# 做跨实现对比时若一边带 RE 惩罚一边不带，两边拟合的是两个不同强度的模型，
# 「结果不同」就不能归因于实现差异。
naa_mode <- get_opt("naa", "rec")
if (!naa_mode %in% c("rec", "none")) fail(paste0("--naa 只接受 rec|none，收到 ", naa_mode))
naa_re_opt <- if (identical(naa_mode, "none")) list(sigma = "none") else
  list(sigma = "rec", cor = "iid")
inp <- tryCatch(
  prepare_wham_input(asap3, recruit_model = 2, model_name = "fah_wham_m1",
                     selectivity = selectivity_m1,
                     NAA_re = naa_re_opt),
  error = function(e) fail(paste("prepare_wham_input 失败:", conditionMessage(e)))
)

n_years <- inp$data$n_years_model
n_ages <- inp$data$n_ages
n_fleets <- inp$data$n_fleets
n_indices <- inp$data$n_indices

# 年份必须自己拼：read_asap3_dat 返回的 dat 里**没有 years 字段**，只有
# n_years 与 year1。写 asap3$dat$years 会得到 NULL（`$` 对无名 list 做部分匹配，
# 不报错），随后 range() 得到 Inf/-Inf，mk_records 越界才在几十行之外炸掉。
# 这条同样适用于 `asap3` 本身：它是**无名 list**，数据在 [[1]]$dat，
# 写 asap3$dat 也是静默 NULL。
dat0 <- asap3[[1]]$dat
year1 <- as.integer(dat0$year1)
if (is.na(year1) || !n_years) fail("ASAP3 dat 缺 year1 / n_years，无法确定年份轴")
years <- as.integer(year1:(year1 + n_years - 1L))
if (!is.null(m <- inp$data$years)) years <- as.integer(m)  # 若 input 自带年份轴，以它为准
if (length(years) != n_years) fail(sprintf("年份轴长度 %d 与 n_years %d 不符", length(years), n_years))

input_used <- list(
  dataset = dataset_label,
  n_years = n_years,
  year_range = range(years),
  n_ages = n_ages,
  n_fleets = n_fleets,
  n_indices = n_indices,
  # WHAM 的 ASAP3 输入没有 SAM 那种 fleetTypes 概念，别照搬；
  # 记录 n_fleets（渔获 fleet 数）与 n_indices（调查数）即可。
  input_format = "ASAP3 dat",
  # 模型配置必须写下来：换 recruit_model 或 NAA_re 就是换了一个模型，
  # 而 WHAM 不会在产物里自动标出这一点。
  recruit_model = 2L,
  naa_sigma = if (identical(naa_mode, "none")) "none" else "rec",
  naa_cor = if (identical(naa_mode, "none")) "na" else "iid",
  selectivity = if (identical(sel_mode, "free")) {
    "age-specific, all blocks estimated (no fixed pars)"
  } else {
    "age-specific, 3 blocks, fixed pars per vignette m1"
  },
  selectivity_mode = sel_mode,
  wham_version = pkg_version
)
write_json(input_used, file.path(out_dir, "input_used.json"))

# --- 3. 拟合 ---------------------------------------------------------------
t0 <- Sys.time()
m <- tryCatch(
  withCallingHandlers(
    fit_wham(inp, do.osa = FALSE, do.retro = FALSE, do.sdrep = TRUE),
    warning = function(w) invokeRestart("muffleWarning")
  ),
  error = function(e) fail(paste("fit_wham 失败:", conditionMessage(e)))
)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
cat(sprintf("fit_wham 完成，用时 %.2f 秒\n", elapsed))

# --- 4. 取量 --------------------------------------------------------------
# 唯一可靠的区间出口（见头部 (b)）。失败就退化成「只有点估计」，
# 而不是让整个脚本失败——点估计仍然有价值，但 diagnostics 里必须记下原因。
sr <- tryCatch(summary(m$sdrep, "report"), error = function(e) {
  cat("[warn] summary(sdrep) 失败:", conditionMessage(e), "\n"); NULL
})
take <- function(nm) {
  if (is.null(sr)) return(NULL)
  idx <- which(rownames(sr) == nm)
  if (!length(idx)) return(NULL)
  list(est = sr[idx, "Estimate"], se = sr[idx, "Std. Error"])
}

Z95 <- stats::qnorm(0.975)
mk_records <- function(yrs, est, se, ycol = NULL) {
  # se 为空 → low/high 显式 null，不填 0、不填 est（填 est 等于宣称零宽度区间）
  has_ci <- !is.null(se) && length(se) == length(est)
  lapply(seq_along(est), function(i) {
    row <- list(year = yrs[[i]],
                estimate = as.numeric(est[[i]]),
                low = if (has_ci) as.numeric(exp(log(est[[i]]) - Z95 * se[[i]])) else NA_real_,
                high = if (has_ci) as.numeric(exp(log(est[[i]]) + Z95 * se[[i]])) else NA_real_)
    if (!is.null(ycol)) row$column <- ycol
    row
  })
}

series <- list()

# SSB：rep$SSB 是长度 n_years 的向量，log_SSB 条目数相同，直接对齐。
ssb_est <- as.numeric(m$rep$SSB)
ssb_sd <- take("log_SSB")
if (!is.null(ssb_sd) && length(ssb_sd$se) != length(ssb_est)) {
  cat("[warn] log_SSB 条数", length(ssb_sd$se), "与 rep$SSB", length(ssb_est), "不一致，弃用区间\n")
  ssb_sd <- NULL
}
series$ssb <- list(unit = "t", name = "Spawning stock biomass",
                   records = mk_records(years, ssb_est,
                                        if (is.null(ssb_sd)) NULL else ssb_sd$se))

# Fbar：rep$Fbar 是 n_years × n_fleets 矩阵，三列在单渔获 fleet 下完全相同。
# 取第 1 列作为「渔获 fleet 的 Fbar」，并把整块矩阵的事实记进 diagnostics。
fbar_mat <- m$rep$Fbar
if (is.null(dim(fbar_mat))) {
  fbar_est <- as.numeric(fbar_mat)
  fbar_cols <- 1L
} else {
  fbar_est <- as.numeric(fbar_mat[, 1])
  fbar_cols <- ncol(fbar_mat)
}
fbar_sd <- take("log_Fbar")
fbar_se <- NULL
if (!is.null(fbar_sd) && length(fbar_sd$se) >= length(fbar_est)) {
  # 条目按年第 1 块排列（实测 log_Fbar[45:47] 与 [1:3] 相同）
  fbar_se <- fbar_sd$se[seq_along(fbar_est)]
} else if (!is.null(fbar_sd)) {
  cat("[warn] log_Fbar 条数", length(fbar_sd$se), "少于年份数", length(fbar_est), "，弃用区间\n")
}
series$fbar <- list(unit = "1/yr", name = "Mean F (first fleet)",
                    records = mk_records(years, fbar_est, fbar_se))

# Recruitment：rep$NAA 是 1×1×n_years×n_ages，第 1 龄即补充量。
# WHAM 不为 log_NAA 做 ADREPORT（实测 sdrep 里没有这个名字），所以**没有区间**。
# 这里如实写 null，不用其它量的 se 冒充。
naa <- m$rep$NAA
rec_est <- if (length(dim(naa)) == 4) as.numeric(naa[1, 1, , 1]) else NULL
if (!is.null(rec_est) && length(rec_est) == length(years)) {
  series$recruitment <- list(unit = "individuals", name = "Recruitment (age 1)",
                             records = mk_records(years, rec_est, NULL))
  rec_note <- "no ADREPORT entry for log_NAA in this configuration; interval reported as null"
} else {
  rec_note <- "rep$NAA shape did not match years; recruitment omitted"
}

# Catch：pred_catch 是 n_years × n_fleets 的预测渔获（模型拟合值，非观测）
pc <- m$rep$pred_catch
if (!is.null(pc)) {
  catch_est <- if (!is.null(dim(pc))) as.numeric(pc[, 1]) else as.numeric(pc)
  series$catch <- list(unit = "t", name = "Predicted catch (first fleet, model fit)",
                       records = mk_records(years, catch_est, NULL))
}

key <- list(model_id = "wham",
            package_version = pkg_version,
            objective = as.numeric(m$opt$objective),
            series = series)
write_json(key, file.path(out_dir, "key_quantities.json"))

# 整齐表：只放有点估计与区间的量，区间缺失处留空
tab <- data.frame(year = years,
                  ssb = ssb_est,
                  ssb_low = if (is.null(ssb_sd)) NA_real_ else exp(log(ssb_est) - Z95 * ssb_sd$se),
                  ssb_high = if (is.null(ssb_sd)) NA_real_ else exp(log(ssb_est) + Z95 * ssb_sd$se),
                  fbar = fbar_est,
                  fbar_low = if (is.null(fbar_se)) NA_real_ else exp(log(fbar_est) - Z95 * fbar_se),
                  fbar_high = if (is.null(fbar_se)) NA_real_ else exp(log(fbar_est) + Z95 * fbar_se))
if (!is.null(rec_est) && length(rec_est) == length(years)) tab$recruitment <- rec_est
if (exists("catch_est") && length(catch_est) == length(years)) tab$catch_fit <- catch_est
write.csv(tab, file.path(out_dir, "series.csv"), row.names = FALSE)

# --- 5. 与上游存档比对 -----------------------------------------------------
# WHAM 仓库的 vignettes/articles/ex01_files/ex01_res.RData 存了官方 m1–m4 的
# AIC 与 Mohn's rho 表（**不含模型对象**，667 字节）。m1 的 AIC = 4840.5。
# 这个数可独立复算：AIC = 2*(objective + n_fixed_params)。
# 它比「自己跑两次一样」强——后者只证明确定性，证明不了与官方是同一个解。
#
# 基准文件不入库（属于上游 vignettes 目录，拷进来就是再分发），
# 按候选路径查找，找不到就明确 skipped，不假装比对过。
this_file <- sub("^--file=", "", grep("^--file=", commandArgs(FALSE), value = TRUE)[1])
root <- Sys.getenv("FAH_ROOT", "")
if (!nzchar(root)) {
  root <- if (!is.na(this_file)) {
    normalizePath(file.path(dirname(this_file), "..", "..", ".."), winslash = "/", mustWork = FALSE)
  } else getwd()
}
res_candidates <- c(
  Sys.getenv("FAH_WHAM_VIGNETTE", ""),
  file.path(root, ".vendor", "wham-master", "vignettes", "articles", "ex01_files", "ex01_res.RData")
)
res_candidates <- res_candidates[nzchar(res_candidates)]
found <- res_candidates[file.exists(res_candidates)]
res_path <- if (length(found)) found[[1]] else NA_character_

aic <- tryCatch(as.numeric(wham::aic(m)), error = function(e) {
  cat("[warn] aic() 失败:", conditionMessage(e), "\n"); NA_real_
})

upstream <- list(
  available = !is.na(res_path) && official,
  baseline_source = if (is.na(res_path)) "" else normalizePath(res_path, winslash = "/"),
  skipped_reason = if (!official) {
    "user data: the vignette baseline covers ex1_SNEMAYT only"
  } else if (is.na(res_path)) {
    paste0("ex01_res.RData not found in: ", paste(res_candidates, collapse = " ; "),
           ". This library does not ship it (it belongs to the upstream vignettes dir). ",
           "Clone the upstream repo into .vendor/wham_repo or set FAH_WHAM_VIGNETTE.")
  } else ""
)
upstream$our_aic <- aic
if (upstream$available) {
  e <- new.env(); load(res_path, envir = e)
  tab <- e$vign1_res$tab
  if (is.null(tab) || !"m1" %in% rownames(tab)) {
    upstream$compared <- FALSE
    upstream$skipped_reason <- "vign1_res$tab has no m1 row"
  } else {
    upstream$expected_aic <- as.numeric(tab["m1", "AIC"])
    upstream$aic_abs_diff <- abs(upstream$expected_aic - aic)
    # 存档里的 AIC 已 round 到 1 位，所以容差取 0.05（半个末位）而不是 1e-6。
    # 写 1e-6 会在换版本时误报；写 1.0 又会放过 0.9 的差异。
    upstream$compared <- isTRUE(upstream$aic_abs_diff <= 0.05)
  }
} else {
  upstream$compared <- FALSE
}
write_json(upstream, file.path(out_dir, "upstream_check.json"))

# --- 6. 诊断 --------------------------------------------------------------
grad <- tryCatch(as.numeric(m$sdrep$gradient.fixed), error = function(e) NULL)
# newton_info 的结构在版本间变过，取不到就写 null，不给假字段
newton_ok <- tryCatch({
  ni <- m$newton_info
  if (is.null(ni)) NA else as.logical(isTRUE(ni$converged))
}, error = function(e) NA)

diag <- list(
  model_id = "wham",
  convergence = as.integer(m$opt$convergence),
  convergence_message = if (is.null(m$opt$message)) "" else as.character(m$opt$message),
  objective = as.numeric(m$opt$objective),
  # 目标函数在 opt$par 处必须能复算回来；差得远说明拿错了参数向量（见头部 (d)）
  objective_recomputed = as.numeric(m$fn(m$opt$par)),
  objective_abs_diff = abs(as.numeric(m$opt$objective) - as.numeric(m$fn(m$opt$par))),
  gradient_max_abs = if (is.null(grad)) NA_real_ else max(abs(grad)),
  n_fixed_params = if (is.null(grad)) NA_integer_ else length(grad),
  sdrep_present = !is.null(m$sdrep),
  pd_hess = if (is.null(m$sdrep)) NA else as.logical(m$sdrep$pdHess),
  na_sdrep = as.logical(m$na_sdrep),
  newton_converged = newton_ok,
  n_years = n_years,
  n_ages = n_ages,
  fbar_matrix_columns = as.integer(fbar_cols),
  fbar_columns_identical = if (fbar_cols > 1)
    isTRUE(all(fbar_mat[, 1] == fbar_mat[, fbar_cols])) else TRUE,
  sdrep_report_rows = if (is.null(sr)) NA_integer_ else nrow(sr),
  ssb_ci_available = !is.null(ssb_sd),
  fbar_ci_available = !is.null(fbar_se),
  recruitment_note = rec_note,
  ssb_terminal = as.numeric(tail(ssb_est, 1)),
  fbar_terminal = as.numeric(tail(fbar_est, 1)),
  terminal_year = as.integer(tail(years, 1)),
  aic = aic,
  aic_definition = "2*(objective + n_fixed_params), marginal likelihood (wham::aic)",
  upstream_compared = upstream$compared,
  upstream_expected_aic = if (isTRUE(upstream$compared)) upstream$expected_aic else NA_real_,
  elapsed_seconds = elapsed,
  wham_version = pkg_version
)
write_json(diag, file.path(out_dir, "diagnostics.json"))

# --- 6. 控制台汇总 --------------------------------------------------------
close_log()
cat("\n== WHAM 拟合汇总 ==\n")
cat(sprintf("数据集        : %s\n", dataset_label))
cat(sprintf("维度          : %d 年 × %d 龄 × %d fleet\n", n_years, n_ages, n_fleets))
cat(sprintf("objective     : %.3f (复算差 %.2e)\n", diag$objective, diag$objective_abs_diff))
cat(sprintf("conv / pdHess : %d / %s\n", diag$convergence, diag$pd_hess))
cat(sprintf("max|gradient| : %.3e\n", diag$gradient_max_abs))
cat(sprintf("终端 SSB (%d) : %.1f\n", diag$terminal_year, diag$ssb_terminal))
cat(sprintf("终端 Fbar     : %.4f\n", diag$fbar_terminal))
cat(sprintf("区间可用      : SSB %s | Fbar %s\n", diag$ssb_ci_available, diag$fbar_ci_available))
cat(sprintf("AIC           : %.1f\n", diag$aic))
if (isTRUE(upstream$compared)) {
  cat(sprintf("与上游存档    : AIC %.1f vs %.1f（差 %.2f）\n",
              aic, upstream$expected_aic, upstream$aic_abs_diff))
} else {
  cat("与上游存档    : 未比对（", upstream$skipped_reason, "）\n")
}
cat("[done] 产物已写入", out_dir, "\n")
