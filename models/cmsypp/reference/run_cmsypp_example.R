## CMSY++ 官方脚本的无交互包装器
## ---------------------------------------------------------------------------
## 官方 CMSY++16.R 是给 RStudio 用的交互脚本，有两处在 Rscript 下会直接失败：
##   (1) `setwd(dirname(rstudioapi::getActiveDocumentContext()$path))`
##       —— Rscript 没有 RStudio 上下文，rstudioapi 要么未装、要么返回空。
##   (2) `windows(14, 9)` 开绘窗 —— Rscript 无图形设备。
## 本包装器只做这两处环境适配（外加指定 stock），**不改任何算法与参数**。
## 改写内容会写进 cmsypp_report.json 的 patches 字段，便于复核。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
options(stringsAsFactors = FALSE)

## 官方脚本开头会自动 install.packages() 补依赖，但它没设 mirror；
## 在 Rscript 下没有默认 mirror，会报 "trying to use CRAN without setting a mirror"。
## 这是配置缺失，不是算法问题 —— 补上 mirror 与私有库即可。
options(repos = c(CRAN = "https://cloud.r-project.org"))
.libPaths(c(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"), .libPaths()))

## 输出目录：argv[1] 优先，缺省退回固定探测目录。
## 注意这里比别的脚本多一步：官方 CMSY++16.R 是按**工作目录相对路径**被
## readLines("CMSY++16.R") 读进来的，所以输出目录必须同时充当工作目录，
## 且里面得有那份脚本。调度时 run_dir 每次都是全新的空目录，所以先把它搬过去。
## 不搬的结果是 readLines 直接报 cannot open file —— 看起来像「CMSY 坏了」，
## 其实只是脚本不在场。
script_path <- local({
  a <- commandArgs(trailingOnly = FALSE)
  hit <- grep("^--file=", a, value = TRUE)
  if (length(hit)) normalizePath(sub("^--file=", "", hit[1]), winslash = "/") else NA_character_
})
ref_dir <- if (!is.na(script_path)) dirname(script_path) else file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "models", "cmsypp", "reference")
## 官方发布包整包在 external/cmsyPlusPlus（脚本 + 两份训练表 + 神经网络权重 ffnn.bin）
pkg_dir <- normalizePath(file.path(ref_dir, "..", "..", "..", "external", "cmsyPlusPlus"),
                         winslash = "/", mustWork = FALSE)
if (!dir.exists(pkg_dir)) pkg_dir <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "external", "cmsyPlusPlus")

work <- local({
  a <- commandArgs(trailingOnly = TRUE)
  if (length(a) >= 1 && nzchar(a[[1]])) a[[1]] else file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "cmsypp_work")
})
work <- normalizePath(work, winslash = "/", mustWork = FALSE)
dir.create(work, showWarnings = FALSE, recursive = TRUE)

need <- c("CMSY++16.R", "Train_Catch_9e.csv", "Train_ID_9e.csv", "ffnn.bin")
for (f in need) {
  src_f <- file.path(pkg_dir, f)
  dst_f <- file.path(work, f)
  if (file.exists(src_f) && !file.exists(dst_f)) file.copy(src_f, dst_f, overwrite = FALSE)
}
miss <- need[!file.exists(file.path(work, need))]
if (length(miss)) {
  stop("工作目录缺官方文件: ", paste(miss, collapse = ", "),
       "（应在 ", pkg_dir, " 下；ffnn.bin 是 B/Bmsy 用的神经网络权重，缺了跑不出状态量）")
}

setwd(work)

stock <- Sys.getenv("CMSYPP_STOCK", "")

## —— 环境适配 1：绘图。attach 到 search path，这样脚本里的
##    `rm(list = ls())` 只清全局环境、不会把这个桩清掉（LBB 用同一手法）。
attach(list(windows = function(...) invisible(NULL)), name = "cmsypp_compat")
options(device = function(...) grDevices::pdf(file = NULL))
grDevices::pdf(file = NULL)   # 占住一个设备，避免 dev.off() 之后无设备可画

src <- readLines("CMSY++16.R", warn = FALSE)
patches <- list()

## —— 环境适配 2：去掉 rstudioapi，直接 cd 到脚本所在目录（即本工作目录）
i <- grep("rstudioapi::getActiveDocumentContext", src)
if (length(i) == 1) {
  patches[[length(patches) + 1]] <- list(
    line = i,
    before = trimws(src[i]),
    after = 'setwd(".")  # 工作目录已由包装器设好',
    reason = "Rscript 下无 RStudio 上下文；官方这行只为把 wd 切到脚本目录"
  )
  src[i] <- 'setwd(".")'
}

## —— 可配置项：默认只跑官方注释里点名的那个 stock
if (nzchar(stock)) {
  j <- grep('^\\s*stocks\\s*<-\\s*"ple\\.27\\.7d"', src)
  if (length(j) == 1) {
    patches[[length(patches) + 1]] <- list(
      line = j,
      before = "stocks <- \"ple.27.7d\"（官方默认：只跑这一个）",
      after = sprintf('stocks <- "%s"', stock),
      reason = "指定待分析 stock"
    )
    src[j] <- sprintf('stocks <- "%s"', stock)
  }
}

sink("cmsypp_console.log", split = TRUE)
## 官方脚本把 outfile 当「持久台账」而不是「本次运行的产物」：
## 表头与结果行都是 append=T，于是同一目录跑第二次会把
## [header][row][header][row] 串在一个文件里，表头混进行数据中间。
## 批量跑或重跑时这会静默产出一个「看起来有多条记录」的 csv。
## 所以跑前清掉本工作目录里的旧 Out_*.csv —— 这个目录是专用的（out/cmsypp_work），
## 删 Out_* 是安全的，且数量会记进报告。
stale <- list.files(".", pattern = "^Out_.*\\.csv$")
if (length(stale)) file.remove(stale)

t0 <- Sys.time()
env <- new.env(parent = globalenv())
eval(parse(text = src), envir = env)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
cat(sprintf("\n[wrapper] elapsed %.1f s\n", elapsed))
sink()

## 结果在 outfile 指向的 csv 里（脚本每次 append 一行）
outfile <- env$outfile
cat("outfile:", outfile, "\n")
res <- read.csv(outfile, check.names = FALSE)
res$elapsed_sec <- elapsed
res$patches <- I(list(patches))
jsonlite::write_json(res, "cmsypp_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 8, na = "null")
cat("rows:", nrow(res), "\n")
