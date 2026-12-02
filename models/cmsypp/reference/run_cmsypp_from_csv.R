#!/usr/bin/env Rscript
## CMSY++：吃**用户自己的渔获序列**（可选再加一条 CPUE）
## ---------------------------------------------------------------------------
## 用法：
##   Rscript run_cmsypp_from_csv.R <catch.csv> <out_dir> \
##           --resilience=Medium [--cpue=<列名>] [--stock=USER] [--force-cmsy=...]
##
## catch.csv：
##   year                 必需。**必须连续**（见下）
##   catch / landings     必需。年渔获量，单位自定但要全表一致
##   cpue / index         可选。有它才会跑第二步 BSM（贝叶斯 Schaefer），
##                        也给不出 F/Fmsy；只给渔获时只有 B/Bmsy 的 CMSY 后验
##
## 为什么单独一个入口：
##   官方 CMSY++16.R 是给 RStudio 用的交互脚本，数据从两份宽表
##   （Train_Catch_9e.csv / Train_ID_9e.csv）里按 stock 名取。用户手里是
##   「年份 - 渔获」两列。这一层做的是**装配**：生成那两份表、把 stock 名写进去，
##   算法与先验一行不改，全交给官方脚本。
##
## 两件不能替用户猜的事：
##   · Resilience（恢复力）：官方用它把 r 的先验定成 [0.6,1.5] / [0.2,0.8] /
##     [0.1,0.4] / [0.05,0.1]。这是**生物学判断**，不是数据里能算出来的量。
##     同一条渔获序列标 High 与标 Low，MSY 能差三倍。所以 --resilience 必填。
##   · 渔获序列的连续性：缺年份不能自动插值——插值等于替用户发明渔获量，
##     而 CMSY 的时间序列结构会把插出来的值当成观测。缺年就停下来说清楚
##     缺哪几年，让用户决定是补数据还是缩短序列。
##
## 产出：cmsypp_report.json（B/Bmsy、F/Fmsy、MSY、Bmsy、r、k 与分位区间）
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
options(stringsAsFactors = FALSE)
Sys.setlocale("LC_CTYPE", "en_US.UTF-8")

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!grepl("^--", args)]
if (length(pos) < 2) {
  stop("用法: Rscript run_cmsypp_from_csv.R <catch.csv> <out_dir> --resilience=Medium")
}
in_csv  <- pos[[1]]
out_dir <- pos[[2]]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
out_dir <- normalizePath(out_dir, winslash = "/", mustWork = TRUE)

opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[[1]]) else default
}
report_path <- file.path(out_dir, "cmsypp_report.json")

`%||%` <- function(a, b) if (is.null(a) || !length(a) || !is.finite(a)) b else a

fail <- function(msg, extra = list()) {
  jsonlite::write_json(c(list(model = "CMSY++", ok = FALSE, error = msg), extra),
                       report_path, auto_unbox = TRUE, pretty = TRUE, na = "null")
  cat("CMSY++ 运行失败：", msg, "\n")
  quit(status = 1, save = "no")
}

## ---- 1) 读渔获表 -----------------------------------------------------------
d <- try(read.csv(in_csv, stringsAsFactors = FALSE, check.names = FALSE,
                  fileEncoding = "UTF-8-BOM"), silent = TRUE)
if (inherits(d, "try-error")) {
  fail(paste0("读不了 ", basename(in_csv), "：", conditionMessage(attr(d, "condition"))))
}
names(d) <- tolower(trimws(names(d)))
pick <- function(cands, what, required = TRUE) {
  hit <- which(names(d) %in% cands)
  if (!length(hit)) {
    if (!required) return(NULL)
    fail(paste0("表里找不到", what, "列（认得的写法：", paste(cands, collapse = " / "),
                "）。表头实际是：", paste(names(d), collapse = ", ")))
  }
  names(d)[hit[[1]]]
}
c_year <- pick(c("year", "yr", "年份", "年"), "年份")
c_catch <- pick(c("catch", "catches", "landings", "yield", "removals",
                  "渔获", "渔获量", "产量", "捕捞量"), "渔获量")
c_cpue <- opt("cpue", NULL)
if (is.null(c_cpue) || !nzchar(c_cpue)) {
  c_cpue <- pick(c("cpue", "index", "idx", "abundance", "biomass", "指数", "丰度"), "CPUE", FALSE)
} else if (!(tolower(c_cpue) %in% names(d))) {
  fail(paste0("--cpue=", c_cpue, " 不在表头里。表头实际是：", paste(names(d), collapse = ", ")))
}

yr <- suppressWarnings(as.numeric(d[[c_year]]))
ct <- suppressWarnings(as.numeric(d[[c_catch]]))
ok_row <- is.finite(yr) & is.finite(ct) & ct >= 0
dropped <- sum(!ok_row)
yr <- yr[ok_row]; ct <- ct[ok_row]
bt <- if (is.null(c_cpue)) rep(NA_real_, length(yr)) else
  suppressWarnings(as.numeric(d[[c_cpue]][ok_row]))
if (!length(yr)) fail("筛掉空值后没有一行可用（year 与 catch 都必需，渔获不能为负）")
o <- order(yr); yr <- yr[o]; ct <- ct[o]; bt <- bt[o]
if (anyDuplicated(yr)) {
  dup <- unique(yr[duplicated(yr)])
  fail(paste0("年份有重复：", paste(head(dup, 8), collapse = "、"),
              "。同一年只能有一条渔获记录——如果是多个海区/船队，先合并或只取其一，",
              "合并方式会改变总量，这个决定不能由我替你做。"))
}
gaps <- setdiff(seq(min(yr), max(yr)), yr)
if (length(gaps)) {
  fail(paste0("渔获序列缺 ", length(gaps), " 个年份（", paste(head(gaps, 8), collapse = "、"),
              if (length(gaps) > 8) " …" else "", "）。CMSY 把这条序列当成连续的时间过程，",
              "缺年只能靠插值补——那等于替你发明渔获量，而模型会把插出来的值当真观测。",
              "请补数据，或把序列截到连续的那一段再跑。"))
}
if (length(yr) < 10) {
  fail(paste0("只有 ", length(yr), " 年。CMSY 靠「渔获长期上升-下降的形状」反推 r 与 k，",
              "十年内的序列通常还没走过一个完整的起伏。至少给 15 年，建议 25 年以上。"))
}

# 恢复力先验：官方只认这四个词，映射到 r 的先验区间
res <- opt("resilience", NULL)
if (is.null(res) || !nzchar(res)) {
  fail(paste0("缺 --resilience。官方用它把 r 的先验定成四档：",
              "High=[0.6,1.5]、Medium=[0.2,0.8]、Low=[0.1,0.4]、Very low=[0.05,0.1]。",
              "这是生物学判断，不是能从渔获里算出来的量——同一条序列标 High 与标 Low，",
              "MSY 能差三倍。请按物种生活史给一个：--resilience=High|Medium|Low|Very low"))
}
res_map <- c("high" = "High", "medium" = "Medium", "low" = "Low",
             "very low" = "Very low", "verylow" = "Very low")
res_key <- tolower(trimws(res))
if (!res_key %in% names(res_map)) {
  fail(paste0("--resilience=", res, " 不是官方认的档位。只能是 High / Medium / Low / Very low"))
}
res <- unname(res_map[[res_key]])
r_prior_txt <- switch(res, "High" = "[0.6, 1.5]", "Medium" = "[0.2, 0.8]",
                      "Low" = "[0.1, 0.4]", "Very low" = "[0.05, 0.1]")

stock <- opt("stock", "USER")
if (!nzchar(stock)) stock <- "USER"
has_cpue <- !is.null(c_cpue) && any(is.finite(bt))
if (!has_cpue) bt <- rep(NA_real_, length(yr))

## ---- 2) 装配成官方要的两份宽表 ---------------------------------------------
catch_tbl <- data.frame(Stock = stock, yr = as.integer(yr), ct = ct, bt = bt,
                        check.names = FALSE)
catch_file <- file.path(out_dir, "Catch_user.csv")
utils::write.csv(catch_tbl, catch_file, row.names = FALSE, na = "")

## ID 表：官方 35 列，除了少数几项我们都留空（NA）。留空是**有语义的**——
## 官方脚本对 NA 的 stb/intb/endb 会走各自的默认推导；给 0 会被当成真实先验。
id_cols <- c("Continent", "Region", "Subregion", "Stock", "Group", "Name",
             "ScientificName", "SpecCode", "Source", "MinOfYear", "MaxOfYear",
             "StartYear", "EndYear", "Flim", "Fpa", "Blim", "Bpa", "Bmsy",
             "MSYBtrigger", "Fmsy", "last_F", "Resilience", "r.low", "r.hi",
             "stb.low", "stb.hi", "int.yr", "intb.low", "intb.hi", "endb.low",
             "endb.hi", "btype", "e.creep", "force.cmsy", "Comments")
id_tbl <- as.data.frame(setNames(replicate(length(id_cols), NA_real_, simplify = FALSE),
                                 id_cols), stringsAsFactors = FALSE)
id_tbl$Stock <- stock
id_tbl$Name <- stock
id_tbl$ScientificName <- opt("scientific-name", stock)
id_tbl$StartYear <- min(yr)
id_tbl$EndYear <- max(yr)
id_tbl$Resilience <- res
id_tbl$btype <- if (has_cpue) "CPUE" else "None"
id_tbl$force.cmsy <- "FALSE"
id_tbl$Comments <- "assembled by run_cmsypp_from_csv.R"
id_file <- file.path(out_dir, "ID_user.csv")
utils::write.csv(id_tbl, id_file, row.names = FALSE, na = "")

## ---- 3) 交给官方脚本（复用示例包装器，含三处环境适配）---------------------
ref_dir <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "models", "cmsypp", "reference")
wrapper <- file.path(ref_dir, "run_cmsypp_example.R")
if (!file.exists(wrapper)) fail(paste0("找不到包装器：", wrapper))
rscript <- file.path(R.home("bin"), "Rscript.exe")
if (!file.exists(rscript)) rscript <- file.path(R.home("bin"), "Rscript")

Sys.setenv(CMSYPP_STOCK = stock,
           CMSYPP_CATCH_FILE = basename(catch_file),
           CMSYPP_ID_FILE = basename(id_file))
t0 <- Sys.time()
rc <- system2(rscript, c(shQuote(wrapper), shQuote(out_dir)),
              stdout = TRUE, stderr = TRUE)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
code <- attr(rc, "status")
if (is.null(code)) code <- 0
tail_txt <- paste(utils::tail(rc, 6), collapse = " | ")
if (code != 0) {
  fail(paste0("官方脚本以退出码 ", code, " 结束。最后几行：", tail_txt),
       list(console_tail = as.list(utils::tail(rc, 20))))
}

## ---- 4) 读回结果、补上人话 -------------------------------------------------
## 结果读官方自己写的 Out_*.csv（一行，列名稳定），不读包装器的 JSON：
## 那份 JSON 是为「人看」准备的（含 patches 这种嵌套数组），用 fromJSON 读回来
## 的层级与预期不一致，第一版因此把所有量都读成 NULL、把成功报成「状态量没产出」。
## CSV 是官方 append 的台账格式，列名就是它内部的变量名，最稳。
outs <- list.files(out_dir, pattern = "^Out_.*\\.csv$", full.names = TRUE)
if (!length(outs)) {
  fail(paste0("官方脚本跑完了但没有产出 Out_*.csv。控制台尾部：", tail_txt))
}
out_csv <- outs[order(file.mtime(outs), decreasing = TRUE)][1]
res_df <- try(read.csv(out_csv, check.names = FALSE, stringsAsFactors = FALSE),
              silent = TRUE)
if (inherits(res_df, "try-error") || !nrow(res_df)) {
  fail(paste0("读不了结果表 ", basename(out_csv), "。控制台尾部：", tail_txt))
}
## 台账是 append 的，多跑几次会有多行；取最后一行＝本次。
r1 <- as.list(res_df[nrow(res_df), , drop = FALSE])
num <- function(k) {
  v <- r1[[k]]
  if (is.null(v)) return(NULL)
  v <- suppressWarnings(as.numeric(unlist(v, use.names = FALSE))[1])
  if (!is.finite(v)) NULL else v
}
## patches 只在 JSON 里，单独取一次；取不到就算了，它只影响可追溯性。
patches_json <- try({
  j <- jsonlite::fromJSON(report_path, simplifyVector = FALSE)
  if (is.list(j) && !is.null(j$patches)) j$patches else NULL
}, silent = TRUE)
if (inherits(patches_json, "try-error")) patches_json <- NULL

bb <- num("last.B_Bmsy"); bb_lo <- num("lcl.last.B_Bmsy"); bb_hi <- num("ucl.last.B_Bmsy")
ff <- num("last.F_Fmsy"); ff_lo <- num("lcl.last.F_Fmsy"); ff_hi <- num("ucl.last.F_Fmsy")
if (is.null(bb)) {   # 只跑 CMSY（无 CPUE）时状态量在这几个字段
  bb <- num("rel_B_CMSY"); bb_lo <- num("2.5th.rel_B_CMSY"); bb_hi <- num("97.5th.rel_B_CMSY")
}
if (is.null(ff)) {
  ff <- num("rel_F_CMSY"); ff_lo <- num("2.5th.rel_F_CMSY"); ff_hi <- num("97.5th.rel_F_CMSY")
}
msy <- num("MSY"); msy_lo <- num("lcl.MSY"); msy_hi <- num("ucl.MSY")
bmsy <- num("Bmsy"); lastb <- num("last.B")
rr <- num("r_BSM"); if (is.null(rr)) rr <- num("r_CMSY")
kk <- num("k_BSM"); if (is.null(kk)) kk <- num("k_CMSY")

headline <- list()
add_h <- function(label, value, unit = "", lo = NULL, hi = NULL, hint = "") {
  if (is.null(value) || !is.finite(value)) return(invisible(NULL))
  headline[[length(headline) + 1]] <<- list(
    label_zh = label, value = round(value, 4), unit = unit,
    lo = if (is.null(lo)) NULL else round(lo, 4),
    hi = if (is.null(hi)) NULL else round(hi, 4), hint = hint)
}
add_h("B/Bmsy（末年）", bb, "", bb_lo, bb_hi, "2.5%–97.5% 后验分位；不是置信区间")
add_h("F/Fmsy（末年）", ff, "", ff_lo, ff_hi,
      if (has_cpue) "由 BSM 从 CPUE 估出" else "无 CPUE 时 CMSY 给的是相对值，不能与单种模型并列")
add_h("MSY", msy, "", msy_lo, msy_hi, "与渔获同单位/年")
add_h("Bmsy", bmsy, "", num("lcl.Bmsy"), num("ucl.Bmsy"), "与渔获同单位")
add_h("末年被捕生物量 B", lastb, "", num("lcl.last.B"), num("ucl.last.B"))
add_h("内禀增长率 r", rr, "1/yr", num("lcl.r_BSM") %||% num("lcl.r_CMSY"),
      num("ucl.r_BSM") %||% num("ucl.r_CMSY"))
add_h("环境容纳量 k", kk, "", num("lcl.k_BSM") %||% num("lcl.k_CMSY"),
      num("ucl.k_BSM") %||% num("ucl.k_CMSY"))

status_txt <- if (is.null(bb)) "状态量没产出" else
  if (bb >= 1) "B 高于 Bmsy" else if (bb >= 0.5) "B 低于 Bmsy 但仍在常见警戒线之上" else
    "B 已低于 0.5×Bmsy"

notes <- c(
  sprintf(paste0("用恢复力档 %s，对应 r 先验 %s。这一档是**判断**不是观测量：",
                 "官方只认 High/Medium/Low/Very low 四档，同一序列换档 MSY 会成倍变化。"),
          res, r_prior_txt),
  if (has_cpue) paste0("跑了 CMSY 与 BSM 两步（渔获 + ", c_cpue,
                      "）。F/Fmsy 取自 BSM；CPUE 与渔获不同源时，q 的估计会把两者口径差吸收进去。")
  else paste0("只跑了 CMSY 一步（没有 CPUE）。B/Bmsy 由渔获形状反推，",
              "F/Fmsy 是相对值，**不能**与 xsa/ss3 那类从年龄结构估出的 F 并列比较。"),
  sprintf(paste0("渔获序列 %d–%d 共 %d 年，连续无缺年（缺年会被拦下，不插值）。"),
          min(yr), max(yr), length(yr)),
  paste0("B/Bmsy 与 F/Fmsy 的区间是 2.5%–97.5% 后验分位，宽度反映的是数据信息量，",
         "不是抽样误差——窄不等于结论稳。"),
  paste0("同一份数据重跑，B/Bmsy 会在后验宽度内跳动（实测两次 0.657 与 0.690）——",
         "那是 MCMC 取样差异，不是数据或设定变了。要固定就设 jags.seed。"),
  "输入表的其它列被忽略：CMSY 只用年份、渔获与（可选的）一条 CPUE。"
)

out <- c(list(model = "CMSY++", ok = TRUE,
              input = list(file = basename(in_csv), n_years = length(yr),
                           year_range = c(min(yr), max(yr)), n_dropped = dropped,
                           catch_column = c_catch,
                           cpue_column = if (has_cpue) c_cpue else NULL,
                           total_catch = round(sum(ct), 2)),
              resilience = res, r_prior = r_prior_txt,
              status = status_txt,
              elapsed_sec = round(elapsed, 1),
              headline = headline, notes = notes),
           r1)
if (!is.null(patches_json)) out$patches <- patches_json
## 官方包装器把「改了哪几行」记成 patches。它比结果本身更值得留着：
## 这份报告是「官方脚本 + 三处环境适配 + 两处上游问题」跑出来的，
## 不写清楚，下一个人会以为官方原版能跑。
jsonlite::write_json(out, report_path, auto_unbox = TRUE, pretty = TRUE,
                     digits = 8, na = "null")

cat(sprintf("CMSY++ %.1f s | %d 年（%d–%d）| 恢复力 %s\n",
            elapsed, length(yr), min(yr), max(yr), res))
if (!is.null(bb)) cat(sprintf("B/Bmsy = %.3f [%.3f, %.3f]  %s\n", bb, bb_lo, bb_hi, status_txt))
if (!is.null(ff)) cat(sprintf("F/Fmsy = %.3f [%.3f, %.3f]\n", ff, ff_lo, ff_hi))
if (!is.null(msy)) cat(sprintf("MSY = %.2f  Bmsy = %.2f\n", msy, bmsy))
cat("done\n")
