#!/usr/bin/env Rscript
## XSA：吃**用户自己的逐年逐龄渔获表**
## ---------------------------------------------------------------------------
## 用法：
##   Rscript run_xsa_from_csv.R <catch_at_age.csv> <out_dir> \
##           --m=0.2 [--index=<指数表.csv>] [--fbar=2,6] [--stock=USER]
##
## catch_at_age.csv（长表，一行一个「年 × 龄」）：
##   year, age, catch          必需。catch 是**数量**（尾/千尾均可，单位自定但要全表一致）
##   weight, maturity          可选。有这两列才报 SSB——缺了就别报，因为
##                             mat=1、wt=1 算出来的「SSB」等于总资源量，不是产卵群体量
##   m                        可选。逐龄自然死亡；没有就用 --m
##
## 指数表（同样长表）：
##   year, index               必需
##   age                       可选。有就是年龄结构的索引，没有就当成全年龄合计
##   name                      可选。一表多套调查时按它分组
##   startf                    可选。调查在年内的时点（0.5 = 年中）；ple4 的
##                             六套索引分别是 0.66 / 0.645 / 0.628 / 0.104，
##                             给错会让 q 与残差整体偏移——所以它必须能写进表里
##
## 为什么单独一个入口：
##   官方 run_xsa_example.R 跑的是 FLCore 内置的 ple4（一个 S4 对象）。
##   S4 对象不是用户能交出来的东西，用户手里是 Excel/CSV。这一层做的是
##   **把长表装配成 FLStock/FLIndices**，算法一行不改，全交给 FLXSA。
##
## 两条不能替用户猜的量：
##   · M：缺了不能默认 0.2 就当没这回事。M 直接决定 VPA 回溯与 F 的水平，
##     所以 --m 是必填（或在表里给 m 列），报告里原样记下用了多少。
##   · fbar 年龄区间：XSA 的 Fbar 是「对哪几个龄求平均」，选 2–6 和选 4–8
##     报出来是两个数。默认取数据里第 2 个龄到第 6 个龄，并在报告里写明。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(FLCore); library(FLXSA); library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!grepl("^--", args)]
if (length(pos) < 2) {
  stop("用法: Rscript run_xsa_from_csv.R <catch_at_age.csv> <out_dir> [--m=0.2] [--index=...]")
}
in_csv  <- pos[[1]]
out_dir <- pos[[2]]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[[1]]) else default
}
opt_num <- function(name, default = NA_real_) {
  v <- opt(name); if (is.null(v) || !nzchar(v)) return(default)
  suppressWarnings(as.numeric(v))
}
report_path <- file.path(out_dir, "xsa_report.json")

fail <- function(msg, extra = list()) {
  write(toJSON(c(list(model = "XSA", ok = FALSE, error = msg), extra),
               auto_unbox = TRUE, pretty = TRUE, na = "null"),
        report_path)
  cat("XSA 运行失败：", msg, "\n")
  quit(status = 1, save = "no")
}

## ---- 1) 读渔获表：列名认中英文 ---------------------------------------------
read_user_csv <- function(p) {
  d <- try(read.csv(p, stringsAsFactors = FALSE, check.names = FALSE,
                    fileEncoding = "UTF-8-BOM"), silent = TRUE)
  if (inherits(d, "try-error")) fail(sprintf("读不了 %s：%s", basename(p),
                                             conditionMessage(attr(d, "condition"))))
  names(d) <- tolower(trimws(names(d)))
  d
}
pick_col <- function(d, cands, what, required = TRUE, default = NA) {
  hit <- which(names(d) %in% cands)
  if (!length(hit)) {
    if (!required) return(rep(default, nrow(d)))
    fail(sprintf("表里找不到%s列（认得的写法：%s）", what, paste(cands, collapse = " / ")))
  }
  d[[hit[[1]]]]
}

d <- read_user_csv(in_csv)
year  <- pick_col(d, c("year", "yr", "年份", "年"), "年份")
age   <- pick_col(d, c("age", "ages", "龄", "年龄"), "年龄")
cn    <- pick_col(d, c("catch", "catch_n", "cn", "numbers", "catch_numbers",
                       "count", "n", "proportion", "prop", "占比", "比例",
                       "渔获", "渔获量", "数量"), "渔获数量")
cn    <- suppressWarnings(as.numeric(cn))
if (any(is.na(cn))) fail(sprintf("渔获数量列里有 %d 个非数值", sum(is.na(cn))))
if (any(cn < 0))    fail("渔获数量里有负数")
if (any(duplicated(paste(year, age)))) fail("同一「年 × 龄」出现了多行，先合并再跑")

has_wt <- any(names(d) %in% c("weight", "wt", "catch_wt", "体重", "体重g"))
# 资源重量与渔获重量不是同一个数：拖网对高龄鱼选择性更强，catch.wt 会偏大。
# SSB 要用的是**资源**重量，用户给了 stock_weight 就优先用它，没给才退回 catch.wt
# 并在报告里标明——这条不说清楚，SSB 会因为一个不该猜的列偏上十几万。
has_swt <- any(names(d) %in% c("stock_weight", "stock_wt", "资源重量", "生物量体重"))
has_mt <- any(names(d) %in% c("maturity", "mat", "成熟度", "成熟比例"))
wt <- if (has_wt) suppressWarnings(as.numeric(pick_col(d, c("weight", "wt", "catch_wt", "体重", "体重g"), "体重"))) else rep(1, nrow(d))
swt <- if (has_swt) suppressWarnings(as.numeric(pick_col(d, c("stock_weight", "stock_wt", "资源重量", "生物量体重"), "资源重量"))) else wt
mt <- if (has_mt) suppressWarnings(as.numeric(pick_col(d, c("maturity", "mat", "成熟度", "成熟比例"), "成熟度"))) else rep(1, nrow(d))
m_col <- if (any(names(d) %in% c("m", "m_natural", "natural_mortality", "自然死亡")))
  suppressWarnings(as.numeric(pick_col(d, c("m", "m_natural", "natural_mortality", "自然死亡"), "自然死亡"))) else NULL

m_arg <- opt_num("m")
if (is.null(m_col) && (is.na(m_arg) || m_arg <= 0)) {
  fail("缺自然死亡 M：要么在表里给 m 列，要么用 --m=0.2。M 直接决定 VPA 回溯与 F 的水平，不能替你默认。",
       list(need = list(list(arg = "--m", zh = "自然死亡系数 M", required = TRUE))))
}
if (is.null(m_col)) m_col <- rep(m_arg, nrow(d))
if (any(is.na(m_col)) || any(m_col <= 0)) fail("自然死亡 M 里有非正数或空值")

years <- sort(unique(year))
ages  <- sort(unique(age))
if (length(years) < 3) fail(sprintf("只有 %d 个年份，XSA 至少要 3 年才能做回溯",
                                    length(years)))
if (length(ages) < 3)  fail(sprintf("只有 %d 个年龄组，XSA 至少要 3 个", length(ages)))

## ---- 1b) 年总渔获（可选）：把年龄组成按比例放大成「逐年逐龄渔获数量」 -------
## 用户手里最常见的组合是「年总渔获一张表 + 年龄组成一张表」。直接拿年龄组成的
## 样本数当渔获数量，XSA 会照常收敛，Fbar 也是个数——只是那个数跟资源没有关系。
## 所以这里两条路都支持：给了 --catch-total 就按年比例放大；没给就要求表里
## 本身就是数量，并且一旦发现「每年加起来正好是 1」就当场拦下。
total_csv <- opt("catch-total")
scaled <- FALSE
if (!is.null(total_csv) && nzchar(total_csv)) {
  if (!file.exists(total_csv)) fail(sprintf("找不到年总渔获表：%s", total_csv))
  td <- read_user_csv(total_csv)
  ty <- pick_col(td, c("year", "yr", "年份", "年"), "年份")
  tc <- suppressWarnings(as.numeric(pick_col(td, c("catch", "total_catch", "landings", "渔获", "渔获量"), "年总渔获")))
  if (any(is.na(tc))) fail("年总渔获表里有非数值")
  tot <- setNames(tc, as.character(ty))[as.character(year)]
  if (any(is.na(tot))) fail(sprintf("年总渔获表缺这些年份：%s",
                                    paste(unique(year[is.na(tot)]), collapse = ", ")))
  by_year <- tapply(cn, year, sum)
  share <- cn / as.numeric(by_year[as.character(year)])
  if (any(!is.finite(share))) fail("有年份的年龄组成为空，无法按比例放大")
  cn <- share * tot
  scaled <- TRUE
  cat(sprintf("[XSA] 按年总渔获放大年龄组成：%d 年\n", length(unique(year))))
} else {
  by_year <- tapply(cn, year, sum)
  if (all(abs(by_year - 1) < 1e-6)) {
    fail(paste0("这张表的年龄组成为「比例」（每年加起来正好是 1），不能直接当渔获数量。",
                "请再用 --catch-total=<年总渔获.csv> 给一份逐年总渔获，我按比例放大。"))
  }
}

## ---- 1c) 归并 plus group（可选） -------------------------------------------
## 实测：FLXSA 在 17 个龄组上会报 "subscript out of bounds"，把 10 龄以上并成
## 一个 plus group（同样的总渔获、同样的死亡）就能跑。归并本身是渔业评估的
## 常规做法（老龄鱼难以分辨），但**必须由用户决定并记录下来**——所以它是参数，
## 不是自动行为。
pg_arg <- opt_num("plusgroup")
aggregated_from <- NA_integer_
if (!is.na(pg_arg)) {
  if (pg_arg < min(age) || pg_arg > max(age)) fail(sprintf("--plusgroup=%s 不在年龄范围内", pg_arg))
  if (pg_arg < max(age)) {
    aggregated_from <- pg_arg
    hi <- age >= pg_arg
    # 渔获按数量相加；体重/成熟度按数量加权，避免「老龄鱼多、体重被平均低」
    wt_num <- tapply(wt * cn, list(year, hi), sum)
    mt_num <- tapply(mt * cn, list(year, hi), sum)
    cn_sum <- tapply(cn, list(year, hi), sum)
    yv <- as.integer(rownames(cn_sum))
    w_agg <- wt_num[, "TRUE"] / cn_sum[, "TRUE"]
    m_agg <- mt_num[, "TRUE"] / cn_sum[, "TRUE"]
    keep <- !hi
    year <- c(year[keep], yv); age <- c(age[keep], rep(pg_arg, length(yv)))
    cn   <- c(cn[keep], cn_sum[, "TRUE"])
    wt   <- c(wt[keep], as.numeric(w_agg))
    swt  <- c(swt[keep], as.numeric(w_agg))
    mt   <- c(mt[keep], as.numeric(m_agg))
    m_col<- c(m_col[keep], rep(unique(m_col)[1], length(yv)))
    cat(sprintf("[XSA] 把 %d 龄及以上并成 plus group %d\n", pg_arg, pg_arg))
  }
}

## ---- 2) 长表 → FLQuant（缺格视为 0 并计数，不静默补成均值） ----------------
to_quant <- function(value, label) {
  mtx <- matrix(NA_real_, nrow = length(ages), ncol = length(years),
                dimnames = list(age = as.character(ages), year = as.character(years)))
  mtx[cbind(match(age, ages), match(year, years))] <- value
  n_na <- sum(is.na(mtx))
  if (n_na == nrow(mtx) * ncol(mtx)) fail(sprintf("%s 一个格都没对上，检查 year/age 是不是数值", label))
  mtx[is.na(mtx)] <- 0
  list(q = FLQuant(mtx, dimnames = list(age = as.character(ages),
                                        year = as.character(years))),
       filled = n_na)
}
to_q <- function(value, label) to_quant(value, label)$q
cn_q <- to_q(cn, "渔获"); wt_q <- to_q(wt, "体重")
swt_q <- to_q(swt, "资源重量")
mt_q <- to_q(mt, "成熟度"); m_q <- to_q(m_col, "M")
n_filled <- to_quant(cn, "渔获")$filled

## 全零的年份会让 VPA 推不出来，也不是「这一年没打鱼」的证据（多半是没填）
yr_sum <- tapply(cn, year, sum)
zero_years <- as.integer(names(yr_sum)[yr_sum <= 0])
if (length(zero_years)) {
  keep <- !(years %in% zero_years)
  if (sum(keep) < 3) fail(sprintf("渔获全为 0 的年份有 %d 个，剩下的年份不够做 XSA",
                                  length(zero_years)))
  cat(sprintf("[XSA] 剔除渔获全为 0 的年份：%s\n", paste(zero_years, collapse = ", ")))
  sub_idx <- year %in% years[keep]
  year <- year[sub_idx]; age <- age[sub_idx]; cn <- cn[sub_idx]
  wt <- wt[sub_idx]; swt <- swt[sub_idx]; mt <- mt[sub_idx]; m_col <- m_col[sub_idx]
  years <- years[keep]; ages <- sort(unique(age))
  cn_q <- to_q(cn, "渔获"); wt_q <- to_q(wt, "体重"); swt_q <- to_q(swt, "资源重量")
  mt_q <- to_q(mt, "成熟度"); m_q <- to_q(m_col, "M")
  n_filled <- n_filled + to_quant(cn, "渔获")$filled
}

## ---- 3) 装配 FLStock ------------------------------------------------------
## 空壳 FLQuant 用「同形状清零」造，不要手写 dimnames：FLQuant(dimnames=...) 拿到
## 一份带空名的 dimnames 会在 filldimnames 里报「replacement has length zero」。
zero_like <- function(q) { z <- q; z[] <- 0; z }
stk <- FLStock(catch.n = cn_q, catch.wt = wt_q, stock.wt = swt_q,
               mat = mt_q, m = m_q,
               harvest.spwn = zero_like(cn_q), m.spwn = zero_like(cn_q))

fbar_arg <- opt("fbar")
if (!is.null(fbar_arg) && nzchar(fbar_arg)) {
  rng <- suppressWarnings(as.numeric(strsplit(fbar_arg, "[,;:]")[[1]]))
  if (length(rng) != 2 || any(is.na(rng))) fail("--fbar 要写成「2,6」这样的两个年龄")
  minfbar <- rng[[1]]; maxfbar <- rng[[2]]
} else {
  minfbar <- ages[[min(2, length(ages))]]
  maxfbar <- ages[[min(6, length(ages))]]
}
if (maxfbar <= minfbar) fail(sprintf("Fbar 区间 %s–%s 不成立", minfbar, maxfbar))
range(stk, c("minfbar", "maxfbar", "plusgroup")) <- c(minfbar, maxfbar, max(ages))

## ---- 4) 指数（可选） ------------------------------------------------------
idx_file <- opt("index")
# XSA 是**调谐** VPA：F 的水平由指数定，没有指数就只剩回溯推算。
# FLXSA 在无指数时不是「跑得差一点」，而是直接报 method 不存在——
# 所以在这里就把话说清楚，并把不需要指数的替代品指出来。
if (is.null(idx_file) || !nzchar(idx_file)) {
  fail(paste0("XSA 需要一套调查指数才能调谐。只给渔获表的话，用 cmsy / dbsra ",
              "（不需要指数），或者补一份 year,index 的指数表再跑。"),
       list(need = list(list(arg = "--index", zh = "调查指数表（year/index）", required = TRUE))))
}
if (!file.exists(idx_file)) fail(sprintf("找不到指数表：%s", idx_file))
idx_list <- NULL
idx_meta <- list()
if (!is.null(idx_file) && nzchar(idx_file) && file.exists(idx_file)) {
  id <- read_user_csv(idx_file)
  iyear <- pick_col(id, c("year", "yr", "年份", "年"), "年份")
  ival  <- suppressWarnings(as.numeric(pick_col(id, c("index", "cpue", "abundance", "指数"), "指数")))
  if (any(is.na(ival))) fail("指数列里有非数值")
  iage  <- if (any(names(id) %in% c("age", "龄", "年龄")))
    as.integer(pick_col(id, c("age", "龄", "年龄"), "年龄")) else NA_integer_
  iname <- if (any(names(id) %in% c("name", "survey", "index_name", "调查")))
    as.character(pick_col(id, c("name", "survey", "index_name", "调查"), "调查名")) else "index"
  isf   <- if (any(names(id) %in% c("startf", "start_f", "timing", "调查时点")))
    suppressWarnings(as.numeric(pick_col(id, c("startf", "start_f", "timing", "调查时点"), "startf"))) else 0.5
  ief   <- if (any(names(id) %in% c("endf", "end_f")))
    suppressWarnings(as.numeric(pick_col(id, c("endf", "end_f"), "endf"))) else isf
  idx_list <- list()
  for (nm in unique(iname)) {
    sel <- iname == nm
    yy <- iyear[sel]; vv <- ival[sel]
    if (all(is.na(iage))) {
      # 不分龄的指数：用单一「龄组 1」装，不要用 age="all"。
      # FLXSA 内部按数值年龄取子集，age="all" 会报 NA/NaN argument——
      # 而这不是数据的问题，是它只认数值年龄。
      uy <- seq(min(yy), max(yy))
      mtx <- matrix(NA_real_, nrow = 1, ncol = length(uy),
                    dimnames = list(age = "1", year = as.character(uy)))
      mtx[1, match(yy, uy)] <- vv
      q <- FLQuant(mtx, dimnames = list(age = "1", year = as.character(uy)))
      iq <- FLIndex(index = q)
      range(iq, c("startf", "endf", "plusgroup")) <- c(isf[sel][[1]], ief[sel][[1]], 1)
    } else {
      # 年份要连续到 min:max，缺的年份留 NA。为什么不能只取出现过的年份：
      # 少一年会让 FLXSA 内部的年份下标错位，实测报 「subscript out of bounds」，
      # 而数据本身没有任何问题——这类错最难查，因为错误信息指向的是库内部。
      aa <- iage[sel]; uv <- sort(unique(aa[!is.na(aa)]))
      uy <- seq(min(yy), max(yy))
      mtx <- matrix(NA_real_, nrow = length(uv), ncol = length(uy),
                    dimnames = list(age = as.character(uv), year = as.character(uy)))
      mtx[cbind(match(aa, uv), match(yy, uy))] <- vv
      q <- FLQuant(mtx, dimnames = list(age = as.character(uv),
                                        year = as.character(uy)))
      iq <- FLIndex(index = q)
      range(iq, c("startf", "endf", "plusgroup")) <- c(isf[sel][[1]], ief[sel][[1]], max(uv))
    }
    # 指数年份裁到渔获年份之内：XSA 只在有资源量的年份上调谐。
    # 不裁会得到 "subscript out of bounds"——实测 SNS 从 1970 年开始、渔获从 1972 年
    # 开始，库内部取子集时越界。裁掉的部分记进报告，不悄悄丢。
    iq <- window(iq, start = min(years), end = max(years))
    if (length(as.numeric(iq@index)) == 0 || all(is.na(iq@index))) {
      cat(sprintf("[XSA] 指数 %s 与渔获年份没有交集，跳过\n", nm))
      next
    }
    idx_list[[nm]] <- iq
    idx_meta[[nm]] <- list(years = length(unique(iq@index@.Data[!is.na(iq@index@.Data)])),
                           ages = if (all(is.na(iage))) 0L else length(unique(iage)),
                           startf = isf[sel][[1]], n_points = sum(is.finite(vv)))
  }
  idx_list <- FLIndices(idx_list)
  cat(sprintf("[XSA] 指数 %d 套：%s\n", length(idx_list), paste(names(idx_list), collapse = " / ")))
}

## ---- 5) 跑 XSA -----------------------------------------------------------
t0 <- Sys.time()
res <- try(FLXSA(stk, idx_list), silent = TRUE)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
if (inherits(res, "try-error")) {
  msg <- conditionMessage(attr(res, "condition"))
  # FLXSA 的报错是库内部实现细节（"subscript out of bounds"），不指向数据。
  # 实测触发条件：龄组太多。同一份渔获在 17 个龄组上报这个错，把 10 龄以上
  # 并成 plus group 就能跑通。所以给一条能照着试的路，而不是把库的原文丢出去。
  advice <- ""
  if (grepl("subscript out of bounds|negative length", msg)) {
    advice <- if (max(ages) > 10)
      paste0("\n这份数据有 ", length(ages), " 个龄组（到 ", max(ages), " 龄）。实测 FLXSA 在",
             "龄组较多时会在这里越界，把 10 龄以上并成 plus group 就能跑：",
             "加 --plusgroup=10。归并会改变老龄部分的 Fbar 构成，所以由你决定。")
    else
      paste0("\n龄组只有 ", length(ages), " 个，不是龄组数的问题；多半是指数的年龄范围",
             "与渔获对不上。检查指数表里的 age 是否与渔获的年龄一致。")
  }
  fail(paste0("FLXSA 报错：", msg, advice))
}

stk2 <- try(stk + res, silent = TRUE)
if (inherits(stk2, "try-error")) fail(sprintf("结果装不回 FLStock：%s",
                                              conditionMessage(attr(stk2, "condition"))))

yrs    <- as.integer(colnames(ssb(stk2)))
fbar_v <- as.numeric(fbar(stk2))
rec_v  <- as.numeric(rec(stk2))
ssb_v  <- if (has_wt && has_mt) as.numeric(ssb(stk2)) else rep(NA_real_, length(yrs))
last   <- length(yrs)

## 索引残差：q=0 的索引残差是 ±Inf，剔除后再算 RMS，并记下剔了谁
resid <- list(); allv <- c(); skipped <- character(0)
for (nm in names(res@index.res)) {
  v <- as.numeric(res@index.res[[nm]]@.Data)
  v <- v[is.finite(v)]
  if (!length(v)) { skipped <- c(skipped, nm); next }
  resid[[nm]] <- list(n = length(v), rms = round(sqrt(mean(v^2)), 4))
  allv <- c(allv, v)
}

hl <- list(
  if (is.finite(ssb_v[last])) list(label = "SSB_terminal", label_zh = "年末产卵群体生物量 SSB",
                                   value = round(ssb_v[last]), unit = "同渔获重量单位")
  else list(label = "SSB_terminal", label_zh = "年末产卵群体生物量 SSB（未算：表里没有体重/成熟度）",
            value = NA, unit = ""),
  list(label = "Fbar_terminal", label_zh = "末年平均捕捞死亡 Fbar",
       value = round(fbar_v[last], 3), unit = "1/yr"),
  list(label = "R_terminal", label_zh = "末年补充量（最小年龄组）",
       value = round(rec_v[last]), unit = "同渔获数量单位"),
  list(label = "SSB_trend", label_zh = "SSB 首末变化（年均 %）",
       value = if (all(is.finite(c(ssb_v[1], ssb_v[last]))) && ssb_v[1] > 0)
         round((exp(log(ssb_v[last] / ssb_v[1]) / (last - 1)) - 1) * 100, 1) else NA,
       unit = "%/yr")
)
hl <- Filter(function(x) !is.null(x), hl)

report <- list(
  model = "XSA", ok = TRUE, stock = opt("stock", "USER"),
  engine = list(r = R.version.string,
                FLCore = as.character(packageVersion("FLCore")),
                FLXSA = as.character(packageVersion("FLXSA"))),
  elapsed_sec = round(elapsed, 2),
  input = list(
    file = basename(in_csv), index_file = if (is.null(idx_file)) NA else basename(idx_file),
    n_years = length(years), year_range = c(min(years), max(years)),
    ages = ages, n_ages = length(ages),
    cells_filled_with_zero = n_filled,
    dropped_zero_catch_years = zero_years,
    scaled_by_total_catch = scaled,
    plusgroup_merged_at = aggregated_from,
    catch_total_file = if (is.null(total_csv) || !nzchar(total_csv)) NA else basename(total_csv),
    has_weight = has_wt, has_maturity = has_mt,
    stock_weight_source = if (has_swt) "表内 stock_weight 列" else if (has_wt) "用渔获体重替代（SSB 会偏高/偏低，不精确）" else "无",
    m_source = if (is.null(m_col)) "参数" else "表内 m 列",
    m_used = if (length(unique(m_col)) == 1) unique(m_col) else "逐龄"
  ),
  settings = list(minfbar = minfbar, maxfbar = maxfbar, plusgroup = max(ages),
                  default_fbar = is.null(fbar_arg) || !nzchar(fbar_arg)),
  indices = idx_meta, index_skipped = skipped, resid = resid,
  series = list(year = yrs, fbar = round(fbar_v, 3), ssb = round(ssb_v),
                recruitment = round(rec_v)),
  headline = hl
)
write(toJSON(report, auto_unbox = TRUE, pretty = TRUE, na = "null"), report_path)
cat(sprintf("XSA %.1f s | %d 年 × %d 龄 | Fbar(%.0f) = %.3f | SSB = %s\n",
            elapsed, length(years), length(ages), max(years), fbar_v[last],
            if (is.finite(ssb_v[last])) format(round(ssb_v[last]), big.mark = ",") else "NA"))
cat("报告:", report_path, "\n")
