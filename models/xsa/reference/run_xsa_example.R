#!/usr/bin/env Rscript
# XSA（Extended Survivors Analysis）参考运行：ICES plaice IV（FLCore 内置 ple4）
#
# 为什么是 ple4：FLCore 自带 ple4（10 年龄组 × 1957-2017 共 61 年）与 ple4.indices
# （6 套调查索引），这是 FLR 生态里最标准的示例，数据随包分发、不需外部下载。
#
# XSA 来自独立包 FLXSA（不在 FLAssess 里；FLAssess 只有 VPA/SepVPA）。
# 这一点值得记：按「FLR = 一个包」的思路去找，会在 FLAssess 里扑空。
#
# 用法：Rscript run_xsa_example.R <输出目录>

Sys.setlocale("LC_CTYPE", "en_US.UTF-8")   # 必须在 library() 之前，否则中文进 JSON 会乱码

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({ library(FLCore); library(FLAssess); library(FLXSA); library(jsonlite) })

args <- commandArgs(trailingOnly = TRUE)
outdir <- if (length(args) >= 1) args[1] else "out/xsa_probe"
dir.create(outdir, recursive = TRUE, showWarnings = FALSE)

data(ple4); data(ple4.indices)

t0 <- Sys.time()
res <- FLXSA(ple4, ple4.indices)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

# FLXSA 结果不是 FLStock，没有 ssb()/fbar() 方法；要塞回 stock 才有
stk <- ple4 + res
ssb_v  <- as.numeric(ssb(stk))
fbar_v <- as.numeric(fbar(stk))
yrs    <- as.integer(colnames(ssb(stk)))

# 索引残差：q=0 的索引（未进 tsrange 窗口）残差为 ±Inf，必须剔除后再算 RMS
resid <- list(); allv <- c(); skipped <- character(0)
for (nm in names(res@index.res)) {
  v <- as.numeric(res@index.res[[nm]]@.Data)
  v <- v[is.finite(v)]
  if (length(v) == 0) { skipped <- c(skipped, nm); next }
  resid[[nm]] <- list(n = length(v), rms = round(sqrt(mean(v^2)), 4),
                      min = round(min(v), 3), max = round(max(v), 3))
  allv <- c(allv, v)
}

# 可捕系数：同样对 q=0 的索引保留信息，但标出来
qhat <- list()
for (nm in names(res@q.hat)) {
  v <- as.numeric(res@q.hat[[nm]]@.Data)
  qhat[[nm]] <- list(min = signif(min(v), 4), max = signif(max(v), 4),
                     all_zero = all(v == 0))
}

# 回溯一致性：截到 2010 年重估。FLXSA 在短序列上会抛
# "negative length vectors are not allowed"，如实记录而不是跳过不提。
retro <- list(available = FALSE, reason = NA_character_)
p10 <- try(window(ple4, end = 2010), silent = TRUE)
i10 <- try(FLIndices(lapply(ple4.indices, function(x) window(x, end = 2010))), silent = TRUE)
if (!inherits(p10, "try-error") && !inherits(i10, "try-error")) {
  r10 <- try(FLXSA(p10, i10), silent = TRUE)
  if (inherits(r10, "try-error")) {
    retro$reason <- conditionMessage(attr(r10, "condition"))
  } else {
    full_2010 <- as.numeric(ssb(stk)[, ac(2010)])
    cut_2010  <- as.numeric(ssb(p10 + r10)[, ac(2010)])
    retro <- list(available = TRUE,
                  ssb_2010_full = round(full_2010),
                  ssb_2010_truncated = round(cut_2010),
                  rel_diff_pct = round(100 * (cut_2010 / full_2010 - 1), 2))
  }
} else {
  retro$reason <- "window 截断失败"
}

report <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  flcore_version = as.character(packageVersion("FLCore")),
  flxsa_version  = as.character(packageVersion("FLXSA")),
  dataset = "FLCore::ple4 + ple4.indices（ICES plaice IV）",
  elapsed_sec = round(elapsed, 2),
  stock = list(
    ages = range(ple4)["min"]:range(ple4)["max"],
    year_range = range(yrs),
    n_year = length(yrs)
  ),
  indices = lapply(seq_along(ple4.indices), function(i) {
    ix <- ple4.indices[[i]]
    list(name = name(ix),
         year_range = as.integer(range(ix)["minyear"]):as.integer(range(ix)["maxyear"])[1],
         age_range = c(range(ix)["min"], range(ix)["max"]))
  }),
  terminal = list(
    year = max(yrs),
    ssb = round(tail(ssb_v, 1)),
    fbar = round(tail(fbar_v, 1), 3),
    stock_n_total = round(sum(as.numeric(res@stock.n[, ac(max(yrs))]))),
    harvest_range = round(range(as.numeric(res@harvest), na.rm = TRUE), 3)
  ),
  ssb_range = round(range(ssb_v)),
  fbar_range = round(range(fbar_v), 3),
  ssb_series = list(year = yrs, value = round(ssb_v)),
  fbar_series = list(year = yrs, value = round(fbar_v, 3)),
  index_residuals = resid,
  index_residuals_pooled = list(n = length(allv), rms = round(sqrt(mean(allv^2)), 4)),
  indices_excluded = skipped,
  q_hat = qhat,
  control = list(tol = res@control@tol, maxit = res@control@maxit,
                 tsrange = res@control@tsrange, rage = res@control@rage,
                 qage = res@control@qage, shk_n = res@control@shk.n,
                 shk_f = res@control@shk.f),
  retrospective = retro
)

writeLines(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null"),
           file.path(outdir, "xsa_report.json"), useBytes = TRUE)

cat("\nXSA", round(elapsed, 2), "s  年末", max(yrs), "SSB", round(tail(ssb_v, 1)),
    " Fbar", round(tail(fbar_v, 1), 3), "\n")
cat("残差合并 RMS:", report$index_residuals_pooled$rms,
    " (", report$index_residuals_pooled$n, " 点 )\n")
cat("未参与索引:", if (length(skipped)) paste(skipped, collapse = "; ") else "无", "\n")
cat("回溯:", if (isTRUE(retro$available)) sprintf("%+.2f%%", retro$rel_diff_pct) else paste("不可用 -", retro$reason), "\n")
cat("报告:", file.path(outdir, "xsa_report.json"), "\n")
