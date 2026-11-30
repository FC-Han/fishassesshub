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

d <- read.csv(in_csv, stringsAsFactors = FALSE)
need <- c("year", "catch", "index_rel", "se_input")
miss <- setdiff(need, names(d))
if (length(miss)) stop("input.csv 缺列: ", paste(miss, collapse = ", "))
d <- d[order(d$year), ]
if (any(is.na(d$catch)) || any(is.na(d$index_rel))) stop("catch/index 有 NA")

t0 <- Sys.time()
set.seed(seed)
## build_jabba 要的是**两列**结构，不是向量：它内部用 catch[, 1] 取年份、catch[, 2] 取数值
## （实测报错 "Error in catch[, 1] : incorrect number of dimensions" 就是这个）。
## se 的行列数必须与 cpue 完全一致，否则报 ncol/nrow 不匹配。
## 另注意 JABBA 把 se 当 **CV** 用（源码里 se2 = se^2），不是对数标准差；
## 本场景生成指数时用的是 lognormal sd 0.15，两者差 0.15 vs sqrt(log(1.15^2))=0.149——
## 量级上无区别，但概念不同，写进 json 说明。
catch_df <- data.frame(year = d$year, catch = d$catch)
cpue_df  <- data.frame(year = d$year, cpue = d$index_rel)
se_df    <- data.frame(year = d$year, se = d$se_input)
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
