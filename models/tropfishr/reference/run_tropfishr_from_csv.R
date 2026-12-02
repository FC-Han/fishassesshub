#!/usr/bin/env Rscript
## TropFishR：吃**用户自己的体长频率表**
## ---------------------------------------------------------------------------
## 用法：
##   Rscript run_tropfishr_from_csv.R <length_freq.csv> <out_dir> \
##           [--unit=cm] [--bin-width=2] [--linf-max=1.6x最大体长] [--seasonal]
##           [--fast] [--stock=USER]
##
## length_freq.csv（长表，一行一个「年 × 体长档」）：
##   year, length, count         必需
##   length 是体长（不是体长组编号）；count 是该档的个体数（尾数或比例都行，
##   比例会被自动还原——ELEFAN 只用到相对形状）
##
## 为什么单独一个入口：
##   官方 run_tropfishr_example.R 跑的是包内 synLFQ4（课程数据集，真值写在帮助
##   文档里）。用户手里是渔获体长频率报表。这一层只做**装配**：把长表装成
##   lfq 对象（定期体长档 × 样本），生长参数与 Z 全部交给 TropFishR。
##
## 三条纪律，都是本库核验时量出来的（见 models/tropfishr/validation.yaml）：
##   1) **不报 F**。Z 从下降支能回收（真值 1.0 上实测 0.975），但把 Z 拆成
##      M 与 F 要一条经验式 + 一个水温；没有实测水温时 M 会偏 +30% 量级，
##      F 跟着偏 −38%。这个错不会报错，只会给出一个看着正常的 F。所以只报 Z，
##      拆分的活留给有水温与年龄数据的人。
##   2) **Linf 与 K 单独不可识别**。ELEFAN 的响应面沿 phi' = log10(K)+log10(Linf)
##      的脊线是平的，换网格就换终点。所以主报 phi'，Linf/K 附带并标出是否贴边界。
##   3) **设置必须写进结论**。同一个 seed 下 popSize/maxiter 从 (40,60) 降到
##      (20,30)，phi' 的相对误差从 2.5% 变到 8.7%。报告里记下档位。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(TropFishR); library(GA); library(jsonlite)
})
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!grepl("^--", args)]
if (length(pos) < 2) {
  stop("用法: Rscript run_tropfishr_from_csv.R <length_freq.csv> <out_dir> [--unit=cm] [--bin-width=2]")
}
in_csv  <- pos[[1]]
out_dir <- pos[[2]]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
report_path <- file.path(out_dir, "tropfishr_report.json")

opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[[1]]) else default
}
opt_num <- function(name, default = NA_real_) {
  v <- opt(name); if (is.null(v) || !nzchar(v)) return(default)
  suppressWarnings(as.numeric(v))
}
flag <- function(name) any(args == paste0("--", name))
fast <- flag("fast")
seasonal <- flag("seasonal")
stock <- opt("stock", "USER")
unit <- opt("unit", "")
pop <- if (fast) 20 else 30
iter <- if (fast) 30 else 50

fail <- function(msg, extra = list()) {
  write(toJSON(c(list(model = "TropFishR", ok = FALSE, error = msg), extra),
               auto_unbox = TRUE, pretty = TRUE, na = "null"), report_path)
  cat("TropFishR 运行失败：", msg, "\n")
  quit(status = 1, save = "no")
}

## ---- 1) 读表：列名认中英文 ------------------------------------------------
d <- try(read.csv(in_csv, stringsAsFactors = FALSE, check.names = FALSE,
                  fileEncoding = "UTF-8-BOM"), silent = TRUE)
if (inherits(d, "try-error")) {
  fail(sprintf("读不了 %s：%s", basename(in_csv), conditionMessage(attr(d, "condition"))))
}
names(d) <- tolower(trimws(names(d)))
pick <- function(cands, what, required = TRUE) {
  hit <- which(names(d) %in% cands)
  if (!length(hit)) {
    if (!required) return(NULL)
    fail(sprintf(paste0("表里找不到%s列（认得的写法：%s）。表头实际是：%s"),
                 what, paste(cands, collapse = " / "), paste(names(d), collapse = ", ")))
  }
  d[[hit[[1]]]]
}
year <- suppressWarnings(as.numeric(pick(c("year", "yr", "年份", "年", "年度"), "年份")))
len  <- suppressWarnings(as.numeric(pick(c("length", "len", "length_mm", "length_cm",
                                           "size", "体长", "叉长", "肛长"), "体长")))
cnt  <- suppressWarnings(as.numeric(pick(c("count", "counts", "n", "number", "freq",
                                           "frequency", "尾数", "数量", "频数"),
                                         "计数", required = FALSE)))
if (is.null(cnt)) cnt <- rep(1, length(len))     # 一行一条记录的表也接受

ok_row <- is.finite(year) & is.finite(len) & is.finite(cnt) & len > 0 & cnt >= 0
dropped <- sum(!ok_row)
year <- year[ok_row]; len <- len[ok_row]; cnt <- cnt[ok_row]
if (!length(len)) fail("筛掉空值后没有一行可用数据（year / length / count 三列都是必需）")

## 取样单元：有月份/日期就用它，否则按年。
## 为什么必须支持月份：ELEFAN 靠**模态随时间的位移**估生长，时间间隔进目标函数。
## 实测同一份 synLFQ4（25 个月度样本）：按「年-月」装，phi'=1.5887（真值 1.6021）；
## 把同样的 25 个样本标成 25 个不同的年份（间隔被放大 12 倍），phi' 掉到 1.1069。
## 数据一个字没改，只是把月份丢了。月份列是免费的精度，不接住等于自己毁数据。
mon <- pick(c("month", "mon", "月份", "月"), "月份", required = FALSE)
mon <- if (is.null(mon)) rep(7, length(len)) else suppressWarnings(as.numeric(mon))
mon[!is.finite(mon) | mon < 1 | mon > 12] <- 7
has_month <- !is.null(d$month) || !is.null(d$mon) ||
  any(names(d) %in% c("月份", "月"))

samp_key <- if (has_month) {
  sprintf("%d-%02d", as.integer(year), as.integer(mon))
} else {
  as.character(as.integer(year))
}
samples <- sort(unique(samp_key))
years <- sort(unique(year))
if (length(samples) < 3) {
  fail(sprintf(paste0("只有 %d 个取样单元。ELEFAN 靠体长分布的模态随时间的位移识别生长，",
                      "单次或两次取样没有位移可追，估出来的是网格边界而不是参数。",
                      "至少给 3 个（建议 5 个以上）同一网具、同一季节的样本。"),
               length(samples)))
}

## ---- 2) 装成 lfq：体长档必须等距 -----------------------------------------
bw <- opt_num("bin-width", NA_real_)
if (is.na(bw) || bw <= 0) {
  dif <- diff(sort(unique(len)))
  bw <- if (length(dif)) stats::median(dif) else 1
}
bw <- as.numeric(bw)
lo <- floor(min(len) / bw) * bw
hi <- ceiling(max(len) / bw) * bw
if (hi <= lo) hi <- lo + bw
breaks <- seq(lo, hi, by = bw)
if (length(breaks) < 5) {
  fail(sprintf(paste0("等距分档后只有 %d 个体长档（范围 %.1f–%.1f，档宽 %g）。",
                      "ELEFAN 至少要 5 档才有曲线可追；档宽可以调小一点（--bin-width）。"),
               length(breaks) - 1, min(len), max(len), bw))
}
mids <- breaks[-length(breaks)] + bw / 2
bidx <- cut(len, breaks, labels = FALSE, right = FALSE)
bidx[is.na(bidx)] <- length(mids)                   # 落在最右端点的那一尾归末档

catch <- matrix(0, nrow = length(mids), ncol = length(samples),
                dimnames = list(as.character(mids), samples))
for (i in seq_along(len)) {
  j <- match(samp_key[i], samples)
  catch[bidx[i], j] <- catch[bidx[i], j] + cnt[i]
}
# 只保留有数据的取样单元（整列 0 会让 lfqRestructure 的 MA 平滑跨空档）
keep <- colSums(catch) > 0
catch <- catch[, keep, drop = FALSE]
samples <- samples[keep]
sample_dates <- if (has_month) {
  as.Date(paste0(samples, "-15"))
} else {
  as.Date(paste0(samples, "-07-01"))
}
# 比例型输入还原成计数：ELEFAN 只用相对形状，但全表都很小（<1e-3）时
# 响应面数值上会退化，乘一个常数不改变结论。
if (max(catch) < 1e-3) catch <- catch * 1e6

lfq <- list(
  midLengths = mids,
  dates = sample_dates,
  catch = catch,
  Lmin = min(breaks), Lmax = max(breaks),
  interval = bw,
  class = "lfq"
)

## ---- 3) 生长参数：ELEFAN_GA，网格按数据定 ---------------------------------
# 网格下界不能取「最大观测体长」：体长频率里总有几尾量到 Linf 以上的个体
# （测量误差、极端个体）。实测 synLFQ4 最大观测 91.5 而真值 Linf=80，
# 硬把下界设成 91.5，等于把正确答案关在门外——GA 只好在 [91.5, 146] 里
# 找，phi' 从 1.60 掉到 1.10，且不贴边界、看起来一切正常。
# 所以下界放宽到 0.7× 最大观测体长，上界 1.6×；要改就 --linf-min/--linf-max。
max_obs <- max(mids)
linf_min <- opt_num("linf-min", max_obs * 0.7)
linf_max <- opt_num("linf-max", max_obs * 1.6)
if (!is.finite(linf_max) || linf_max <= linf_min) {
  linf_max <- max(max_obs * 1.6, linf_min * 1.2)
}
if (!is.finite(linf_min) || linf_min <= 0) linf_min <- max_obs * 0.7
GRID <- list(Linf = c(linf_min, linf_max), K = c(0.05, 1.5), t_anchor = c(0, 1))
at_bound <- function(v, rng, tol = 1e-6) {
  !is.na(v) && (abs(v - rng[1]) < tol || abs(v - rng[2]) < tol)
}
phi <- function(Linf, K) log10(Linf) + log10(K)

d_rs <- try(lfqRestructure(lfq, MA = 11, addl.sqrt = TRUE), silent = TRUE)
if (inherits(d_rs, "try-error")) {
  fail(sprintf(paste0("lfqRestructure 失败：%s。多半是年份间断太多或某年只有一档体长。"),
               conditionMessage(attr(d_rs, "condition"))))
}

t0 <- Sys.time()
g <- try(ELEFAN_GA(
  d_rs,
  low_par = list(Linf = GRID$Linf[1], K = GRID$K[1], t_anchor = GRID$t_anchor[1]),
  up_par  = list(Linf = GRID$Linf[2], K = GRID$K[2], t_anchor = GRID$t_anchor[2]),
  seasonalised = seasonal, popSize = pop, maxiter = iter,
  MA = 11, seed = 1, plot = FALSE, monitor = FALSE
), silent = TRUE)
ga_secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)
if (inherits(g, "try-error")) {
  fail(sprintf("ELEFAN_GA 失败：%s", conditionMessage(attr(g, "condition"))))
}
p <- unlist(g$par)
Linf <- unname(p["Linf"]); K <- unname(p["K"]); t_anchor <- unname(p["t_anchor"])
phi_v <- phi(Linf, K)
bound <- list(Linf = at_bound(Linf, GRID$Linf), K = at_bound(K, GRID$K),
              t_anchor = at_bound(t_anchor, GRID$t_anchor))

## ---- 4) 总死亡 Z：只从下降支，且不拆 M/F ----------------------------------
# catchCurve 要的是「按体长聚合」的分布。用户数据若跨很多年且努力量在变，
# 这个聚合本身就是个假设——所以结论里写明「假设各年捕捞强度相当」。
z_res <- local({
  obj <- g
  obj$catch <- setNames(as.numeric(rowSums(g$catch)), as.character(g$midLengths))
  zz <- try(catchCurve(obj, catch_columns = NA, plot = FALSE, auto = TRUE,
                       cumulative = FALSE), silent = TRUE)
  if (inherits(zz, "try-error")) {
    return(list(ok = FALSE, error = conditionMessage(attr(zz, "condition"))))
  }
  list(ok = TRUE, Z = unname(zz$Z), Z_se = unname(zz$se),
       r_squared = if (!is.null(zz$linear_mod)) unname(summary(zz$linear_mod)$r.squared) else NA_real_,
       n_points = if (!is.null(zz$linear_mod)) nrow(zz$linear_mod$model) else NA_integer_,
       reg_range = if (!is.null(zz$reg_int)) as.integer(zz$reg_int) else NULL)
})

## ---- 5) 报告 -------------------------------------------------------------
notes <- c(
  paste0("主报 phi' = ", sprintf("%.4f", phi_v),
         "：Linf 与 K 单独不可识别（响应面沿 phi' 脊线是平的），换网格会换终点。"),
  paste0("GA 设置：popSize=", pop, ", maxiter=", iter, ", seed=1",
         if (fast) "（--fast 档，结论与默认档可差数个百分点）" else ""),
  "不报 F：把 Z 拆成 M 与 F 需要实测水温与年龄结构；缺了会让 F 偏 −38% 量级而不报错。"
)
if (any(unlist(bound))) {
  notes <- c(notes, paste0(
    "有参数贴在搜索边界上（",
    paste(c("Linf", "K", "t_anchor")[unlist(bound)], collapse = "、"),
    "）——这时它说的是「网格到这里为止」，不是「鱼长到这么大」。"))
}
if (isTRUE(z_res$ok)) {
  notes <- c(notes, "Z 由各年体长分布**聚合**后从下降支估得，前提是各年捕捞强度大体相当。")
}

hl <- list(
  list(label = "phi'（可识别的那一个）", label_zh = "phi'", value = round(phi_v, 4),
       unit = "log10(K)+log10(Linf)"),
  list(label = "Linf", value = round(Linf, 2), unit = if (nzchar(unit)) unit else "同输入单位"),
  list(label = "K", value = round(K, 4), unit = "1/yr"),
  list(label = "t_anchor", value = round(t_anchor, 3), unit = "0–1（年内的时点）")
)
if (isTRUE(z_res$ok)) {
  hl <- append(hl, list(list(label = "Z（下降支）", value = round(z_res$Z, 3), unit = "1/yr")))
}

report <- list(
  model = "TropFishR (ELEFAN_GA)",
  ok = TRUE,
  stock = stock,
  engine = list(TropFishR = as.character(packageVersion("TropFishR")),
                GA = as.character(packageVersion("GA"))),
  elapsed_sec = ga_secs,
  input = list(
    file = basename(in_csv), n_rows = length(len), dropped_rows = dropped,
    n_samples = length(samples), year_range = c(min(years), max(years)),
    sample_unit = if (has_month) "year-month" else "year",
    n_classes = length(mids), length_range = c(min(breaks), max(breaks)),
    bin_width = bw, unit = if (nzchar(unit)) unit else "user"
  ),
  settings = list(algorithm = "ELEFAN_GA", seasonalised = seasonal,
                  popSize = pop, maxiter = iter, seed = 1, MA = 11,
                  grid = GRID),
  growth = list(phi_prime = round(phi_v, 4), Linf = round(Linf, 2), K = round(K, 4),
                t_anchor = round(t_anchor, 3), at_boundary = bound),
  mortality = if (isTRUE(z_res$ok)) list(
    Z = round(z_res$Z, 3), Z_se = round(z_res$Z_se, 3),
    r_squared = round(z_res$r_squared, 3), n_points = z_res$n_points,
    reg_range = z_res$reg_range,
    method = "catchCurve(auto=TRUE) on 聚集体长分布") else list(ok = FALSE, error = z_res$error),
  not_reported = list(
    F = "Z 拆 M/F 需要实测水温；没有温度时 M 的经验式估计偏 +30% 量级，F 跟着偏 −38%，且不报错。",
    status = "体长频率只能给生长与死亡，给不出 B/Bmsy 这类相对参考点的量。"
  ),
  caveats = notes,
  headline = hl
)
write(toJSON(report, auto_unbox = TRUE, pretty = TRUE, na = "null"), report_path)
cat(sprintf("TropFishR %.1f s | %d 个样本 × %d 档 | phi'=%.4f | Linf=%.1f K=%.3f%s\n",
            ga_secs, length(samples), length(mids), phi_v, Linf, K,
            if (any(unlist(bound))) "（有参数贴边界）" else ""))
cat("报告:", report_path, "\n")
