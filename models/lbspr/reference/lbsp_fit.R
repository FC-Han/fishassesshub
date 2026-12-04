#!/usr/bin/env Rscript
# =============================================================================
# LBSPR 官方示例拟合脚本（FishAssessHub 适配器调用入口）
#
# 用法：Rscript lbsp_fit.R <in_dir> <out_dir> [--official]
#   in_dir/params.json : 生物学与开关参数
#   in_dir/lengths.csv : 第一列为体长组中点，其余各列为一年的计数，列名为年份
#   --official         : 忽略 in_dir 的输入，改用 LBSPR 包自带示例
#                        （LFreq_MultiYrHead.csv），并把实际喂入的数据
#                        写进 out_dir/input_used.csv 以便追溯
#
# 产物（out_dir）：
#   key_quantities.json  逐年 SPR/FM/SL50/SL95 + 平滑序列 + 均值
#   diagnostics.json     可机检诊断（边界、标准误、拟合优度、缺失年份）
#   per_year.csv         逐年原始点估计
#   smoothed.csv         多年 Kalman/RTS 平滑估计
#   r_run.log            完整 R 输出
#   error.txt            仅失败时生成
#
# 设计约束（与 spict_fit.R 一致）：
#   1. 不修改模型。只做「读数据 → 建 LB_pars/LB_lengths → 调官方 LBSPRfit → 存产物」。
#   2. 任何单点失败都写 error.txt 并非零退出，Python 侧据此分类。
#   3. 独立字段独立容错：某个量取不到就写 null 并记原因，不因它丢掉全部结果。
#
# 四个已实测确认的取值规则（LBSPR 0.1.6 / R 4.6.1）：
#   a) @SPR / @FM / @SL50 / @SL95 是**逐年向量**，@Ests 才是平滑后的矩阵。
#      两者数值不同（官方示例第 5 年 raw SPR=0.3507，平滑后 0.45），
#      混用会让"当前状态"在南辕北辙的两年之间跳。
#   b) 拟合对象**不含收敛码**：fitLog 为长度 NYears 的全 0 向量。
#      本脚本因此不输出 convergence 字段，改以边界检查与 Vars 有限性替代。
#   c) @Vars 是逐年标准误矩阵（行=年，列=SL50/SL95/FM/SPR），
#      与 SPiCT 的 get.par 不同，这里的不确定性是**可用**的。
#   d) freq 数据路径下 LBSPR 的 BinWidth 槽位不参与计算（实测取 1/5/10/20
#      结果完全相同），体长组完全由文件首列决定。
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
flags <- args[grepl("^--", args)]
pos <- args[!grepl("^--", args)]
if (length(pos) < 2) stop("用法: Rscript lbsp_fit.R <in_dir> <out_dir> [--official]")
in_dir <- pos[[1]]
out_dir <- pos[[2]]
official <- "--official" %in% flags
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

suppressPackageStartupMessages(library(LBSPR))
if (!requireNamespace("jsonlite", quietly = TRUE)) {
  fail("R 包 jsonlite 未安装，无法导出 key_quantities.json")
}

cat("R version:", R.version.string, "\n")
cat("LBSPR version:", as.character(utils::packageVersion("LBSPR")), "\n")

# ---- 1) 输入 ---------------------------------------------------------------
if (official) {
  src <- file.path(DataDir(), "LFreq_MultiYrHead.csv")
  cat("数据来源: LBSPR 包内置", src, "\n")
  raw <- read.csv(src, check.names = FALSE, stringsAsFactors = FALSE)
  # 原样落盘，保证「跑的是哪份数据」可追溯，不依赖包安装状态
  write.csv(raw, file.path(out_dir, "input_used.csv"), row.names = FALSE)
  use_cpp <- TRUE
  pars <- list(species = "LBSPR official example", linf = 100, mk = 1.5,
               l50 = 66, l95 = 70, l_units = "mm", bin_width = 5, cv_linf = 0.1)
} else {
  pf <- file.path(in_dir, "params.json")
  if (!file.exists(pf)) fail(paste("缺少 params.json:", pf))
  pars <- tryCatch(jsonlite::fromJSON(pf, simplifyVector = TRUE),
                   error = function(e) fail(paste("读取 params.json 失败:", conditionMessage(e))))
  raw <- tryCatch(
    read.csv(file.path(in_dir, "lengths.csv"), check.names = FALSE, stringsAsFactors = FALSE),
    error = function(e) fail(paste("读取 lengths.csv 失败:", conditionMessage(e)))
  )
  use_cpp <- if (is.null(pars$use_cpp)) TRUE else isTRUE(pars$use_cpp)
}

if (ncol(raw) < 2) fail("lengths.csv 至少需要一列体长中点 + 一列计数")

bins <- as.numeric(raw[[1]])
counts <- as.matrix(raw[, -1, drop = FALSE])
storage.mode(counts) <- "double"
years <- suppressWarnings(as.numeric(colnames(raw)[-1]))
if (anyNA(years)) {
  cat("警告: lengths.csv 表头不是年份，退化为 1..N\n")
  years <- seq_len(ncol(counts))
}
cat("体长组:", length(bins), "范围", min(bins), "-", max(bins), "\n")
cat("年份:", paste(years, collapse = ","), "\n")
cat("样本量:", paste(colSums(counts), collapse = ","), "\n")

# ---- 2) 构造 LB_pars -------------------------------------------------------
# 注意：new("LB_pars", Linf=100, ...) 不接受命名参数（会报 unused arguments），
# S4 槽位必须逐个赋值。
P <- new("LB_pars", verbose = FALSE)
need <- function(nm, val) {
  if (is.null(val) || length(val) == 0 || is.na(val)) fail(paste("params.json 缺少必需参数:", nm))
  val
}
P@Species <- if (is.null(pars$species)) "unidentified" else as.character(pars$species)
P@Linf <- as.numeric(need("linf", pars$linf))
P@MK   <- as.numeric(need("mk", pars$mk))
P@L50  <- as.numeric(need("l50", pars$l50))
P@L95  <- as.numeric(need("l95", pars$l95))
P@L_units <- if (is.null(pars$l_units)) "mm" else as.character(pars$l_units)
P@CVLinf <- if (is.null(pars$cv_linf)) 0.1 else as.numeric(pars$cv_linf)
# BinWidth 在 freq 路径不参与计算，但仿真/绘图会用到，按数据间距给一个一致的默认值
bw <- if (length(bins) > 1) min(diff(bins)) else 1
P@BinWidth <- if (is.null(pars$bin_width)) bw else as.numeric(pars$bin_width)

# MLL / fDisc / sdLegal 必须同进同退（见 model.yaml R06）
mll_set <- !is.null(pars$mll)
fdisc_set <- !is.null(pars$f_disc)
sdlegal_set <- !is.null(pars$sd_legal)
if (mll_set && fdisc_set && sdlegal_set) {
  P@MLL <- as.numeric(pars$mll)
  P@fDisc <- as.numeric(pars$f_disc)
  P@sdLegal <- as.numeric(pars$sd_legal)
}

# ---- 3) 构造 LB_lengths ----------------------------------------------------
L <- new("LB_lengths", dataType = "freq", verbose = FALSE)
L@LMids <- bins
L@LData <- counts
L@Years <- years
L@NYears <- length(years)
L@L_units <- P@L_units
L@Elog <- numeric(0)

# ---- 4) 拟合 ---------------------------------------------------------------
fit <- tryCatch(
  LBSPRfit(P, L, verbose = FALSE, useCPP = use_cpp),
  error = function(e) fail(paste("LBSPRfit 失败:", conditionMessage(e)))
)

spr <- as.numeric(fit@SPR)
fm <- as.numeric(fit@FM)
sl50 <- as.numeric(fit@SL50)
sl95 <- as.numeric(fit@SL95)
nll <- as.numeric(fit@NLL)

ests <- as.matrix(fit@Ests)
vars <- tryCatch(as.matrix(fit@Vars), error = function(e) NULL)

# ---- 5) 关键量 -------------------------------------------------------------
key <- list(
  model = "lbspr",
  package_version = as.character(utils::packageVersion("LBSPR")),
  r_version = R.version.string,
  use_cpp = use_cpp,
  n_years = length(years),
  years = as.numeric(years),
  n_bins = length(bins),
  bin_min = min(bins),
  bin_max = max(bins),
  bin_width_used = as.numeric(P@BinWidth),
  sample_size_total = sum(counts),
  sample_size_by_year = as.numeric(colSums(counts)),
  linf = as.numeric(P@Linf),
  mk = as.numeric(P@MK),
  l50 = as.numeric(P@L50),
  l95 = as.numeric(P@L95),
  spr = spr,
  fm = fm,
  sl50 = sl50,
  sl95 = sl95,
  nll = nll,
  spr_mean = mean(spr, na.rm = TRUE),
  fm_mean = mean(fm, na.rm = TRUE),
  spr_smoothed = as.numeric(ests[, "SPR"]),
  fm_smoothed = as.numeric(ests[, "FM"]),
  sl50_smoothed = as.numeric(ests[, "SL50"]),
  sl95_smoothed = as.numeric(ests[, "SL95"]),
  maxFM_bound = as.numeric(fit@maxFM),
  # 诚实声明：本模型不提供收敛码
  convergence_code = NULL,
  convergence_note = "not provided by LBSPR: slot fitLog is a zero vector without optimizer status"
)
# digits = NA 保留全部有效位。默认只写 4 位小数会让 1e-9 容差形同虚设。
jsonlite::write_json(key, file.path(out_dir, "key_quantities.json"),
                     auto_unbox = TRUE, pretty = TRUE, na = "null", digits = NA)

write.csv(data.frame(year = years, SPR = spr, FM = fm, SL50 = sl50, SL95 = sl95, NLL = nll),
          file.path(out_dir, "per_year.csv"), row.names = FALSE)
write.csv(data.frame(year = years, SPR = ests[, "SPR"], FM = ests[, "FM"],
                     SL50 = ests[, "SL50"], SL95 = ests[, "SL95"]),
          file.path(out_dir, "smoothed.csv"), row.names = FALSE)

# ---- 6) 诊断（可机检） -----------------------------------------------------
# 说明：以下判据由本脚本计算，不是 LBSPR 官方清单——该包不提供验收清单。
verdict <- function(pass, value = NA, criterion = NA_character_, reason = NA_character_) {
  list(pass = pass, value = value, criterion = criterion, reason = reason)
}

# 6.1 边界：SPR 是否贴在上界 1，或 FM 是否贴在下界 0 / 上界 maxFM
#      SPR 贴在下界 0 同样要拦：产卵群体被完全捕尽是生物学上不可能的状态。
#      实测过 SPR=0.0 而诊断判通过的情形（Linf/L50 与数据量级不匹配时），
#      那种结果读出来像「资源已经崩溃」，其实是参数配错了。
#      原始值与平滑值都要查：报告首屏「最新年 SPR」用的是平滑值，
#      只查 raw 会出现「标题写 0.0、诊断说没问题」这种自相矛盾。
spr_all <- c(spr, as.numeric(ests[, "SPR"]))
spr_at_one <- any(!is.na(spr_all) & spr_all >= 0.999)
spr_at_zero <- any(!is.na(spr_all) & spr_all <= 0.01)
fm_at_zero <- any(!is.na(fm) & fm <= 1e-6)
fm_at_max <- any(!is.na(fm) & fm >= as.numeric(fit@maxFM) * 0.999)
v_bound <- verdict(
  pass = !(spr_at_one || spr_at_zero || fm_at_zero || fm_at_max),
  value = max(spr, na.rm = TRUE),
  criterion = "0.01 < SPR < 0.999 and 1e-6 < FM < maxFM*0.999",
  reason = if (spr_at_one) "SPR pinned at 1 (parameter out of range, not 'no fishing')"
           else if (spr_at_zero) "SPR pinned near 0 (F 把产卵群体打到零，多半是 Linf/L50 与数据量级不匹配)"
           else if (fm_at_zero) "FM pinned at 0"
           else if (fm_at_max) "FM at maxFM bound"
           else NA_character_
)

# 6.2 观测组成 vs 预测组成的偏差（我们自己算的拟合优度，非包内输出）
# 只报告，不判定。理由：LBSPR 是刚性平衡模型，对真实体长组成存在系统性 misfit
# 是预期内的（官方示例本身就是最大单组偏差 5.1%、L1 距离 0.08-0.22），
# 且没有任何公开发表的接受阈值。此处若自设阈值，等于用想象的标准否定官方示例。
obs_prop <- sweep(counts, 2, colSums(counts), "/")
pred_prop <- as.matrix(fit@pLCatch)
dev_ok <- identical(dim(obs_prop), dim(pred_prop)) && all(is.finite(obs_prop))
max_dev <- if (dev_ok) max(abs(obs_prop - pred_prop), na.rm = TRUE) else NA_real_
l1_dev <- if (dev_ok) apply(abs(obs_prop - pred_prop), 2, sum) else rep(NA_real_, ncol(counts))

# 6.3 标准误是否有限（Vars 是逐年矩阵）
se_spr <- if (!is.null(vars) && "SPR" %in% colnames(vars)) as.numeric(vars[, "SPR"]) else rep(NA_real_, length(spr))
se_finite <- all(is.finite(se_spr))
v_se <- verdict(
  pass = se_finite,
  value = if (se_finite) max(sqrt(se_spr), na.rm = TRUE) else NA,
  criterion = "all SPR standard errors finite",
  reason = if (!se_finite) "some standard errors are not finite" else NA_character_
)

# 6.4 缺失年份
v_missing <- verdict(
  pass = !anyNA(spr),
  value = sum(is.na(spr)),
  criterion = "no NA among per-year SPR",
  reason = if (anyNA(spr)) "some years produced NA SPR" else NA_character_
)

items <- list(boundary = v_bound, std_error = v_se, no_missing_year = v_missing)
failed <- names(Filter(function(x) isFALSE(x$pass), items))
unknown <- names(Filter(function(x) is.na(x$pass), items))

diag <- list(
  schema_version = "1.0",
  checklist_source = "FishAssessHub (no official acceptance checklist ships with LBSPR)",
  package_version = as.character(utils::packageVersion("LBSPR")),
  use_cpp = use_cpp,
  items = items,
  # 描述性指标：不参与 usable 判定，也不设阈值
  descriptive = list(
    max_abs_proportion_deviation = max_dev,
    l1_deviation_by_year = as.numeric(l1_dev),
    note = paste(
      "Reported, not gated. LBSPR is a rigid equilibrium model, so systematic",
      "composition misfit is expected; no published acceptance threshold exists.",
      "The official example itself gives max deviation 0.051 and L1 0.08-0.22."
    )
  ),
  se_spr = as.numeric(sqrt(se_spr)),
  spr_cv = if (se_finite) as.numeric(sqrt(se_spr) / spr) else NULL,
  failed_items = as.list(failed),
  unknown_items = as.list(unknown),
  usable = length(failed) == 0L && length(unknown) == 0L,
  convergence_available = FALSE,
  convergence_note = "LBSPR does not expose an optimizer convergence code (fitLog is a zero vector)",
  settings = list(modtype = if (is.null(pars$modtype)) "GTG (package default)" else as.character(pars$modtype),
                  use_cpp = use_cpp),
  note = paste(
    "usable=TRUE means our four machine checks passed.",
    "It does NOT mean the assessment is correct: LBSPR's equilibrium assumption",
    "cannot be verified from the data, and no official checklist exists to defer to."
  )
)
jsonlite::write_json(diag, file.path(out_dir, "diagnostics.json"),
                     auto_unbox = TRUE, pretty = TRUE, na = "null", digits = NA)

cat("\n--- 诊断 ---\n")
for (nm in names(items)) {
  it <- items[[nm]]
  cat(sprintf("%-16s %s\n", nm, if (is.na(it$pass)) "NA" else if (it$pass) "pass" else "FAIL"))
}
cat("usable:", diag$usable, " failed:", paste(failed, collapse = ","), "\n")
cat("\n--- 逐年 SPR ---\n")
print(round(data.frame(year = years, SPR = spr, FM = fm), 4), row.names = FALSE)
cat("完成：产物已写入", out_dir, "\n")
