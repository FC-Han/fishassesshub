#!/usr/bin/env Rscript
# SSMSE 入口：用 SS3 做闭环 MSE（management strategy evaluation）。
#
# 用法：Rscript run_ssmse_example.R <out_dir>
#
# 这一条与库内其它模型不是一类：别的模型「估一次」，它「估很多次」——
# 每 nyrs_assess 年把 OM（真值）按抽样结构抽出数据喂给 EM（评估模型），
# EM 给出建议渔获，再喂回 OM 往前走。所以它的产物不是一条估计，而是一条轨迹。
#
# 用包内自带的 cod 示例（extdata/models/cod），OM 与 EM 用同一套文件：
# 这是 SSMSE 官方演示的做法，好处是第一次跑通时排除「模型错配」这个变量，
# 代价是这里的「估计误差」只反映抽样噪声，不反映错配——见 validation.yaml 的 L03。
#
# 四个坑，全是本轮实测踩出来的（前三次尝试都在这些地方秒挂，且错误被 run_SSMSE
# 的 tryCatch 吞进返回值的 errored_iterations$error 列，不打出来就什么都看不到）：
#   1. MS = "EM" 时 sample_struct 必填，NULL 会在断言处直接 stop，连目录都不建；
#   2. create_sample_struct() 对数据里不存在的成分返回 **NA 而不是 NULL**，
#      而 check_sample_struct() 会报「Some values in sample_struct are NA」——要丢掉，不能补 0；
#   3. 同一个函数按「观测年份等间距」推断未来采样年，cod 的 lencomp 前期每 10 年、
#      后期每 4 年，模式不成立 → 返回 Yr=NA。必须手工给投影期的 lencomp 年份；
#   4. nyrs 小于采样间隔时，「未来采样年」落不进投影窗口，也会返回 NA。
#      本例 lencomp 间隔 4 年、agecomp/CPUE 间隔 5 年，所以 nyrs 取 12 才能覆盖两轮。

# ---- locale 守卫（本机 R 常以 C locale 启动） ------------------------------
# 现象：Rscript 启动时报 "Setting LC_CTYPE=C.UTF-8 failed"，回落到 C locale。
# 后果：源文件里的中文字面量被当字节解读，jsonlite 写出来是乱码。
# 修法：显式设 UTF-8，必须放在 library() 之前。
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(SSMSE)
  library(r4ss)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "out/ssmse"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
out_dir <- normalizePath(out_dir)
work <- file.path(out_dir, "work")
unlink(work, recursive = TRUE)
dir.create(work, recursive = TRUE, showWarnings = FALSE)

NYRS <- 12
NYRS_ASSESS <- 6

# ---- 1. 准备 OM / EM 输入目录 ---------------------------------------------
src <- system.file("extdata", "models", "cod", package = "SSMSE")
if (!nzchar(src)) stop("E_SSMSE_NO_EXTDATA: 包内找不到 extdata/models/cod")
for (nm in c("om", "em")) {
  d <- file.path(work, nm)
  dir.create(d, recursive = TRUE, showWarnings = FALSE)
  file.copy(list.files(src, full.names = TRUE), d, overwrite = TRUE)
}
om_dir <- file.path(work, "om")
em_dir <- file.path(work, "em")

# ---- 2. 抽样结构 -----------------------------------------------------------
dat <- r4ss::SS_readdat(file.path(om_dir, "ss3.dat"), verbose = FALSE)
ss <- suppressWarnings(SSMSE::create_sample_struct(dat = dat, nyrs = NYRS))

dropped_na_block <- names(ss)[vapply(ss, function(x) length(x) == 1 && is.na(x), logical(1))]
ss <- ss[!vapply(ss, function(x) length(x) == 1 && is.na(x), logical(1))]

# lencomp 观测年份不规则（26/36/46 每 10 年，56 起每 4 年），模式检验过不去 → Yr=NA。
# 保留能用的行，然后按 1960 年后的 4 年节奏手工补投影期：100 之后是 104/108/112。
if (!is.null(ss$lencomp)) ss$lencomp <- ss$lencomp[!is.na(ss$lencomp$Yr), , drop = FALSE]
if (is.null(ss$lencomp) || nrow(ss$lencomp) == 0) ss$lencomp <- NULL
ss$lencomp <- data.frame(
  Yr = c(104L, 108L, 112L), Seas = 1L, FltSvy = 1L,
  Sex = 0L, Part = 0L, Nsamp = 125L
)

sample_struct_window <- lapply(ss, function(x) {
  if (is.data.frame(x)) x[, intersect(c("Yr", "Seas", "FltSvy", "Nsamp"), names(x)), drop = FALSE]
})

# ---- 3. 跑闭环 -------------------------------------------------------------
t0 <- Sys.time()
res <- SSMSE::run_SSMSE(
  scen_name_vec = "cod", out_dir_scen_vec = file.path(work, "runs"), iter_vec = 1,
  OM_in_dir_vec = om_dir, EM_in_dir_vec = em_dir,
  MS_vec = "EM", nyrs_vec = NYRS, nyrs_assess_vec = NYRS_ASSESS,
  sample_struct_list = list(ss), verbose = FALSE, seed = 21
)
elapsed <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)

errored <- res$cod$errored_iterations
err_txt <- if (is.data.frame(errored)) as.character(errored$error[1]) else as.character(errored)

iter_dir <- file.path(work, "runs", "cod", "1")
om_out <- file.path(iter_dir, "om_OM")
em_dirs <- list.dirs(iter_dir, recursive = FALSE, full.names = TRUE)
em_dirs <- em_dirs[grepl("^em_", basename(em_dirs))]

# ---- 4. 取数：建议渔获、OM 真值轨迹、EM 估计与真值的偏差 -------------------
dat_fin <- r4ss::SS_readdat(file.path(om_out, "ss3.dat"), verbose = FALSE)
catch <- dat_fin$catch
proj <- catch[catch$year > dat$endyr, c("year", "catch")]
names(proj) <- c("year", "catch_mt")

om <- r4ss::SS_output(om_out, verbose = FALSE, printstats = FALSE)
ts <- om$timeseries[om$timeseries$Era == "TIME", c("Yr", "SpawnBio")]
b0_truth <- as.numeric(om$derived_quants["SSB_Virgin", "Value"])
ssb_last_hist <- ts$SpawnBio[ts$Yr == dat$endyr]
ssb_end <- tail(ts$SpawnBio, 1)

# EM 与 OM 的终端 SSB 对比：MSE 的核心量不是「EM 说多少」，而是「EM 说多少 vs 真值多少」
em_cmp <- list()
for (d in em_dirs) {
  o <- try(r4ss::SS_output(d, verbose = FALSE, printstats = FALSE), silent = TRUE)
  if (inherits(o, "try-error")) next
  ye <- o$endyr
  est <- o$timeseries$SpawnBio[o$timeseries$Yr == ye & o$timeseries$Era == "TIME"]
  tru <- ts$SpawnBio[ts$Yr == ye]
  if (length(est) == 1 && length(tru) == 1) {
    est_v <- as.numeric(o$derived_quants["SSB_Virgin", "Value"])
    em_cmp[[length(em_cmp) + 1]] <- list(
      dir = basename(d), endyr = ye,
      em_ssb = signif(est, 6), om_ssb_truth = signif(tru, 6),
      rel_err_ssb = round(100 * (est - tru) / tru, 2),
      em_ssb_virgin = signif(est_v, 6),
      rel_err_ssb_virgin = round(100 * (est_v - b0_truth) / b0_truth, 2),
      em_dead_catch_msy = signif(as.numeric(o$derived_quants["Dead_Catch_MSY", "Value"]), 6),
      n_active_pars = sum(o$parameters$Phase > 0)
    )
  }
}

report <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  ssmse_version = as.character(utils::packageVersion("SSMSE")),
  ss3_version = om$SS_version,
  config = list(
    scenario = "cod", iter = 1L, MS = "EM",
    nyrs = NYRS, nyrs_assess = NYRS_ASSESS,
    om_in_dir = "SSMSE::extdata/models/cod",
    em_in_dir = "SSMSE::extdata/models/cod（与 OM 同一套文件）"
  ),
  elapsed_sec = elapsed,
  errored_iterations = err_txt,
  sample_struct = list(
    window = sample_struct_window,
    dropped_na_components = dropped_na_block,
    manual_lencomp = "lencomp 观测年份不规则，按 1960 年后的 4 年节奏手工补 104/108/112"
  ),
  catch_advice = list(
    series = proj,
    first_mt = proj$catch_mt[1], last_mt = tail(proj$catch_mt, 1),
    change_pct = round(100 * (tail(proj$catch_mt, 1) / proj$catch_mt[1] - 1), 2),
    step_year = dat$endyr + NYRS_ASSESS,
    step_change_pct = round(100 * (proj$catch_mt[NYRS_ASSESS + 1] / proj$catch_mt[NYRS_ASSESS] - 1), 2)
  ),
  om_truth = list(
    endyr = dat$endyr, nyrs_proj = NYRS,
    ssb_virgin = signif(b0_truth, 6),
    ssb_at_endyr = signif(ssb_last_hist, 6),
    ssb_at_proj_end = signif(ssb_end, 6),
    ssb_change_pct = round(100 * (ssb_end / ssb_last_hist - 1), 2),
    depletion_end = round(ssb_end / b0_truth, 4)
  ),
  em_vs_om = em_cmp,
  n_em_runs = length(em_dirs)
)

json <- toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA)
writeLines(json, file.path(out_dir, "ssmse_report.json"), useBytes = TRUE)
cat(json, "\n")
cat("\n报告写入:", file.path(out_dir, "ssmse_report.json"), "\n")
