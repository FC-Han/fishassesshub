## 用 ss3sim 造一份带真值的数据，供「只有观测」的模型（SPiCT / JABBA / CMSY / DB-SRA）做回收检验
## ---------------------------------------------------------------------------
## 为什么需要这一步
##   那四个模型平时只能吃渔获（和指数），它们的结论没法判对错——因为没有真值。
##   ss3sim 是唯一能同时给出「真值」和「按真值生成的可观测数据」的东西：
##   OM 跑完，真值是 OM 自己报的（SSB_Virgin / SSB_MSY / annF_MSY / Dead_Catch_MSY），
##   观测是 OM 的期望值再叠一层抽样噪声。
##
## 为什么不用默认场景（setup_scenarios_defaults 的原值）
##   默认：F 恒为 0.1052，指数只有 62–100 年的 20 个点，那一段耗竭率只在 0.34–0.45 之间晃。
##   对剩余产量模型来说，这等于「只给一小段平缓曲线」，Bmsy 与 K 几乎不可识别——
##   跑出来的偏差主要是数据设计造成的，不能算成模型能力。
##   所以这里换成「F 先升后降 + 全程年际指数」，让耗竭率走完 1.0 → 低点 → 回升。
##
## 纪律
##   1. 真值只从 OM 取，不从 EM 取。EM 是「被检验者」，用它的结果当真值就是循环论证。
##   2. 不为了让某个模型好看而调 F 曲线。曲线的唯一目标是「有对比度」，不是「好估」。
##   3. 观测误差按公开的抽样机制生成（si.sds_obs），不手工扰动数据。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages({
  library(ss3sim)
  library(r4ss)
})

args <- commandArgs(trailingOnly = TRUE)
n_iter <- if (length(args) >= 1) as.integer(args[[1]]) else 1L
work <- if (length(args) >= 2) args[[2]] else file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "ss3sim_truth")
dir.create(work, showWarnings = FALSE, recursive = TRUE)
setwd(work)

## ss3sim 自带的 ss3.exe 优先于 PATH（上一轮的实测结论：改 PATH 不生效，
## EM 的 Report.sso 头写的是 V3.30.24.2）。这里仍设 PATH，只为在有外来二进制时保持一致。
Sys.setenv(PATH = paste(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "SS3"), Sys.getenv("PATH"), sep = .Platform$path.sep))

simdf <- setup_scenarios_defaults()

## --- 渔获动力学：F 从 0.02 升到 0.22（26→68 年），再降到 0.04（69→100 年）--------
## 45 + 32 = 77 年？不：26:68 是 43 年，69:100 是 32 年，共 75 年。下面按长度自动对齐。
f_up <- seq(0.02, 0.22, length.out = 43)   # 26..68
f_dn <- seq(0.22, 0.04, length.out = 32)   # 69..100
stopifnot(length(f_up) + length(f_dn) == 75)
simdf[["cf.years.1"]] <- "26:100"
simdf[["cf.fvals.1"]] <- paste0(
  "c(", paste(sprintf("%.6f", c(f_up, f_dn)), collapse = ","), ")"
)

## --- 指数：全程年度调查，CV 0.15（接近真实底拖调查的量级）--------------------------
simdf[["si.years.2"]] <- "26:100"
simdf[["si.sds_obs.2"]] <- "0.15"
simdf[["si.month.2"]] <- "1"

## 组成样本保持默认（对剩余产量模型无用，但去掉会让 EM 变成完全不同的模型）。
## 注意：run_ss3sim 的 iterations 是「要跑哪几个迭代编号」，不是「跑几次」。
## 写 iterations = n_iter 当 n_iter = 3 时只会跑编号 3 的那一次（上一轮实测：
## 3 轮总共 167.7 s ≈ 单轮 154 s，目录里只剩 s<id>/3，其余两个从未生成）。
t0 <- Sys.time()
res <- try(run_ss3sim(iterations = seq_len(n_iter), simdf = simdf, parallel = FALSE),
           silent = TRUE)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
if (inherits(res, "try-error")) {
  cat("FAILED:", conditionMessage(attr(res, "condition")), "\n")
  quit(status = 1)
}
cat("ss3sim done in", round(elapsed, 1), "s\n")

## --- 定位场景目录（ss3sim 用 s<随机数> 命名，不能写死）----------------------------
scen <- list.dirs(".", recursive = FALSE)
scen <- basename(scen[grepl("^s[0-9]+$", basename(scen))])
if (length(scen) == 0) stop("找不到场景目录 s<数字>")
cat("scenario dir:", scen, "\n")

rows <- list()
for (it in seq_len(n_iter)) {
  om_dir <- file.path(scen, it, "om")
  em_dir <- file.path(scen, it, "em")
  om <- SS_output(om_dir, verbose = FALSE, printstats = FALSE)
  em <- SS_output(em_dir, verbose = FALSE, printstats = FALSE)

  dq <- om$derived_quants
  g <- function(nm) as.numeric(dq[nm, "Value"])
  truth <- list(
    iteration  = it,
    ssb_virgin = g("SSB_Virgin"),
    ssb_msy    = g("SSB_MSY"),
    f_msy      = g("annF_MSY"),
    msy        = g("Dead_Catch_MSY"),
    bmsy_over_b0 = g("B_MSY/SSB_unfished"),
    steep      = as.numeric(om$parameters["SR_BH_steep", "Value"]),
    sigma_r    = as.numeric(om$parameters["SR_sigmaR", "Value"])
  )

  ts <- om$timeseries[om$timeseries$Era == "TIME", ]
  dat <- data.frame(
    year      = ts$Yr,
    ssb       = ts$SpawnBio,
    recr      = ts$Recruit_0,
    f         = ts[["F:_1"]],
    catch     = ts[["dead(B):_1"]],
    depletion = ts$SpawnBio / truth$ssb_virgin,
    b_bmsy    = ts$SpawnBio / truth$ssb_msy,
    f_fmsy    = ts[["F:_1"]] / truth$f_msy
  )

  ## 观测指数：用 EM 输入文件里那一列（= OM 期望值 × 抽样误差）。
  ## 不用 OM 的 Vuln_bio——那是无误差真值，喂给模型等于送答案。
  idx <- em$cpue[em$cpue$Fleet == 2, c("Yr", "Obs", "SE", "SE_input")]
  names(idx) <- c("year", "index", "se", "se_input")
  idx <- idx[order(idx$year), ]

  ## 相对化：真实 CPUE 不会是 1e9 量级。除以自身均值只改 q，不改任何被估参数的形状。
  idx$index_rel <- idx$index / mean(idx$index)

  rows[[it]] <- list(truth = truth, series = dat, index = idx)
  cat(sprintf("iter %d: SSB0 %.4e  SSB_MSY %.4e  F_MSY %.5f  MSY %.4e  depl %.3f->%.3f\n",
              it, truth$ssb_virgin, truth$ssb_msy, truth$f_msy, truth$msy,
              min(dat$depletion), dat$depletion[nrow(dat)]))
}

## --- 落盘 ------------------------------------------------------------------------
dir.create("inputs", showWarnings = FALSE)
for (it in seq_len(n_iter)) {
  r <- rows[[it]]
  d <- file.path("inputs", sprintf("iter%02d", it))
  dir.create(file.path(d, "spict"), showWarnings = FALSE, recursive = TRUE)
  dir.create(file.path(d, "catchonly"), showWarnings = FALSE, recursive = TRUE)

  ## SPiCT：time 用年份的整数部分（年度数据），flag = 1 表示观测
  write.csv(data.frame(time = r$series$year, obsC = r$series$catch, flag = 1L),
            file.path(d, "spict", "catch.csv"), row.names = FALSE)
  write.csv(data.frame(time = r$index$year, obsI = r$index$index_rel, flag = 1L),
            file.path(d, "spict", "index.csv"), row.names = FALSE)

  ## 只看渔获的三个（CMSY / DB-SRA 用同一个文件，格式一致：year, catch）
  ## 必须去掉前置零年：本 OM 前 25 年 F=0（未开发），所以渔获恒为 0。
  ## 实测后果（上一轮）：cmsy_run.R 用 which.min(ct) 找「渔获最低年」来锚定中期
  ## 生物量窗口，25 个零把它锚到第 4 年，窗口落错位置，r-k 轨迹几乎全不可行，
  ## 搜索 20 分钟零字节日志、不终止。这不是 CMSY 的 bug——真实渔获序列里
  ## 也不存在「渔业开始之前」的记录。所以按「渔业开始之后的序列」给输入。
  catch_only <- r$series[r$series$catch > 0, c("year", "catch")]
  write.csv(catch_only, file.path(d, "catchonly", "catch.csv"), row.names = FALSE)
  ## JABBA 需要 cpue 与 se（与渔获同年对齐；调查只在 26 年起，所以先取交集）
  m <- merge(r$series[, c("year", "catch")], r$index[, c("year", "index_rel", "se_input")],
             by = "year")
  write.csv(m, file.path(d, "jabba_input.csv"), row.names = FALSE)

  ## 真值
  jsonlite::write_json(r$truth, file.path(d, "truth.json"),
                       auto_unbox = TRUE, pretty = TRUE, digits = NA)
  write.csv(r$series, file.path(d, "truth_series.csv"), row.names = FALSE)
  write.csv(r$index, file.path(d, "index_observed.csv"), row.names = FALSE)
}

jsonlite::write_json(
  list(scenario = scen, n_iter = n_iter, elapsed_sec = round(elapsed, 1),
       f_ramp = sprintf("0.02->0.22 (yr26-68), 0.22->0.04 (yr69-100)"),
       index = "annual yr26-100, lognormal sd 0.15"),
  "run_meta.json", auto_unbox = TRUE, pretty = TRUE
)
cat("done\n")
