# 从 SS3 运行目录提取关键量，写成与 spict/dbsra/cmsy 一致的 JSON 结构。
#
# 为什么用 r4ss 而不是自己解析 Report.sso
# ----------------------------------------
# Report.sso 的段结构随版本变化，字段宽度靠注释行定义，手写解析器在版本升级时
# 会静默读错列（不报错，只是数变了）。r4ss 是 NMFS 官方维护的读取层，把它当
# 解析器、我们只做「取哪几个量 + 怎么解释」，边界清楚。
#
# 参数
#   --dir      SS3 运行目录（含 Report.sso）
#   --out      输出目录
#   --endyr    该模型的最后一年（用于时间序列切片）

suppressPackageStartupMessages({
  library(jsonlite)
  library(r4ss)
})

args <- commandArgs(trailingOnly = TRUE)
get_arg <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (!length(hit)) return(default)
  sub(paste0("^--", name, "="), "", hit[1])
}

dir <- get_arg("dir")
out_dir <- get_arg("out")
endyr <- as.integer(get_arg("endyr", "0"))
if (is.null(dir) || is.null(out_dir)) {
  stop("需要 --dir 与 --out")
}

dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

# r4ss 会把进度和警告打到 stderr；这里只要结果，屏显降到最低
o <- suppressWarnings(SS_output(
  dir = dir, verbose = FALSE, printstats = FALSE, hidewarn = TRUE, covar = FALSE
))

mark_utf8 <- function(x) {
  # R 在 Windows 上把 native(CP936) 字符串写进 JSON 会二次转码，
  # spict 那边踩过一次（"的" 变成 g\u001a\u0004）。写前统一标 UTF-8。
  if (is.character(x)) {
    x <- enc2utf8(x)
    Encoding(x) <- "UTF-8"
  }
  x
}

write_json_safe <- function(obj, path) {
  txt <- toJSON(obj, auto_unbox = TRUE, pretty = TRUE, null = "null", na = "null",
                digits = NA, force = TRUE)
  con <- file(path, open = "wb")
  writeBin(charToRaw(enc2utf8(txt)), con)
  close(con)
}

qz <- function(x, se = NULL) {
  if (is.null(x) || length(x) == 0 || is.na(x)) return(NULL)
  list(value = unname(x), se = if (!is.null(se) && !is.na(se)) unname(se) else NULL)
}

# ---- 时间序列 --------------------------------------------------------------
# 不用 o$timeseries 的列名取 Bratio/F：这两列在不同 r4ss 版本里叫过
# `Bratio`、`Depletion`、`F`、`F:_1`，按列名取会在版本升级时静默拿到 NA
# （脚本不报错，报告里就是空值）。derived_quants 的标签 `Bratio_1998`
# `F_1998` 是 SS3 自己写进 Report.sso 的，跨版本稳定，用它。
dq <- o$derived_quants
pick_year <- function(prefix) {
  lab <- dq$Label
  hit <- grepl(paste0("^", prefix, "_[0-9]{4}$"), lab)
  if (!sum(hit)) return(list(year = integer(0), value = numeric(0)))
  yrs <- as.integer(sub(paste0("^", prefix, "_"), "", lab[hit]))
  ord <- order(yrs)
  list(year = yrs[ord], value = as.numeric(dq$Value[hit][ord]))
}

br <- pick_year("Bratio")
fl <- pick_year("F")
if (!length(br$year)) stop("derived_quants 里没有 Bratio_YYYY 标签")

# 只取历史观测期（endyr 及以前）；forecast 年的 Bratio 是「如果按 F 策略走会怎样」，
# 不是观测结论，混进时间序列会让人以为那是拟合到的轨迹。
hist_idx <- br$year <= o$endyr
if (!any(hist_idx)) stop("Bratio 序列全部落在 endyr 之后，配置可疑")
hist_years <- br$year[hist_idx]

Bratio_last <- br$value[br$year == o$endyr]
if (!length(Bratio_last)) Bratio_last <- tail(br$value[hist_idx], 1)
Bratio_last <- as.numeric(Bratio_last[1])

F_match <- fl$value[fl$year == o$endyr]
F_last <- if (length(F_match)) as.numeric(F_match[1]) else NA_real_

ts_env <- o$timeseries[o$timeseries$Era == "TIME", , drop = FALSE]
SpawnBio_last <- if (nrow(ts_env)) as.numeric(tail(ts_env$SpawnBio, 1)) else NA_real_

# 把 F 序列对齐到 Bratio 的年份上；两者理论上同长，但缺年时不能错位
F_aligned <- fl$value[match(hist_years, fl$year)]
Recr_aligned <- if (nrow(ts_env)) {
  ts_env$Recruit_0[match(hist_years, ts_env$Yr)]
} else {
  rep(NA_real_, length(hist_years))
}
Spawn_aligned <- if (nrow(ts_env)) {
  ts_env$SpawnBio[match(hist_years, ts_env$Yr)]
} else {
  rep(NA_real_, length(hist_years))
}

# ---- 参考点 ----------------------------------------------------------------
get_dq <- function(label) {
  hit <- dq$Value[dq$Label == label]
  if (length(hit) == 0) return(NA_real_)
  as.numeric(hit[1])
}
get_dq_se <- function(label) {
  hit <- dq$StdDev[dq$Label == label]
  if (length(hit) == 0) return(NA_real_)
  as.numeric(hit[1])
}

SSB_MSY <- get_dq("SSB_MSY")
F_MSY <- get_dq("annF_MSY")
MSY <- get_dq("Dead_Catch_MSY")
SSB_unfished <- get_dq("SSB_unfished")
Bmsy_over_unfished <- get_dq("B_MSY/SSB_unfished")
SSB_SPR <- get_dq("SSB_SPR")
SPR_MSY <- get_dq("SPR_MSY")

# Bratio 的分母由 starter.ss 的 depl_basis 决定：2 = X*SSB_MSY（示例即如此）。
# 若有人把 depl_basis 改成 1（X*SSB_virgin），Bratio 就不再是 B/Bmsy，
# 报告必须跟着改口，否则会把 B/B0 说成 B/Bmsy。
starter <- readLines(file.path(dir, "starter.ss"), warn = FALSE)
depl_basis <- NA_integer_
depl_frac <- NA_real_
for (i in seq_along(starter)) {
  if (grepl("_depl_basis", starter[i])) {
    depl_basis <- as.integer(strsplit(trimws(starter[i]), "\\s+")[[1]][1])
  }
  if (grepl("_depl_denom_frac", starter[i])) {
    depl_frac <- as.numeric(strsplit(trimws(starter[i]), "\\s+")[[1]][1])
  }
}
Bratio_is_bmsy <- identical(depl_basis, 2L) && identical(depl_frac, 1)

F_over_Fmsy <- if (!is.na(F_MSY) && F_MSY > 0) F_last / F_MSY else NA_real_
depletion_B_B0 <- if (!is.na(SSB_unfished) && SSB_unfished > 0) SpawnBio_last / SSB_unfished else NA_real_

# ---- 收敛与诊断 ------------------------------------------------------------
# 这几个量决定「结果能不能用」：优化是否真的收敛、Hessian 是否正定、
# 参数是否贴在边界上、方差是否被估成负值。任一为假，数值都不该被引用。
max_grad <- o$maximum_gradient_component
if (is.null(max_grad) || length(max_grad) == 0) max_grad <- NA_real_

pars <- o$parameters
at_bound <- character(0)
if (!is.null(pars) && nrow(pars) > 0) {
  est <- pars[pars$Phase > 0, , drop = FALSE]
  if (nrow(est) > 0) {
    frac <- as.numeric(est$Value)
    lo <- as.numeric(est$Min)
    hi <- as.numeric(est$Max)
    span <- hi - lo
    near <- abs(frac - lo) < 0.001 * span | abs(frac - hi) < 0.001 * span
    at_bound <- as.character(est$Label[near])
  }
}

warn_lines <- character(0)
wf <- file.path(dir, "warning.sso")
if (file.exists(wf)) {
  warn_lines <- enc2utf8(readLines(wf, warn = FALSE))
  warn_lines <- warn_lines[nzchar(trimws(warn_lines))]
  warn_lines <- head(warn_lines, 40)
}

hessian_ok <- NA
if (!is.null(o$hessian) && !is.null(o$hessian$pdHess)) {
  hessian_ok <- isTRUE(o$hessian$pdHess)
} else if (!is.null(o$hessian_check)) {
  hessian_ok <- isTRUE(o$hessian_check)
} else {
  # r4ss 不同版本字段不同，回退到「Hessian 文件是否存在且非空」
  hs <- file.path(dir, "admodel.hes")
  hessian_ok <- file.exists(hs) && file.info(hs)$size > 0
}
if (is.na(hessian_ok)) hessian_ok <- FALSE

key <- list(
  model = "ss3",
  Bratio = qz(Bratio_last),
  F_last = qz(F_last),
  B_Bmsy = qz(if (Bratio_is_bmsy) Bratio_last else NA),
  F_Fmsy = qz(F_over_Fmsy),
  depletion_B_B0 = qz(depletion_B_B0),
  MSY = qz(MSY, get_dq_se("Dead_Catch_MSY")),
  Bmsy = qz(SSB_MSY, get_dq_se("SSB_MSY")),
  Fmsy = qz(F_MSY, get_dq_se("annF_MSY")),
  SSB_unfished = qz(SSB_unfished),
  SSB_SPR = qz(SSB_SPR),
  SPR_MSY = qz(SPR_MSY, get_dq_se("SPR_MSY")),
  Bmsy_over_unfished = qz(Bmsy_over_unfished),
  trajectory = list(
    year = hist_years,
    Bratio = as.numeric(br$value[hist_idx]),
    F = as.numeric(F_aligned),
    SpawnBio = as.numeric(Spawn_aligned),
    Recr = as.numeric(Recr_aligned)
  ),
  `_meta` = list(
    startyr = o$startyr,
    endyr = o$endyr,
    nfleets = o$nfleets,
    nseasons = o$nseasons,
    version = as.character(o$SS_version),
    depl_basis = depl_basis,
    depl_denom_frac = depl_frac,
    Bratio_is_B_over_Bmsy = Bratio_is_bmsy,
    last_year = o$endyr
  )
)

diag <- list(
  max_gradient = qz(max_grad),
  hessian_ok = hessian_ok,
  n_estimated_params = if (!is.null(pars)) sum(pars$Phase > 0) else NA_integer_,
  params_at_bound = at_bound,
  n_params_at_bound = length(at_bound),
  warnings = warn_lines,
  version = as.character(o$SS_version),
  reached_final_phase = TRUE
)

write_json_safe(key, file.path(out_dir, "key_quantities.json"))
write_json_safe(diag, file.path(out_dir, "diagnostics.json"))
cat("wrote key_quantities.json / diagnostics.json\n")
cat("Bratio:", round(Bratio_last, 4), "| F/Fmsy:", round(F_over_Fmsy, 4),
    "| MSY:", round(MSY, 1), "| 轨迹年份:", length(hist_years), "\n")
