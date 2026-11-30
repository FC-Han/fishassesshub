#!/usr/bin/env Rscript
# ramlegacy 入口：下载 / 载入 RAM Legacy Stock Assessment Database，做结构盘点与取数演示。
#
# 用法：Rscript run_ramlegacy_example.R <out_dir>
#
# 定位提醒（写在这里因为最容易搞错）：RAM 是**评估结果汇编**，不是模型。
# 它给的是各 stock 逐年 SSB / F / 捕捞量 / 参考点，以及评估方法、评估者、文献。
# 它**不含**原始输入、参数配置与可执行工程，所以能做的比较是「结论层」的，
# 不能用来复现别人的评估。
#
# 版本可选项（0.2.0 只认这三个）：4.40 / 4.41 / 4.44。
# 传 4.65 会报 "Invalid version number"——不是网络问题。

# ---- locale 守卫 -----------------------------------------------------------
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(ramlegacy)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "out/ramlegacy"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

VERSION <- "4.44"

## 1) 下载（已存在则跳过；首次约 1–3 分钟、上百 MB）
message("[ramlegacy] 检查本地数据库 v", VERSION)
t0 <- Sys.time()
dl <- try(download_ramlegacy(version = VERSION, quiet = TRUE), silent = TRUE)
dl_secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)
if (inherits(dl, "try-error")) {
  payload <- list(ok = FALSE, error = as.character(dl)[1], version = VERSION,
                  seconds = dl_secs)
  write_json(payload, file.path(out_dir, "ramlegacy_report.json"),
             auto_unbox = TRUE, pretty = TRUE, na = "null")
  cat("下载失败：", as.character(dl)[1], "\n")
  quit(status = 1)
}

## 2) 载入
# 坑：v4.44 的 `v4.44.rds` 里含 NUL 字节（某条 URL 字符串带 \0），
# `readRDS` 直接报 "embedded nul in string"，于是 load_ramlegacy() 失败。
# 同一个压缩包里还有 `DBdata.RData`，load() 能正常读——所以这里做两级回退，
# 并把这个事实写进 JSON，避免下次有人以为是网络或版本问题。
message("[ramlegacy] load_ramlegacy()")
t1 <- Sys.time()
db <- try(load_ramlegacy(version = VERSION), silent = TRUE)
load_method <- "load_ramlegacy"
load_error <- NULL
if (inherits(db, "try-error")) {
  load_error <- as.character(db)[1]
  message("[ramlegacy] load_ramlegacy 失败，回退到 DBdata.RData")
  cand <- list.files(file.path(ram_dir(), VERSION), pattern = "^DBdata\\.RData$",
                     recursive = TRUE, full.names = TRUE)
  if (!length(cand)) stop("既读不了 rds，也找不到 DBdata.RData")
  e <- new.env()
  loaded <- load(cand[1], envir = e)
  db <- mget(loaded, envir = e)
  load_method <- paste0("DBdata.RData 回退（", basename(cand[1]), "）")
}
load_secs <- round(as.numeric(difftime(Sys.time(), t1, units = "secs")), 1)

tables <- lapply(names(db), function(n) {
  d <- db[[n]]
  list(name = n, nrow = if (is.data.frame(d)) nrow(d) else NA_integer_,
       ncol = if (is.data.frame(d)) ncol(d) else NA_integer_)
})
names(tables) <- names(db)

## 3) 取一份完整时间序列做演示：挑 SSB 记录最长的那个 stock
ts <- db$timeseries
meta_stock <- db$stock

# RAM 的 timeseries 是长表：stockid / tsid / tsyear / tsvalue
need <- c("stockid", "tsid", "tsyear", "tsvalue")
has_long <- all(need %in% names(ts))

demo <- NULL
if (has_long) {
  # RAM 4.44 的 tsid 带单位后缀（"SSB-MT" 而不是 "SSB"）——按 "SSB" 精确匹配会得到 0 行。
  ssb_id <- if ("SSB-MT" %in% ts$tsid) "SSB-MT" else grep("^SSB-", unique(ts$tsid), value = TRUE)[1]
  ssb <- ts[ts$tsid == ssb_id & !is.na(ts$tsvalue), , drop = FALSE]
  if (nrow(ssb)) {
    lens <- tapply(ssb$tsyear, ssb$stockid, function(x) diff(range(x)))
    best <- names(which.max(lens))
    one <- ssb[ssb$stockid == best, , drop = FALSE]
    one <- one[order(one$tsyear), , drop = FALSE]
    sci <- meta_stock[meta_stock$stockid == best, , drop = FALSE]
    demo <- list(
      stockid = best,
      tsid = ssb_id,
      scientificname = if (nrow(sci) && "scientificname" %in% names(sci)) sci$scientificname[1] else NA,
      commonname = if (nrow(sci) && "commonname" %in% names(sci)) sci$commonname[1] else NA,
      region = if (nrow(sci) && "region" %in% names(sci)) sci$region[1] else NA,
      n_years = nrow(one),
      year_range = range(one$tsyear),
      ssb_first = one$tsvalue[1],
      ssb_last = one$tsvalue[nrow(one)],
      ssb_min = min(one$tsvalue),
      ssb_max = max(one$tsvalue),
      ssb_series = setNames(as.list(round(one$tsvalue, 6)), as.character(one$tsyear))
    )
  }
}

## 4) 汇总
payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  ramlegacy_version = as.character(packageVersion("ramlegacy")),
  db_version = VERSION,
  ram_dir = ram_dir(),
  ok = TRUE,
  download_seconds = dl_secs,
  load_seconds = load_secs,
  load_method = load_method,
  load_ramlegacy_error = load_error,
  n_tables = length(db),
  tables = tables,
  n_stocks = if ("stock" %in% names(db)) nrow(db$stock) else NA_integer_,
  n_timeseries_rows = nrow(ts),
  demo_stock = demo,
  note = paste(
    "RAM 是评估结果汇编：有逐年 SSB/F/捕捞量与参考点，没有原始输入与可执行工程。",
    "所以它只能支撑「结论层」的比较（例如把本库算出的 B/Bmsy 与已发表评估并列），",
    "不能用来复现别人的评估，也不能当作真值来源——别人的评估本身也有误差。"
  )
)
write_json(payload, file.path(out_dir, "ramlegacy_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

## 只把演示序列单独落 CSV，方便下游直接用
if (!is.null(demo)) {
  d <- data.frame(year = as.integer(names(demo$ssb_series)),
                  ssb = unlist(demo$ssb_series), row.names = NULL)
  write.csv(d, file.path(out_dir, "ramlegacy_demo_ssb.csv"), row.names = FALSE)
}

cat("\n=== RAM Legacy v", VERSION, " ===\n", sep = "")
cat(sprintf("表 %d 个 ｜ stock %s 个 ｜ timeseries %s 行 ｜ 下载 %.0fs 载入 %.1fs\n",
            length(db), format(payload$n_stocks, big.mark = ","),
            format(nrow(ts), big.mark = ","), dl_secs, load_secs))
cat("最大的 5 张表：\n")
ord <- order(-vapply(tables, function(x) ifelse(is.na(x$nrow), 0, x$nrow), numeric(1)))
for (i in head(ord, 5)) {
  cat(sprintf("  %-42s %10s 行\n", tables[[i]]$name, format(tables[[i]]$nrow, big.mark = ",")))
}
if (!is.null(demo)) {
  cat(sprintf("\n演示 stock：%s（%s, %s）%d 年 %d–%d\n  SSB %.4g → %.4g（min %.4g, max %.4g）\n",
              demo$stockid, demo$scientificname, demo$region, demo$n_years,
              demo$year_range[1], demo$year_range[2],
              demo$ssb_first, demo$ssb_last, demo$ssb_min, demo$ssb_max))
}
cat("\n产物：", file.path(out_dir, "ramlegacy_report.json"), "\n")
