#!/usr/bin/env Rscript
# openMSE 入口：MSEtool + DLMtool 的开环/闭环管理策略评价。
#
# 用法：Rscript run_openmse_example.R <out_dir>
#
# 为什么它不是「一个模型」：openMSE 是三个包的分工——MSEtool 管 OM/观测/投影引擎，
# DLMtool 供 110 个管理策略（MP），OMtool 管从真实评估工程搭 OM。
# 所以 registry 里它记作 framework + mse_toolkit 一条，实际跑的是「引擎 + 策略库」的组合。
#
# 四个版本坑，全是本轮实测踩出来的：
#   1. runMSE 在 DLMtool 6.0.7 里已不再导出，搬到 MSEtool 3.7.6；且形参从
#      (Data, MPs, proyears, nsim, interval) 改成 (OM, MPs, ...)，
#      投影年/迭代数改为在 OM 对象的槽上设。
#   2. 光传 Data 对象不行，runMSE 会报 "You must specify an operating model"。
#      官方路径是 OMexample(dir) 导出示例 xlsx → XL2OM(xlsx) 读成 OM 对象。
#   3. OMinit() 不是「读表」，是「造一张空模板」——名字取成已有文件会直接覆盖它。
#   4. MPs 的名字定义在 DLMtool 里，只 attach MSEtool 时 runMSE 会报
#      "object 'AvC' not found"，而且**不报错退出**，只 warning 后返回一个 Hist 对象，
#      看起来像「跑完了但没有结果」。必须 library(DLMtool)。
#   5. 官方示例 xlsx 里有若干列在当前 MSEtool 版本里已不是 Stock/Fleet/Obs 的合法槽
#      （M2/Mexp/Mgrad/Period/Amplitude/Kgrad/Linfgrad、SelYears 一族、Ibiascv/FMSYbiascv），
#      XL2OM 会 warning 并忽略它们。也就是「官方示例表比包版本新」，读进来的 OM
#      并不完全等于表里写的那个。

# ---- locale 守卫（本机 R 常以 C locale 启动） ------------------------------
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(MSEtool)
  library(DLMtool)   # 必须：MP 的定义在这里
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "out/openmse"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
out_dir <- normalizePath(out_dir)
work <- file.path(out_dir, "om_xlsx")
unlink(work, recursive = TRUE)
dir.create(work, recursive = TRUE, showWarnings = FALSE)

NSIM <- 8L        # 只够看流程，不够出分布（见 validation.yaml 的 L02）
PROYEARS <- 10L
INTERVAL <- 4L
MPS <- c("FMSYref", "AvC", "DCAC", "matlenlim")
# FMSYref 是「已知真值 F_MSY」的参照策略，不现实但要看它当上限；
# AvC 是平均渔获，DCAC 是衰减修正平均渔获，matlenlim 是体长限制——三个都能吃「只有渔获+体长」。

# ---- 1. 从官方示例表建 OM -------------------------------------------------
OMexample(dir = work)
xlsx <- file.path(work, "Example_Chile_hake.xlsx")
if (!file.exists(xlsx)) stop("E_OPENMSE_NO_XLSX: OMexample 没导出示例表")

warns <- character(0)
om <- withCallingHandlers(
  XL2OM(xlsx),
  warning = function(w) {
    warns <<- c(warns, conditionMessage(w))
    invokeRestart("muffleWarning")
  }
)
om@nsim <- NSIM
om@proyears <- PROYEARS
om@interval <- INTERVAL

# ---- 2. 跑策略评价 ---------------------------------------------------------
t0 <- Sys.time()
mse <- withCallingHandlers(
  MSEtool::runMSE(om, MPs = MPS, silent = TRUE),
  warning = function(w) {
    warns <<- c(warns, conditionMessage(w))
    invokeRestart("muffleWarning")
  }
)
elapsed <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)
if (!methods::is(mse, "MSE")) {
  stop("E_OPENMSE_NO_MSE: runMSE 返回 ", class(mse)[1],
       "（不是 MSE）——通常是 MP 名字在当前作用域里找不到，见脚本顶部第 4 条")
}

# ---- 3. 取数 ---------------------------------------------------------------
last_yr <- dim(mse@SB_SBMSY)[3]
per_mp <- lapply(dimnames(mse@SB_SBMSY)[[2]], function(mp) {
  sb <- mse@SB_SBMSY[, mp, ]
  ff <- mse@F_FMSY[, mp, ]
  cc <- mse@Catch[, mp, ]
  list(
    mp = mp,
    sb_sbmsy_mean_last = round(mean(sb[, last_yr]), 3),
    sb_sbmsy_min_mean = round(min(apply(sb, 2, mean)), 3),
    p_sb_below_0.5 = round(mean(sb[, last_yr] < 0.5), 3),
    p_sb_below_0.1 = round(mean(sb[, last_yr] < 0.1), 3),
    f_fmsy_mean_last = round(mean(ff[, last_yr]), 3),
    catch_mean_last = round(mean(cc[, last_yr]), 1),
    catch_cv_last = round(sd(cc[, last_yr]) / mean(cc[, last_yr]), 3)
  )
})

report <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  msetool_version = as.character(utils::packageVersion("MSEtool")),
  dlmtool_version = as.character(utils::packageVersion("DLMtool")),
  n_available_mps = length(avail("MP")),
  config = list(
    om_source = "MSEtool::OMexample() 导出的 Example_Chile_hake.xlsx，经 XL2OM() 读入",
    species = om@Common_Name, region = om@Region,
    nsim = NSIM, proyears = PROYEARS, interval = INTERVAL,
    n_MPs = length(MPS), MPs = MPS
  ),
  elapsed_sec = elapsed,
  om_state = list(
    R0 = om@R0, M = om@M, h = om@h, Linf = om@Linf, K = om@K,
    maxage = om@maxage, nyears = om@nyears, D_start = om@D
  ),
  xl2om_warnings = unique(warns),
  performance = per_mp
)

writeLines(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA),
           file.path(out_dir, "openmse_report.json"), useBytes = TRUE)
cat(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA), "\n")
cat("\n报告写入:", file.path(out_dir, "openmse_report.json"), "\n")
