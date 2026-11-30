## ss3sim 重跑确定性检验
## ---------------------------------------------------------------------------
## 为什么这是 L1 的地基：ss3sim 的产物是「模拟数据 + 从数据里估回来的值」。
## 如果连跑两次生成的**数据**不同，那么
##   (a) 任何一个回收误差数字都只属于那一次运行，不可复现；
##   (b) OM 与 EM 的差异里混进了「两次随机抽取不同」这一项，
##       无法归因到估计方法上。
##
## setup_scenarios_defaults() 的场景表里**没有 seed 列**（实测 colnames 15 个，
## 无 seed）。这既可能是「内部固定了种子」，也可能是「靠 rnorm 默认流」。
## 两种情况的后果完全不同，所以必须实测，不能靠读文档推断。
##
## 判据：同机连跑两次，两次生成的 OM Report.sso 时序表若逐位相同 → 确定性成立。
## 若有任何差异 → 记录差异量级，并把「需固定种子」写进 limitation。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages({ library(ss3sim); library(r4ss) })

root <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "ss3sim_det")
dir.create(root, showWarnings = FALSE, recursive = TRUE)

ss3_bin <- file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "SS3")
Sys.setenv(PATH = paste(ss3_bin, Sys.getenv("PATH"), sep = .Platform$path.sep))

## 跑两次到两个独立工作目录，互不干扰
run_once <- function(tag) {
  wd <- file.path(root, tag)
  dir.create(wd, showWarnings = FALSE, recursive = TRUE)
  old <- setwd(wd); on.exit(setwd(old), add = TRUE)
  t0 <- Sys.time()
  res <- try(run_ss3sim(iterations = 1,
                        simdf = setup_scenarios_defaults(),
                        parallel = FALSE), silent = TRUE)
  el <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
  if (inherits(res, "try-error"))
    stop(tag, " 运行失败: ", conditionMessage(attr(res, "condition")))
  ## 找出这次新建的场景目录
  scen <- list.dirs(wd, recursive = FALSE)
  scen <- scen[grepl("/s[0-9]+$", scen)]
  if (!length(scen)) stop(tag, " 下没有场景目录")
  list(dir = scen[order(file.mtime(scen), decreasing = TRUE)][1],
       elapsed = el)
}

cat("== 第一次 ==\n"); a <- run_once("run_a"); cat("  ", a$dir, sprintf("%.1fs", a$elapsed), "\n")
cat("== 第二次 ==\n"); b <- run_once("run_b"); cat("  ", b$dir, sprintf("%.1fs", b$elapsed), "\n")

## ---- 对照 OM 时序 ----------------------------------------------------------
om_a <- SS_output(file.path(a$dir, "1", "om"), verbose = FALSE, printstats = FALSE)
om_b <- SS_output(file.path(b$dir, "1", "om"), verbose = FALSE, printstats = FALSE)
ts_a <- om_a$timeseries[om_a$timeseries$Era == "TIME", ]
ts_b <- om_b$timeseries[om_b$timeseries$Era == "TIME", ]

cols <- c("SpawnBio", "Recruit_0", "Bio_all")
cmp <- lapply(cols, function(cl) {
  x <- ts_a[[cl]]; y <- ts_b[[cl]]
  list(column = cl,
       identical = identical(x, y),
       max_abs_rel = max(abs((y - x) / x)),
       n_diff = sum(x != y))
})

## 递归遍历任意嵌套的 list 求最大相对差
## （easyRecovery 返回的结构随版本变，不硬编码 $SSB$Mohns_rho）
max_rel <- function(z) {
  if (is.numeric(z) && length(z)) return(max(abs(z), na.rm = TRUE))
  if (is.list(z)) {
    v <- vapply(z, function(e) {
      r <- try(max_rel(e), silent = TRUE)
      if (inherits(r, "try-error")) 0 else r
    }, numeric(1))
    return(if (length(v)) max(v, na.rm = TRUE) else 0)
  }
  0
}
rec <- try(easyRecovery(.om_dir = file.path(a$dir, "1", "om"),
                        .em_dir = file.path(b$dir, "1", "em")), silent = TRUE)

## ---- 对照 EM 的 Report.sso（更硬：这是 nlminb 优化出来的值） ---------------
em_a <- SS_output(file.path(a$dir, "1", "em"), verbose = FALSE, printstats = FALSE)
em_b <- SS_output(file.path(b$dir, "1", "em"), verbose = FALSE, printstats = FALSE)
ts_ea <- em_a$timeseries[em_a$timeseries$Era == "TIME", ]
ts_eb <- em_b$timeseries[em_b$timeseries$Era == "TIME", ]
em_cmp <- lapply(cols, function(cl) {
  x <- ts_ea[[cl]]; y <- ts_eb[[cl]]
  list(column = cl, identical = identical(x, y),
       max_abs_rel = max(abs((y - x) / x)), n_diff = sum(x != y))
})

deterministic <- all(vapply(c(cmp, em_cmp), function(z) z$identical, logical(1)))

out <- list(
  check = "ss3sim 1.24.0 default scenario, run twice on same machine",
  run_a = a$dir, run_b = b$dir,
  elapsed_a_sec = round(a$elapsed, 1), elapsed_b_sec = round(b$elapsed, 1),
  seed_in_simdf = FALSE,     # setup_scenarios_defaults() 无 seed 列，见脚本头
  om_comparison = cmp,
  em_comparison = em_cmp,
  deterministic = deterministic,
  note_json_ascii_only = TRUE
)
jsonlite::write_json(out, file.path(root, "ss3sim_determinism.json"),
                     auto_unbox = TRUE, pretty = TRUE, digits = 6, na = "null")

for (z in c(cmp, em_cmp)) {
  cat(sprintf("%-12s identical=%-5s n_diff=%-4d max|rel|=%.3e\n",
              z$column, z$identical, z$n_diff, z$max_abs_rel))
}
cat("deterministic:", deterministic, "\n")
cat("done\n")
