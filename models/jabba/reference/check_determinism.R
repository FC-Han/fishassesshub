#!/usr/bin/env Rscript
# JABBA 确定性检查：同一先验、同一 JAGS 种子，跑两次，逐位比较。
#
# 为什么单独一个脚本：
#   主示例 `run_jabba_example.R` 要跑 base + tight 两个案例（约 36 秒），
#   在里面再翻倍会拖慢调度。这里用更短的链（ni=2000, nt=1, nb=500）只回答
#   「同样的种子会不会给出同样的数」，不回答「估得准不准」。
#
# 种子必须固定两层（这正是原 pending 备注里说的坑）：
#   1. R 侧 `set.seed()`——影响 init.values 等 R 内随机；
#   2. `fit_jabba(seed = ...)`——它把种子传给 rjags，控制 JAGS 的 RNG。
#   只设 set.seed() 不够：JAGS 有自己的 RNG，默认 seed 是 fit_jabba 的 123。

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({
  library(JABBA)
  library(jsonlite)
})

out_dir <- local({
  a <- commandArgs(trailingOnly = TRUE)
  if (length(a) >= 1 && nzchar(a[[1]])) a[[1]] else
    file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "jabba_determinism")
})
out_dir <- normalizePath(out_dir, winslash = "/", mustWork = FALSE)
dir.create(out_dir, showWarnings = FALSE, recursive = TRUE)

data(pol.sim)
SEED <- 20261201L

run_once <- function(tag) {
  d <- file.path(out_dir, tag)
  dir.create(d, showWarnings = FALSE, recursive = TRUE)
  set.seed(SEED)
  jb <- build_jabba(
    catch = pol.sim$catch, cpue = pol.sim$cpue, se = pol.sim$se,
    assessment = "pollack_sim", scenario = tag,
    model.type = "Schaefer",
    r.prior = c(0.2, 0.5), K.prior = NULL,
    Plim = 0.1, psi.prior = c(0.9, 0.25),
    sigma.est = TRUE, sigma.proc = TRUE,
    projection = FALSE
  )
  fit_jabba(jb, ni = 2000, nt = 1, nb = 500,
            save.trj = FALSE, save.jabba = FALSE,
            output.dir = d, seed = SEED, verbose = FALSE)
}

t0 <- Sys.time()
a <- run_once("run_a")
b <- run_once("run_b")
elapsed <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)

num <- function(x) {
  x <- as.matrix(x)
  storage.mode(x) <- "double"
  x
}
pa <- num(a$pars); pb <- num(b$pars)
ra <- num(a$refpts[sapply(a$refpts, is.numeric)])
rb <- num(b$refpts[sapply(b$refpts, is.numeric)])

same_dim <- identical(dim(pa), dim(pb)) && identical(dim(ra), dim(rb))
max_par_diff <- if (same_dim) max(abs(pa - pb), na.rm = TRUE) else NA_real_
max_ref_diff <- if (same_dim) max(abs(ra - rb), na.rm = TRUE) else NA_real_

# 五个关键量单独列出来，便于人读；判定仍用「整个矩阵逐位相同」。
pick <- function(fit, nm, col = "Median") as.numeric(fit$pars[nm, col])
hat <- a$refpts[a$refpts$quant == "hat", ]
hat_b <- b$refpts[b$refpts$quant == "hat", ]
key <- list(
  K = c(pick(a, "K"), pick(b, "K")),
  r = c(pick(a, "r"), pick(b, "r")),
  q = c(pick(a, "q"), pick(b, "q")),
  MSY = c(as.numeric(hat$msy), as.numeric(hat_b$msy)),
  Bmsy = c(as.numeric(hat$bmsy), as.numeric(hat_b$bmsy)),
  Fmsy = c(as.numeric(hat$fmsy), as.numeric(hat_b$fmsy))
)
key_identical <- vapply(key, function(v) identical(v[1], v[2]), logical(1))

report <- list(
  model = "JABBA",
  version = as.character(packageVersion("JABBA")),
  seed_r = SEED,
  seed_jags = SEED,
  mcmc = list(ni = 2000, nt = 1, nb = 500),
  runtime_seconds = elapsed,
  dims_match = same_dim,
  pars_dim = dim(pa),
  refpts_dim = dim(ra),
  max_abs_diff_pars = max_par_diff,
  max_abs_diff_refpts = max_ref_diff,
  bitwise_identical = isTRUE(same_dim && max_par_diff == 0 && max_ref_diff == 0),
  key_quantities = lapply(key, function(v) list(run_a = v[1], run_b = v[2],
                                                identical = identical(v[1], v[2]))),
  key_all_identical = all(key_identical),
  notes = c(
    "逐位比较的是整个 pars 矩阵与 refpts 的数值列，不只是五个中位数。",
    "JAGS 种子由 fit_jabba(seed=) 控制；只设 set.seed() 不够。",
    "短链（ni=2000）只用于确定性，不代表主示例的收敛质量。"
  )
)

writeLines(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = 12),
           file.path(out_dir, "jabba_determinism.json"), useBytes = TRUE)

cat("JABBA 确定性：", elapsed, "s\n")
cat("  pars", paste(dim(pa), collapse = "x"), " max|diff| =", max_par_diff, "\n")
cat("  refpts", paste(dim(ra), collapse = "x"), " max|diff| =", max_ref_diff, "\n")
cat("  bitwise_identical =", report$bitwise_identical,
    " key_all_identical =", report$key_all_identical, "\n")
for (nm in names(key)) {
  cat(sprintf("  %-5s A=%.10g B=%.10g %s\n", nm, key[[nm]][1], key[[nm]][2],
              if (key_identical[[nm]]) "identical" else "DIFF"))
}
cat("  明细：", file.path(out_dir, "jabba_determinism.json"), "\n")

if (!report$bitwise_identical) quit(status = 2)
