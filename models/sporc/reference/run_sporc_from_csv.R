#!/usr/bin/env Rscript
# SPoRC 用户数据入口（单区域、单性别、单渔业渔具 + 单调查渔具）
#
# 用法：
#   Rscript run_sporc_from_csv.R <catch.csv> <out_dir> [index.csv|none] [comp.csv|none]
#
# catch.csv : year, catch            （必需）
# index.csv : year, index            （可选）
# comp.csv  : year, age, n           （可选；给了才能估选择性）
#
# 生物学假设走环境变量（缺省即在 assumptions 里登记为 default）：
#   SPORC_NAGES（12） SPORC_LINF（60） SPORC_K（0.25） SPORC_T0（0）
#   SPORC_WA（1e-5） SPORC_WB（3） SPORC_M（0.2）
#   SPORC_A50_MAT（0.4×nages） SPORC_A50_SEL（0.35×nages） SPORC_CATCH_UNIT（t）
#
# 与 rceattle 入口的事实差别（实测，同一份数据 BS2017SS Pollock 39 年）：
#   · SPoRC 装配完 0.5 秒出结果，depletion 0.616；
#   · 但它在装配阶段就会警告「Fleet 1 有渔获没组成，选择性只能共享或固定」——
#     这是同一件事的另一种说法：没有组成数据，选择性这一维没有被数据约束。
#   · SPoRC 的年龄组成是可选的（Use=0 即可），装不上不会报错，所以更要靠报告
#     里的 usable 字段把「哪些是假设」讲清楚，而不是靠模型自己拒绝。
#
# 11 个 Setup_Mod_* 里，数据能定的是 3 个（渔获、渔业指数、调查指数），
# 其余（选择性形状、繁殖、数据权重）由本脚本按下面的默认值填 —— 逐条登记在
# assumptions 里，并做敏感性。

for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages({
  library(SPoRC)
  library(RTMB)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) {
  cat("用法: Rscript run_sporc_from_csv.R <catch.csv> <out_dir> [index.csv|none] [comp.csv|none]\n")
  quit(status = 2)
}
## 位置参数照旧（<输入.csv> <输出目录>），额外开关走 --key=value，
## 与编排层 csv_plus_outdir 的拼法一致（它把 extra_args 接在最后）。
kv <- list()
pos <- character(0)
for (a in args) {
  if (grepl("^--[A-Za-z0-9_-]+=", a)) {
    ## 键统一成下划线：param_ui 里写的是 --a50-mat（连字符），脚本内部是
    ## a50_mat（下划线）。不归一化的话 --a50-mat=4 会被当成**位置参数**，
    ## 变成「第三个文件名」，报错还是「cannot open file '4'」——查半天。
    k <- gsub("-", "_", sub("=.*$", "", sub("^--", "", a)))
    v <- sub("^[^=]*=", "", a)
    kv[[k]] <- v
  } else pos <- c(pos, a)
}
catch_file <- pos[1]
out_dir <- pos[2]
index_file <- if ("index" %in% names(kv) && !kv[["index"]] %in% c("none", "")) {
  kv[["index"]]
} else if (length(pos) >= 3 && !pos[3] %in% c("none", "NA", "")) {
  pos[3]
} else NULL
comp_file <- if ("comp" %in% names(kv) && !kv[["comp"]] %in% c("none", "")) {
  kv[["comp"]]
} else if (length(pos) >= 4 && !pos[4] %in% c("none", "NA", "")) {
  pos[4]
} else NULL

## 指数是绝对丰度还是相对 CPUE。这一项直接决定 q 估不估，而 q 估不估就是
## 「剩多少吨」定不定得住的分水岭：
##   absolute → srv_q_spec="fix"，q 钉住，绝对量级可识别；
##   relative → srv_q_spec="est_all"，q 与 R0 同乘同除都能把指数拟合同样好，
##              于是「降了多少」有信息、「剩多少吨」定不住。
## 实测同一份模拟数据（真值末期耗竭 0.127、SSB 200 kt）：q 自由时 SSB 报
## 1169 kt，把 q 钉住后耗竭率落到 0.122。所以这一项不是「调参」，是数据口径。
## 先落环境变量再判：命令行开关统一走 .kv_map，与其余参数同一条通路，
## 免得「界面上能填、脚本收不到」那类静默丢参再犯一次。
index_scale <- ""
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

## 命令行开关统一落到环境变量：后面所有 env_num()/def() 不必各写一遍，
## 而 assumptions 里的 source 会自动从 default 变成 user —— 报告就是在说这件事。
.kv_map <- c(linf = "SPORC_LINF", k = "SPORC_K", t0 = "SPORC_T0",
             wa = "SPORC_WA", wb = "SPORC_WB", m = "SPORC_M",
             a50_mat = "SPORC_A50_MAT", a50_sel = "SPORC_A50_SEL",
             nages = "SPORC_NAGES", unit = "SPORC_CATCH_UNIT",
             index_scale = "SPORC_INDEX_SCALE",
             sr_model = "SPORC_SR_MODEL", steepness = "SPORC_STEEPNESS")
for (.k in names(.kv_map)) {
  if (!is.null(kv[[.k]])) do.call(Sys.setenv, setNames(list(as.character(kv[[.k]])), .kv_map[[.k]]))
}
rm(.k, .kv_map)

index_scale <- tolower(trimws(Sys.getenv("SPORC_INDEX_SCALE", "")))
## 中文别名：用户在对话里说的是「相对 CPUE」「绝对丰度」，参数智能体有时会把
## 原话透传下来。与 unit（吨/千吨/公斤/条）保持一致，别让它卡在「只接受英文」。
if (index_scale %in% c("绝对", "绝对丰度", "绝对量", "abs")) index_scale <- "absolute"
if (index_scale %in% c("相对", "相对cpue", "相对指数", "相对cpue指数", "cpue", "rel")) index_scale <- "relative"
if (!index_scale %in% c("", "absolute", "relative")) {
  cat("--index-scale 只接受 absolute 或 relative，收到：", index_scale, "\n", sep = "")
  quit(status = 2)
}
## R 的顶层 if/else 不能跨行：换行处表达式会被判成完整语句，下一行的 else 就成了
## 「意外的 else」。这里必须写成一行。
srv_q_spec_fixed <- if (identical(index_scale, "absolute")) "fix" else if (identical(index_scale, "relative")) "est_all" else Sys.getenv("SPORC_SRV_Q", "est_all")

env_num <- function(name, default) {
  v <- Sys.getenv(name, "")
  if (nzchar(v)) as.numeric(v) else default
}
rd <- function(f) {
  d <- read.csv(f, stringsAsFactors = FALSE, check.names = FALSE,
                fileEncoding = "UTF-8-BOM")
  names(d) <- tolower(trimws(names(d)))
  d
}
pick <- function(d, cands, what, required = TRUE) {
  for (c in cands) if (c %in% names(d)) return(d[[c]])
  if (required) stop(sprintf("%s 里找不到列 %s（可用列：%s）", what,
                             paste(cands, collapse = "/"), paste(names(d), collapse = ",")))
  NULL
}

cd <- rd(catch_file)
yr <- as.integer(pick(cd, c("year", "yr", "年份"), "渔获表"))
cc <- as.numeric(pick(cd, c("catch", "landings", "yield", "渔获", "渔获量"), "渔获表"))
ok <- is.finite(yr) & is.finite(cc) & cc >= 0
yr <- yr[ok]; cc <- cc[ok]; o <- order(yr); yr <- yr[o]; cc <- cc[o]
## 同一年多行 = 年龄别渔获，按年求和（理由同 rceattle 入口）
agg_note <- ""
if (anyDuplicated(yr)) {
  n_before <- length(yr)
  s_by <- tapply(cc, yr, sum)
  yr <- as.integer(names(s_by)); cc <- as.numeric(s_by)
  agg_note <- sprintf("渔获表同一年多行，已按年求和（%d 行 → %d 年）。",
                      n_before, length(yr))
}
yrs <- sort(unique(yr))
ny <- length(yrs)
catch_vec <- cc[match(yrs, yr)]

idx_vec <- NULL
if (!is.null(index_file)) {
  id <- rd(index_file)
  iyr <- as.integer(pick(id, c("year", "yr", "年份"), "指数表"))
  iob <- as.numeric(pick(id, c("index", "obs", "abundance", "cpue", "指数", "丰度"), "指数表"))
  iok <- is.finite(iyr) & is.finite(iob) & iob > 0
  idx_vec <- rep(NA_real_, ny)
  m <- match(iyr[iok], yrs)
  idx_vec[m[!is.na(m)]] <- iob[iok][!is.na(m)]
  if (all(is.na(idx_vec))) idx_vec <- NULL
}

comp_tab <- NULL
if (!is.null(comp_file)) {
  cp <- rd(comp_file)
  cyr <- as.integer(pick(cp, c("year", "yr", "年份"), "组成表"))
  cag <- as.integer(pick(cp, c("age", "年龄"), "组成表"))
  cnn <- as.numeric(pick(cp, c("n", "count", "number", "sample", "数量", "尾数"), "组成表"))
  cok <- is.finite(cyr) & is.finite(cag) & is.finite(cnn) & cnn >= 0
  comp_tab <- data.frame(year = cyr[cok], age = cag[cok], n = cnn[cok])
  if (!nrow(comp_tab)) comp_tab <- NULL
}

nages_u <- env_num("SPORC_NAGES", NA)
if (is.na(nages_u)) {
  nages_u <- if (!is.null(comp_tab)) max(comp_tab$age) - min(comp_tab$age) + 1 else 12
}
minage <- if (!is.null(comp_tab)) min(comp_tab$age) else 1L
nages <- as.integer(round(nages_u))
age <- seq(minage, length.out = nages)

P <- list(
  Linf = env_num("SPORC_LINF", 60), K = env_num("SPORC_K", 0.25),
  t0 = env_num("SPORC_T0", 0), wa = env_num("SPORC_WA", 1e-5),
  wb = env_num("SPORC_WB", 3), M = env_num("SPORC_M", 0.2),
  a50_mat = env_num("SPORC_A50_MAT", 0.4 * nages),
  a50_sel = env_num("SPORC_A50_SEL", 0.35 * nages),
  unit = Sys.getenv("SPORC_CATCH_UNIT", "t"),
  ## 补充-补充关系。默认 mean_rec 是「补充量取历史平均」——它不承认「亲鱼少
  ## → 补充少」这件事，所以在长年高渔获的序列上会把种群衰退压平：实测同一份
  ## 模拟数据（真值 BH h=0.7、末期耗竭 0.127），mean_rec 报 0.356，差 2.8 倍。
  ## 这不是模型错，是结构假设选错了。
  sr_model = Sys.getenv("SPORC_SR_MODEL", "mean_rec"),
  steepness = env_num("SPORC_STEEPNESS", 0.8)
)
def <- function(k) if (nzchar(Sys.getenv(k, ""))) "user" else "default"

## 三个数据权重是**自由参数**，它们决定「让哪份数据说话」。包自带的示例里
## 是 50 / 0.448 / 1 / 1.5，这组数不是按数据质量推出来的 —— 实测同一份模拟
## 数据（真值末期耗竭 0.127、SSB 200 kt），只改指数权重，末期耗竭率就在
## 0.12–0.36 之间移动，SSB 在 656–2437 kt 之间移动。所以这个结论不能只报
## 一个数，必须把它对权重的敏感性一起报出来（见 sensitivity 的 weights 档）。
WT <- list(catch = env_num("SPORC_WT_CATCH", 50),
           idx = env_num("SPORC_WT_IDX", 0.448),
           comp = env_num("SPORC_WT_COMP", 1),
           rec = env_num("SPORC_WT_REC", 1.5))

assumptions <- list(
  list(key = "Linf", zh = "渐近体长 L∞（cm）", value = P$Linf, source = def("SPORC_LINF")),
  list(key = "K", zh = "生长系数 K（/年）", value = P$K, source = def("SPORC_K")),
  list(key = "wa", zh = "体重-体长系数 a（W=a·L^b，cm→kg）", value = P$wa, source = def("SPORC_WA")),
  list(key = "wb", zh = "体重-体长指数 b", value = P$wb, source = def("SPORC_WB")),
  list(key = "M", zh = "自然死亡率 M（常数）", value = P$M, source = def("SPORC_M")),
  list(key = "a50_mat", zh = "50% 成熟年龄", value = P$a50_mat, source = def("SPORC_A50_MAT")),
  ## 这一项是**不生效**的：SPoRC 的选择性由组成数据估，初值走包自己的参数表。
  ## 留在表里是为了让用户看到「你填的 4 没有被用上」，而不是以为填了就算数。
  list(key = "a50_sel", zh = "50% 选择年龄（不生效：选择性由年龄组成估）",
       value = P$a50_sel, source = "ignored"),
  list(key = "nages", zh = "年龄组数", value = nages,
       source = if (is.na(nages_u)) "default" else "user"),
  list(key = "catch_unit", zh = "渔获单位", value = P$unit, source = def("SPORC_CATCH_UNIT")),
  ## 这一行以前写死成 "mean_rec（均值补充）"，跑 bh_rec 时也照样这么报 ——
  ## 报的是假设表里的字面量，不是实际进模型的 rec_model。改为跟着 P$sr_model 走。
  list(key = "rec", zh = "补充量-亲体关系",
       value = if (identical(P$sr_model, "bh_rec"))
                 sprintf("bh_rec（Beverton-Holt；陡度初值 %g，模型会估它——实测这条数据定不住：0.5 起估到 0.54、0.9 起估到 0.71）", P$steepness)
               else "mean_rec（均值补充：不承认「亲鱼少→补充少」）",
       source = if (nzchar(Sys.getenv("SPORC_SR_MODEL", ""))) "user" else "default"),
  list(key = "weighting", zh = "数据权重（渔获/指数/组成/补充）",
       value = sprintf("%g / %g / %g / %g", WT$catch, WT$idx, WT$comp, WT$rec),
       source = "default"),
  ## 指数口径必须登记：它不改变拟合好坏，只改变「剩多少吨」能不能读。
  ## 同一份数据 q 自由时报 SSB 1169 kt、q 钉住后耗竭 0.122，而两次的对数残差
  ## 都在 0.15 上下——从拟合看不出差别，所以更不能让它静悄悄默认。
  list(key = "index_scale", zh = "指数口径（绝对丰度 / 相对 CPUE）",
       value = if (!nzchar(index_scale))
                 sprintf("未指定的默认：q %s（「降了多少」可用，「剩多少吨」定不住，要绝对量级请给 --index-scale absolute）",
                         srv_q_spec_fixed)
               else if (identical(index_scale, "absolute"))
                 "absolute（q 固定为 1，绝对量级可识别）"
               else
                 "relative（q 自由估计：绝对量级不可识别，只引用相对趋势）",
       source = if (nzchar(index_scale)) "user" else "default")
)

## SPoRC 的单位是**千吨（kt）**，不是 kg —— 照它自己的示例数据 sgl_rg_sable_data：
## ObsCatch 3.1–30.0（sablefish 年渔获 2–3 万吨）、WAA 1.07–5.85 kg、
## admb_spbiom 131–189（即 13–19 万吨）。三者里只有体重是 kg。
## 早先这层把渔获换成 kg 再传（大 1e6 倍），模型只能把参数推到边界，
## 表现为 singular convergence（目标函数在一个方向上完全平坦）——
## 那不是「数据分辨不出模型」，是量纲错到模型连梯度都拿不到。
unit_fac_kt <- switch(tolower(trimws(P$unit)),
                      "t" = 1e-3, "ton" = 1e-3, "tonne" = 1e-3, "吨" = 1e-3,
                      "kt" = 1, "千吨" = 1,
                      "kg" = 1e-6, "公斤" = 1e-6,
                      "n" = NA_real_, "ind" = NA_real_, "条" = NA_real_,
                      1e-3)
L_at_age <- P$Linf * (1 - exp(-P$K * (age - P$t0)))
W_at_age <- P$wa * L_at_age^P$wb
mean_w <- mean(W_at_age)
if (is.na(unit_fac_kt)) {
  catch_kt <- catch_vec * mean_w / 1e6   # 条数 → kg → kt
} else {
  catch_kt <- catch_vec * unit_fac_kt
}
catch_kt <- catch_kt * env_num("SPORC_CATCH_SCALE", 1)
implied_n <- sum(catch_kt * 1e6 / mean_w)
unit_note <- sprintf("渔获按「%s」解释，总渔获 %.3g kt；平均体重 %.3g kg → 隐含约 %.3g 个个体。",
                     P$unit, sum(catch_kt), mean_w, implied_n)
unit_suspect <- (implied_n < 1e3) || (implied_n > 1e15)

## ------------------------------------------------------------------ 装配
build_input <- function(a50_sel = P$a50_sel, M = P$M, Linf = P$Linf,
                        a50_mat = P$a50_mat, comp = comp_tab, wt = WT,
                        steep = P$steepness) {
  L <- Linf * (1 - exp(-P$K * (age - P$t0)))
  W <- P$wa * L^P$wb
  matv <- 1 / (1 + exp(-0.9 * (age - a50_mat)))

  WAA <- array(W, dim = c(1, ny, nages, 1))
  MatAA <- array(matv, dim = c(1, ny, nages, 1))
  SAT <- array(0, dim = c(1, ny, nages, nages, 1))
  for (a in seq_len(nages)) SAT[1, , a, a, 1] <- 1

  ObsCatch <- array(NA_real_, dim = c(1, ny, 1))
  ObsCatch[1, , 1] <- catch_kt
  UseCatch <- array(0, dim = c(1, ny, 1)); UseCatch[1, , 1] <- 1

  nsf <- if (is.null(idx_vec)) 0L else 1L
  ObsSrvIdx <- array(NA_real_, dim = c(1, ny, max(1, nsf)))
  ObsSrvIdx_SE <- array(0.2, dim = c(1, ny, max(1, nsf)))
  UseSrvIdx <- array(0, dim = c(1, ny, max(1, nsf)))
  if (nsf == 1L) {
    ObsSrvIdx[1, , 1] <- idx_vec
    UseSrvIdx[1, , 1] <- ifelse(is.na(idx_vec), 0, 1)
  }

  il <- Setup_Mod_Dim(years = seq_len(ny), ages = seq_len(nages),
                      lens = seq_len(nages), n_regions = 1, n_sexes = 1,
                      n_fish_fleets = 1, n_srv_fleets = max(1, nsf),
                      verbose = FALSE)
  ## sr_model 只接受 SPoRC 自己的两个值（mean_rec=平均补充、bh_rec=BH）。
  ## bh_rec 时 h_spec 留 NULL：SPoRC 会**估** steepness，我们给的值只是初值。
  ## 实测这条数据定不住它 —— --steepness 0.5 与 0.9 两路起跑，最优点
  ## 分别落在 0.54 与 0.71（内部参数 -0.29 / 0.58，按 0.2+0.8·plogis(x) 换算），
  ## 末期 SSB 从 1443 kt 跳到 7685 kt。所以报告里这一行必须同时写「初值」
  ## 与「它会动」，不能写成「陡度 = 0.7」这种像是设定值的措辞。
  ## 反例记一笔：曾经用 r$par 里的 steepness_h=0.7 断言「陡度是固定值」——
  ## r$par 是**起点**，RTMB 不回写它。要看估计值只能看 last.par.best。
  sr_rec_args <- list(
    input_list = il, do_rec_bias_ramp = 0, sigmaR_switch = 1L,
    dont_est_recdev_last = 1, ln_sigmaR = log(c(0.4, 1.2)),
    rec_model = P$sr_model, sigmaR_spec = "fix",
    init_age_strc = 1, init_F_prop = 0.1)
  if (identical(P$sr_model, "bh_rec")) sr_rec_args$steepness_h <- steep
  ## R0 的初值。SPoRC 默认 log(15)——「15 个个体」的平衡补充量，对任何真实
  ## 量级的渔获都是荒谬起点。实测后果不是「估得偏」，而是**优化器一步都不走**：
  ## 96 个参数全部停在初值（ln_global_R0=2.708=log(15)、ln_F_mean=-2.303=log(0.1)），
  ## nlminb 当场返回 convergence=1 singular convergence。换 SR 函数、换权重、
  ## 换 ISS 全都一样——因为根子在起点，不在结构。
  ## 按「平均年渔获尾数 ÷ 0.2 的开发率」给量级：只求同一个数量级，不求准。
  catch_n_year <- sum(catch_kt * 1e6 / mean_w) / max(1, ny)
  r0_init <- max(15, catch_n_year / 0.2)
  sr_rec_args$ln_global_R0 <- log(env_num("SPORC_R0_INIT", r0_init))
  il <- do.call(Setup_Mod_Rec, sr_rec_args)
  il <- Setup_Mod_Biologicals(input_list = il, WAA = WAA, MatAA = MatAA,
                              AgeingError = diag(nages), SizeAgeTrans = SAT,
                              Use_M_prior = 0, fit_lengths = 0, M_spec = "fix",
                              Fixed_natmort = array(M, dim = c(1, ny, nages, 1)))
  il <- Setup_Mod_Movement(input_list = il, use_fixed_movement = 1,
                           Fixed_Movement = NA, do_recruits_move = 0)
  il <- Setup_Mod_Tagging(input_list = il, UseTagging = 0)
  il <- Setup_Mod_Catch_and_F(
    input_list = il, ObsCatch = ObsCatch, Catch_Type = array(1, dim = c(ny, 1)),
    UseCatch = UseCatch, Use_F_pen = 1, sigmaC_spec = "fix", sigmaF_spec = "fix",
    ln_sigmaC = array(log(sqrt(1 / 2)), dim = c(1, ny, 1)),
    ln_sigmaF = array(log(sqrt(1 / 2)), dim = c(1, 1)))

  ## 渔业指数：本例不建，但 fish_idx_type 必须存在
  il <- Setup_Mod_FishIdx_and_Comps(
    input_list = il, ObsFishIdx = array(0, dim = c(1, ny, 1)),
    ObsFishIdx_SE = array(0.2, dim = c(1, ny, 1)),
    UseFishIdx = array(0, dim = c(1, ny, 1)), fish_idx_type = "none",
    ObsFishAgeComps = array(0, dim = c(1, ny, nages, 1, 1)),
    UseFishAgeComps = array(0, dim = c(1, ny, 1)),
    ISS_FishAgeComps = array(0, dim = c(1, ny, 1, 1)),
    ObsFishLenComps = array(0, dim = c(1, ny, nages, 1, 1)),
    UseFishLenComps = array(0, dim = c(1, ny, 1)),
    ISS_FishLenComps = array(0, dim = c(1, ny, 1, 1)),
    FishAgeComps_LikeType = "none", FishLenComps_LikeType = "none",
    FishAgeComps_Type = "none_Year_1-terminal_Fleet_1",
    FishLenComps_Type = "none_Year_1-terminal_Fleet_1")

  ## 调查指数与（可选）组成
  nsfc <- max(1, nsf)
  ObsSrvAge <- array(0, dim = c(1, ny, nages, 1, nsfc))
  ObsSrvLen <- array(0, dim = c(1, ny, nages, 1, nsfc))
  UseSrvAge <- array(0, dim = c(1, ny, nsfc))
  UseSrvLen <- array(0, dim = c(1, ny, nsfc))
  SrvAgeType <- rep("none_Year_1-terminal_Fleet_1", nsfc)
  SrvLenType <- rep("none_Year_1-terminal_Fleet_1", nsfc)
  SrvAgeLike <- rep("none", nsfc)
  SrvLenLike <- rep("none", nsfc)
  il <- Setup_Mod_SrvIdx_and_Comps(
    input_list = il, ObsSrvIdx = ObsSrvIdx, ObsSrvIdx_SE = ObsSrvIdx_SE,
    UseSrvIdx = UseSrvIdx, srv_idx_type = rep("biom", nsfc),
    ObsSrvAgeComps = ObsSrvAge, UseSrvAgeComps = UseSrvAge,
    ISS_SrvAgeComps = array(0, dim = c(1, ny, 1, nsfc)),
    ObsSrvLenComps = ObsSrvLen, UseSrvLenComps = UseSrvLen,
    ISS_SrvLenComps = array(0, dim = c(1, ny, 1, nsfc)),
    SrvAgeComps_LikeType = SrvAgeLike, SrvLenComps_LikeType = SrvLenLike,
    SrvAgeComps_Type = SrvAgeType, SrvLenComps_Type = SrvLenType)

  ## 渔业组成：有 comp 才填，且只有这时选择性才估（否则 data_check 会拒收）
  has_comp <- !is.null(comp)
  ObsFishAge <- array(0, dim = c(1, ny, nages, 1, 1))
  UseFishAge <- array(0, dim = c(1, ny, 1))
  ISS_FishAge <- array(0, dim = c(1, ny, 1, 1))
  FishAgeType <- "none_Year_1-terminal_Fleet_1"
  FishAgeLike <- "none"
  if (has_comp) {
    for (i in seq_len(nrow(comp))) {
      j <- match(comp$year[i], yrs)
      k <- match(comp$age[i], age)
      if (!is.na(j) && !is.na(k)) ObsFishAge[1, j, k, 1, 1] <- ObsFishAge[1, j, k, 1, 1] + comp$n[i]
    }
    for (j in seq_len(ny)) {
      s <- sum(ObsFishAge[1, j, , 1, 1])
      if (s > 0) {
        ObsFishAge[1, j, , 1, 1] <- ObsFishAge[1, j, , 1, 1] / s
        UseFishAge[1, j, 1] <- 1
        ISS_FishAge[1, j, 1, 1] <- env_num("SPORC_ISS", 200)
      }
    }
    FishAgeType <- "agg_Year_1-terminal_Fleet_1"
    FishAgeLike <- "Multinomial"
  }
  ## 重做一次，把渔业组成填进去（Setup_Mod_FishIdx_and_Comps 只建一次）
  il <- Setup_Mod_FishIdx_and_Comps(
    input_list = il, ObsFishIdx = array(0, dim = c(1, ny, 1)),
    ObsFishIdx_SE = array(0.2, dim = c(1, ny, 1)),
    UseFishIdx = array(0, dim = c(1, ny, 1)), fish_idx_type = "none",
    ObsFishAgeComps = ObsFishAge, UseFishAgeComps = UseFishAge,
    ISS_FishAgeComps = ISS_FishAge,
    ObsFishLenComps = array(0, dim = c(1, ny, nages, 1, 1)),
    UseFishLenComps = array(0, dim = c(1, ny, 1)),
    ISS_FishLenComps = array(0, dim = c(1, ny, 1, 1)),
    FishAgeComps_LikeType = FishAgeLike, FishLenComps_LikeType = "none",
    FishAgeComps_Type = FishAgeType,
    FishLenComps_Type = "none_Year_1-terminal_Fleet_1")

  il <- Setup_Mod_Fishsel_and_Q(
    input_list = il, cont_tv_fish_sel = "none_Fleet_1",
    fish_sel_blocks = "none_Fleet_1", fish_sel_model = "logist1_Fleet_1",
    fish_q_blocks = "none_Fleet_1",
    ## 官方警告直说了：有渔获没组成时，选择性要么共享要么 fix，别 est_all。
    ## 实测 est_all 会得到 singular convergence（目标函数在那几个方向上是平的）。
    fish_fixed_sel_pars_spec = if (has_comp) "est_all" else "fix",
    fish_q_spec = "fix")
  il <- Setup_Mod_Srvsel_and_Q(
    input_list = il, cont_tv_srv_sel = rep("none_Fleet_1", nsfc),
    srv_sel_blocks = rep("none_Fleet_1", nsfc),
    srv_sel_model = rep("logist1_Fleet_1", nsfc),
    srv_q_blocks = rep("none_Fleet_1", nsfc),
    srv_fixed_sel_pars_spec = rep(if (has_comp) "est_all" else "fix", nsfc),
    ## q 是否估计。自由估时 q 与 R0 之间存在一条平坦方向——两者同乘同除都能把
    ## 指数拟合同样的好，绝对量级于是不可识别（实测 R0 估成真值 4 倍、F 估成
    ## 1/4，渔获照样逐点对上）。指数本身是绝对量级（如生物量表、或可观测率已知
    ## 为 1）时，用 SPORC_SRV_Q=fix 把它钉住，绝对量级才有意义。
    srv_q_spec = rep(srv_q_spec_fixed, nsfc))
  ## 组成数据的权重不能是 0：等于把它喂进去又不让它说话（实测权重 0 时
  ## 优化器报 singular convergence，且选择年龄 ±30% 对结论 0% 影响）。
  WtFishAge <- array(0, dim = c(1, ny, 1, 1))
  if (has_comp) WtFishAge[1, , 1, 1] <- wt$comp
  il <- Setup_Mod_Weighting(
    input_list = il, Wt_Catch = wt$catch,
    Wt_FishIdx = wt$idx,
    Wt_SrvIdx = wt$idx,
    Wt_Rec = wt$rec, Wt_F = 0.1, Wt_Tagging = 0,
    Wt_FishAgeComps = WtFishAge,
    Wt_FishLenComps = array(0, dim = c(1, ny, 1, 1)),
    Wt_SrvAgeComps = array(0, dim = c(1, ny, 1, nsfc)),
    Wt_SrvLenComps = array(0, dim = c(1, ny, 1, nsfc)))
  il
}

## 指数拟合诊断。指数是这份数据里唯一带「丰量随时间怎么变」的信息源：
## 渔获定的是「拿走多少」，年龄组成定的是「拿的是哪些龄」，都不直接说
## 资源剩多少。所以当模型把指数拟歪了，SSB 的绝对量级与耗竭率的趋势
## 就失去依据——这时报一个「可以引用」比不报更糟。
## 实测（自检模拟数据：真值末期 SSB 200 kt、耗竭率 0.127）：
##   · 指数权重 0.448 / 组成权重 1 时，模型预测指数从 6565 升到 8511，
##     观测却一直在 4000 上下 —— 趋势完全相反，末期 SSB 报成 1169 kt。
##   · 单看 nll、收敛码、渔获逐点拟合，全部「正常」。
index_fit_diag <- function(r, obs) {
  pred <- tryCatch(as.numeric(r$rep$PredSrvIdx), error = function(e) NULL)
  if (is.null(pred) || is.null(obs)) return(NULL)
  n <- min(length(pred), length(obs))
  pr <- pred[seq_len(n)]; ob <- obs[seq_len(n)]
  k <- is.finite(pr) & is.finite(ob) & pr > 0 & ob > 0
  if (sum(k) < 3) return(NULL)
  lr <- log(pr[k]) - log(ob[k])
  nk <- sum(k)
  ## 逐年差分的相关系数在真实调查数据上本来就接近 0（观测噪声占主导），
  ## 拿它当判据会误伤。改用**整段累计对数差**：预测与观测各自对年份回归，
  ## 斜率差 × 年数 = 两者在整段上「一共差了几个对数单位」。
  slp <- function(y) {
    if (nk < 3) return(NA_real_)
    stats::coef(stats::lm.fit(cbind(1, seq_len(nk)), y))[[2]]
  }
  s_pr <- slp(log(pr[k])); s_ob <- slp(log(ob[k]))
  trend_gap <- if (is.finite(s_pr) && is.finite(s_ob)) (s_pr - s_ob) * (nk - 1) else NA_real_
  list(log_rmse = sqrt(mean(lr^2)),
       log_bias = mean(lr),
       ratio_last = utils::tail(pr[k], 1) / utils::tail(ob[k], 1),
       trend_gap = trend_gap,
       trend_cor = if (nk >= 4) suppressWarnings(stats::cor(diff(log(pr[k])), diff(log(ob[k])))) else NA_real_,
       n = nk)
}

fit_one <- function(a50_sel = P$a50_sel, M = P$M, Linf = P$Linf, comp = comp_tab,
                    wt = WT, steep = P$steepness) {
  t0 <- Sys.time()
  r <- try({
    il <- suppressWarnings(build_input(a50_sel, M, Linf, P$a50_mat, comp, wt, steep))
    suppressWarnings(fit_model(il$data, il$par, il$map, random = NULL,
                               newton_loops = 3, silent = TRUE))
  }, silent = TRUE)
  secs <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
  if (inherits(r, "try-error")) {
    return(list(ok = FALSE, error = substr(as.character(r)[1], 1, 400), seconds = secs))
  }
  ssb <- tryCatch(as.numeric(r$rep$SSB), error = function(e) NULL)
  idx_fit <- index_fit_diag(r, idx_vec)
  ## nll 必须取**最优点**的值。r$par 是 AD 对象的**起始参数**（优化过程中
  ## RTMB 不会回写它），r$fn(r$par) 算的是起点的目标函数——两者能差两个
  ## 数量级（这份模拟数据：起点 4.16e5，最优点 3500.7）。报告里写错这个数，
  ## 读的人会以为「模型根本没拟合上」。
  nll <- tryCatch(as.numeric(r$optim$objective), error = function(e) NA_real_)
  nll_start <- tryCatch(as.numeric(r$fn(r$par)), error = function(e) NA_real_)
  ## 诊断用：把估计出的参数落盘。singular convergence 说的是「Hessian 有一个
  ## 零方向」，但不说是哪个方向；不把 par 与 map 摊开看，就只能靠猜。
  if (nzchar(Sys.getenv("SPORC_DUMP_PAR", ""))) {
    dump <- list(par = tryCatch(as.list(r$par), error = function(e) NULL),
                 map = tryCatch(lapply(r$env$map, function(x) as.integer(x)),
                                error = function(e) NULL),
                 convergence = tryCatch(as.integer(r$optim$convergence), error = function(e) NA_integer_),
                 message = tryCatch(r$optim$message, error = function(e) NULL))
    dump[["par_values"]] <- tryCatch(as.numeric(unlist(r$par)), error = function(e) numeric(0))
    dump[["par_names"]] <- tryCatch(names(unlist(r$par)), error = function(e) character(0))
    dump[["gradient"]] <- tryCatch(as.numeric(r$gr(r$par)), error = function(e) NA_real_)
    dump[["gradient_names"]] <- tryCatch(names(unlist(r$gr(r$par))), error = function(e) character(0))
    ## 沿每个参数方向走一小步，看目标函数能不能算。若走一步就 NaN，
    ## line search 只能退回起点，nlminb 于是报 singular convergence 且 par 不动。
    probe <- tryCatch({
      base <- r$par
      out <- numeric(length(base))
      for (i in seq_along(base)) {
        p2 <- base; p2[i] <- p2[i] + 0.05
        out[i] <- tryCatch(as.numeric(r$fn(p2)), error = function(e) NA_real_)
      }
      out
    }, error = function(e) NA_real_)
    dump[["nll_at_step"]] <- as.numeric(probe)
    ## 优化器自己返回了什么。r$par 与 r$optim$par 若不同，说明报告取错了对象。
    dump[["optim_par"]] <- tryCatch(as.numeric(r$optim$par), error = function(e) NA_real_)
    dump[["optim_names"]] <- tryCatch(names(unlist(r$optim$par)), error = function(e) character(0))
    dump[["optim_fields"]] <- tryCatch(names(r$optim), error = function(e) character(0))
    dump[["optim_objective"]] <- tryCatch(as.numeric(r$optim$objective), error = function(e) NA_real_)
    ## SSB 系列：`as.numeric(r$rep$SSB)` 一旦维数不是 [1, ny, 1]，
    ## 拍平顺序会把别的维度混进来（比如投影年、区域、性别），
    ## 「末期」与「历史最高」就不再取在同一个量上。把它摊开看。
    dump[["ssb_dim"]] <- tryCatch(as.integer(dim(r$rep$SSB)), error = function(e) NA_integer_)
    dump[["ssb_len"]] <- tryCatch(length(as.numeric(r$rep$SSB)), error = function(e) NA_integer_)
    dump[["ssb_series"]] <- tryCatch(round(as.numeric(r$rep$SSB), 3), error = function(e) NA_real_)
    dump[["ssb_names"]] <- tryCatch(names(attributes(r$rep$SSB)), error = function(e) NA_character_)
    ## rep 里还有什么：想核对「模型的 N/F/补充量」与真值差在哪一段，
    ## 得先知道这些量怎么取。
    dump[["rep_names"]] <- tryCatch(names(r$rep), error = function(e) NA_character_)
    dump[["rep_dims"]] <- tryCatch(
      vapply(r$rep, function(x) paste(dim(x) %||% length(x), collapse = "x"), character(1)),
      error = function(e) NA_character_)
    ## 绝对量级要对账，就得把「模型认为的未捕捞产卵量」「补充量」「F」摊开，
    ## 跟真值逐段比。只报 SSB 一个数，只能说「偏了 5 倍」，说不清偏在哪。
    for (nm in c("SSB", "Dynamic_SSB0", "Total_Biom", "Rec", "Fmort",
                 "PredCatch", "fish_sel", "R0", "init_F",
                 "srv_q", "fish_q", "srv_sel", "PredSrvIdx", "natmort")) {
      dump[[nm]] <- tryCatch(round(as.numeric(r$rep[[nm]]), 4), error = function(e) NA_real_)
    }
    ## 各数据源的 nll 分量：哪一块被拟合、哪一块被放弃，看这个比看总 nll 清楚。
    dump[["nll_parts"]] <- tryCatch({
      p <- c("Catch_nLL", "FishIdx_nLL", "SrvIdx_nLL", "FishAgeComps_nLL",
             "SrvAgeComps_nLL", "Rec_nLL", "Fmort_nLL", "Init_Rec_nLL", "jnLL")
      v <- vapply(p, function(k) sum(as.numeric(r$rep[[k]]), na.rm = TRUE), numeric(1))
      as.list(round(v, 2))
    }, error = function(e) NULL)
    dump[["optim_iterations"]] <- tryCatch(as.integer(r$optim$iterations), error = function(e) NA_integer_)
    dump[["optim_evaluations"]] <- tryCatch(as.integer(r$optim$evaluations), error = function(e) NA_integer_)
    dump[["best_par_5"]] <- tryCatch(as.numeric(r$env$last.par.best)[1:5], error = function(e) NA_real_)
    dump[["nll_at_best"]] <- tryCatch(as.numeric(r$fn(r$env$last.par.best)), error = function(e) NA_real_)
    dump[["optim_counts"]] <- tryCatch(as.list(r$optim$counts), error = function(e) NULL)
    dump[["start_par"]] <- tryCatch(as.numeric(unlist(r$env$parList))[1:5],
                                    error = function(e) NA_real_)
    ## 上面那些 `par` / `par_values` 取的都是 **r$par**，也就是**起点**：
    ## RTMB 优化时不回写它。差点又栽在同一个坑里——我用 r$par 里的
    ## steepness_h=0.7 断言「陡度是固定值」，而同一个对象里 ln_global_R0=20.95
    ## 只是我们传进去的初值，真正的估计是 rep$R0=3794（百万尾）。
    ## 所以判「某个参数到底估没估」必须看这一份：最优点处的带名参数表。
    dump[["best_named"]] <- tryCatch({
      pl <- as.list(unlist(r$env$parList(r$env$last.par.best)))
      nz <- names(pl)
      # 只留真正进入优化的（长度 1 或与名同长），全量落盘太长
      keep <- nz[nz %in% c("ln_global_R0", "steepness_h", "ln_srv_q", "ln_F_mean")]
      pl[keep]
    }, error = function(e) NULL)
    writeLines(jsonlite::toJSON(dump, auto_unbox = TRUE, digits = 8, na = "null"),
               Sys.getenv("SPORC_DUMP_PAR"))
  }
  list(ok = TRUE, seconds = secs, nll = nll, nll_start = nll_start,
       iterations = tryCatch(as.integer(r$optim$iterations), error = function(e) NA_integer_),
       ssb_end = if (is.null(ssb)) NA_real_ else tail(ssb, 1),
       ssb_max = if (is.null(ssb)) NA_real_ else max(ssb),
       depletion = if (is.null(ssb)) NA_real_ else tail(ssb, 1) / max(ssb),
       ## 整条耗竭率序列（与上面的 depletion 同一分母：历史最高 SSB）。
       ## 回顾性检验要按同一年份比：砍掉末尾 3 年重估后，2017 年的耗竭率
       ## 变成多少。只报末期一个数时，截断模型的「末期」是 2017、完整模型
       ## 的是 2020，直接相减分不清「估计漂移」和「年份不同」。
       dep_series = if (is.null(ssb) || !is.finite(max(ssb)) || max(ssb) <= 0)
                       NULL else round(as.numeric(ssb) / max(ssb), 6),
       years = c(min(yrs), max(yrs)),
       convergence = tryCatch(as.integer(r$optim$convergence), error = function(e) NA_integer_),
       message = tryCatch(r$optim$message, error = function(e) NULL),
       index_fit = idx_fit,
       fit = r)
}

main <- fit_one()

sens <- list()
if (isTRUE(main$ok) && is.finite(main$depletion)) {
  base <- main$depletion
  variants <- list(
    ## `a50_sel` 这一档不在这里，因为它**根本没进模型**：SPoRC 的选择性由
    ## fish_fixed_sel_pars_spec 决定要不要估，初值来自包自己的参数表，
    ## 我们传的 a50_sel 只出现在函数签名里。以前它在敏感性表上永远显示
    ## 「相对变化 0.0%」——那不是「结论稳健」，是这一档压根没被施加。
    ## 报一个 0.0% 的敏感性比不报更糟：它会被读成「选择年龄不影响结论」。
    list(key = "M", zh = "自然死亡率 ±50%",
         f = function() list(fit_one(M = P$M * 0.5), fit_one(M = P$M * 1.5))),
    ## Linf ±10% 的 0.0% 是真结论，留着：耗竭率是比值，体重尺度在分子分母约掉，
    ## 只有绝对吨位跟着变。这一条要保留，它不是 bug。
    list(key = "Linf", zh = "渐近体长 ±10%",
         f = function() list(fit_one(Linf = P$Linf * 0.9), fit_one(Linf = P$Linf * 1.1))),
    ## 数据权重不是「设定的噪声」，它是**模型选择**：谁权重大，谁的趋势就当
    ## 结论。这一档把它摆到台面上——指数权重 ×10 与 ÷10，看耗竭率移多少。
    ## 实测这份数据：指数权重从 0.448 一路提到 1e4，末期耗竭率在 0.12–0.36
    ## 之间单调不单调地走（真值 0.127）。移得越多，说明「这个数」越是权重
    ## 的产物，越不该单报一个值。
    list(key = "weights", zh = "数据权重（指数 ×10 / ÷10）",
         f = function() list(
           fit_one(wt = modifyList(WT, list(idx = WT$idx * 10))),
           fit_one(wt = modifyList(WT, list(idx = WT$idx / 10))))),
    ## 补充量关系的陡度由模型估，起点不同落到不同地方 → 这条数据定不住它。
    ## 这里给的是「初值 0.5 与 0.9 两路起跑」，不是「h=0.5 与 h=0.9 两种假设」。
    ## 实测末期 SSB 从 1443 kt 跳到 7685 kt，最优点陡度 0.54 / 0.71。
    list(key = "steepness", zh = "补充量陡度初值 0.5 / 0.9（模型会估）",
         f = function() list(fit_one(steep = 0.5), fit_one(steep = 0.9)))
  )
  for (v in variants) {
    rs <- tryCatch(v$f(), error = function(e) NULL)
    if (is.null(rs)) next
    vals <- numeric(0)
    for (r in rs) if (isTRUE(r$ok) && is.finite(r$depletion)) vals <- c(vals, r$depletion)
    if (length(vals)) {
      sens[[length(sens) + 1]] <- list(key = v$key, zh = v$zh,
                                       values = round(vals, 4),
                                       max_rel_change = round(max(abs(vals - base) / max(abs(base), 1e-12)), 4))
    }
  }
}

usable <- TRUE
why_not <- character(0)
warnings <- character(0)
if (!isTRUE(main$ok)) {
  usable <- FALSE
  why_not <- c(why_not, paste("模型没跑完：", main$error))
} else {
  if (!is.na(main$convergence) && main$convergence != 0) {
    ## 收敛码不能单独当死刑。实测这份数据：nlminb 走满 364 步，目标函数
    ## 从 4.16e5 降到 3500.7（下降 99.2%），只是**末期 Hessian 秩亏**——
    ## 参数强相关（F 序列与补充量偏差、选择性两参数之间），点估计仍然可用，
    ## 不能用的是协方差矩阵与标准误。一刀切成「不可引用」会把一个拟合得
    ## 很好的结果扔掉，还会让人以为「模型没收敛 = 没拟合上」。
    dropped <- is.finite(main$nll) && is.finite(main$nll_start) &&
      main$nll_start > 0 && main$nll <= 0.5 * main$nll_start
    if (main$convergence == 1L && dropped) {
      warnings <- c(warnings, sprintf(
        paste("优化器收敛码 1（singular convergence）：目标函数从 %.4g 降到 %.4g",
              "（下降 %.1f%%），说明模型确实拟合上了。这个码的意思是**末期",
              "Hessian 秩亏**（参数之间强相关），所以点估计可以用、标准误不能用。"),
        main$nll_start, main$nll,
        100 * (1 - main$nll / main$nll_start)))
    } else {
      usable <- FALSE
      why_not <- c(why_not, sprintf("优化器未正常收敛（convergence=%s）：%s",
                                    main$convergence, paste(main$message, collapse = " ")))
    }
  }
  if (is.null(comp_tab)) {
    usable <- FALSE
    why_not <- c(why_not, paste(
      "没有提供年龄组成：SPoRC 装配时会警告「Fleet 1 有渔获没组成」，",
      "选择性只能靠共享/固定成假设曲线，渔获与资源量分不开。给一份 year,age,n 即可。"))
  }
  if (unit_suspect) {
    why_not <- c(why_not, paste("渔获单位可能填错：", unit_note,
                                "请用 SPORC_CATCH_UNIT 指定（t/kt/kg/n）。"))
  }
  ## 绝对口径的量纲护栏。
  ## SPoRC 把指数当**生物量**（srv_idx_type="biom"），单位与 SSB 一样是 kt；
  ## q 固定为 1 只在「指数本来就是吨」时成立。指数比年渔获大两三个数量级时，
  ## 它多半是**尾数**，q=1 会直接把绝对量级推到 1e6。
  ## 实测同一份数据（BS2017SS Pollock 39 年）：
  ##   absolute → SSB 3.08e6 kt、耗竭 0.210、指数对数残差 0.85 → 不可引用
  ##   relative → SSB 2570 kt、耗竭 0.191、残差 0.35 → 可引用
  ## 耗竭率只差 0.02 而吨数差 1200 倍——正是「相对趋势还对、绝对量级全错」
  ## 的样子。这一项如果只警告不拦，用户拿到的就是一个看起来很正常的错数。
  if (identical(index_scale, "absolute") && !is.null(idx_vec)) {
    catch_med_kt <- stats::median(catch_kt, na.rm = TRUE)
    idx_med <- stats::median(idx_vec, na.rm = TRUE)
    if (is.finite(catch_med_kt) && catch_med_kt > 0 && is.finite(idx_med) && idx_med > 0) {
      ratio <- idx_med / catch_med_kt
      if (ratio > 100 || ratio < 0.01) {
        usable <- FALSE
        why_not <- c(why_not, sprintf(
          paste("选了绝对口径（--index-scale absolute，q 固定为 1），但指数的量级",
                "与渔获差 %.0f 倍（指数中位数 %.3g vs 年渔获中位数 %.3g kt）。",
                "SPoRC 把指数当生物量、单位是 kt；这个比值说明它更像个体数",
                "（尾数）而不是吨。此时绝对量级会被放大到 %.0f 倍，耗竭率却",
                "几乎不变——正是「趋势看着对、吨数全错」。若指数确实是个体数，",
                "改用 --index-scale relative（相对 CPUE，q 会估）；若它真是生物量，",
                "请先换算成 kt 再给。"),
          ratio, idx_med, catch_med_kt, ratio))
      }
    }
  }
  ## 指数拟合：模型连「唯一带丰量趋势的序列」都没对上时，SSB 的绝对量与
  ## 耗竭率方向就没有依据。阈值取自实测：对数残差 0.5 ≈ 指数整体差 65%，
  ## 已经足以把耗竭率带偏一倍以上；趋势相关系数 < 0 表示升/降方向相反。
  ix <- main$index_fit
  if (!is.null(ix) && is.finite(ix$log_rmse)) {
    bad_rmse <- ix$log_rmse > 0.5
    bad_trend <- is.finite(ix$trend_gap) && abs(ix$trend_gap) > 0.5
    if (bad_rmse || bad_trend) {
      usable <- FALSE
      why_not <- c(why_not, sprintf(
        paste("指数没被拟合上（对数残差 %.2f、整段趋势差 %.2f 个对数单位、",
              "末点预测/观测 %.2f）：渔获定「拿走多少」、组成定「拿哪些龄」，",
              "都不直接说「剩多少」，丰量趋势全靠这条指数。它没对上，",
              "SSB 的绝对量与耗竭率的升降方向都不能引用。先检查指数单位与",
              "标度（SPORC_SRV_Q=fix 可把可观测率钉住），再看数据权重",
              "（SPORC_WT_IDX / SPORC_WT_COMP）。"),
        ix$log_rmse,
        if (is.finite(ix$trend_gap)) ix$trend_gap else NA_real_,
        if (is.finite(ix$ratio_last)) ix$ratio_last else NA_real_))
    } else if (ix$log_rmse > 0.25) {
      warnings <- c(warnings, sprintf(
        "指数拟合一般（对数残差 %.2f）：SSB 的绝对量级与耗竭率趋势请打折看。",
        ix$log_rmse))
    }
  }
}

headline <- list()
if (isTRUE(main$ok)) {
  headline <- list(
    list(name_zh = "末期产卵群体量 SSB", label_zh = "末期产卵群体量 SSB",
         value = signif(main$ssb_end, 4), unit = "kt"),
    list(name_zh = "末期耗竭率（相对历史最高）", label_zh = "末期耗竭率（相对历史最高）",
         value = signif(main$depletion, 3), unit = ""),
    list(name_zh = "负对数似然 nll", label_zh = "负对数似然 nll",
         value = signif(main$nll, 4), unit = "")
  )
}

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  sporc_version = as.character(packageVersion("SPoRC")),
  source = list(catch = basename(catch_file),
                index = if (is.null(index_file)) NULL else basename(index_file),
                comp = if (is.null(comp_file)) NULL else basename(comp_file)),
  data = list(styr = min(yrs), endyr = max(yrs), n_year = ny,
              n_index = if (is.null(idx_vec)) 0L else sum(!is.na(idx_vec)),
              n_comp_rows = if (is.null(comp_tab)) 0L else nrow(comp_tab),
              nages = nages, minage = minage),
  unit_note = unit_note, unit_suspect = unit_suspect,
  aggregate_note = agg_note,
  assumptions = assumptions,
  ok = isTRUE(main$ok), usable = usable, why_not = as.list(why_not),
  warnings = as.list(warnings),
  seconds = round(main$seconds, 1),
  fit = list(nll = if (isTRUE(main$ok)) main$nll else NULL,
             nll_start = if (isTRUE(main$ok)) main$nll_start else NULL,
             iterations = if (isTRUE(main$ok)) main$iterations else NULL,
             convergence = if (isTRUE(main$ok)) main$convergence else NULL,
             index_fit = if (isTRUE(main$ok)) main$index_fit else NULL,
             ## 耗竭率整条序列（分母＝历史最高 SSB）。回顾性检验按同一年份比较，
             ## 见 fit_one 里的说明。
             dep_series = if (isTRUE(main$ok)) main$dep_series else NULL,
             years = if (isTRUE(main$ok)) main$years else NULL),
  sensitivity = sens, headline = headline,
  note = paste(
    "SPoRC 的 11 个 Setup_Mod_* 里数据只能定 3 个（渔获、渔业指数、调查指数），",
    "选择性形状、补充量关系与数据权重都由本脚本按默认值填 —— 逐条列在 assumptions，",
    "并对选择年龄、M、L∞ 做了 ± 敏感性。usable=false 时这些数不能引用。"))

write_json(payload, file.path(out_dir, "sporc_report.json"), auto_unbox = TRUE,
           digits = 8, pretty = TRUE, na = "null")

cat("\n=== SPoRC（用户数据）===\n")
cat(sprintf("年份 %d–%d（%d 年）｜ 年龄 %d–%d ｜ 指数 %d 点 ｜ 组成 %d 行\n",
            min(yrs), max(yrs), ny, minage, max(age),
            if (is.null(idx_vec)) 0L else sum(!is.na(idx_vec)),
            if (is.null(comp_tab)) 0L else nrow(comp_tab)))
cat(unit_note, "\n")
if (isTRUE(main$ok)) {
  cat(sprintf("用时 %.1f s ｜ nll %.4g ｜ convergence %s\n",
              main$seconds, main$nll, main$convergence))
  cat(sprintf("末期 SSB %.4g kt ｜ 耗竭率 %.3f\n", main$ssb_end, main$depletion))
  if (!is.null(main$index_fit) && is.finite(main$index_fit$log_rmse)) {
    ix <- main$index_fit
    cat(sprintf("指数拟合 对数残差 %.2f ｜ 整段趋势差 %.2f ｜ 末点预测/观测 %.2f\n",
                ix$log_rmse,
                if (is.finite(ix$trend_gap)) ix$trend_gap else NA_real_,
                if (is.finite(ix$ratio_last)) ix$ratio_last else NA_real_))
  }
  for (s in sens) cat(sprintf("敏感性 %-22s 相对变化 %.1f%%（%s）\n", s$zh,
                              s$max_rel_change * 100, paste(s$values, collapse = " / ")))
} else {
  cat("拟合失败：", main$error, "\n")
}
cat(sprintf("可用性：%s\n", if (usable) "可以引用" else "不可引用"))
for (w in why_not) cat("  -", w, "\n")
for (w in warnings) cat("  !", w, "\n")
cat("产物：", file.path(out_dir, "sporc_report.json"), "\n")
