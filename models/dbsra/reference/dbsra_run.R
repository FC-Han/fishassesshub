#!/usr/bin/env Rscript
# ---------------------------------------------------------------------------
# DB-SRA（Dick & MacCall 2011）官方示例复现 —— fishmethods::dbsra
#
# 为什么是 fishmethods 而不是别的实现：
#   1. DLMtool::DBSRA 是「管理程序包装」：它在 MSE 里被调用，内部对参数做了
#      放宽（允许模拟耗竭高于 Bmsy/B0、去掉比目鱼修正）。它的帮助页自己写明
#      "isn't exactly the same as the original method of Dick and MacCall (2011)"。
#   2. fishmethods::dbsra 是 FRDC 工具箱点名的「supported version」，
#      函数体就是论文的延迟差分产量函数 + 反解 K，没有为 MSE 让步。
#   3. 它在 CRAN 上、有 Windows 二进制、依赖全在 CRAN —— 不需要 JAGS，
#      因此不受本机 JAGS 阻塞的影响。
# 代价：它把 14 张诊断图与两张 csv 直接写进 getwd()，不是可以「纯函数式」调用的接口。
# 所以本脚本一律先 setwd(out_dir) 再调用，事后把这些文件登记到 diagnostics.json。
#
# 用法：
#   Rscript models/dbsra/reference/dbsra_run.R --out <dir> [--seed 20260101] [--nsims 2000]
#           [--btk-mean 0.1] [--btk-sd 0.1] [--btk-unif] [--agemat 11]
#
# 设计纪律（与 models/sam/reference/sam_fit.R 相同）：
#   - JSON 字段名与字符串一律 ASCII。jsonlite 在 C locale 下会把非 ASCII 写成乱码，
#     而 writeLines 不会 —— 这是上一轮踩过的坑，靠「只用 ASCII」规避。
#   - 结果文件不写时间戳与耗时，否则两次运行必然不同，「可复现」就无从判定。
#     运行元数据进 diagnostics.json。
#   - digits = NA，不截断成 4 位小数（jsonlite 默认只写 4 位，会让容差检查变成
#     比较两个被截断的数）。
# ---------------------------------------------------------------------------

suppressPackageStartupMessages({
  library(fishmethods)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
# 注意前缀：args 里的长选项带 "--"，只比 name 永远为 FALSE。
# 2026-11-21 实测踩过：写成 name %in% args 时 --btk-unif 被静默忽略，
# 于是 unif 臂跑成了 beta 臂，而 input_used.json 的 config 标签也跟着写错，
# 事后无法从产物里看出「这一臂其实没生效」。
get_flag <- function(name) paste0("--", name) %in% args
get_opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (!length(hit)) {
    # 也接受 "--name value" 形式
    i <- which(args == paste0("--", name))
    if (length(i) && length(args) > i[1]) return(args[i[1] + 1L])
    return(default)
  }
  sub(paste0("^--", name, "="), "", hit[1])
}

out_dir <- get_opt("out")
if (is.null(out_dir)) stop("必须指定 --out <目录>", call. = FALSE)
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
out_dir <- normalizePath(out_dir, winslash = "/", mustWork = TRUE)

seed <- as.integer(get_opt("seed", "20260101"))
nsims <- as.integer(get_opt("nsims", "2000"))
agemat <- as.integer(get_opt("agemat", "11"))
btk_mean <- as.numeric(get_opt("btk-mean", "0.1"))   # 文档示例：beta(mean=0.1, sd=0.1)
btk_sd <- as.numeric(get_opt("btk-sd", "0.1"))
btk_unif <- get_flag("btk-unif")                     # 包默认：unif(0,1)，等于「没有耗竭先验」

if (!is.finite(seed) || !is.finite(nsims) || nsims < 1L) {
  stop("seed / nsims 必须是有效数值", call. = FALSE)
}

# --- 1. 输入 --------------------------------------------------------------
# 两条路径，绝不混用：
#   --input <dir> : 读 <dir>/catch.csv（必须含 year / catch 两列）
#   默认          : 读 fishmethods 内置 cowcod（官方示例）
# 为什么不把官方示例也落成 CSV：官方路径的可复现性锚点是「包里那份数据」，
# 落一份副本进仓库会把许可问题从「读用」变成「再分发」。
input_dir <- get_opt("input")
config_file <- get_opt("config")

# 在 setwd(out_dir) 之前锚定绝对路径：dbsra() 要求先 chdir，之后所有相对路径
# 都会以 out_dir 为基准解析。实测过：相对路径的 --config 在写 input_used 时
# 会被 normalizePath 判为不存在，产出的溯源信息指向一个不存在的路径。
if (!is.null(config_file) && file.exists(config_file)) {
  config_file <- normalizePath(config_file, winslash = "/", mustWork = TRUE)
}

if (!is.null(input_dir)) {
  catch_file <- file.path(input_dir, "catch.csv")
  if (!file.exists(catch_file)) {
    stop("--input 目录下缺 catch.csv: ", catch_file, call. = FALSE)
  }
  df <- utils::read.csv(catch_file, stringsAsFactors = FALSE)
  miss <- setdiff(c("year", "catch"), names(df))
  if (length(miss)) {
    stop("catch.csv 缺列: ", paste(miss, collapse = ", "), call. = FALSE)
  }
  year <- as.integer(df$year)
  catch <- as.numeric(df$catch)
  if (anyNA(year)) stop("catch.csv 的 year 含无法解析为整数的值", call. = FALSE)
  if (anyNA(catch)) {
    stop("catch.csv 的 catch 含缺失值：DB-SRA 的递推要求逐年连续，" ,
         "缺一年不等于 0 渔获", call. = FALSE)
  }
  if (anyDuplicated(year)) stop("catch.csv 的 year 有重复值", call. = FALSE)
  ord <- order(year)
  year <- year[ord]
  catch <- catch[ord]
  # dbsra 的产量函数按「逐年递推」处理，断档会被当成相邻年，静默错位。
  # 这里直接停：让调用方决定是补齐还是换方法，而不是替它猜。
  if (any(diff(year) != 1L)) {
    gap_at <- which(diff(year) != 1L)[1]
    stop(sprintf("年份不连续：%d 与 %d 之间断档。DB-SRA 要求逐年连续。",
                 year[gap_at], year[gap_at + 1L]), call. = FALSE)
  }
  data_source <- paste0("user_input:", normalizePath(input_dir, winslash = "/", mustWork = TRUE))
} else {
  data(cowcod, package = "fishmethods", envir = environment())
  year <- as.integer(cowcod$year)
  catch <- as.numeric(cowcod$catch)
  data_source <- "fishmethods::cowcod"
}
n_year <- length(year)

# --- 1b. 可选配置覆盖 -----------------------------------------------------
# 只允许覆盖「已知字段」。写错字段名不报错的话，用户会以为生效了——
# 这正是 dbsra() 自己的行为（btk 拼错就静默用默认 unif(0,1)），不能复制到这个入口。
cfg <- list()
if (!is.null(config_file)) {
  if (!file.exists(config_file)) stop("找不到 --config 文件: ", config_file, call. = FALSE)
  cfg <- jsonlite::fromJSON(config_file, simplifyVector = FALSE)
}

merge_dist <- function(base, override, label) {
  if (is.null(override)) return(base)
  unknown <- setdiff(names(override), names(base))
  if (length(unknown)) {
    stop(sprintf("%s 里有未知字段: %s（允许: %s）", label,
                 paste(unknown, collapse = ", "), paste(names(base), collapse = ", ")),
         call. = FALSE)
  }
  for (nm in names(override)) {
    val <- override[[nm]]
    base[[nm]] <- if (nm == "dist") as.character(val) else as.numeric(val)
  }
  base
}

if (!is.null(cfg$agemat)) agemat <- as.integer(cfg$agemat)
if (!is.finite(agemat) || agemat < 0L) {
  stop("agemat 必须是非负整数", call. = FALSE)
}

# 文档示例的 refyr 是 2009，即 max(year) + 1。
# 这个下标在实现里映射到 B[timelen + 1]，也就是「序列末端生物量」，
# 不是「2009 年这一年」。写成 2009 而不是 2008 是示例的写法，含义相同。
refyr <- if (!is.null(cfg$refyr)) as.integer(cfg$refyr) else max(year) + 1L
if (!is.finite(refyr)) stop("refyr 必须是整数年份", call. = FALSE)
# R03：越界不会给出指向 refyr 的错误，只会报 optimize 失败。前置拦住。
if (refyr < min(year) || refyr > max(year) + 1L) {
  stop(sprintf("refyr=%d 超出允许范围 [%d, %d]：dbsra 只会报 'invalid function value in optimize'，" ,
               "看不出是 refyr 的问题。", refyr, min(year), max(year) + 1L), call. = FALSE)
}

btk_spec <- if (!is.null(cfg$btk)) {
  if (btk_unif) stop("--btk-unif 与 --config 里的 btk 不能同时给", call. = FALSE)
  base <- list(dist = "beta", low = 0.01, up = 0.99, mean = btk_mean, sd = btk_sd, refyr = refyr)
  merged <- merge_dist(base, cfg$btk, "btk")
  merged$refyr <- refyr   # refyr 统一由顶层决定，避免两处不一致
  merged
} else if (btk_unif) {
  list(dist = "unif", low = 0, up = 1, mean = 0, sd = 0, refyr = refyr)
} else {
  list(dist = "beta", low = 0.01, up = 0.99, mean = btk_mean, sd = btk_sd, refyr = refyr)
}

priors <- list(
  agemat = agemat,
  # Fmsy/M：lnorm(mean=-0.223, sd=0.2) → 中位数 0.80，与 Dick & MacCall 的经验区间一致
  fmsym = merge_dist(list(dist = "lnorm", low = 0.1, up = 2, mean = -0.223, sd = 0.2),
                     cfg$fmsym, "fmsym"),
  # Bmsy/K：beta(mean=0.4, sd=0.05)
  bmsyk = merge_dist(list(dist = "beta", low = 0.05, up = 0.95, mean = 0.4, sd = 0.05),
                     cfg$bmsyk, "bmsyk"),
  # M：lnorm(mean=-2.90, sd=0.4) → 中位数 0.055/yr
  M = merge_dist(list(dist = "lnorm", low = 0.001, up = 1, mean = -2.90, sd = 0.4),
                 cfg$M, "M"),
  b1k = merge_dist(list(dist = "unif", low = 0, up = 1, mean = 0, sd = 0), cfg$b1k, "b1k"),
  btk = btk_spec,
  # k 的上界默认值与数据来源绑定：
  #   官方路径固定 15000——这是 cowcod 示例的写法，改了基线数字就变，复现性锚点会漂。
  #   用户数据路径取 max(100, 100 * 历史最大渔获)。
  # 倍数 100 有实测依据：cowcod 接受样本里 K_max/max(catch)=46.0、K_median/max(catch)=18.4，
  # 而官方示例的 15000 只相当于 46.1 倍——结果 max(K)=14987.6 贴在上界（0.196% 的样本被截断）。
  # 也就是说示例自己的 k.up 给紧了。用户数据不给界时按 100 倍放，并靠 diagnose 里
  # 「K 是否顶界」这一项兜底：顶界了会被抓出来，而不是静默截断。
  k = merge_dist(
    list(low = 100,
         up = if (!is.null(input_dir)) max(100, 100 * max(catch)) else 15000,
         tol = 0.01, permax = 1000),
    cfg$k, "k")
)

msg_text <- character(0)
msg <- function(...) {
  txt <- paste0(...)
  msg_text <<- c(msg_text, txt)
  cat(txt, "\n", sep = "")
}

pkg_dir <- dirname(system.file(package = "fishmethods"))
pkg_ver <- as.character(utils::packageVersion("fishmethods"))
msg("[env] R ", R.version.string)
msg("[env] fishmethods ", pkg_ver, " @ ", pkg_dir)
msg("[cfg] seed=", seed, " nsims=", nsims, " agemat=", agemat,
    " btk=", btk_spec$dist, "(mean=", btk_spec$mean, ", sd=", btk_spec$sd,
    ", refyr=", refyr, ")")

# --- 2. 运行 --------------------------------------------------------------
# 先把工作目录切到 out_dir：dbsra() 无条件把 Biotraj-dbsra.csv 写进 getwd()，
# 即使 grout=0（只关图，不关 csv）。不切目录就会污染调用者的当前目录。
old_wd <- getwd()
setwd(out_dir)
on.exit(setwd(old_wd), add = TRUE)

seed_state_before <- if (exists(".Random.seed", envir = globalenv())) {
  get(".Random.seed", envir = globalenv())
} else {
  NULL
}
# DB-SRA 是纯蒙特卡洛：所有输出都来自先验抽样 + 反解 K，没有似然优化。
# 不设种子就没有任何可复现性可言 —— 而 dbsra() 自己不会替你设。
set.seed(seed)

started <- Sys.time()
warnings_seen <- character(0)
fit <- withCallingHandlers(
  tryCatch(
    dbsra(
      year = year, catch = catch, catchCV = NULL,
      catargs = list(dist = "none", low = 0, up = Inf, unit = "as_supplied"),
      agemat = agemat,
      k = priors$k,
      btk = priors$btk,
      fmsym = priors$fmsym,
      bmsyk = priors$bmsyk,
      M = priors$M,
      b1k = priors$b1k,
      nsims = nsims,
      grout = 0            # 0 = 不出图；csv 仍然会写，见上面的 setwd
    ),
    error = function(e) e
  ),
  warning = function(w) {
    warnings_seen <<- c(warnings_seen, conditionMessage(w))
    invokeRestart("muffleWarning")
  }
)
elapsed <- round(as.numeric(difftime(Sys.time(), started, units = "secs")), 2)

if (inherits(fit, "error")) {
  writeLines(paste("DB-SRA 运行失败:", conditionMessage(fit)), file.path(out_dir, "error.txt"))
  stop("dbsra() 报错: ", conditionMessage(fit), call. = FALSE)
}

# --- 3. 取出结果 ----------------------------------------------------------
values <- fit$Values                    # 16 列，每个 sim 一行：ll + 15 个量
est <- fit$Estimates                    # 7 × 6：MSY/Bmsy/Fmsy/Umsy/OFL/Brefyr/K
par_tab <- fit$Parameters               # 5 × 6：抽到的先验参数的分布摘要
acc <- values[values$ll == 1, , drop = FALSE]

if (nrow(acc) < 10L) {
  stop("接受的模拟不足 10 个（", nrow(acc), "/", nrow(values),
       "），结论不能成立；通常是 k 的上下界与数据量级不匹配。", call. = FALSE)
}

metric_rows <- rownames(est)
stopifnot(identical(metric_rows, c("MSY", "Bmsy", "Fmsy", "Umsy", "OFL", "Brefyr", "K")))
col_names <- colnames(est)
stopifnot(identical(col_names, c("Mean (ll=1)", "Median (ll=1)", "2.5% (ll=1)",
                                 "97.5% (ll=1)", "min (ll=1)", "max (ll=1)")))

# 关键量：按 ASCII 字段名写出，避免列名里的括号与百分号进 JSON key
to_num <- function(x) as.numeric(x[1])
key_quantities <- list()
for (m in metric_rows) {
  v <- as.numeric(est[m, ])
  key_quantities[[m]] <- list(
    mean = to_num(v[1]), median = to_num(v[2]), p025 = to_num(v[3]),
    p975 = to_num(v[4]), min = to_num(v[5]), max = to_num(v[6])
  )
}
key_quantities[["_meta"]] <- list(
  n_sims = nrow(values), n_accepted = nrow(acc),
  accept_rate = round(nrow(acc) / nrow(values), 6),
  refyr_index = as.integer(fit$end1yr), agemat = fit$agemat,
  type = fit$type, unit_catch = "as_supplied"
)

# 接受样本与全样本都落盘：Python 侧要独立复算恒等式，不能只信 R 侧的摘要
write.csv(values, file.path(out_dir, "values_all.csv"), row.names = FALSE)
write.csv(acc, file.path(out_dir, "values_accepted.csv"), row.names = FALSE)
write.csv(est, file.path(out_dir, "estimates.csv"), row.names = TRUE)
write.csv(par_tab, file.path(out_dir, "parameters.csv"), row.names = TRUE)

# --- 4. 输入的回头核对 ----------------------------------------------------
# 不靠「我记得传了什么」，靠「包里真的记了什么」：
# Initial 表是 dbsra() 自己回显的分布设定，拿它与传入值逐项比对，
# 才能发现「传了 beta 但包里按 unif 跑」这类静默替换。
initial <- fit$Initial
input_used <- list(
  # 用实际生效的 btk_spec 生成标签，不用命令行参数：--config 覆盖时
  # 两者会不一致，而标签写错等于产物无法自证（2026-11-21 踩过 --btk-unif 那次）。
  config = sprintf("btk_%s_mean_%s_sd_%s", btk_spec$dist, btk_spec$mean, btk_spec$sd),
  config_file = if (is.null(config_file)) NA_character_ else normalizePath(config_file, winslash = "/"),
  seed = seed, nsims = nsims, agemat = agemat, refyr = refyr,
  # 不做 unlist：混了 character 与 numeric 的 unlist 会把数值全变成字符串，
  # 下游要做数值比对时还得再解析一遍。保持原结构，让 JSON 里数值就是数值。
  priors = list(
    btk = btk_spec[c("dist", "low", "up", "mean", "sd", "refyr")],
    fmsym = priors$fmsym, bmsyk = priors$bmsyk,
    M = priors$M, b1k = priors$b1k, k = priors$k
  ),
  # 按行名索引，不按位置：Initial 表的第 5 行是 refyr（只把年份写在 Lower 列里），
  # 不是第 5 个先验。按位置取会把它当成一个分布，比对结果全是 NA。
  # 列名 "Mean " 带一个尾随空格（包里的原样写法），去掉后再用。
  echo_initial = local({
    nm <- rownames(initial)
    out <- list()
    for (i in seq_along(nm)) {
      vals <- as.character(unlist(initial[i, , drop = TRUE]))
      names(vals) <- trimws(colnames(initial))
      out[[trimws(nm[i])]] <- as.list(vals)
    }
    out
  }),
  data = list(
    source = data_source,
    n_years = n_year, year_first = min(year), year_last = max(year),
    catch_sum = sum(catch), catch_max = max(catch),
    catch_min = min(catch), catch_na = sum(is.na(catch)),
    has_missing_year_gaps = any(diff(sort(year)) != 1L)
  ),
  environment = list(
    r_version = R.version.string, platform = R.version$platform,
    package = "fishmethods", package_version = pkg_ver, package_dir = pkg_dir,
    tmb_version = tryCatch(as.character(utils::packageVersion("TMB")), error = function(e) NA_character_),
    private_lib = .libPaths()[1]
  )
)
if (!is.null(seed_state_before)) {
  input_used$rng_kind <- RNGkind()[1]
}

# --- 5. 落盘 --------------------------------------------------------------
write_json(key_quantities, file.path(out_dir, "key_quantities.json"),
           auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")
write_json(input_used, file.path(out_dir, "input_used.json"),
           auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

side_effects <- intersect(list.files(out_dir), c("Biotraj-dbsra.csv", "Catchtraj-dbsra.csv"))
biotraj_rows <- if ("Biotraj-dbsra.csv" %in% side_effects) {
  length(readLines(file.path(out_dir, "Biotraj-dbsra.csv"), warn = FALSE))
} else {
  0L
}

diagnostics <- list(
  elapsed_seconds = elapsed,
  warnings = as.list(unique(warnings_seen)),
  side_effect_files = as.list(side_effects),
  biotraj_rows = biotraj_rows,
  biotraj_rows_expected = nrow(values),
  runtime = msg_text,
  notes = list(
    "dbsra() writes Biotraj-dbsra.csv into getwd() even when grout=0; the caller must chdir first.",
    "Estimate columns are rounded to 3-4 decimals by the package itself; values_all.csv keeps full precision."
  )
)
write_json(diagnostics, file.path(out_dir, "diagnostics.json"),
           auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null")

msg("[done] accepted ", nrow(acc), "/", nrow(values),
    "  MSY_median=", signif(key_quantities$MSY$median, 6),
    "  OFL_median=", signif(key_quantities$OFL$median, 6),
    "  Brefyr_median=", signif(key_quantities$Brefyr$median, 6),
    "  (", elapsed, "s)")
cat("RESULT: COMPLETED\n")
