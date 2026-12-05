#!/usr/bin/env Rscript
# Rceattle 用户数据入口（单物种模式 msmMode=0）
#
# 用法：
#   Rscript run_rceattle_from_csv.R <catch.csv> <out_dir> [index.csv|none] [comp.csv|none]
#
# catch.csv : year, catch            （必需；单位由 RCEATTLE_CATCH_UNIT 指定，默认 t）
# index.csv : year, index[, fleet]   （可选；丰度指数，q 会被估计）
# comp.csv  : year, age, n           （可选；年龄组成。给了它选择性才能估，
#                                      不给就只能固定选择性 —— 见报告 usable 字段）
#
# 生物学参数走环境变量，缺省即「假设」并在报告的 assumptions 里逐条登记：
#   RCEATTLE_NAGES（默认 20） RCEATTLE_LINF（60） RCEATTLE_K（0.25） RCEATTLE_T0（0）
#   RCEATTLE_WA（1e-5） RCEATTLE_WB（3） RCEATTLE_M（0.2）
#   RCEATTLE_A50_MAT（0.4×nages） RCEATTLE_A50_SEL（0.35×nages）
#   RCEATTLE_SIGMAR（0.7） RCEATTLE_CATCH_UNIT（t）
#
# 为什么必须区分「有组成 / 没组成」：
#   实测（BS2017SS Pollock 单物种化，1541 条 39 年）：只有总渔获 + 一个指数时，
#   选择性若自由估计（非参数 12 参数），模型与 39 个 log_F、39 个 rec_dev 不可辨识，
#   max_gradient 3.67、log_F(1980) 顶在上界 10（等价 F=22026），数字-at-age 触 0.001 地板。
#   改用 2 参数 logistic 选择性 + 体长组成后，同一份数据 max_gradient 降到 1.1e-3、目标函数
#   从 11005 降到 -16.8 —— 差别不在「跑不跑得动」，而在「这份数据能不能分辨它自己」。
#
# 单位陷阱：渔获单位必须与体重单位一致。脚本按 kg 重算体重，渔获按 CATCH_UNIT 换算，
#   并在报告里给出「隐含渔获个数」——数量级离谱就说明单位填错了（实测把吨当条数，
#   会让 R0 差三个数量级，而模型不会报错，只是把数字压到地板上）。

for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(Rceattle)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) {
  cat("用法: Rscript run_rceattle_from_csv.R <catch.csv> <out_dir> [index.csv|none] [comp.csv|none]\n")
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
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

## 命令行开关统一落到环境变量：后面所有 env_num()/def() 不必各写一遍，
## 而 assumptions 里的 source 会自动从 default 变成 user —— 报告就是在说这件事。
.kv_map <- c(linf = "RCEATTLE_LINF", k = "RCEATTLE_K", t0 = "RCEATTLE_T0",
             wa = "RCEATTLE_WA", wb = "RCEATTLE_WB", m = "RCEATTLE_M",
             a50_mat = "RCEATTLE_A50_MAT", a50_sel = "RCEATTLE_A50_SEL",
             nages = "RCEATTLE_NAGES", unit = "RCEATTLE_CATCH_UNIT",
             sigma_r = "RCEATTLE_SIGMAR", comp_n = "RCEATTLE_COMP_N",
             index_scale = "RCEATTLE_INDEX_SCALE",
             sr_fun = "RCEATTLE_SRR_FUN", steepness = "RCEATTLE_STEEPNESS")
for (.k in names(.kv_map)) {
  if (!is.null(kv[[.k]])) do.call(Sys.setenv, setNames(list(as.character(kv[[.k]])), .kv_map[[.k]]))
}
rm(.k, .kv_map)

env_num <- function(name, default) {
  v <- Sys.getenv(name, "")
  if (nzchar(v)) as.numeric(v) else default
}

## ---------------------------------------------------------------- 读表
rd <- function(f) {
  d <- read.csv(f, stringsAsFactors = FALSE, check.names = FALSE,
                fileEncoding = "UTF-8-BOM")
  names(d) <- tolower(trimws(names(d)))
  d
}
pick <- function(d, cands, what, required = TRUE) {
  for (c in cands) if (c %in% names(d)) return(d[[c]])
  if (required) stop(sprintf("%s 里找不到列 %s（可用列：%s）",
                             what, paste(cands, collapse = "/"),
                             paste(names(d), collapse = ",")))
  NULL
}

cat_d <- rd(catch_file)
yr <- as.integer(pick(cat_d, c("year", "yr", "年份"), "渔获表"))
cat_ch <- as.numeric(pick(cat_d, c("catch", "catch_t", "landings", "yield", "渔获", "渔获量"),
                          "渔获表"))
ok <- is.finite(yr) & is.finite(cat_ch) & cat_ch >= 0
yr <- yr[ok]; cat_ch <- cat_ch[ok]
if (!length(yr)) stop("渔获表没有可用行")
sort_i <- order(yr); yr <- yr[sort_i]; cat_ch <- cat_ch[sort_i]
## 同一年多行 = 年龄别渔获。按年求和才是这份渔业的总渔获；直接按行当序列，
## 模型会看到「1990 年」出现 12 次，把它当成 12 条独立记录。
agg_note <- ""
if (anyDuplicated(yr)) {
  n_before <- length(yr)
  s_by <- tapply(cat_ch, yr, sum)
  yr <- as.integer(names(s_by)); cat_ch <- as.numeric(s_by)
  agg_note <- sprintf("渔获表同一年多行，已按年求和（%d 行 → %d 年）。",
                      n_before, length(yr))
}
styr <- min(yr); endyr <- max(yr)

idx_d <- NULL
if (!is.null(index_file)) {
  idx_d <- rd(index_file)
  iyr <- as.integer(pick(idx_d, c("year", "yr", "年份"), "指数表"))
  iob <- as.numeric(pick(idx_d, c("index", "obs", "abundance", "cpue", "指数", "丰度"),
                         "指数表"))
  ik <- is.finite(iyr) & is.finite(iob) & iob > 0
  idx_d <- data.frame(year = iyr[ik], index = iob[ik])
  idx_d <- idx_d[order(idx_d$year), ]
  if (!nrow(idx_d)) idx_d <- NULL
}

cmp_d <- NULL
if (!is.null(comp_file)) {
  cmp_d <- rd(comp_file)
  cyr <- as.integer(pick(cmp_d, c("year", "yr", "年份"), "组成表"))
  cag <- as.integer(pick(cmp_d, c("age", "年龄"), "组成表"))
  cnn <- as.numeric(pick(cmp_d, c("n", "count", "number", "catch", "sample", "数量", "尾数"),
                         "组成表"))
  cok <- is.finite(cyr) & is.finite(cag) & is.finite(cnn) & cnn >= 0
  cmp_d <- data.frame(year = cyr[cok], age = cag[cok], n = cnn[cok])
  if (!nrow(cmp_d)) cmp_d <- NULL
}

## ---------------------------------------------------------------- 假设
n_comp_eff <- env_num("RCEATTLE_COMP_N", 200)
nages_u <- env_num("RCEATTLE_NAGES", NA)
age_obs <- if (!is.null(cmp_d)) sort(unique(cmp_d$age)) else NULL
if (is.na(nages_u)) nages_u <- if (!is.null(age_obs)) length(age_obs) else 20L
minage <- if (!is.null(age_obs)) min(age_obs) else 1L
nages <- max(1L, as.integer(round(nages_u)))
if (!is.null(age_obs) && max(age_obs) - minage + 1 > nages) {
  nages <- as.integer(max(age_obs) - minage + 1)
}
age <- seq(minage, length.out = nages)
nlengths <- nages

P <- list(
  Linf = env_num("RCEATTLE_LINF", 60),
  K = env_num("RCEATTLE_K", 0.25),
  t0 = env_num("RCEATTLE_T0", 0),
  wa = env_num("RCEATTLE_WA", 1e-5),
  wb = env_num("RCEATTLE_WB", 3),
  M = env_num("RCEATTLE_M", 0.2),
  a50_mat = env_num("RCEATTLE_A50_MAT", 0.4 * nages),
  a50_sel = env_num("RCEATTLE_A50_SEL", 0.35 * nages),
  sigmaR = env_num("RCEATTLE_SIGMAR", 0.7),
  unit = Sys.getenv("RCEATTLE_CATCH_UNIT", "t")
)
def <- function(key, val) if (nzchar(Sys.getenv(key, ""))) "user" else "default"

assumptions <- list(
  list(key = "Linf", zh = "渐近体长 L∞（cm）", value = P$Linf, source = def("RCEATTLE_LINF", P$Linf)),
  list(key = "K", zh = "生长系数 K（/年）", value = P$K, source = def("RCEATTLE_K", P$K)),
  list(key = "t0", zh = "理论零龄 t0（年）", value = P$t0, source = def("RCEATTLE_T0", P$t0)),
  list(key = "wa", zh = "体重-体长系数 a（W=a·L^b，L 用 cm、W 用 kg）", value = P$wa, source = def("RCEATTLE_WA", P$wa)),
  list(key = "wb", zh = "体重-体长指数 b", value = P$wb, source = def("RCEATTLE_WB", P$wb)),
  list(key = "M", zh = "自然死亡率 M（常数）", value = P$M, source = def("RCEATTLE_M", P$M)),
  list(key = "a50_mat", zh = "50% 成熟年龄", value = P$a50_mat, source = def("RCEATTLE_A50_MAT", P$a50_mat)),
  list(key = "a50_sel", zh = "50% 选择年龄（logistic）", value = P$a50_sel, source = def("RCEATTLE_A50_SEL", P$a50_sel)),
  list(key = "sigmaR", zh = "补充量对数标准差", value = P$sigmaR, source = def("RCEATTLE_SIGMAR", P$sigmaR)),
  list(key = "nages", zh = "年龄组数", value = nages, source = if (is.na(nages_u)) "default" else "user"),
  list(key = "catch_unit", zh = "渔获单位", value = P$unit, source = def("RCEATTLE_CATCH_UNIT", P$unit))
)

## ---------------------------------------------------------------- 单位换算
## Rceattle 是**两套单位**，照它的官方示例 BS2017SS 抄：
##   · catch_data$Catch    —— 吨（t）。1979 年 pollock = 935714，即 93.6 万吨；
##   · weight 表（Wt）      —— kg。Age1=0.0132、Age3=0.218；
##   · B0 / SSB / biomass   —— 也是**吨**。官方 B0 = 1.027e7、SB0 = 1.512e6，
##     白令海 pollock 未捕生物量约一千万吨，按千吨读就是一百亿吨——不可能。
##     （早先这里写成「千吨」，于是报告把 SSB 标成 kt，整体小了 1000 倍。）
## 渔获和生物量不能换成 kg：早先这层把渔获按 kg 传，凭空大 1000 倍，
## 模型只能把 40 年的 F 全顶到上界（log_F=10，即 F=22030）去「一年把鱼捕光」，
## 诊断报「36 年 log_F 贴界」——那不是数据定不住，是量纲错了一位。
unit_fac_t <- switch(tolower(trimws(P$unit)),
                     "t" = 1, "ton" = 1, "tonne" = 1, "吨" = 1,
                     "kt" = 1000, "千吨" = 1000,
                     "kg" = 1e-3, "公斤" = 1e-3,
                     "n" = NA_real_, "ind" = NA_real_, "条" = NA_real_,
                     1)
L_at_age <- P$Linf * (1 - exp(-P$K * (age - P$t0)))
W_at_age <- P$wa * L_at_age^P$wb
mean_w <- mean(W_at_age)

if (is.na(unit_fac_t)) {
  catch_t <- cat_ch * mean_w / 1000   # 用户给的是「条数」：尾 × kg/尾 ÷ 1000 = 吨
} else {
  catch_t <- cat_ch * unit_fac_t
}
## 标定开关只为排查保留，默认 1：查出量纲问题时能一键缩放验证，不必改代码。
catch_t <- catch_t * env_num("RCEATTLE_CATCH_SCALE", 1)
implied_n <- sum(catch_t * 1000 / mean_w)
unit_note <- sprintf(
  "渔获按「%s」解释，总渔获 %.3g t；平均体重 %.3g kg → 隐含渔获约 %.3g 个个体。",
  P$unit, sum(catch_t), mean_w, implied_n)
unit_suspect <- (implied_n < 1e3) || (implied_n > 1e15)

## ---------------------------------------------------------------- 指数的尺度
## Rceattle 的调查渔具没有「相对指数」这个概念：index_data$Observation 被当作
## **绝对丰度**，而 catchability 由 fleet_control 的 Catchability 决定。
## 官方 BS2017SS 的调查渔具是 Catchability=0（也就是 q 固定为 1），因为那份
## Observation 就是拖网估计的绝对尾数（2.9e6 量级，与 R0=1e10 同一数量级）。
##
## 用户给的多半是相对 CPUE（几百到几千）。若照抄 q=1，模型必须把 R0 缩到
## 指数那个量级才配得上指数，可渔获是按吨给的、折成尾数比它大三个数量级——
## 于是只能「每年把鱼捕光」：log_F 整段顶在上界（F=exp(10)）、末期耗竭率算成 0.000、
## zero_n_penalty 一直响。看着像模型不行，实际是「指数没告诉它尺度，它也不许自己学」。
##
## 所以这里把 q 放开估（Catchability=1），初值只按量级给：中位渔获尾数 ≈ 中位指数/q。
## 这一步不是「调到通过」，是把「指数是相对还是绝对」这件事交给数据自己定——
## 若用户的指数本来就是绝对的，q 会估到 1 附近。
est_q <- !is.null(idx_d) &&
  tolower(trimws(Sys.getenv("RCEATTLE_INDEX_SCALE", "absolute"))) %in%
    c("relative", "rel", "cpue", "相对", "相对cpue")
med_catch_n <- stats::median(catch_t * 1000 / mean_w)
q_init <- if (est_q && is.finite(med_catch_n) && med_catch_n > 0) {
  max(1e-12, stats::median(idx_d$index) / med_catch_n)
} else 1
q_note <- if (!is.null(idx_d)) {
  sprintf(paste0("指数中位数 %.4g，中位渔获约 %.4g 尾 → q 初值 %.3g。",
                 if (est_q) "指数按**相对 CPUE**处理，q 放开估（绝对指数会估到 q≈1）"
                 else "指数按**绝对丰度**处理，q 固定为 1（官方 BS2017SS 的约定）"), 
          stats::median(idx_d$index), med_catch_n, q_init)
} else "没有指数表，不涉及可捕系数。"
## 追加到 assumptions（这一项要等 q 的初值算出来才写得了）
assumptions <- c(assumptions, list(list(
  key = "index_q", zh = "指数可捕系数 q",
  value = if (est_q) sprintf("估计（初值 %.3g）", q_init) else 1,
  source = if (est_q) "user" else "default")))

## ---------------------------------------------------------------- 构造 data_list
na_ <- sprintf("Age%d", age)
make_dl <- function(a50_sel = P$a50_sel, M = P$M, Linf = P$Linf,
                    a50_mat = P$a50_mat) {
  L <- Linf * (1 - exp(-P$K * (age - P$t0)))
  W <- P$wa * L^P$wb

  wt <- data.frame(Wt_name = "stock", Wt_index = 1L, Species = 1L, Sex = 0L,
                   Year = styr:endyr, stringsAsFactors = FALSE)
  for (i in seq_along(age)) wt[[na_[i]]] <- W[i]

  mt <- data.frame(Species = 1L, stringsAsFactors = FALSE)
  matv <- 1 / (1 + exp(-0.9 * (age - a50_mat)))
  for (i in seq_along(age)) mt[[na_[i]]] <- round(matv[i], 6)

  m1 <- data.frame(Species = 1L, Sex = 0L, stringsAsFactors = FALSE)
  for (i in seq_along(age)) m1[[na_[i]]] <- M

  sr <- data.frame(Species = 1L, stringsAsFactors = FALSE)
  for (i in seq_along(age)) sr[[na_[i]]] <- 0.5

  ae <- data.frame(Species = 1L, True_age = age, stringsAsFactors = FALSE)
  for (i in seq_along(age)) for (j in seq_along(age)) {
    ae[[sprintf("Obs_age%d", age[j])]] <- as.numeric(age[i] == age[j])
  }

  lmax <- max(L) * 1.15
  lb <- seq(lmax / nlengths, lmax, length.out = nlengths)
  wbin <- (max(lb) - min(lb)) / max(1, nlengths - 1) / 2
  A <- outer(L, lb, function(a, b) as.numeric(abs(a - b) < wbin))
  rs <- rowSums(A); rs[rs == 0] <- 1
  A <- A / rs
  atm <- data.frame(Age_transition_name = "stock", Age_transition_index = 1L,
                    Species = 1L, Sex = 0L, Age = age, stringsAsFactors = FALSE)
  for (j in seq_along(lb)) atm[[sprintf("Length%d", j)]] <- A[, j]

  ## 渔具：1 个渔业渔具；有指数再加 1 个调查渔具
  fl <- c("fishery", if (!is.null(idx_d)) "survey")
  ftype <- c(1L, rep(2L, length(fl) - 1))
  tpl_f <- BS_tpl_fleet(type = 1L)
  tpl_s <- BS_tpl_fleet(type = 2L)
  fc <- do.call(rbind, lapply(seq_along(fl), function(i) {
    r <- if (ftype[i] == 1L) tpl_f else tpl_s
    r$Fleet_name <- fl[i]; r$Fleet_code <- i; r$Fleet_type <- ftype[i]
    r$Species <- 1L; r$Month <- 0; r$Selectivity_index <- i
    ## 有组成数据的渔具才能估选择性；没有的（比如调查）只能固定成假设曲线，
    ## 否则 data_check 直接拒收：「estimated Selectivity but no comp_data」。
    r$Selectivity <- if (ftype[i] == 1L && !is.null(cmp_d)) 1L else "Fixed"
    ## 调查渔具的 q：模板行带的是 Catchability=0（q 固定为 1，官方示例的指数就是
    ## 绝对尾数）。用户给的相对 CPUE 照抄这个，尺度就锁死了，见上面「指数的尺度」。
    ## Catchability=1 + Catchability_prior_sd=0 是官方 EIT_Pollock 那一行的写法：
    ## 估、但不加先验（先验 sd=0 表示不约束）。
    if (ftype[i] == 2L && !is.null(idx_d)) {
      r$Catchability <- if (est_q) 1L else 0L
      r$Catchability_init <- q_init
      r$Catchability_prior_sd <- 0
    }
    r$N_sel_bins <- NA
    r$Sel_curve_pen1 <- NA; r$Sel_curve_pen2 <- NA
    r$Time_varying_sel <- 0; r$Time_varying_sel_sd <- 0
    r
  }))

  cdf <- data.frame(Fleet_name = "fishery", Fleet_code = 1L, Species = 1L,
                    Year = yr, Month = 0, Catch = catch_t,
                    Log_sd = 0.05, stringsAsFactors = FALSE)
  idf <- NULL
  if (!is.null(idx_d)) {
    idf <- data.frame(Fleet_name = "survey", Fleet_code = 2L, Species = 1L,
                      Year = idx_d$year, Month = 0, Observation = idx_d$index,
                      Log_sd = 0.2, stringsAsFactors = FALSE)
  }

  cd_ <- NULL
  if (!is.null(cmp_d)) {
    ## 年龄组成 -> 宽表；每行归一
    yrs <- sort(unique(cmp_d$year))
    cd_ <- do.call(rbind, lapply(yrs, function(y) {
      sub <- cmp_d[cmp_d$year == y, ]
      v <- numeric(nages)
      for (k in seq_len(nrow(sub))) {
        j <- match(sub$age[k], age)
        if (!is.na(j)) v[j] <- v[j] + sub$n[k]
      }
      s <- sum(v); if (s > 0) v <- v / s
      ## Sample_size 是组成数据的「有效样本量」，决定它在似然里的话语权；
      ## 不能用 sum(n) —— 那是原始计数（实测 8e4 量级），会把目标函数放大 400 倍。
      out <- data.frame(Fleet_name = "fishery", Fleet_code = 1L, Species = 1L,
                        Sex = 0L, Age0_Length1 = 0L, Year = y, Month = 0,
                        Sample_size = n_comp_eff, stringsAsFactors = FALSE)
      for (j in seq_along(age)) out[[sprintf("Comp_%d", j)]] <- v[j]
      out
    }))
  }

  sel <- 1 / (1 + exp(-1.2 * (age - a50_sel)))
  es <- do.call(rbind, lapply(seq_along(fl), function(i) {
    o <- data.frame(Fleet_name = fl[i], Fleet_code = i, Species = 1L, Sex = 0L,
                    Year = styr:endyr, stringsAsFactors = FALSE)
    for (j in seq_along(age)) o[[sprintf("Comp_%d", j)]] <- sel[j]
    o
  }))

  build_data(
    nspp = 1L, spnames = "stock", nsex = 1L, styr = styr, endyr = endyr,
    projyr = endyr + 10, minage = minage, nages = nages, nlengths = nlengths,
    spawn_month = 0, other_food = 0,
    fleet_control = fc, catch_data = cdf, index_data = idf, comp_data = cd_,
    emp_sel = es, weight = wt, maturity = mt, M1_base = m1, sex_ratio = sr,
    age_error = ae, age_trans_matrix = atm,
    pop_wt_index = 1L, ssb_wt_index = 1L, pop_age_transition_index = 1L,
    Cindex = 1L, sigma_rec = P$sigmaR,
    ## numbers-at-age 的下限。默认 0.001 会让老龄组触底并触发 zero_n_penalty
    ## （「拟合的是被截断的模型」）；放到 1e-8 后模型不必靠地板代表「几乎没有」。
    minNByage = rep(env_num("RCEATTLE_MIN_N", 1e-8), 1L))
}

## 渔具行的模板：从包内数据借一份完整列结构，避免逐列手写 33 个字段
BS_local <- local({
  e <- new.env()
  data("BS2017SS", package = "Rceattle", envir = e)
  e$BS2017SS$fleet_control
})
BS_tpl_fleet <- function(type) {
  BS_local[BS_local$Fleet_type == type, , drop = FALSE][1, ]
}

fit_one <- function(d) {
  t0 <- Sys.time()
  ## niter 是分阶段拟合的轮数。5 轮时模型从「R0 初值」起步，若这份数据的
  ## 渔获量级比初值大几个数量级，5 轮内尺度还没放大到位，F 会整段顶在上界
  ## （实测 F=22030=exp(10)），表现为「36 年 log_F 贴界」。放大到 30 轮再判。
  ## initMode：默认 NonEquilibrium(2) 从「每年龄一个 init_dev」起步，若渔获
  ## 量级比初值大几个数量级，第一轮就能把 F 推到上界、种群打崩，之后回不来。
  ## FishedNonEquilibriumScaled(4) 按渔获尺度定初始 N，正是为这种情形准备的。
  ## 补充-补充关系。build_srr 的 srr_fun 编码：0=mean（平均补充）、2=Beverton-Holt、
  ## 4=Ricker。默认 0 是「补充量取历史平均」，它不承认「亲鱼少 → 补充少」，
  ## 于是在长年高渔获的序列上把衰退压平：同一份模拟数据（真值 BH h=0.7、
  ## 末期耗竭 0.127）用 mean 报 0.288。结构假设选错不会报错，只会让结论偏。
  ## srr_est_mode=1（Estimated）时 srr_prior 是 **steepness 的初值**，不是固定值。
  sr_args <- list(srr_fun = as.integer(env_num("RCEATTLE_SRR_FUN", 0)))
  if (sr_args$srr_fun %in% c(2L, 4L)) {
    ## est_mode：1=Estimated（srr_prior 当 steepness 初值）、3=BetaPrior
    ## （srr_prior 当 prior 均值，需要 sd < sqrt(h(1-h))）。
    ## 实测 1 在这份数据上报 NA/NaN gradient——BH 的 alpha/beta 由 h 反解，
    ## h 跑到边界就会出 NaN。3 把 h 约束在 (0,1) 内，梯度不会炸。
    sr_args$srr_est_mode <- as.integer(env_num("RCEATTLE_SRR_EST_MODE", 3))
    sr_args$srr_prior <- env_num("RCEATTLE_STEEPNESS", 0.7)
    if (sr_args$srr_est_mode == 3L) {
      sr_args$srr_prior_sd <- env_num("RCEATTLE_STEEPNESS_SD", 0.2)
    }
  }
  f <- try(fit_mod(data_list = d, msmMode = 0, estimateMode = 0,
                   initMode = Sys.getenv("RCEATTLE_INITMODE", "FishedNonEquilibrium"),
                   niter = as.integer(env_num("RCEATTLE_NITER", 60)),
                   recFun = do.call(build_srr, sr_args),
                   quiet_data_check = TRUE,
                   fit_control = fit_control(getsd = FALSE,
                                             getJointPrecision = FALSE,
                                             verbose = 0)),
           silent = TRUE)
  secs <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
  if (inherits(f, "try-error")) {
    return(list(ok = FALSE, error = substr(as.character(f)[1], 1, 400), seconds = secs))
  }
  dep <- as.numeric(f$quantities$ssb_depletion)
  ssb <- as.numeric(f$quantities$ssb)
  ## 取哪一年当作「末期」，是这一层最容易错的地方。
  ## Rceattle 的 ssb / depletion / F 序列覆盖 styr..**projyr**，而 projyr =
  ## endyr + 10（模型必需的 10 年投影）。tail(x, 1) 拿到的是 2030 年那一格：
  ## 那一年没有渔获，F 恒为 0，SSB 在「不捕」的假设下回升——于是报告上写着
  ## 「末期 F = 0、耗竭率 0.507」，而最后一年真正有数据的是 2020：
  ## F 估到 0.4 上下、耗竭 0.127。两个数差 4 倍，看着像模型估错，其实是取错年份。
  i_end <- endyr - styr + 1
  if (!is.finite(i_end) || i_end < 1 || i_end > length(ssb)) i_end <- length(ssb)
  list(ok = TRUE, seconds = secs,
       objective = f$opt$objective,
       max_gradient = f$opt$max_gradient,
       n_par = length(f$opt$par),
       # 模型到底吃进了多少行渔获。40 行 vs 0 行，是「这份数据没信息」和
       # 「这份数据没进去」的分界线；不写进报告就只能靠猜。
       n_catch_rows = if (is.null(d$catch_data)) 0L else nrow(d$catch_data),
       n_catch_na = if (is.null(d$catch_data)) 0L else sum(is.na(d$catch_data$Catch)),
       catch_t_sum = if (is.null(d$catch_data)) NA_real_ else sum(d$catch_data$Catch, na.rm = TRUE),
       years_observed = c(styr, endyr),
       years_projected = c(endyr + 1, endyr + 10),
       dep_end = dep[i_end], dep_min = min(dep[seq_len(i_end)]),
       ssb_end = ssb[i_end],
       ssb_max = max(ssb[seq_len(i_end)]),
       status = paste(attr(f$convergence, "status"), collapse = "/"),
       checks = f$convergence$checks,
       F_end = tryCatch(as.numeric(f$quantities$F_spp)[i_end], error = function(e) NA_real_),
       fit = f)
}

main <- fit_one(make_dl())

## 排查用：RCEATTLE_DEBUG=1 时把数量对象的名字与 F 序列打到 stdout。
## 「F 贴界」到底是「F 真的被估成 0」还是「F 那一列根本没进优化」，
## 只有把序列打出来才分得清。
if (nzchar(Sys.getenv("RCEATTLE_DEBUG")) && isTRUE(main$ok)) {
  cat("QUANT:", paste(names(main$fit$quantities), collapse = " | "), "\n")
  cat("FSEQ:", paste(signif(as.numeric(main$fit$quantities$F_spp), 4), collapse = ","), "\n")
  cat("CATCHOBS:", paste(signif(as.numeric(main$fit$data_list$catch_data$Catch), 4), collapse = ","), "\n")
  cat("B0:", signif(as.numeric(main$fit$quantities$B0), 4),
      "avgR:", signif(as.numeric(main$fit$quantities$avg_R), 4),
      "SSBhead:", paste(signif(head(as.numeric(main$fit$quantities$ssb), 5), 4), collapse=","), "\n")
}

## ---------------------------------------------------------------- 敏感性
sens <- list()
if (isTRUE(main$ok)) {
  base_dep <- main$dep_end
  variants <- list(
    list(key = "a50_sel", zh = "50% 选择年龄 ±30%",
         d = function() list(make_dl(a50_sel = P$a50_sel * 0.7),
                             make_dl(a50_sel = P$a50_sel * 1.3))),
    list(key = "M", zh = "自然死亡率 ±50%",
         d = function() list(make_dl(M = P$M * 0.5),
                             make_dl(M = P$M * 1.5))),
    list(key = "Linf", zh = "渐近体长 ±10%",
         d = function() list(make_dl(Linf = P$Linf * 0.9),
                             make_dl(Linf = P$Linf * 1.1)))
  )
  for (v in variants) {
    ds <- tryCatch(v$d(), error = function(e) NULL)
    if (is.null(ds)) next
    vals <- numeric(0)
    for (d in ds) {
      r <- fit_one(d)
      if (isTRUE(r$ok)) vals <- c(vals, r$dep_end)
    }
    if (length(vals)) {
      rel <- max(abs(vals - base_dep) / max(abs(base_dep), 1e-12))
      sens[[length(sens) + 1]] <- list(key = v$key, zh = v$zh,
                                       values = round(vals, 4),
                                       max_rel_change = round(rel, 4))
    }
  }
}

## ---------------------------------------------------------------- 可用性裁决
usable <- TRUE
why_not <- character(0)
if (!isTRUE(main$ok)) {
  usable <- FALSE
  why_not <- c(why_not, paste("模型没跑完：", main$error))
} else {
  if (grepl("FAIL", main$status)) {
    usable <- FALSE
    why_not <- c(why_not, sprintf(
      "收敛诊断 FAIL（max_gradient=%.3g）：这不是「解偏了多少」，是「没找到解」。",
      main$max_gradient))
  }
  chk <- main$checks
  if (!is.null(chk)) {
    for (nm in names(chk)) {
      if (identical(chk[[nm]]$severity, "WARN") || identical(chk[[nm]]$severity, "FAIL")) {
        if (nm == "zero_n_penalty") {
          usable <- FALSE
          why_not <- c(why_not, paste(
            "数字-at-age 触到 0.001 地板：拟合的是被截断的模型，不是指定的模型。",
            "补年龄组成（comp.csv）通常能让它消失 —— 实测用 BS2017SS Pollock 单物种化数据，",
            "无组成时 excursion=0.0125，改用组成 + 2 参数 logistic 选择性后消失并收敛。"))
        } else if (nm == "parameters_on_bounds") {
          usable <- FALSE
          why_not <- c(why_not, sprintf(
            "有参数贴在上界/下界（%s）：那一年的捕捞强度不是估出来的，是被边界顶住的。",
            chk[[nm]]$message))
        }
      }
    }
  }
  if (is.null(cmp_d)) {
    usable <- FALSE
    why_not <- c(why_not, paste(
      "没有提供年龄组成：选择性只能固定成假设曲线，同期渔获与资源量分不开。",
      "给一份 year,age,n 的组成表，选择性才能估。"))
  }
  if (unit_suspect) {
    why_not <- c(why_not, paste(
      "渔获单位可能填错：", unit_note, "请用 RCEATTLE_CATCH_UNIT 指定（t/kt/kg/n）。"))
  }
}

headline <- list()
if (isTRUE(main$ok)) {
  headline <- list(
    list(name_zh = "末期产卵群体量 SSB", label_zh = "末期产卵群体量 SSB",
         value = signif(main$ssb_end, 4), unit = "t"),
    list(name_zh = "末期耗竭率（相对历史最高）", label_zh = "末期耗竭率（相对历史最高）",
         value = signif(main$dep_end, 3), unit = ""),
    list(name_zh = "历史最低耗竭率", label_zh = "历史最低耗竭率",
         value = signif(main$dep_min, 3), unit = ""),
    list(name_zh = "末期捕捞死亡 F", label_zh = "末期捕捞死亡 F",
         value = signif(main$F_end, 3), unit = "/年")
  )
}

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  rceattle_version = as.character(packageVersion("Rceattle")),
  source = list(catch = basename(catch_file),
                index = if (is.null(index_file)) NULL else basename(index_file),
                comp = if (is.null(comp_file)) NULL else basename(comp_file)),
  data = list(styr = styr, endyr = endyr, n_year = length(yr),
              n_index = if (is.null(idx_d)) 0L else nrow(idx_d),
              n_comp_rows = if (is.null(cmp_d)) 0L else nrow(cmp_d),
              nages = nages, minage = minage),
  unit_note = unit_note,
  index_q_note = q_note,
  unit_suspect = unit_suspect,
  aggregate_note = agg_note,
  assumptions = assumptions,
  ok = isTRUE(main$ok),
  usable = usable,
  why_not = as.list(why_not),
  seconds = round(main$seconds, 1),
  fit = list(objective = if (isTRUE(main$ok)) main$objective else NULL,
             max_gradient = if (isTRUE(main$ok)) main$max_gradient else NULL,
             n_par = if (isTRUE(main$ok)) main$n_par else NULL,
             n_catch_rows = if (isTRUE(main$ok)) main$n_catch_rows else NULL,
             catch_t_sum = if (isTRUE(main$ok)) main$catch_t_sum else NULL,
             status = if (isTRUE(main$ok)) main$status else NULL),
  sensitivity = sens,
  headline = headline,
  note = paste(
    "Rceattle 是评估模型，这份结果没有真值可对，所以能查的只有「收敛 + 量级 + 可解释」。",
    "usable=false 时里面的数不能引用 —— 它不是「偏了百分之几」，是「这份数据分辨不出这个模型」。")
)

write_json(payload, file.path(out_dir, "rceattle_report.json"),
           auto_unbox = TRUE, digits = 8, pretty = TRUE, na = "null")

cat("\n=== Rceattle（用户数据）===\n")
cat(sprintf("年份 %d–%d（%d 年）｜ 年龄 %d–%d ｜ 指数 %d 点 ｜ 组成 %d 行\n",
            styr, endyr, length(yr), minage, max(age),
            if (is.null(idx_d)) 0L else nrow(idx_d),
            if (is.null(cmp_d)) 0L else nrow(cmp_d)))
cat(unit_note, "\n")
if (isTRUE(main$ok)) {
  cat(sprintf("用时 %.1f s ｜ 参数 %d ｜ 目标函数 %.2f ｜ max_gradient %.3g ｜ 诊断 %s\n",
              main$seconds, main$n_par, main$objective, main$max_gradient, main$status))
  cat(sprintf("末期 SSB %.4g t ｜ 耗竭率 %.3f（历史最低 %.3f）｜ F %.3f\n",
              main$ssb_end, main$dep_end, main$dep_min, main$F_end))
  for (s in sens) {
    cat(sprintf("敏感性 %-22s 相对变化 %.1f%%（%s）\n", s$zh,
                s$max_rel_change * 100, paste(s$values, collapse = " / ")))
  }
} else {
  cat("拟合失败：", main$error, "\n")
}
cat(sprintf("可用性：%s\n", if (usable) "可以引用" else "不可引用"))
for (w in why_not) cat("  -", w, "\n")
cat("产物：", file.path(out_dir, "rceattle_report.json"), "\n")
