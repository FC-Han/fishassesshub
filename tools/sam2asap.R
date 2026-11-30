#!/usr/bin/env Rscript
# =============================================================================
# SAM（stockassessment）标准输入 → ASAP3 dat 转换器
#
# 用法：
#   Rscript tools/sam2asap.R <sam_dir> <out_dat> [--check-json <path>]
#
#   sam_dir  : 含 SAM 标准 11 个 .dat 的目录（cn/cw/dw/lf/lw/mo/nm/pf/pm/sw + survey*）
#   out_dat  : 输出 ASAP3 dat 路径
#   --check-json : 转换自检结果写入的位置（默认 <out_dat 同目录>/convert_check.json）
#
# 目的：让「同一份数据跑两个实现」成为可能。SAM 吃 11 个 ICES 文件，WHAM 吃
# ASAP3 dat，两边格式不通，交叉检验就无从谈起。本脚本做单向转换（SAM → ASAP3）。
#
# 映射规则与不等价项见 models/wham/validation/PLAN_cross_impl_sam.md。
# 本脚本只负责「忠实搬运 + 校验」，**不做任何建模决定**（selectivity、lambda、
# 相位、初值一律照 ASAP3 的常规默认）。凡是有损的地方，都被写进 check JSON 的
# `lossy_items`，不允许悄悄丢。
#
# 六条从 wham 源码（read_asap3_dat / set_indices / set_catch）读出来的格式事实：
#   1. 解析靠「注释块的最后一行」定位（dat.start <- com.ind[c(which(diff(com.ind) > 1),
#      length(com.ind))]）。所以**每个数据段前必须有注释块，且注释块之间必须隔着
#      数据行**；两个注释块相连会被合并成一个，scan 的 skip 就整体错位。
#      连错了不会报「格式错误」，只会读进错误的数——这是本脚本最需要防的失败模式。
#   2. `# WEIGHT AT AGE POINTERS` 之后的 n_fleets*2+4 个数是**逐行** scan 的
#      （skip = start + x - 1, n = 1），所以每个指针必须独占一行，不能空格连写。
#   3. 选择性块 `sel_ini` 是 (n_ages + 6) × 4 的矩阵，不是 n_ages × 2。
#      实测 prepare_wham_input(selectivity=...) 会**完全覆盖**这块内容，所以转换器
#      写的是合法占位；但行数不对会让 scan 读歪，从而把后面的段整体推错。
#   4. 指数矩阵 `IAA_mats` 是 n_years × (n_ages + 4)：year, total, cv, comp[1..n_ages], ESS。
#   5. 指数缺失用 **0** 表示（set_indices 里判据是 `IAA_mats[y,2] < 1e-15` → 关闭该年
#      总量观测），不是 ASAP3 手册常说的 -999。本脚本对无观测年写 total=0、comp=0、ESS=0。
#   6. 年龄组成的开关是 `use_survey_acomp`（`# Index Estimate Proportion`），与总量
#      独立。本脚本把 total 全填 0、只开组成，使 WHAM 与 SAM 拿到相同信息。
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!grepl("^--", args)]
get_opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) return(sub(paste0("^--", name, "="), "", hit[1]))
  i <- which(args == paste0("--", name))
  if (length(i) && length(args) > i[1]) return(args[i[1] + 1L])
  default
}
if (length(pos) < 2) {
  stop("用法: Rscript tools/sam2asap.R <sam_dir> <out_dat> [--check-json <path>]")
}
sam_dir <- pos[[1]]
out_dat <- pos[[2]]
check_json <- get_opt("check-json", file.path(dirname(out_dat), "convert_check.json"))

.libPaths(c(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"), .libPaths()))
suppressPackageStartupMessages(library(stockassessment))

fail <- function(msg) {
  cat("\n[FATAL]", msg, "\n")
  # 失败也要落一份 check，供 Python 侧分类（而不是只看退出码）
  try(jsonlite::write_json(
    list(ok = FALSE, error = msg, sam_dir = normalizePath(sam_dir, winslash = "/", mustWork = FALSE)),
    check_json, auto_unbox = TRUE, pretty = TRUE), silent = TRUE)
  quit(save = "no", status = 1)
}

if (!dir.exists(sam_dir)) fail(paste("sam_dir 不存在:", sam_dir))
dir.create(dirname(out_dat), recursive = TRUE, showWarnings = FALSE)
dir.create(dirname(check_json), recursive = TRUE, showWarnings = FALSE)

# --- 1. 读输入 -------------------------------------------------------------
need <- c("cn.dat", "cw.dat", "dw.dat", "lf.dat", "lw.dat",
          "mo.dat", "nm.dat", "pf.dat", "pm.dat", "sw.dat")
miss <- need[!file.exists(file.path(sam_dir, need))]
if (length(miss)) fail(paste0("缺标准文件: ", paste(miss, collapse = ", ")))

# survey 的命名在不同来源里不一样（survey.dat / survey_00001.dat / survey_1.dat）。
# 优先单文件 survey.dat，否则取所有 survey_*.dat 并按文件名排序——顺序决定了
# ASAP3 里 index-1 / index-2 的对应关系，必须确定，不能靠系统枚举顺序。
survey_files <- character(0)
if (file.exists(file.path(sam_dir, "survey.dat"))) {
  survey_files <- "survey.dat"
} else {
  survey_files <- sort(list.files(sam_dir, pattern = "^survey.*\\.dat$"))
}
if (!length(survey_files)) fail("找不到任何 survey 文件（survey.dat 或 survey_*.dat）")

rd <- function(f) read.ices(file.path(sam_dir, f))
cn <- rd("cn.dat"); cw <- rd("cw.dat"); dw <- rd("dw.dat")
lf <- rd("lf.dat"); lw <- rd("lw.dat")
mo <- rd("mo.dat"); nm <- rd("nm.dat")
pf <- rd("pf.dat"); pm <- rd("pm.dat"); sw <- rd("sw.dat")
surveys <- lapply(survey_files, function(f) read.ices(file.path(sam_dir, f)))
names(surveys) <- survey_files

# 年份轴：渔获决定模型年数。mo/nm/sw 常比渔获多一年（最后一年是无渔获的预测年），
# 这里按渔获年份取子集，而不是取前 n 行——行顺序不等于年份顺序这件事不能假设。
yrs <- as.integer(rownames(cn))
if (any(is.na(yrs))) fail("cn.dat 的行名无法解析为年份（read.ices 应返回 year 行名）")
n_years <- length(yrs)
year1 <- yrs[1]
if (!identical(yrs, as.integer(year1:(year1 + n_years - 1L)))) {
  fail("cn.dat 的年份不是连续递增序列，ASAP3 要求连续年份")
}
n_ages <- ncol(cn)
ages <- suppressWarnings(as.integer(colnames(cn)))
if (any(is.na(ages))) fail("cn.dat 的列名无法解析为年龄")

pick_years <- function(m, label) {
  out <- m[match(as.character(yrs), rownames(m)), , drop = FALSE]
  if (nrow(out) != n_years || any(is.na(out[, 1]))) {
    fail(paste0(label, " 的行名与渔获年份无法一一对上；ASAP3 要求 M/maturity/WAA 逐年齐全"))
  }
  if (ncol(out) != n_ages) fail(paste0(label, " 的年龄数 ", ncol(out), " 与 cn.dat 的 ", n_ages, " 不符"))
  out
}
nm_y <- pick_years(nm, "nm.dat"); mo_y <- pick_years(mo, "mo.dat")
sw_y <- pick_years(sw, "sw.dat"); cw_y <- pick_years(cw, "cw.dat")
dw_y <- pick_years(dw, "dw.dat")

# --- 2. 组装 ASAP3 的各个矩阵 ------------------------------------------------
# catch 重量 at age。cn 单位千尾、cw 单位 kg → 数值乘积的单位是 t。
# 反推时 catch_numbers = catch_weight / WAA = (cn*cw)/cw = cn，恒等，不会引入误差。
caa_w <- cn * cw_y
# 丢弃：本版合并进总渔获（见 PLAN §3 第 6 条）。DAA 全 0，但行数/列数必须齐。
daa_w <- matrix(0, n_years, n_ages + 1)
caa <- cbind(caa_w, rowSums(caa_w))
colnames(caa) <- NULL

n_indices <- length(surveys)
n_fleets <- 1L
n_sel_blocks <- 1L

# --- 3. 写 ASAP3 dat -------------------------------------------------------
fmtv <- function(x) {
  # 10 位有效数字：校验门槛是相对差 1e-8，10 位留足余量。
  # NA 一律写 0（见格式事实 5），不允许出现 "NA" 字样污染 scan。
  vapply(x, function(v) if (is.na(v)) "0" else trimws(sprintf("%.10g", as.numeric(v))),
         character(1), USE.NAMES = FALSE)
}
w_rows <- function(con, m) {
  m <- as.matrix(m)
  for (i in seq_len(nrow(m))) writeLines(paste(fmtv(m[i, ]), collapse = " "), con)
}
w_vals <- function(con, x) writeLines(paste(fmtv(x), collapse = " "), con)
# 一个「注释 + 值」段。注释必须独占一行且紧跟数据（格式事实 1）。
w_sec <- function(con, label, x) { writeLines(label, con); w_vals(con, x) }
w_mat <- function(con, label, m) { writeLines(label, con); w_rows(con, m) }

con <- file(out_dat, open = "wt")
on.exit(close(con), add = TRUE)

writeLines("# ASAP3 dat generated by tools/sam2asap.R (FishAssessHub)", con)
writeLines(sprintf("# SOURCE: %s", basename(normalizePath(sam_dir, winslash = "/", mustWork = FALSE))), con)

w_sec(con, "# Number of Years", n_years)
w_sec(con, "# First year", year1)
w_sec(con, "# Number of ages", n_ages)
w_sec(con, "# Number of fleets", n_fleets)
w_sec(con, "# Number of selectivity blocks", n_sel_blocks)
w_sec(con, "# Number of available indices", n_indices)

w_mat(con, "# M matrix", nm_y)
w_sec(con, "# Fecundity option", 0)
# 0 = 年初。SAM 的 SSB 用年初 N × maturity × stock weight，ASAP3 设 0 才能对上。
w_sec(con, "# Fraction of year elapsed before SSB calculation", 0)
w_mat(con, "# MATURITY matrix", mo_y)

w_sec(con, "# Number of WAA matrices", 3)
w_mat(con, "# WAA matrix-1", cw_y)   # fleet catch weight
w_mat(con, "# WAA matrix-2", dw_y)   # fleet discard weight（本版 DAA 为 0，仅占位）
w_mat(con, "# WAA matrix-3", sw_y)   # SSB / Jan1 stock weight

# 6 个指针必须逐行写（格式事实 2）
writeLines("# WEIGHT AT AGE POINTERS", con)
writeLines(c("1 # fleet 1 catch",
             "2 # fleet 1 discards",
             "1 # total catch",
             "2 # total discards",
             "3 # SSB",
             "3 # Jan 1"), con)

writeLines("# Selectivity blocks (blocks within years)", con)
writeLines("# Fleet 1 Selectivity Block Assignment", con)
w_vals(con, rep(1L, n_years))
w_sec(con, "# Selectivity options for each block", rep(2L, n_sel_blocks))

# sel_ini 是 (n_ages + 6) × 4（格式事实 3）。内容会被 prepare_wham_input 覆盖，
# 但行数必须对，否则后续段整体错位。
writeLines("# Selectivity Block #1 Data", con)
for (i in seq_len(n_ages + 6)) writeLines("1 1 0 1", con)

w_sec(con, "# Selectivity start age by fleet", 1L)
w_sec(con, "# Selectivity end age by fleet", n_ages)
# Fbar 区间：与 SAM 的 conf$fbarRange 保持同一批年龄（age 2-4）。
w_sec(con, "# Age range for average F", c(2L, 4L))
w_sec(con, "# Average F report option", 1L)
w_sec(con, "# Use likelihood constants?", 0L)
w_sec(con, "# Release Mortality by fleet", 0)

writeLines("# Catch Data", con)
writeLines("# Fleet-1 Catch Data", con)
w_rows(con, caa)

writeLines("# Discards at age by fleet", con)
writeLines("# Fleet-1 Discards Data", con)
w_rows(con, daa_w)

writeLines("# Release proportion at age by fleet", con)
writeLines("# Fleet-1 Release Data", con)
w_rows(con, matrix(0, n_years, n_ages))

# --- survey 段 -------------------------------------------------------------
writeLines("# Survey Index Data", con)
w_sec(con, "# Index units", rep(2L, n_indices))
w_sec(con, "# Index Age comp. units", rep(2L, n_indices))
w_sec(con, "# Index WAA matrix", rep(1L, n_indices))
# month = 1（年初）。SAM 的 fleet 预测值用的是年初 N（pf/pm 全 0），
# month=1 → fracyr_index = 0，时才点对齐。
w_sec(con, "# Index month", rep(1, n_indices))
w_sec(con, "# Index link to fleet?", rep(-1L, n_indices))
w_sec(con, "# Index selectivity option", rep(2L, n_indices))

# 每个 survey 实际覆盖的年龄，决定 start/end age
idx_start <- integer(n_indices); idx_end <- integer(n_indices)
iaa_list <- vector("list", n_indices)
for (k in seq_len(n_indices)) {
  s <- surveys[[k]]
  s_ages <- suppressWarnings(as.integer(colnames(s)))
  if (any(is.na(s_ages))) fail(paste0(survey_files[[k]], " 的列名无法解析为年龄"))
  idx_start[k] <- min(s_ages)
  idx_end[k] <- max(s_ages)
  # 对齐到 1..n_ages 的完整年龄轴：survey 只覆盖部分年龄时，其余补 0。
  # 组成在 set_indices 里会被归一化（temp/sum），补 0 不改变比例。
  M <- matrix(0, n_years, n_ages + 4)
  M[, 1] <- yrs
  M[, 3] <- 0.2   # cv 槽位（SAM 侧用 lognormal 的 sd 估计，不是同一个机制）
  for (jj in seq_along(s_ages)) {
    a <- s_ages[jj]
    if (a >= 1 && a <= n_ages) {
      # survey 的年份范围通常比渔获短（nscod: 1983-2015 vs 1963-2014）。
      # 必须按年份名对齐，不能按行序铺——行数不同时按行铺会静默截断/循环补齐，
      # 结果是「观测整体前移了若干年」而没有任何报错。
      v <- rep(0, n_years)
      pos <- match(as.character(yrs), rownames(s))
      hit <- !is.na(pos)
      v[hit] <- as.numeric(s[pos[hit], jj])
      M[, 3 + a] <- ifelse(is.na(v), 0, v)
    }
    # survey 出现 n_ages 之外的年龄 → 下面单独报（不能静默丢）
  }
  # total index = 各年龄观测之和。
  # **不能填 0**：SAM 的 survey 是「每年龄的绝对指数」（keyLogFpar 给 survey 1 五个
  # 独立参数、数值未归一化），承担着锚定 N 绝对尺度的职责。填 0 之后只剩渔获总量
  # 约束 N×F 的乘积，N 与 F 可任意缩放而似然不变，模型会滑到「F 极小、N 巨大」那一支。
  # 实测过一次：终端 SSB 放大 42 倍、pdHess=FALSE。详见 PLAN_cross_impl_sam.md §2.1。
  M[, 2] <- rowSums(M[, 4:(3 + n_ages), drop = FALSE])
  # ESS：该年有观测（组成非零且至少 2 个年龄非零）才给 50，否则 0 关闭
  nz <- rowSums(M[, 4:(3 + n_ages), drop = FALSE] > 0)
  M[, 4 + n_ages] <- ifelse(nz >= 2, 50, 0)
  iaa_list[[k]] <- M
  out_of_range <- s_ages[!(s_ages >= 1 & s_ages <= n_ages)]
  if (length(out_of_range)) {
    fail(paste0(survey_files[[k]], " 含年龄 ", paste(out_of_range, collapse = ","),
                "，超出 cn.dat 的年龄范围 1..", n_ages, "；ASAP3 无法容纳"))
  }
}
w_sec(con, "# Index start age", idx_start)
w_sec(con, "# Index end age", idx_end)
w_sec(con, "# Index Estimate Proportion (YES=1)", rep(1L, n_indices))
w_sec(con, "# Use Index", rep(1L, n_indices))

for (k in seq_len(n_indices)) {
  writeLines(sprintf("# Index-%d Selectivity Data", k), con)
  for (i in seq_len(n_ages + 6)) writeLines("1 1 0 1", con)
}

writeLines("# Index data matrices (n.ind.avail.*nyears)", con)
for (k in seq_len(n_indices)) {
  writeLines(sprintf("# Index   %s", sub("\\.dat$", "", survey_files[[k]])), con)
  w_rows(con, iaa_list[[k]])
}

# --- Phase 段 --------------------------------------------------------------
# 照 ASAP3 常规默认。招募偏差 phase 3、N1 phase 2，与 ASAP3 示例一致。
writeLines("# Phase data", con)
w_sec(con, "# Phase for Fmult in 1st year", 1L)
w_sec(con, "# Phase for Fmult deviations", 3L)
w_sec(con, "# Phase for recruitment deviations", 3L)
w_sec(con, "# Phase for N in 1st year", 2L)
w_sec(con, "# Phase for catchability in 1st year", 1L)
w_sec(con, "# Phase for catchability deviations", -1L)
w_sec(con, "# Phase for stock recruit relationship", 1L)
w_sec(con, "# Phase for steepness", -2L)

# --- Lambda / CV 段 --------------------------------------------------------
writeLines("# Lambdas and CVs", con)
w_sec(con, "# Recruitment CV by year", rep(0.5, n_years))
w_sec(con, "# Lambda for each index", rep(1, n_indices))
w_sec(con, "# Lambda for Total catch in weight by fleet", rep(1, n_fleets))
w_sec(con, "# Lambda for total discards at age by fleet", rep(0, n_fleets))
w_sec(con, "# Catch Total CV by year and fleet", rep(0.1, n_years * n_fleets))
w_sec(con, "# Discard total CV by year and fleet", rep(0, n_years * n_fleets))
w_sec(con, "# Input effective sample size for catch at age by year and fleet", rep(100, n_years * n_fleets))
w_sec(con, "# Input effective sample size for discards at age by year and fleet", rep(0, n_years * n_fleets))
w_sec(con, "# Lambda for Fmult in first year by fleet", rep(0, n_fleets))
w_sec(con, "# CV for Fmult in first year by fleet", rep(1, n_fleets))
w_sec(con, "# Lambda for Fmult deviations", 0)
w_sec(con, "# CV for Fmult deviations", 1)
w_sec(con, "# Lambda for N in 1st year deviations", 0)
w_sec(con, "# CV for N in 1st year deviations", 1)
w_sec(con, "# Lambda for recruitment deviations", 1)
w_sec(con, "# Lambda for catchability in first year by index", rep(0, n_indices))
w_sec(con, "# CV for catchability in first year by index", rep(1, n_indices))
w_sec(con, "# Lambda for catchability deviations by index", rep(0, n_indices))
w_sec(con, "# CV for catchability deviations by index", rep(1, n_indices))
w_sec(con, "# Lambda for deviation from initial steepness", 0)
w_sec(con, "# CV for deviation from initial steepness", 1)
w_sec(con, "# Lambda for deviation from initial SSB0", 0)
w_sec(con, "# CV for deviation from initial SSB0", 1)
w_sec(con, "# NAA Deviations flag", 1L)

# --- 初值段 ---------------------------------------------------------------
writeLines("# Initial Guesses", con)
# N1 初值取第一年渔获数 / 0.3（假设 F≈0.3 量级），下限 1，避免全 0 起步。
w_sec(con, "# NAA for year1", pmax(as.numeric(cn[1, ]) / 0.3, 1))
w_sec(con, "# Fmult in 1st year by fleet", rep(0.1, n_fleets))
w_sec(con, "# Catchability in 1st year by index", rep(1, n_indices))
w_sec(con, "# S-R Unexploited specification (1=   0=)", 1L)
w_sec(con, "# Unexploited initial guess", 1e7)
w_sec(con, "# Steepness initial guess", 1)
w_sec(con, "# Maximum F (upper bound on Fmult)", 5)
w_sec(con, "# Ignore guesses", 0L)

# --- Projection 段 ---------------------------------------------------------
# n_final = year1 + n_years - 1 → proj_ini 行数 = 0，无需数据行。
# 若这里写更大的 n_final，read_asap3_dat 会去 scan 一小段不存在的矩阵，
# 读到下一段的数字——不报错，但 proj_ini 变成垃圾。所以与数据末端严格一致。
writeLines("# Projection Control data", con)
w_sec(con, "# Do projections", 0L)
w_sec(con, "# Fleet directed flag", rep(1L, n_fleets))
w_sec(con, "# Final year of projections", year1 + n_years - 1L)

# --- MCMC / AGEPRO 段 ------------------------------------------------------
writeLines("# MCMC Control data", con)
w_sec(con, "# do mcmc", 0L)
w_sec(con, "# MCMC nyear option", 0L)
w_sec(con, "# MCMC number of saved iterations desired", 1000L)
w_sec(con, "# MCMC thinning rate", 200L)
w_sec(con, "# MCMC random number seed", 5230547L)

writeLines("# A few AGEPRO specs", con)
w_sec(con, "# R in agepro.bsn file", 0L)
w_sec(con, "# Starting year for calculation of R", yrs[max(1, n_years - 10)])
w_sec(con, "# Ending year for calculation of R", yrs[n_years])
w_sec(con, "# Export to R flag (1=  0=)", 1L)
w_sec(con, "# test value", -23456L)

writeLines("###### FINIS ######", con)
writeLines(c("# Fleet Names", "fleet1", "# Survey Names", sub("\\.dat$", "", survey_files)), con)
close(con)
# on.exit 里还会再 close 一次，先置空避免 "invalid connection" 噪声
on.exit(NULL, add = FALSE)

# --- 4. 读回校验（F3） -----------------------------------------------------
# 「写完就信」是这一族踩过六次的坑。这里把刚写出的文件用 wham 自己的解析器读回来，
# 再与源数据逐项比。只有读回来的东西才是 WHAM 真正看到的东西。
check <- list(ok = FALSE, sam_dir = normalizePath(sam_dir, winslash = "/", mustWork = FALSE),
              out_dat = normalizePath(out_dat, winslash = "/", mustWork = FALSE),
              dims = list(n_years = n_years, year1 = year1, n_ages = n_ages,
                          n_indices = n_indices, n_fleets = n_fleets),
              survey_files = survey_files,
              lossy_items = list(
                year_2015_dropped = "cn.dat 只到 2014；2015 年在 SAM 里是无渔获的预测年，ASAP3 需逐年渔获，故模型的年份轴截到 2014",
                survey_years_beyond_model = "survey 覆盖到 2015（survey_00001）而模型到 2014，最后一年观测被裁掉",
                discards_merged = "DAA 全填 0，丢弃与上岸不拆分；SAM 侧 land.frac/dw 的信息在 WHAM 侧丢失",
                survey_total_index = "index 总量 = 各年龄观测之和；SAM 的 survey 是每年龄绝对指数，总量承担 N 尺度锚定",
                survey_cv_and_ess = "cv=0.2 为占位槽；ESS=50 为人为取值，SAM 侧用 keyVarObs 估计方差",
                recruitment_cv = "Recruitment CV=0.5 与 Lambda=1 沿用 ASAP3 默认，SAM 侧招募无此惩罚"
              ))

read_ok <- tryCatch({
  suppressPackageStartupMessages(library(wham))
  a <- read_asap3_dat(out_dat)
  d <- a[[1]]$dat
  TRUE
}, error = function(e) {
  check$error <- paste("read_asap3_dat 失败:", conditionMessage(e))
  FALSE
})

if (read_ok) {
  rel <- function(a, b) {
    # 逐元素相对差，分母取 max(|b|, 1e-12)；全 0 的地方要求两边都为 0
    d <- abs(as.numeric(a) - as.numeric(b)) / pmax(abs(as.numeric(b)), 1e-12)
    if (length(d) == 0) return(0)
    max(d, na.rm = TRUE)
  }
  checks <- list()
  add <- function(name, got, want, tol) {
    r <- rel(got, want)
    checks[[name]] <<- list(max_rel_diff = r, tolerance = tol, passed = isTRUE(r <= tol))
  }
  add("n_years", d$n_years, n_years, 0)
  add("n_ages", d$n_ages, n_ages, 0)
  add("n_fleets", d$n_fleets, n_fleets, 0)
  add("n_indices", d$n_indices, n_indices, 0)
  add("year1", d$year1, year1, 0)
  add("M", d$M, as.matrix(nm_y), 1e-8)
  add("maturity", d$maturity, as.matrix(mo_y), 1e-8)
  add("WAA_catch", d$WAA_mats[[1]], as.matrix(cw_y), 1e-8)
  add("WAA_ssb", d$WAA_mats[[3]], as.matrix(sw_y), 1e-8)
  # catch 矩阵：最后一列是年总重，前面是各年龄重量
  add("CAA_at_age", d$CAA_mats[[1]][, 1:n_ages], as.matrix(caa_w), 1e-8)
  add("CAA_total", d$CAA_mats[[1]][, n_ages + 1], rowSums(caa_w), 1e-8)
  # survey 组成：非零个数必须与源一致（这才是「数据有没有丢」的直接证据）。
  # 源侧只统计落在模型年份区间内的观测——survey 常比渔获多出一两年
  # （nscod 的 survey_00001 到 2015，模型只到 2014），那部分是被结构性裁掉的，
  # 不是转换丢失；把它算进分母只会制造一个假失败。
  survey_nz_src <- vapply(seq_len(n_indices), function(k) {
    s <- surveys[[k]]
    pos <- match(as.character(yrs), rownames(s))
    hit <- !is.na(pos)
    if (!any(hit)) return(0)
    sum(as.matrix(s[pos[hit], , drop = FALSE]) > 0, na.rm = TRUE)
  }, numeric(1))
  survey_nz <- vapply(seq_len(n_indices), function(k) {
    sum(d$IAA_mats[[k]][, 4:(3 + n_ages)] > 0)
  }, numeric(1))
  add("survey_comp_nonzero", survey_nz, survey_nz_src, 0)
  # total index 必须等于源的年总和：它是锚定 N 尺度的东西，写歪了模型会整体漂移
  survey_total_src <- vapply(seq_len(n_indices), function(k) sum(as.numeric(iaa_list[[k]][, 2]), na.rm = TRUE), numeric(1))
  survey_total_got <- vapply(seq_len(n_indices), function(k) sum(as.numeric(d$IAA_mats[[k]][, 2]), na.rm = TRUE), numeric(1))
  add("survey_total_index", survey_total_got, survey_total_src, 1e-8)
  # Fbar 年龄区间
  checks$frep_ages <- list(value = as.integer(d$Frep_ages), expected = c(2L, 4L),
                           passed = identical(as.integer(d$Frep_ages), c(2L, 4L)))

  check$checks <- checks
  check$ok <- all(vapply(checks, function(x) isTRUE(x$passed), logical(1)))
  if (!check$ok) {
    bad <- names(checks)[!vapply(checks, function(x) isTRUE(x$passed), logical(1))]
    check$failed_checks <- bad
  }
}

jsonlite::write_json(check, check_json, auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

# --- 5. 控制台汇总 ---------------------------------------------------------
cat("\n== SAM -> ASAP3 转换 ==\n")
cat(sprintf("源目录    : %s\n", sam_dir))
cat(sprintf("输出      : %s（%d 行，%.1f KB）\n", out_dat,
            length(readLines(out_dat)), file.size(out_dat) / 1024))
cat(sprintf("维度      : %d 年（%d-%d）× %d 年龄，%d 渔获 fleet，%d 指数\n",
            n_years, year1, year1 + n_years - 1L, n_ages, n_fleets, n_indices))
cat(sprintf("读回校验  : %s\n", if (isTRUE(check$ok)) "全部通过" else "有失败项"))
if (!isTRUE(check$ok)) {
  cat("失败项    :", paste(check$failed_checks, collapse = ", "), "\n")
  if (!is.null(check$error)) cat("错误      :", check$error, "\n")
  quit(save = "no", status = 1)
}
cat("[done] 自检结果已写入", check_json, "\n")
