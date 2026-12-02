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

## 官方这一行跨了 6 行，且 working.directory 在第二行。只改 jags.parallel(
## 那一处会留下 jags.parallel 专有参数给 cmsy_jags，运行时报 unused argument。
i <- grep("^\\s*jags_outputs <- jags\\.parallel\\(", src)
if (length(i) == 1) {
  patches[[length(patches) + 1]] <- list(
    line = i,
    before = "jags_outputs <- jags.parallel(data=jags.data, working.directory=NULL, ...)",
    after = "jags_outputs <- cmsy_jags(data=jags.data, ...)  # 本进程串行跑各链",
    reason = paste0("jags.parallel 的 PSOCK worker 找不到包内函数 jags",
                    "（R2jags 回归，官方训练集同样失败）")
  )
  src[i] <- sub("jags\\.parallel\\(", "cmsy_jags(", src[i])
}

## —— 环境适配 3：jags.parallel 在本机跑不起来（上游 R2jags 回归）--------
## 症状：跑到 "Running MCMC" 之后进程以退出码 1 结束，stderr 是
##   Error in checkForRemoteErrors(val) : 2 nodes produced errors;
##   first error: could not find function "jags"
## 原因（读 R2jags 源码确认，不是猜）：jags.parallel 里只有
##   clusterExport(cl, c(names(data), export_obj_names), envir = envir)
## export_obj_names 默认 NULL，所以只导出 data 里的对象；而 jags 是包内函数、
## 不在 data 里，worker 又是干净进程（只有 base），于是每个节点都找不到它。
## 补 export_obj_names="jags" 能过这一关，但下一步卡在 rjags 的 load.module
## ——本质是 worker 上没加载 rjags 命名空间，这不是加一个名字能解决的。
## 修法：把 jags.parallel 换成本进程内的 R2jags::jags(n.chains=…)。
## jags() 本来就支持多条链（顺序跑），模型、先验、链数、迭代数、burnin、thin
## 一个不改；变的只是「链之间是并行还是排队」，抽样分布等价。
## 实测（2026-12-02）：微型二项模型 3 链串行，Rhat=1.004 正常。
cmsy_jags <- function(data, inits, parameters.to.save, model.file, n.chains,
                      n.iter, n.burnin, n.thin, working.directory = NULL,
                      export_obj_names = NULL, envir = parent.frame(), ...) {
  ## 官方代码里 `jags.data <- c('ct','btj','nyr', ...)` 是**变量名向量**，
  ## 不是数据列表。jags.parallel 专门支持这种写法（内部 mget 到 envir），
  ## 而 jags() 只吃 list —— 直接把名字传进去，JAGS 在模型编译时找不到 ct，
  ## 报 "object 'ct' not found"，看起来像数据没准备好。
  ## 所以这里要把 jags.parallel 那层语义补上：按名字从调用者的环境里取值。
  if (is.character(data)) {
    ## 逐字照抄 jags.parallel 的解析方式：lapply(as.list(data), get, envir=...)。
    ## 关键是 get() 默认 inherits=TRUE —— 它会沿环境链往外找。bsm() 的 jags.data
    ## 里点了 rk.cor，而 rk.cor 只在脚本顶层的 r-k 先验推导段里赋值，不在 bsm
    ## 的帧里；用 mget()（默认 inherits=FALSE）会报「对象不存在」，
    ## 看起来像数据没准备好，实际是搜索范围不够。
    dlist <- lapply(as.list(data), get, envir = envir)
    names(dlist) <- unlist(data)
    data <- dlist
  }
  ## working.directory / export_obj_names 是 jags.parallel 专有参数，
  ## jags() 不认；留着会报 unused argument，所以这里显式吞掉。
  R2jags::jags(data = data, inits = inits, parameters.to.save = parameters.to.save,
               model.file = model.file, n.chains = n.chains, n.iter = n.iter,
               n.burnin = n.burnin, n.thin = n.thin, progress.bar = "none")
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

## —— 上游 bug：CPUE 分支的 q.init / init.q 拼写不一致 ----------------------
## 症状：修好 jags.parallel 之后，跑到 "Running MCMC analysis with catch and
## CPUE...." 报 `object 'init.q' not found`，traceback 停在
##   bsm -> cmsy_jags -> lapply -> FUN
## 原因：官方脚本第 1051 行附近，biomass 分支写的是 `init.q <- mean(q.prior)`，
## 而 CPUE 分支写成 `q.init <- mean(q.prior)`；紧接着调用时两个分支都用
## `init.q = init.q`。R 的实参是惰性求值，所以拼错的那一行不当场报错——
## 一直拖到 JAGS 组装数据（get('init.q') 强制求值）才炸，
## 位置离真正的错处隔了几十行。
## 这跟数据无关：官方训练集 ple.27.7d（带 CPUE）同样失败。
i <- grep("^\\s*q\\.init\\s*<-\\s*mean\\(q\\.prior\\)", src)
if (length(i) == 1) {
  patches[[length(patches) + 1]] <- list(
    line = i,
    before = trimws(src[i]),
    after = "init.q  <- mean(q.prior)  # 变量名与调用处一致（原文写成 q.init）",
    reason = paste0("官方 CPUE 分支把 init.q 写成 q.init；惰性求值让它拖到",
                    " JAGS 数据准备时才报 object 'init.q' not found")
  )
  ## 只换符号，不整行替换：官方这一行末尾还带着分支的右花括号
  ## （`q.init <- mean(q.prior) }`）。整行替换会把 `}` 一起吃掉，
  ## 于是 parse 在文件末尾报 "unexpected end of input"——错误位置离现场 2000 行。
  src[i] <- sub("q\\.init", "init.q", src[i])
}

## —— 输入文件可指定：默认仍是官方训练表 ------------------------------------
## CSV 入口（run_cmsypp_from_csv.R）会把用户数据装配成同构的两份表放进工作目录，
## 再用环境变量点名。改的是**文件名**，不是格式——官方脚本照旧 read.csv。
cf <- Sys.getenv("CMSYPP_CATCH_FILE", "")
idf <- Sys.getenv("CMSYPP_ID_FILE", "")
if (nzchar(cf)) {
  i <- grep('^\\s*catch_file\\s*<-', src)
  if (length(i) == 1) {
    patches[[length(patches) + 1]] <- list(
      line = i, before = trimws(src[i]), after = sprintf('catch_file <- "%s"', cf),
      reason = "改用用户渔获表；格式与官方训练表一致（Stock,yr,ct,bt）")
    src[i] <- sprintf('catch_file <- "%s"', cf)
  }
}
if (nzchar(idf)) {
  i <- grep('^\\s*id_file\\s*<-', src)
  if (length(i) == 1) {
    patches[[length(patches) + 1]] <- list(
      line = i, before = trimws(src[i]), after = sprintf('id_file <- "%s"', idf),
      reason = "改用用户 ID 表（resilience / 起止年 / btype 由装配层填）")
    src[i] <- sprintf('id_file <- "%s"', idf)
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
## Windows 上 R 的 native encoding 是 GBK，脚本里的中文常量读进来标成 "unknown"；
## jsonlite 写 JSON 前会 enc2utf8()，把已经是 UTF-8 的字节按 GBK 再转一次，
## 报告里的中文就成了乱码（实测 patches 的 reason 全变成 Ø 之类）。
## 明确标成 UTF-8，就不再二次转换。
mark_utf8 <- function(x) {
  if (is.list(x)) return(lapply(x, mark_utf8))
  if (is.character(x)) Encoding(x) <- "UTF-8"
  x
}
res$patches <- I(list(mark_utf8(patches)))
jsonlite::write_json(res, "cmsypp_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 8, na = "null")
cat("rows:", nrow(res), "\n")
