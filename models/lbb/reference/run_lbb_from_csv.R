#!/usr/bin/env Rscript
## LBB：吃**用户自己的体长频率数据**
## ---------------------------------------------------------------------------
## 用法：
##   Rscript run_lbb_from_csv.R <length.csv> <out_dir> [选项]
##
## 手上没有体长数据时，可以拿官方示例切一份来试（数据不入库，因为 external/
## 下的是第三方数据，本库只做运行时使用，不再分发）：
##   Rscript -e 'd <- read.csv("external/LBB/Example_Dat.csv");
##               d <- d[d$Stock == "Ille_coi_AD", c("Year","Length","CatchNo")];
##               write.csv(data.frame(year=d$Year, length_cm=d$Length/10,
##                                    count=d$CatchNo), ".scratch/length_example.csv",
##                         row.names = FALSE)'
## 用这份跑出来应与官方示例一致：B/Bmsy = 0.40 (0.21–0.56)，前提是
## --years 取官方 ID 表里那七年、--linf=23（官方给的 Linf.user）。
## 选项：
##   --unit=cm|mm     用户数据里的体长单位（默认 cm；渔业报表多为 cm）
##   --linf=<cm>      指定渐近体长（不给则由 LBB 从数据估）
##   --lm50=<cm>      50% 成熟体长（只影响成熟比例与图，不影响 B/Bmsy）
##   --stock=<名字>   写进报告的 stock 标识（默认 USER）
##   --years=1990,1991 只用这些年（不给则全用，并允许自动剔除）
##   --max-drop=<n>   自动剔除不合适年份的轮数上限（默认 8）
##
## 为什么单独一个入口：
##   官方 run_lbb_example.R 跑的是包内 Example_Dat.csv + Example_ID.csv，
##   Stock 写死 Ille_coi_AD。要回答「用户这片渔业状态如何」，必须把用户数据
##   整理成官方要求的**两份文件**（长度频率表 + ID 表），其余算法一行不改。
##
## 两个单位约定必须写死说明（见官方脚本第 270 行 `Lmax.med <- .../10`
## 与它打印的 REMINDER）：
##   · 长度频率表（Example_Dat.csv）的 Length 一律 **mm**
##   · ID 表里的 Linf.user / Lc.user / Lcut.user / Lm50 一律 **cm**
## 用户给 cm 时这里乘 10 写进 LF 表，ID 表仍用 cm。搞反会让 Linf 差 10 倍，
## 而 LBB 照样「跑出结果」——这种错只能靠人看出来，所以报告里明确记录本次
## 用的是哪种单位、是否做过换算。
##
## 关于「年份不合适」：
##   LBB 在单年循环里有一条判据（官方 LBB_33a.R 第 796–804 行）：某年拟合出的
##   Z/K 落在 [0.9, 25] 之外、Lopt/Linf 偏离、或 Lc 偏离各年中位数的 0.4–1.8 倍，
##   就 stop("Unsuitable data")。它一次只报一年。
##   这里不去改那条判据，而是照它说的话做：把被点名的年份从 Years.user 里剔掉、
##   重跑，最多 --max-drop 轮，并把这几次剔除完整记进报告的 dropped_years。
##   为什么不自己另立筛选规则：那是替模型改科学判据，改完就说不清「谁在判定」。
##   注意另一类失败（B/B0 区间过宽、死亡率为负）**不重试**——那不是某一年脏，
##   是整份数据撑不住，重试只会把失败藏起来。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(R2jags)
  library(crayon)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) stop("用法: Rscript run_lbb_from_csv.R <length.csv> <out_dir>")
in_csv  <- args[[1]]
out_dir <- args[[2]]
opt <- function(name, default) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[1]) else default
}

unit     <- tolower(opt("unit", if (nzchar(opt("mm", ""))) "mm" else "cm"))
stock    <- opt("stock", "USER")
linf_s   <- opt("linf", "")
lm50_s   <- opt("lm50", "")
years_s  <- opt("years", "")
max_drop <- suppressWarnings(as.integer(opt("max-drop", "20")))
if (!is.finite(max_drop) || max_drop < 0) max_drop <- 20
if (!unit %in% c("cm", "mm")) stop("--unit 只能是 cm 或 mm")

out_dir <- normalizePath(out_dir, winslash = "/", mustWork = FALSE)
dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

## ---- 1) 读用户数据：列名认中英文与带单位的写法 ---------------------------
d <- read.csv(in_csv, stringsAsFactors = FALSE, check.names = FALSE, fileEncoding = "UTF-8-BOM")
pick <- function(cands) {
  nm <- tolower(trimws(names(d)))
  hit <- which(nm %in% cands)
  if (!length(hit)) {
    # 形如 length_cm / length(mm) / 体长（cm）这类带单位后缀的写法：
    # 精确匹配落空后，按「以候选词开头且后面不是字母」再试一次。
    # 不这样做，用户表里叫 length_cm 就会报「缺体长列」——列明明在。
    for (c in cands) {
      hit <- grep(paste0("^", c, "([^a-z]|$)"), nm)
      if (length(hit)) break
    }
  }
  if (length(hit)) names(d)[hit[1]] else NA_character_
}
c_year <- pick(c("year", "年份", "年", "yr"))
c_len  <- pick(c("length", "len", "体长", "长度", "l"))
c_n    <- pick(c("count", "n", "catchno", "数量", "尾数", "frequency", "freq"))
miss <- c(if (is.na(c_year)) "年份列", if (is.na(c_len)) "体长列")
if (length(miss)) {
  stop("输入缺列：", paste(miss, collapse = "、"),
       "。需要的列：year/年份, length/体长, 可选 count/数量。现有列：",
       paste(names(d), collapse = ", "))
}

year   <- suppressWarnings(as.numeric(gsub("[^0-9.-]", "", as.character(d[[c_year]]))))
len    <- suppressWarnings(as.numeric(gsub("[^0-9.-]", "", as.character(d[[c_len]]))))
n      <- if (!is.na(c_n)) suppressWarnings(as.numeric(d[[c_n]])) else rep(1, nrow(d))
ok     <- is.finite(year) & is.finite(len) & is.finite(n) & n > 0 & year > 1900 & len > 0
dropped <- sum(!ok)
year <- year[ok]; len <- len[ok]; n <- n[ok]
if (!length(year)) stop("过滤掉非法行后没有可用记录（原始 ", nrow(d), " 行）")

## 单位换算：统一成 mm 写进 LF 表
if (unit == "cm") len_mm <- len * 10 else len_mm <- len
lmax_cm <- max(len_mm) / 10

## 年份过滤
if (nzchar(years_s)) {
  keep_years <- suppressWarnings(as.numeric(strsplit(years_s, ",")[[1]]))
  keep_years <- keep_years[is.finite(keep_years)]
  if (length(keep_years)) {
    sel <- year %in% keep_years
    if (!any(sel)) stop("--years 指定的年份在数据里一个都没有：", years_s)
    year <- year[sel]; len_mm <- len_mm[sel]; n <- n[sel]
  }
}

## 聚合到 (年, 体长)：LBB 要的是频率表，不是逐尾记录
agg <- aggregate(n ~ year + len_mm, data = data.frame(year = year, len_mm = len_mm, n = n), FUN = sum)
names(agg) <- c("Year", "Length", "CatchNo")
agg <- agg[order(agg$Year, agg$Length), ]
agg$Stock <- stock
lf <- agg[, c("Stock", "Year", "Length", "CatchNo")]
write.csv(lf, file.path(out_dir, "Example_Dat.csv"), row.names = FALSE)

## ---- 2) 准备官方脚本（只替换 Stock 一行）---------------------------------
lbb_dir <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "external", "LBB")
script  <- file.path(lbb_dir, "LBB_33a.R")
if (!file.exists(script)) stop("找不到官方脚本: ", script)
src <- readLines(script, warn = FALSE, encoding = "UTF-8")
hit <- grep('^Stock\\s+<-', src)
if (length(hit) != 1) stop("官方脚本里 Stock 赋值行不止一处或找不到，拒绝盲改")
src[hit] <- sprintf('Stock       <-  "%s"', stock)
tmp <- file.path(out_dir, "LBB_33a_user.R")
writeLines(src, tmp, useBytes = TRUE)

## 官方脚本用 windows() 画图，Rscript 下没有图形设备
attach(list(windows = function(...) grDevices::png(tempfile(fileext = ".png"),
                                                   width = 1200, height = 800)),
       name = "lbb_headless", warn.conflicts = FALSE)

linf <- suppressWarnings(as.numeric(linf_s))
lm50 <- suppressWarnings(as.numeric(lm50_s))

write_id <- function(years_use) {
  id <- data.frame(
    File = "Example_Dat.csv", Species = "user data", Stock = stock,
    StartYear = NA, EndYear = NA,
    Years.user = if (length(years_use)) paste(years_use, collapse = ",") else NA,
    Year.select = NA, Gears.user = NA,
    Lcut.user = NA, Lc.user = NA, Lstart.user = NA,
    Linf.user = if (is.finite(linf) && linf > 0) linf else NA,
    MK.user = NA, mm.user = FALSE,
    GausSel = FALSE, MergeLF = FALSE, Pile = 0,
    Lm50 = if (is.finite(lm50) && lm50 > 0) lm50 else NA,
    Comment = sprintf("generated from %s (unit=%s)", basename(in_csv), unit),
    Source = basename(in_csv),
    stringsAsFactors = FALSE
  )
  write.csv(id, file.path(out_dir, "Example_ID.csv"), row.names = FALSE, na = "NA")
}

run_lbb <- function(years_use, tag) {
  write_id(years_use)
  log_path <- file.path(out_dir, sprintf("lbb_console_%s.log", tag))
  old_wd <- getwd()
  setwd(out_dir)
  zz <- file(log_path, open = "wt", encoding = "UTF-8")
  sink(zz, split = FALSE)
  t0 <- Sys.time()
  err <- tryCatch({ sys.source(tmp, envir = new.env(parent = globalenv())); NULL },
                  error = function(e) e)
  elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
  sink(); close(zz); setwd(old_wd)
  list(ok = is.null(err), err = err, log = log_path, seconds = elapsed)
}

## ---- 3) 跑：被点名「不合适」的年份剔掉重试，其余失败不重试 --------------
all_years <- sort(unique(year))

run_rounds <- function(linf_val, tag_prefix) {
  linf <<- linf_val
  use_years <- all_years
  drops <- list()
  last <- NULL
  for (round in seq_len(max_drop + 1)) {
    tag <- sprintf("%s_r%d", tag_prefix, round)
    r <- run_lbb(use_years, tag)
    txt <- if (file.exists(r$log)) readLines(r$log, warn = FALSE, encoding = "UTF-8") else character(0)
    r$log_text <- txt
    r$years_used <- use_years
    last <- r
    if (r$ok) return(list(ok = TRUE, final = r, drops = drops))

    # 整份数据撑不住的失败：重试只会把失败藏起来，直接收手
    fatal <- any(grepl("Uncertainty in B/B0|negative mortality|Data are unsuitable", txt))
    y1 <- unique(sub(".*Year\\s+([0-9]{4})\\s+data unsuitable.*", "\\1",
                     grep("Year\\s+[0-9]{4}\\s+data unsuitable", txt, value = TRUE)))
    y2 <- unique(sub(".*remove\\s+([0-9]{4}).*", "\\1",
                     grep("remove\\s+[0-9]{4}", txt, value = TRUE)))
    bad_years <- suppressWarnings(as.numeric(c(y1, y2)))
    bad_years <- bad_years[is.finite(bad_years) & bad_years %in% use_years]
    if (fatal || !length(bad_years) || length(use_years) - length(bad_years) < 3) break

    drops[[length(drops) + 1]] <- list(
      round = round, dropped = bad_years,
      reason = "LBB 单年判据报 data unsuitable（Z/K 越界 / Lopt 偏离 / Lc 偏离各年中位数）"
    )
    use_years <- setdiff(use_years, bad_years)
    cat(sprintf("[LBB] 第 %d 轮：剔除 %s 后重跑（剩余 %d 年）\n",
                round, paste(bad_years, collapse = ","), length(use_years)))
  }
  list(ok = FALSE, final = last, drops = drops)
}

have_linf <- is.finite(linf) && linf > 0
sol <- run_rounds(if (have_linf) linf else NA_real_, "a")
auto_linf <- NA_real_

## 兜底：没给 Linf 时，LBB 会自己从数据估，估到接近最大观测体长就会让
## ((Linf-L[i])/(Linf-L[i-1]))^(...) 的底数变负，JAGS 报
## "Error in node (((Linf.d-L.y[..])..." —— 这不是数据错，是起点贴边界。
## 按官方「Linf 取比最大观测体长略大」的惯例再试一次，并把这件事写进报告。
if (!sol$ok && !have_linf) {
  auto_linf <- ceiling(lmax_cm * 1.05)
  cat(sprintf("[LBB] 数值求解未收敛（Linf 估到 %.1f cm，贴近观测最大体长 %.1f cm）\n",
              lmax_cm, lmax_cm))
  cat(sprintf("[LBB] 改用 Linf = %.1f cm（观测最大值 ×1.05）重试\n", auto_linf))
  sol <- run_rounds(auto_linf, "b")
}

final <- sol$final
drop_log <- sol$drops
if (is.na(auto_linf)) auto_linf <- NA_real_
if (!final$ok) {
  cat("LBB 运行失败：", conditionMessage(final$err), "\n")
  ## 失败也要留一份可读的报告，否则上层只看到「退出码 1」
  write_json(list(model = "LBB", ok = FALSE,
                  error = conditionMessage(final$err),
                  stock = stock, unit = unit,
                  years_attempted = final$years_used,
                  dropped_years = drop_log,
                  n_records = length(year), n_years = length(unique(year))),
             file.path(out_dir, "lbb_report.json"),
             auto_unbox = TRUE, pretty = TRUE, na = "null")
  quit(status = 1)
}

elapsed <- final$seconds
txt <- final$log_text

## ---- 4) 从控制台文本里抓量（官方脚本只 cat，不返回值）------------------
grab <- function(label) {
  ln <- grep(paste0("^\\s*", label, "\\s*="), txt, value = TRUE)
  if (!length(ln)) return(NULL)
  rest <- sub("^[^=]*=", "", ln[length(ln)])
  est <- suppressWarnings(as.numeric(regmatches(rest, regexpr("-?[0-9.]+", rest))))
  m <- regmatches(rest, regexec("\\(\\s*(-?[0-9.]+)\\s*-\\s*(-?[0-9.]+)\\s*\\)", rest))[[1]]
  if (length(m) == 3) list(est = est, lo = as.numeric(m[2]), hi = as.numeric(m[3]))
  else list(est = est, lo = NA_real_, hi = NA_real_)
}
grab_inline <- function(key) {
  pat <- paste0(key, "\\s*=\\s*(-?[0-9.]+)\\s*(\\(\\s*(-?[0-9.]+)\\s*-\\s*(-?[0-9.]+)\\s*\\))?")
  hits <- Filter(function(x) length(x) >= 2, regmatches(txt, regexec(pat, txt)))
  if (!length(hits)) return(NULL)
  h <- hits[[length(hits)]]
  list(est = as.numeric(h[2]),
       lo = if (length(h) >= 4 && nzchar(h[4])) as.numeric(h[4]) else NA_real_,
       hi = if (length(h) >= 5 && nzchar(h[5])) as.numeric(h[5]) else NA_real_)
}

metrics <- c("Linf", "Lc50", "M/K", "F/M", "B/B0", "B/Bmsy", "Y/R'")
res <- lapply(metrics, grab); names(res) <- metrics
for (k in c("F/K", "Z/K")) res[[k]] <- grab_inline(k)
metrics <- c(metrics, "F/K", "Z/K")
res <- res[!vapply(res, is.null, logical(1))]

bbmsy <- res[["B/Bmsy"]]
## headline：只放「结论量」。
## 为什么必须自己声明：兜底的扁平化会把 input.n_records / n_length_classes 这些
## 「这次读了什么」排在最前面，用户看到的关键量表第一条是「120 条记录」。
## 这里按「能不能拿去判断资源状态」排序，B/Bmsy 排第一。
hl_one <- function(key, zh, unit) {
  m <- res[[key]]
  if (is.null(m) || is.null(m$est) || !is.finite(m$est)) return(NULL)
  list(label = key, label_zh = zh, value = m$est,
       lo = if (is.finite(m$lo)) m$lo else NA,
       hi = if (is.finite(m$hi)) m$hi else NA,
       unit = unit)
}
hl <- Filter(Negate(is.null), list(
  hl_one("B/Bmsy", "当前生物量 / Bmsy（<1 表示低于能支撑 MSY 的水平）", "ratio"),
  hl_one("B/B0",   "当前生物量 / 未捕捞生物量 B0", "ratio"),
  hl_one("F/M",    "捕捞死亡 F / 自然死亡 M（>1 通常表示捕捞压力偏大）", "ratio"),
  hl_one("Linf",   "渐近体长 Linf", "cm"),
  hl_one("M/K",    "自然死亡 M / 生长系数 K", "ratio"),
  hl_one("Z/K",    "总死亡 Z / 生长系数 K", "ratio"),
  hl_one("Y/R'",   "相对单位补充量渔获 Y/R'", "ratio")
))
report <- list(
  model = "LBB",
  ok = TRUE,
  engine = list(r = R.version.string,
                r2jags = as.character(packageVersion("R2jags"))),
  stock = stock,
  input = list(
    file = basename(in_csv),
    unit_in = unit,
    converted_to_mm = identical(unit, "cm"),
    n_records = length(year),
    n_years_total = length(all_years),
    n_years_used = length(final$years_used),
    years_used = final$years_used,
    n_length_classes = length(unique(len_mm)),
    year_range = c(min(year), max(year)),
    lmax_cm = round(lmax_cm, 2),
    dropped_rows = dropped,
    linf_user_cm = if (is.finite(linf) && linf > 0) linf else NA,
    linf_auto_cm = if (is.na(auto_linf)) NA else auto_linf,
    lm50_cm = if (is.finite(lm50) && lm50 > 0) lm50 else NA
  ),
  ## 自动剔除过的年份单独摆出来：这是本次结论的前提，藏起来等于没说
  dropped_years = drop_log,
  metrics = res,
  ## 模型自己知道哪些是结论量，这个声明就是那条知识的落点
  headline = hl,
  ## 单列出来：这是 LBB 唯一直接回答「资源状态」的量
  B_over_Bmsy = if (is.null(bbmsy)) NULL else bbmsy$est,
  elapsed_sec = round(elapsed, 1),
  notes = paste(
    "体长频率表按官方要求以 mm 写入；若 unit_in=cm，则已乘 10。",
    "B/Bmsy < 1 表示当前生物量低于能支撑 MSY 的水平；区间是 LBB 自身给出的。",
    "LBB 假定补充量与选择性在时间上稳定、长度分布不受抽样强度影响；",
    "年份抽样强度差异大时，脚本会把个别年份判为 unsuitable，本次已按它的判据剔除并记录。"
  )
)
write_json(report, file.path(out_dir, "lbb_report.json"),
           auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

cat("\n==== LBB（stock =", stock, "）耗时", round(elapsed, 1), "秒 ====\n")
cat(sprintf("数据：%d 条记录，用 %d/%d 年（%d–%d），%d 个体长组\n",
            length(year), length(final$years_used), length(all_years),
            min(year), max(year), length(unique(len_mm))))
for (m in names(res)) {
  v <- res[[m]]
  cat(sprintf("  %-8s = %.3f%s\n", m, v$est,
              if (is.finite(v$lo)) sprintf("  (%.3f - %.3f)", v$lo, v$hi) else ""))
}
