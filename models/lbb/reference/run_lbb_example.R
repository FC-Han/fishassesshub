# LBB 官方脚本跑通（SISTA16/LBB 的 LBB_33a.R + 官方示例数据）
#
# 为什么不是「装个包」：渔业的 LBB 没有 R 包（CRAN 上的 lfda 是另一个东西，
# LBB 也没有 CRAN 包），官方发布形态就是**一个 1000 多行的 R 脚本 + 两份 CSV**。
# 所以「跑通」的正确形态是：用官方脚本跑官方数据，不改算法。
#
# 本脚本做三件事，都不改 LBB_33a.R 本身：
#   1) 提供无头图形设备（脚本里写死了 windows()，Rscript 下会开真窗口）
#   2) 换 stock（脚本第 26 行硬编码 Stock <- "Ille_coi_AD"）
#   3) 把控制台输出里的关键量抓成 JSON
#
# 抓取方式说明：LBB_33a.R 的结论只 `cat()` 到控制台，没有返回值也没有 CSV 输出。
# 所以只能 sink 捕获文本再正则——这是「脚本不是包」的直接后果，
# 不是偷懒。真要稳定取数，得 fork 一份脚本改成返回 list，那样就不再是官方脚本了。

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(R2jags)
  library(crayon)
  library(jsonlite)
})

lbb_dir <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "external", "LBB")
script  <- file.path(lbb_dir, "LBB_33a.R")
## 输出目录：argv[1] 优先（自动调度会传本次专用的 run_dir），缺省退回固定探测目录。
out_dir <- local({
  a <- commandArgs(trailingOnly = TRUE)
  if (length(a) >= 1 && nzchar(a[[1]])) a[[1]] else file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "lbb_probe")
})
out_dir <- normalizePath(out_dir, winslash = "/", mustWork = FALSE)
dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

stock <- "Ille_coi_AD"   # 官方示例 ID 表里的第一条（Illex coindetii，1996–2016 抽样年）

# ---- 1) 无头设备：脚本在 Windows 下调用 windows()，这里替换成 png ----
attach(list(windows = function(...) grDevices::png(tempfile(fileext = ".png"),
                                                   width = 1200, height = 800)),
       name = "lbb_headless", warn.conflicts = FALSE)

# ---- 2) 生成一份「只改了 Stock 行」的副本，原脚本不动 ----
src <- readLines(script, warn = FALSE, encoding = "UTF-8")
hit <- grep('^Stock\\s+<-', src)
stopifnot(length(hit) == 1)
src[hit] <- sprintf('Stock       <-  "%s"', stock)
tmp <- file.path(out_dir, "LBB_33a_stock.R")
writeLines(src, tmp, useBytes = TRUE)

# ---- 3) 跑，边跑边把控制台输出存下来 ----
old_wd <- getwd()
setwd(lbb_dir)                       # 脚本按相对路径读 Example_Dat.csv
log_path <- file.path(out_dir, "lbb_console.log")
zz <- file(log_path, open = "wt", encoding = "UTF-8")
sink(zz, split = TRUE)
t0 <- Sys.time()
err <- tryCatch({
  sys.source(tmp, envir = new.env(parent = globalenv()))
  NULL
}, error = function(e) e)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
sink()
close(zz)
setwd(old_wd)

if (!is.null(err)) {
  cat("LBB 运行失败：", conditionMessage(err), "\n")
  quit(status = 1)
}

# ---- 4) 从控制台文本里抓量 ----
txt <- readLines(log_path, warn = FALSE, encoding = "UTF-8")
grab <- function(label) {
  # 形如 "B/Bmsy    = 0.4 (0.21-0.56)"
  # 两个坑：①标签本身可能含数字（B/B0 里的 0），所以必须先切掉 "=" 左边再取数，
  #        否则会把标签里的 0 当成估计值；②区间用 hyphen 连接且两侧无空格
  #        （"1.8-3.1"），所以不能用 split("-")，要用整段括号匹配。
  ln <- grep(paste0("^\\s*", label, "\\s*="), txt, value = TRUE)
  if (!length(ln)) return(NULL)
  rest <- sub("^[^=]*=", "", ln[length(ln)])
  est <- suppressWarnings(as.numeric(regmatches(rest, regexpr("-?[0-9.]+", rest))))
  m <- regmatches(rest, regexec("\\(\\s*(-?[0-9.]+)\\s*-\\s*(-?[0-9.]+)\\s*\\)", rest))[[1]]
  if (length(m) == 3) list(est = est, lo = as.numeric(m[2]), hi = as.numeric(m[3]))
  else list(est = est, lo = NA_real_, hi = NA_real_)
}

# 只抓「数值紧跟在标签后面」的量。刻意不要 Lc95：那行是
# "Lc95 = 8.25, alpha=1.44 (1.39-1.49)"，括号属于 alpha 不属于 Lc95，
# 按行抓会把 alpha 的区间挂到 Lc95 头上（第一版就这么错过一次）。
metrics <- c("Linf", "Lc50", "M/K", "F/M", "B/B0", "B/Bmsy", "Y/R'")

# 行内的 F/K、Z/K：它们和 F/M 挤在同一行（"F/M = 2.3 (1.8-3.1), F/K=3.5 (3.1-3.9), ..."），
# 不能按行首匹配，只能按键名整段匹配。
grab_inline <- function(key) {
  pat <- paste0(key, "\\s*=\\s*(-?[0-9.]+)\\s*(\\(\\s*(-?[0-9.]+)\\s*-\\s*(-?[0-9.]+)\\s*\\))?")
  hits <- Filter(function(x) length(x) >= 2, regmatches(txt, regexec(pat, txt)))
  if (!length(hits)) return(NULL)
  h <- hits[[length(hits)]]
  list(est = as.numeric(h[2]),
       lo = if (length(h) >= 4 && nzchar(h[4])) as.numeric(h[4]) else NA_real_,
       hi = if (length(h) >= 5 && nzchar(h[5])) as.numeric(h[5]) else NA_real_)
}

res <- lapply(metrics, function(m) grab(m))
names(res) <- metrics
for (k in c("F/K", "Z/K")) res[[k]] <- grab_inline(k)
metrics <- c(metrics, "F/K", "Z/K")

report <- list(
  model = "LBB (Length-based Bayesian Biomass estimator)",
  script = "LBB_33a.R（SISTA16/LBB 官方脚本，未改算法）",
  script_md5 = as.character(tools::md5sum(script)),   # digest 包未装，报 md5 不冒充 sha256
  stock = stock,
  dataset = "Example_Dat.csv / Example_ID.csv（官方随脚本分发）",
  engine = list(r = R.version.string, r2jags = as.character(packageVersion("R2jags")),
                jags = "5.0 (D:/JAGS)"),
  elapsed_sec = round(elapsed, 1),
  metrics = res,
  notes = "脚本只 cat 到控制台，这里 sink 下来正则抓取；区间是脚本自身打印的括号内数值"
)
con <- file(file.path(out_dir, "lbb_report.json"), open = "wb")
writeLines(enc2utf8(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = 6)),
           con, useBytes = TRUE)
close(con)

cat("\n==== LBB（stock =", stock, "）耗时", round(elapsed, 1), "秒 ====\n")
for (m in metrics) {
  v <- res[[m]]
  if (is.null(v)) next
  cat(sprintf("  %-8s = %.3f%s\n", m, v$est,
              if (is.finite(v$lo)) sprintf("  (%.3f - %.3f)", v$lo, v$hi) else ""))
}
