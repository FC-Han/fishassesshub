#!/usr/bin/env Rscript
## MLZ：吃**用户自己的逐年平均体长序列**
## ---------------------------------------------------------------------------
## 用法：
##   Rscript run_mlz_from_csv.R <length.csv> <out_dir> \
##       --linf=44 --k=0.35 --t0=-0.5 --m=0.42 [--lc=22] [--unit=cm] [--cpue=列名]
##   Linf / Lc 与表的体长同单位（表 mm 就填 mm），内部统一折到 mm。
##
## CSV 列（列名容错见下方 pick()）：
##   year          年份
##   mean_length   当年平均体长（单位由 --unit 定，默认 cm）
##   sample_size   当年样本量（可不给：不给则各年等权，报告里会标明）
##   cpue          单位努力量渔获（可不给；给了才能跑 MLCR 变体）
##
## 为什么这个入口值得单独写：
##   MLZ 要的不是体长频率矩阵，而是**逐年平均体长**——很多渔业报表只有这个
##   （一条「年份 + 平均体长 + 样品数」的表）。LBB/LBSPR 都吃不了这种数据，
##   所以以前这份数据在本库里无路可走。
##
## 为什么 Linf/K/t0/M 必须用户给：
##   MLZ 用生长方程把平均体长换算成总死亡率 Z，公式里 Linf 与 K 是分母，
##   M 决定能不能从 Z 得到 F。这几个量估不出来（一条平均体长序列里同时反解
##   生长与死亡是不适定的），也不该由我们填默认值——填了之后报告上的
##   F/M 就是「用假设值堆出来的」，而数字本身看不出这一点。
##
## 与官方示例的差别只有一处：官方 MuttonSnapper 没有 M，所以只能报 Z；
## 这里只要用户给了 --m，就能报 F = Z − M 与 F/M，且明确标注 F 依赖给定 M。

for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(MLZ)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!startsWith(args, "--")]
if (length(pos) < 2) {
  cat("用法：Rscript run_mlz_from_csv.R <length.csv> <out_dir> [--linf= --k= --t0= --m= --lc=]\n")
  quit(status = 2)
}
in_csv <- normalizePath(pos[1], mustWork = FALSE)
out_dir <- pos[2]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
report_path <- file.path(out_dir, "mlz_report.json")

## 失败也要留报告：上层只看到「退出码 1」，真正的原因必须留在磁盘上
fail <- function(msg, extra = list()) {
  write_json(c(list(model = "MLZ", ok = FALSE, error = msg), extra), report_path,
             auto_unbox = TRUE, pretty = TRUE, na = "null")
  cat(msg, "\n")
  quit(status = 1)
}

opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (!length(hit)) return(default)
  sub(paste0("^--", name, "="), "", hit[length(hit)])
}
fopt <- function(name) {
  v <- opt(name)
  if (is.null(v) || v == "") return(NA_real_)
  suppressWarnings(as.numeric(v))
}

if (!file.exists(in_csv)) fail(paste("输入文件不存在:", in_csv))

## ---- 1) 读表 ---------------------------------------------------------------
d <- try(read.csv(in_csv, check.names = FALSE, stringsAsFactors = FALSE,
                  fileEncoding = "UTF-8-BOM"), silent = TRUE)
if (inherits(d, "try-error")) fail(paste("读不了 CSV:", as.character(d)[1]))

pick <- function(cands) {
  nm <- tolower(trimws(names(d)))
  for (c in cands) if (c %in% nm) return(names(d)[match(c, nm)])
  for (c in cands) {
    hit <- grep(paste0("^", c, "([^a-z]|$)"), nm)
    if (length(hit)) return(names(d)[hit[1]])
  }
  NULL
}
cy <- pick(c("year", "yr", "年份", "年"))
cl <- pick(c("mean_length", "meanlen", "mean_len", "ml", "length", "平均体长", "体长"))
cs <- pick(c("sample_size", "ss", "n", "number", "样本量", "样品数"))
cp <- opt("cpue")
if (is.null(cp)) cp <- pick(c("cpue", "wpue", "npue", "单位努力量", "cpue指数"))
if (is.null(cy) || is.null(cl)) {
  fail(paste("认不出年份列或平均体长列。当前表头：", paste(names(d), collapse = ", ")),
       list(header = names(d)))
}

year <- suppressWarnings(as.integer(d[[cy]]))
ml <- suppressWarnings(as.numeric(d[[cl]]))
keep <- is.finite(year) & is.finite(ml) & ml > 0 & year > 0
if (!any(keep)) fail("没有可用记录：年份需为正整数、平均体长需为正数")
year <- year[keep]; ml <- ml[keep]
ss <- if (!is.null(cs)) suppressWarnings(as.numeric(d[[cs]]))[keep] else rep(NA_real_, length(year))
cpue <- if (!is.null(cp)) suppressWarnings(as.numeric(d[[cp]]))[keep] else rep(NA_real_, length(year))
ord <- order(year)
year <- year[ord]; ml <- ml[ord]; ss <- ss[ord]; cpue <- cpue[ord]
if (anyDuplicated(year)) fail(paste("年份有重复：", paste(year[duplicated(year)], collapse = ",")))

unit <- tolower(opt("unit", "cm"))
if (!unit %in% c("cm", "mm")) fail(paste("--unit 只能是 cm 或 mm，收到", unit))
scale <- if (unit == "cm") 10 else 1        # 内部统一 mm

linf <- fopt("linf"); k <- fopt("k"); t0 <- fopt("t0"); m <- fopt("m"); lc <- fopt("lc")
need <- c(linf = linf, k = k, t0 = t0)
miss <- names(need)[!is.finite(need)]
if (length(miss)) {
  fail(paste0("缺必需参数：", paste0("--", miss, collapse = " "),
              "\n      理由：MLZ 用生长方程把平均体长换成 Z，Linf 与 K 是公式里的分母；",
              "t0 参与同一方程。这三个估不出来，也不该由本脚本填默认值——",
              "填了之后报告上的 F/M 就是「用假设值堆出来的」，而数字本身看不出这一点。\n",
              "      没把握时可用 fishbase_fishlife 先查同种参数（Loo / K / M / Lm）。"),
       list(need = c("linf", "k", "t0")))
}
if (isTRUE(linf <= 0) || isTRUE(k <= 0)) fail("Linf 与 K 必须为正")

## ---- 2) 装配 MLZ_data ------------------------------------------------------
D <- new("MLZ_data")
D@Stock <- opt("stock", "USER")
D@Year <- year
D@MeanLength <- ml * scale
D@vbLinf <- linf * scale
D@vbK <- k
D@vbt0 <- t0
D@length.units <- "mm"
if (is.finite(lc)) D@Lc <- lc * scale
if (is.finite(m)) D@M <- m
if (any(is.finite(ss))) D@ss <- ss
## MLCR 的 WPUE 路径要把「单位努力量渔获」换算回生物量，换算里用到体长-体重
## 关系的指数 b（W = a·L^b）。包内示例的 MLZ_data 自带 lwb，用户自建的对象
## 默认是空向量——空向量进去的症状是
##   Error when reading the variable: 'b'. Please check data and parameters.
## 与我们给的数据毫无关系，所以这里显式处理：给了就用，没给按等速生长取 3，
## 并在报告里记成 lwb_assumed，而不是悄悄用一个数。
lwb <- fopt("lwb")
lwb_assumed <- NA_real_
if (any(is.finite(cpue))) {
  if (!is.finite(lwb)) {
    lwb <- 3.0
    lwb_assumed <- 3.0
    cat("[warn] 未给 --lwb，MLCR 的体长-体重指数按等速生长取 b=3；报告里记为 lwb_assumed\n")
  }
  D@lwb <- lwb
}
if (any(is.finite(cpue))) D@CPUE <- cpue

if (isTRUE(max(ml * scale) >= linf * scale)) {
  cat("[warn] 有年份的平均体长 >= Linf，多半是 Linf 给小了；MLZ 不会因此报错\n")
}

## ---- 3) 三个变体 -----------------------------------------------------------
run_case <- function(tag, expr) {
  t0_ <- Sys.time()
  fit <- try(eval(expr), silent = TRUE)
  secs <- round(as.numeric(difftime(Sys.time(), t0_, units = "secs")), 2)
  if (inherits(fit, "try-error")) {
    return(list(case = tag, ok = FALSE, error = as.character(fit)[1], seconds = secs))
  }
  s <- summary(fit)$Estimates
  zrows <- grep("^Z(\\[[0-9]+\\])?$", rownames(s))
  list(
    case = tag, ok = TRUE, seconds = secs,
    model = summary(fit)$Model,
    n_changepoint = fit@n.changepoint,
    negLL = unname(fit@negLL),
    Z = setNames(as.list(s[zrows, "Estimate"]), rownames(s)[zrows]),
    Z_se = setNames(as.list(s[zrows, "Std. Error"]), rownames(s)[zrows]),
    changepoint_year = if ("yearZ[1]" %in% rownames(s)) unname(s["yearZ[1]", "Estimate"]) else NULL
  )
}

ml0 <- run_case("ML_ncp0", quote(ML(D, ncp = 0, figure = FALSE)))
ml1 <- run_case("ML_ncp1", quote(ML(D, ncp = 1, figure = FALSE)))
mlcr <- if (any(is.finite(cpue))) {
  run_case("MLCR_ncp1", quote(MLCR(D, ncp = 1, CPUE.type = "WPUE", figure = FALSE)))
} else NULL

## ---- 4) F = Z − M（只有用户给了 M 才算） -----------------------------------
M_given <- is.finite(m)
f_of <- function(case) {
  if (!isTRUE(case$ok) || !M_given) return(NULL)
  lapply(case$Z, function(z) list(Z = z, F = z - m, F_over_M = (z - m) / m))
}

used <- Filter(function(x) isTRUE(x$ok) && length(x$Z) > 0,
               Filter(Negate(is.null), list(ml0, ml1, mlcr)))
if (!length(used)) {
  fail(paste("三个变体全部失败：", paste(vapply(ml0$error, identity, ""), collapse = "；")),
       list(n_years = length(year)))
}

## headline 只放结论量。两种读法并列摆出来，不替用户挑一个：
## MLCR 的 Z 与 ML 的 Z 可以差一倍以上（本例 0.35 vs 1.00），
## 挑其中一个当「结论」等于把方法假设藏进数字里。
last_of <- function(case) {
  z <- unlist(case$Z); se <- unlist(case$Z_se)
  list(z = z[length(z)], se = if (length(se)) se[length(se)] else NA_real_)
}
z_entry <- function(case, tag, zh) {
  v <- last_of(case)
  list(label = tag, label_zh = zh,
       value = round(v$z, 4),
       lo = if (is.finite(v$se)) round(v$z - 1.96 * v$se, 4) else NA_real_,
       hi = if (is.finite(v$se)) round(v$z + 1.96 * v$se, 4) else NA_real_,
       unit = "1/yr")
}
headline <- list()
if (isTRUE(ml1$ok) && length(ml1$Z)) headline <- c(headline, list(
  z_entry(ml1, "Z_ML", "总死亡率 Z（平均体长读法，末区间）")))
if (!is.null(mlcr) && isTRUE(mlcr$ok) && length(mlcr$Z)) headline <- c(headline, list(
  z_entry(mlcr, "Z_MLCR", "总死亡率 Z（平均体长+CPUE 读法，末区间）")))
if (M_given && isTRUE(ml1$ok) && length(ml1$Z)) {
  z_ml <- last_of(ml1)$z
  headline <- c(headline, list(
    list(label = "F_from_ML", label_zh = "捕捞死亡 F = Z − M（按 ML 读法）",
         value = round(z_ml - m, 4), lo = NA_real_, hi = NA_real_, unit = "1/yr"),
    list(label = "F_over_M_from_ML", label_zh = "F/M（按 ML 读法）",
         value = round((z_ml - m) / m, 3), lo = NA_real_, hi = NA_real_, unit = "ratio")
  ))
}

payload <- list(
  model = "MLZ",
  ok = TRUE,
  stock = D@Stock,
  engine = list(package = "MLZ", package_version = as.character(packageVersion("MLZ")),
                r = R.version.string),
  input = list(
    file = basename(in_csv),
    header_used = list(year = cy, mean_length = cl, sample_size = cs, cpue = cp),
    unit_in = unit, converted_to_mm = unit == "cm",
    n_years = length(year), years = c(min(year), max(year)),
    sample_size_total = if (any(is.finite(ss))) sum(ss, na.rm = TRUE) else NULL,
    has_cpue = any(is.finite(cpue)),
    lwb = if (any(is.finite(cpue))) lwb else NULL,
    lwb_assumed = if (is.finite(lwb_assumed)) lwb_assumed else NULL,
    params_given = list(linf = linf, k = k, t0 = t0,
                        m = if (M_given) m else NULL,
                        lc = if (is.finite(lc)) lc else NULL)
  ),
  cases = list(ML_ncp0 = ml0, ML_ncp1 = ml1, MLCR_ncp1 = mlcr),
  F_from_Z_minus_M = list(ML_ncp0 = f_of(ml0), ML_ncp1 = f_of(ml1), MLCR_ncp1 = f_of(mlcr)),
  M_available = M_given,
  headline = headline,
  notes = paste(
    "Z 是总死亡率（自然 + 捕捞）。F = Z − M 用的是**用户给定的 M**，不是估出来的：",
    "M 每偏 0.1，F 就同比偏 0.1，而报出的 F 本身看不出这一点。",
    "两种读法并列给出：ML 只用平均体长（假定补充量恒定、选择性不变），",
    "MLCR 再加上 CPUE（允许渔获率变化）。两者差得多时，说明这份数据对「补充量恒定」",
    "这条假设很敏感——那不是模型出错，是这份数据的边界。",
    if (is.finite(lwb_assumed))
      paste("MLCR 用到的体长-体重指数 b 未由用户给出，按等速生长取 3.0（报告 input.lwb_assumed）。")
    else ""
  )
)
write_json(payload, report_path, auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

cat(sprintf("\n==== MLZ（stock = %s）====\n", D@Stock))
cat(sprintf("数据：%d 年（%d–%d），Linf=%.1f mm K=%.3f M=%s\n",
            length(year), min(year), max(year), D@vbLinf, D@vbK,
            if (M_given) sprintf("%.3f", m) else "未给（只能报 Z）"))
for (nm in c("ML_ncp0", "ML_ncp1", "MLCR_ncp1")) {
  c_ <- payload$cases[[nm]]
  if (is.null(c_)) next
  if (!isTRUE(c_$ok)) { cat(sprintf("  %-10s FAILED %s\n", nm, c_$error)); next }
  cat(sprintf("  %-10s Z=%s  %.2fs\n", nm,
              paste(sprintf("%.4f", unlist(c_$Z)), collapse = " / "), c_$seconds))
}
cat("产物：", report_path, "\n")
