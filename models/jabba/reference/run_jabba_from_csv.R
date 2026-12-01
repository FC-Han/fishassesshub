## JABBA：从 CSV 读「渔获 + CPUE」并出一份可核对的 key_quantities
## ---------------------------------------------------------------------------
## 为什么单独写一个入口：models/jabba/reference/run_jabba_example.R 是「官方示例复现」，
## 写死了 pol.sim。要拿 JABBA 吃自己的数据（本轮是 ss3sim 造的真值场景），
## 必须有一个吃 CSV 的入口。这个脚本就是它，逻辑与示例脚本同一套（不调先验、只用默认）。
##
## 用法：
##   Rscript run_jabba_from_csv.R <input.csv> <out_dir> [--seed 1] [--model Schaefer]
##   input.csv 列：year, catch, index_rel, se_input
##
## 纪律：
##   - 不拿真值调先验。r.prior 用 JABBA 默认 c(0.2, 0.5)，K.prior = NULL。
##   - JSON 只写 ASCII（GBK locale 下 jsonlite 写中文会坏）。
##   - 产物不含时间戳，否则「两次跑一样」无法判定。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages({
  library(JABBA)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) stop("用法: Rscript run_jabba_from_csv.R <input.csv> <out_dir>")
in_csv <- args[[1]]
out_dir <- args[[2]]
get_opt <- function(name, default) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[1]) else default
}
seed <- as.integer(get_opt("seed", "1"))
model_type <- get_opt("model", "Schaefer")

dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

d <- read.csv(in_csv, stringsAsFactors = FALSE, check.names = FALSE, fileEncoding = "UTF-8-BOM")
pick <- function(df, cands) {
  nm <- tolower(trimws(names(df)))
  hit <- which(nm %in% cands)
  if (!length(hit)) {
    for (c in cands) { hit <- grep(paste0("^", c, "([^a-z]|$)"), nm); if (length(hit)) break }
  }
  if (length(hit)) names(df)[hit[1]] else NA_character_
}
c_year  <- pick(d, c("year", "年份", "年", "yr"))
c_catch <- pick(d, c("catch", "渔获", "渔获量", "产量", "catch_t"))
if (is.na(c_year) || is.na(c_catch)) {
  stop("渔获表缺列：需要 year/年份 与 catch/渔获。现有列：", paste(names(d), collapse = ", "))
}
catch_df <- data.frame(
  year  = suppressWarnings(as.numeric(gsub("[^0-9.-]", "", as.character(d[[c_year]])))),
  catch = suppressWarnings(as.numeric(gsub("[^0-9.,-]", "", as.character(d[[c_catch]]))))
)
catch_df$catch <- as.numeric(gsub(",", "", as.character(d[[c_catch]])))
catch_df <- catch_df[is.finite(catch_df$year) & is.finite(catch_df$catch), ]
if (nrow(catch_df) < 5) stop("渔获可用年份只有 ", nrow(catch_df), " 个，JABBA 至少要 5 年")

## ---- 指数：--index 指向另一份文件，或渔获表里自带 index/cpue 列 -------------
index_path <- get_opt("index", "")
if (nzchar(index_path)) {
  idx <- read.csv(index_path, stringsAsFactors = FALSE, check.names = FALSE, fileEncoding = "UTF-8-BOM")
  c_iy <- pick(idx, c("year", "年份", "年", "yr"))
  c_iv <- pick(idx, c("index", "cpue", "指数", "abundance", "value", "观测值"))
  c_is <- pick(idx, c("se", "cv", "std", "标准误"))
  if (is.na(c_iy) || is.na(c_iv)) {
    stop("指数表缺列：需要 year/年份 与 index/cpue。现有列：", paste(names(idx), collapse = ", "))
  }
  index_df <- data.frame(
    year  = suppressWarnings(as.numeric(as.character(idx[[c_iy]]))),
    index = suppressWarnings(as.numeric(gsub(",", "", as.character(idx[[c_iv]]))))
  )
  index_df$se <- if (!is.na(c_is)) suppressWarnings(as.numeric(idx[[c_is]])) else NA_real_
  index_df <- index_df[is.finite(index_df$year) & is.finite(index_df$index) & index_df$index > 0, ]
} else {
  c_self <- pick(d, c("index_rel", "index", "cpue", "指数"))
  if (is.na(c_self)) {
    stop("JABBA 需要丰度指数（CPUE/调查指数）才能把渔获序列锚定到生物量水平。",
         "请用 --index <index.csv> 提供，或在渔获表里加一列 index。",
         "只有渔获时请改用 cmsy（只要渔获 + r 先验）。")
  }
  index_df <- data.frame(
    year  = catch_df$year,
    index = suppressWarnings(as.numeric(gsub(",", "", as.character(d[[c_self]])))),
    se = NA_real_
  )
  index_df <- index_df[is.finite(index_df$index) & index_df$index > 0, ]
}

## 按年份对齐：模型要求 cpue 与 se 行数、行序完全一致
d <- merge(catch_df, index_df, by = "year")
d <- d[order(d$year), ]
if (nrow(d) < 5) {
  stop("渔获与指数按年份取交集后只剩 ", nrow(d), " 年，JABBA 至少要 5 年。",
       "两份表的年份可能没对上，请先核对。")
}
## se 缺省：JABBA 把 se 当 CV 用（源码 se2 = se^2）。没有观测误差时给 0.2 是
## 常见的保守设定，但这会直接决定指数权重，所以必须记进报告。
se_assumed <- FALSE
if (all(is.na(d$se))) { d$se <- 0.2; se_assumed <- TRUE }
d$se[is.na(d$se)] <- 0.2

n_used <- nrow(d)
year_range <- range(d$year)

t0 <- Sys.time()
set.seed(seed)
## build_jabba 要的是**两列**结构，不是向量：它内部用 catch[, 1] 取年份、catch[, 2] 取数值
## （实测报错 "Error in catch[, 1] : incorrect number of dimensions" 就是这个）。
## se 的行列数必须与 cpue 完全一致，否则报 ncol/nrow 不匹配。
## 另注意 JABBA 把 se 当 **CV** 用（源码里 se2 = se^2），不是对数标准差；
## 本场景生成指数时用的是 lognormal sd 0.15，两者差 0.15 vs sqrt(log(1.15^2))=0.149——
## 量级上无区别，但概念不同，写进 json 说明。
catch_df <- data.frame(year = d$year, catch = d$catch)
cpue_df  <- data.frame(year = d$year, cpue = d$index)
se_df    <- data.frame(year = d$year, se = d$se)
jb <- build_jabba(
  catch = catch_df, cpue = cpue_df, se = se_df,
  assessment = "csv_input", scenario = "csv_input",
  model.type = model_type,
  r.prior = c(0.2, 0.5), K.prior = NULL,
  Plim = 0.1, psi.prior = c(0.9, 0.25),
  sigma.est = TRUE, sigma.proc = TRUE,
  projection = FALSE, verbose = FALSE
)
fit <- fit_jabba(jb, ni = 8000, nt = 2, nb = 2000,
                 save.trj = TRUE, save.jabba = FALSE, output.dir = out_dir)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

par_med <- function(nm) {
  if (is.null(fit$pars) || !nm %in% rownames(fit$pars)) return(NULL)
  as.numeric(fit$pars[nm, "Median"])
}
# refpts 是**列存**的 data.frame：列 = k/bmsy/fmsy/msy，行 = quant（"hat" 与 "logse"）。
# 实测踩过：按「行名是量名」去取，四个量全是 NULL，JSON 里变成 {}——
# 看起来像「JABBA 不给参考点」，其实是我取错方向。
ref <- function(nm) {
  rp <- fit$refpts
  if (is.null(rp) || !nm %in% names(rp)) return(NULL)
  hit <- rp[[nm]][rp$quant == "hat"]
  if (!length(hit)) return(NULL)
  as.numeric(hit[1])
}

## timeseries 是三维数组：[年, c(mu,lci,uci), c(B,F,BBmsy,FFmsy,BB0,procB,SPt)]
ts <- fit$timeseries
yrs <- as.integer(dimnames(ts)[[1]])
last <- length(yrs)
b_last   <- as.numeric(ts[last, 1, "B"])
bbmsy_last <- as.numeric(ts[last, 1, "BBmsy"])
bb0_last   <- as.numeric(ts[last, 1, "BB0"])
f_last   <- as.numeric(ts[last, 1, "F"])
ffmsy_last <- as.numeric(ts[last, 1, "FFmsy"])
## 区间：timeseries 的第二个维度是 c(mu, lci, uci)。
## 只报点估计会让「1.43 和 0.98」看起来是确定的两个不同结论，
## 而它们可能只是同一条分布上的两个抽样。
ci <- function(var) {
  v <- try(as.numeric(c(ts[last, 2, var], ts[last, 3, var])), silent = TRUE)
  if (inherits(v, "try-error") || length(v) != 2 || anyNA(v)) c(NA_real_, NA_real_) else v
}
bbmsy_ci <- ci("BBmsy"); ffmsy_ci <- ci("FFmsy"); bb0_ci <- ci("BB0")

k_est <- par_med("K"); r_est <- par_med("r"); q_est <- par_med("q")
msy_est <- ref("msy"); bmsy_est <- ref("bmsy"); fmsy_est <- ref("fmsy")

out <- list(
  model = "JABBA",
  jabba_version = as.character(packageVersion("JABBA")),
  model_type = model_type,
  seed = seed,
  n_year = nrow(d),
  year_first = min(d$year),
  year_last = max(d$year),
  K = k_est, r = r_est, q = q_est, psi = par_med("psi"),
  MSY = msy_est, Bmsy = bmsy_est, Fmsy = fmsy_est,
  Bmsy_over_K = if (!is.null(bmsy_est) && !is.null(k_est)) bmsy_est / k_est else NULL,
  MSY_over_K = if (!is.null(msy_est) && !is.null(k_est)) msy_est / k_est else NULL,
  B_last = b_last, F_last = f_last,
  B_Bmsy_last = bbmsy_last, F_Fmsy_last = ffmsy_last, B_B0_last = bb0_last,
  ## 结论量单独声明：上层据此展示，不必从一长串键里猜哪些是「结果」。
  ## 顺序按读者关心的先后排，不按变量在代码里出现的顺序。
  headline = Filter(Negate(is.null), list(
    list(label = "B/Bmsy", label_zh = "状态比值 B/Bmsy（末年）", value = bbmsy_last,
         lo = bbmsy_ci[1], hi = bbmsy_ci[2]),
    list(label = "F/Fmsy", label_zh = "捕捞压力 F/Fmsy（末年）", value = ffmsy_last,
         lo = ffmsy_ci[1], hi = ffmsy_ci[2]),
    list(label = "B/B0", label_zh = "相对原始生物量 B/B0（末年）", value = bb0_last,
         lo = bb0_ci[1], hi = bb0_ci[2]),
    list(label = "MSY", label_zh = "最大可持续产量 MSY", value = msy_est),
    list(label = "Bmsy", label_zh = "Bmsy", value = bmsy_est),
    list(label = "K", label_zh = "环境容纳量 K", value = k_est),
    list(label = "r", label_zh = "内禀增长率 r", value = r_est)
  )),
  input = list(
    catch_file = basename(in_csv),
    index_file = if (nzchar(index_path)) basename(index_path) else NA_character_,
    n_year_used = n_used,
    year_range = year_range,
    ## 指数观测误差是假设出来的还是用户给的，直接决定指数权重，必须写明
    se_assumed_cv = se_assumed,
    se_cv_used = if (se_assumed) 0.2 else "user-provided"
  ),
  elapsed_sec = round(elapsed, 1)
)
write_json(out, file.path(out_dir, "key_quantities.json"),
           auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

## 逐年轨迹单独出 CSV：回收检验要看的是「整条曲线对不对」，不只是末年
write.csv(
  data.frame(year = yrs,
             B = as.numeric(ts[, 1, "B"]),
             BBmsy = as.numeric(ts[, 1, "BBmsy"]),
             BB0 = as.numeric(ts[, 1, "BB0"]),
             F = as.numeric(ts[, 1, "F"])),
  file.path(out_dir, "timeseries.csv"), row.names = FALSE
)
cat("jabba ok:", round(elapsed, 1), "s  K =", format(k_est, digits = 6),
    " MSY =", format(msy_est, digits = 6), "\n")
