#!/usr/bin/env Rscript
# FLR 框架参考运行：验证「多个 FLR 组件能串起来」，而不是验证某一个方法
#
# 为什么 FLR 要单独登记成 framework：它是 ICES 圈子的基础设施，包里同时装着
# 数据容器（FLCore）、评估方法（FLAssess 的 VPA/SepVPA、FLXSA 的 XSA）、
# 以及下游的 MSE（mse）。按「一个模型一个条」登记会把一个生态系拆碎，
# 所以按 framework + contains_methods 处理，具体方法的结论量归到 xsa 那条。
#
# 本脚本实测三件事：
#   ① 数据容器与运算（FLQuant/FLStock/window/units）可用；
#   ② XSA 能出完整结论量（SSB/Fbar/残差/q）；
#   ③ VPA 的行为不稳定：历史三次复现里，一次返回 FLVPA、两次零输出终止进程，
#      且 try() 接不住（不是抛错，是进程没了）。所以结论量只用 XSA，
#      VPA 仅以子进程探一次并如实记录状态。
#
# 用法：Rscript run_flr_example.R <输出目录>

Sys.setlocale("LC_CTYPE", "en_US.UTF-8")

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(FLCore); library(FLAssess); library(FLXSA); library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
outdir <- if (length(args) >= 1) args[1] else "out/flr_probe"
dir.create(outdir, recursive = TRUE, showWarnings = FALSE)

data(ple4); data(ple4.indices)

# ---- ① 数据容器与运算 ----
t0 <- Sys.time()
q <- FLQuant(rlnorm(60), dim = c(6, 10), quant = "age", units = "t")
q2 <- q * 2
container_ok <- is(q2, "FLQuant") && all.equal(as.numeric(q2), 2 * as.numeric(q)) == TRUE
sub <- window(ple4, start = 2000, end = 2010)
window_ok <- dim(sub)[2] == 11 && range(sub)["maxyear"] == 2010
container_sec <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

# ---- ② XSA ----
t1 <- Sys.time()
xsa <- FLXSA(ple4, ple4.indices)
xsa_sec <- as.numeric(difftime(Sys.time(), t1, units = "secs"))
stk <- ple4 + xsa
ssb_v <- as.numeric(ssb(stk)); fbar_v <- as.numeric(fbar(stk))
yrs <- as.integer(colnames(ssb(stk)))

resid_all <- c()
for (nm in names(xsa@index.res)) {
  v <- as.numeric(xsa@index.res[[nm]]@.Data); v <- v[is.finite(v)]
  resid_all <- c(resid_all, v)
}

# ---- ③ VPA（子进程隔离）----
# 实测结果不稳定，两次相反：
#   - 第一次：打印 "RESULT_CLASS: FLVPA"，退出码 0 → 看起来能用；
#   - 第二次：同样的调用，连 CLASS 那一行都不打印，进程直接没了；
#   - 第三次（独立复现）：仍然零输出。
# try() 接不住它——不是抛错，是进程终止。这是最恶劣的一类失效：没有错误、
# 没有栈、退出码还可能被 system2 读成 0。因此 VPA 不纳入本库可用方法，
# 只用子进程隔离探一次并如实记录状态，不让它拖垮主脚本。
vpa <- list(status = NA_integer_, returned_class = NA_character_,
            returned_ok = FALSE, reproducible = FALSE, note = NA_character_)
rscript <- file.path(R.home("bin"), "Rscript")
probe_json <- tempfile(fileext = ".json")
probe <- tempfile(fileext = ".R")
writeLines(c(
  'Sys.setlocale("LC_CTYPE", "en_US.UTF-8")',
  sprintf('.libPaths("%s")', .libPaths()[1]),
  'suppressPackageStartupMessages({library(FLCore); library(FLAssess); library(jsonlite)})',
  'data(ple4)',
  'v <- VPA(ple4, FLQuant(0.5))',
  'cat("RESULT_CLASS:", class(v)[1], "\n")',
  sprintf('writeLines(toJSON(list(cls = class(v)[1]), auto_unbox = TRUE), "%s")', probe_json)
), probe)
out <- suppressWarnings(system2(rscript, probe, stdout = TRUE, stderr = TRUE))
st <- attr(out, "status"); if (is.null(st)) st <- 0L
vpa$status <- st
hit <- grep("^RESULT_CLASS:", out, value = TRUE)
if (length(hit)) {
  vpa$returned_class <- sub("^RESULT_CLASS: *", "", hit[1])
  vpa$returned_ok <- TRUE
  vpa$note <- "本次返回了 FLVPA，但历史复现中出现过零输出终止，故仍不视为可靠"
} else {
  vpa$note <- "未打印 RESULT_CLASS：进程在 VPA 调用处终止（try() 接不住）"
}

report <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  versions = list(
    R = paste(R.version$major, R.version$minor, sep = "."),
    FLCore = as.character(packageVersion("FLCore")),
    FLAssess = as.character(packageVersion("FLAssess")),
    FLXSA = as.character(packageVersion("FLXSA"))
  ),
  components_loaded = c("FLCore", "FLAssess", "FLXSA"),
  container = list(
    flquant_ok = container_ok,
    window_ok = window_ok,
    elapsed_sec = round(container_sec, 3),
    note = "FLQuant 运算与 FLStock window() 均正常；sub 的 maxyear 为 2010、列数 11"
  ),
  xsa = list(
    ok = TRUE,
    elapsed_sec = round(xsa_sec, 2),
    n_year = length(yrs),
    year_range = range(yrs),
    terminal_year = max(yrs),
    ssb_terminal = round(tail(ssb_v, 1)),
    fbar_terminal = round(tail(fbar_v, 1), 3),
    ssb_range = round(range(ssb_v)),
    fbar_range = round(range(fbar_v), 3),
    residuals_pooled_rms = round(sqrt(mean(resid_all^2)), 4),
    residuals_n = length(resid_all)
  ),
  vpa = vpa,
  flr_gap = "FLAssess 只含 VPA/SepVPA，XSA 在独立包 FLXSA；按包名找会扑空"
)

writeLines(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null"),
           file.path(outdir, "flr_report.json"), useBytes = TRUE)

cat("\n=== FLR ===\n")
cat("版本: FLCore", report$versions$FLCore, " FLAssess", report$versions$FLAssess,
    " FLXSA", report$versions$FLXSA, "\n")
cat("容器: FLQuant", container_ok, " window", window_ok, "\n")
cat("XSA :", report$xsa$elapsed_sec, "s  SSB", report$xsa$ssb_terminal,
    " Fbar", report$xsa$fbar_terminal, " 残差RMS", report$xsa$residuals_pooled_rms, "\n")
cat("VPA : 退出码", vpa$status, " 返回类", vpa$returned_class, " |", vpa$note, "\n")
cat("报告:", file.path(outdir, "flr_report.json"), "\n")
