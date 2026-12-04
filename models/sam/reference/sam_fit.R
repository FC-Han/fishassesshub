#!/usr/bin/env Rscript
# =============================================================================
# SAM（stockassessment）官方示例拟合脚本（FishAssessHub 适配器调用入口）
#
# 用法：Rscript sam_fit.R <out_dir> [--official]
#   --official : 用包内置 nscodData / nscodConf / nscodParameters（北海鳕鱼，
#                1963-2015，6 个年龄组、3 个 fleets），并把实际喂入的维度
#                写进 out_dir/input_used.json 以便追溯。
#
# 产物（out_dir）：
#   key_quantities.json  逐年 SSB / Fbar / Recruitment / Catch + 区间
#   diagnostics.json     可机检诊断（收敛、梯度、与上游参考拟合的一致性）
#   series.csv           上面四条序列的整齐表
#   upstream_check.json  与 tests/nscod/fit.expected.Rdata 的逐项比对
#   r_run.log            完整 R 输出
#   error.txt            仅失败时生成
#
# 设计约束（与 spict_fit.R / lbsp_fit.R 一致）：
#   1. 不修改模型。只做「取数据 → sam.fit → 取表 → 存产物」。
#   2. 任何单点失败写 error.txt 并非零退出，Python 侧据此分类。
#   3. 独立字段独立容错：某个量取不到就写 null 并记原因，不丢掉全部结果。
#
# 三条已实测确认的事实（stockassessment 0.12.1 / TMB 1.9.25 / R 4.6.1）：
#   a) CRAN 上的 `SAM` 是 "Sparse Additive Modelling"，与本模型**毫无关系**。
#      本模型的包名是 `stockassessment`，主分发在 fishfollower.r-universe.dev
#      与 GitHub fishfollower/SAM。装错包不会报错，只会拿到一堆同名函数之外的东西。
#   b) 拟合函数是 sam.fit(data, conf, par)，返回值本身**不带** par.fixed 之外的
#      现成表；SSB/Fbar/Recruitment 必须用 ssbtable()/fbartable()/rectable() 取，
#      `ssb(fit)` 这类名字不存在（会报 could not find function）。
#   c) mohn() 需要 retro() 产出的 samset，不接受单个 sam 对象；
#      因此回顾性诊断不在本脚本内做（L1 不做，留给 L2）。
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
flags <- args[grepl("^--", args)]
pos <- args[!grepl("^--", args)]
if (length(pos) < 1) stop("用法: Rscript sam_fit.R <out_dir> [--official | --dir <目录> --fbar a,b --cor 0|1|2]")
out_dir <- pos[[1]]
official <- "--official" %in% flags

# --name=value 与 --name value 两种写法都接受。
# 前缀 "--" 必须显式拼上：只比 name 会让 --dir 被静默忽略，
# 于是脚本照旧跑官方示例，而产物标签也照旧写官方示例——查不出来（dbsra 那边踩过）。
get_opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) return(sub(paste0("^--", name, "="), "", hit[1]))
  i <- which(args == paste0("--", name))
  if (length(i) && length(args) > i[1]) return(args[i[1] + 1L])
  default
}
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

# sam.fit 的内部优化会把每一轮参数向量打到 stdout（实测数百行），
# 所以全程 sink 进日志、不在控制台回显；末尾只把汇总显式打到控制台。
con <- file(file.path(out_dir, "r_run.log"), open = "wt")
sink(con)
sink(con, type = "message")
log_open <- TRUE
close_log <- function() {
  if (isTRUE(log_open)) {
    sink(type = "message")
    sink()
    close(con)
    log_open <<- FALSE
  }
}
on.exit(close_log(), add = TRUE)

fail <- function(msg) {
  writeLines(msg, file.path(out_dir, "error.txt"))
  close_log()
  cat("\n[FATAL]", msg, "\n")
  quit(save = "no", status = 1)
}

write_json <- function(x, path) {
  jsonlite::write_json(x, path, auto_unbox = TRUE, digits = NA, pretty = TRUE,
                       na = "null")
}

# --- 1. 环境与版本 ---------------------------------------------------------
.libPaths(c(file.path(Sys.getenv("FAH_ROOT", Sys.getenv("FAH_ROOT", "G:/assess")), ".rlib"), .libPaths()))
suppressPackageStartupMessages(library(stockassessment))

pkg_version <- tryCatch(as.character(packageVersion("stockassessment")),
                        error = function(e) NA_character_)
cat("stockassessment:", pkg_version, "\n")
cat("R:", R.version.string, "\n")
cat("TMB:", tryCatch(as.character(packageVersion("TMB")), error = function(e) NA_character_), "\n")

# --- 2. 取数据 -------------------------------------------------------------
# 两条路径：
#   --official        包内置 nscodData（北海鳕鱼 1963-2015）
#   --dir <目录>      标准 SAM 输入目录：11 个 .dat 文件（与上游 sam_script.R 同构）
# 为什么 --dir 要求「标准 .dat 文件集」而不是自定义 JSON：
#   SAM 的 setup.sam.data 需要 11 个按年龄×年的矩阵，且各自语义不同
#   （cn=渔获数、cw=渔获均重、mo=成熟比例、pf/pm=年内 F/M 分布…）。
#   自己发明一套 JSON 结构，等于让用户去猜哪个字段对应哪个矩阵；
#   而 .dat 是 SAM 官方脚本读的格式，用户手上有现成的。
data_dir <- get_opt("dir")
if (!is.null(data_dir) && official) fail("--official 与 --dir 只能二选一")
if (is.null(data_dir) && !official) fail("必须给 --official 或 --dir <目录>")

if (official) {
  ok <- tryCatch({
    data(nscodData, envir = environment())
    data(nscodConf, envir = environment())
    data(nscodParameters, envir = environment())
    TRUE
  }, error = function(e) { fail(paste("读包内置示例失败:", conditionMessage(e))) })

  cat("nscodData 结构:", paste(names(nscodData), collapse = ", "), "\n")
  dat <- nscodData
  conf <- nscodConf
  par <- nscodParameters
  dataset_label <- "stockassessment::nscodData (North Sea cod, package built-in example)"
} else {
  if (!dir.exists(data_dir)) fail(paste("--dir 不存在:", data_dir))
  # 缺任何一个都直接停：setup.sam.data 对缺项的处理是「当作没有这条 fleet」，
  # 于是模型会以少一条渔获或调查的方式跑完，结论完全不同却没有任何提示。
  need <- c("cn.dat", "cw.dat", "dw.dat", "lf.dat", "lw.dat",
            "mo.dat", "nm.dat", "pf.dat", "pm.dat", "sw.dat")
  miss <- need[!file.exists(file.path(data_dir, need))]
  # survey 有两种标准写法：单份 survey.dat，或多份 survey_00001.dat…
  # 早先只认第一种，于是按上游规范给多份的目录被拒，理由是「缺 survey.dat」。
  survey_files <- sort(list.files(data_dir, pattern = "^survey.*\\.dat$"))
  if (length(survey_files) == 0) miss <- c(miss, "survey.dat（或 survey_00001.dat…）")
  if (length(miss) > 0) {
    fail(paste0("输入目录缺标准文件: ", paste(miss, collapse = ", "),
                "。SAM 的 setup.sam.data 需要 cn/cw/dw/lf/lw/mo/nm/pf/pm/sw 十份，",
                "外加至少一份 survey 数据。"))
  }
  old_wd <- getwd()
  setwd(data_dir)
  on.exit(setwd(old_wd), add = TRUE)
  rd <- function(f) read.ices(f)
  # 多份调查要传 list，单份传矩阵——setup.sam.data 按类型区分 fleet 数。
  surveys <- if (length(survey_files) == 1) rd(survey_files) else lapply(survey_files, rd)
  dat <- setup.sam.data(
    surveys = surveys,
    residual.fleet = rd("cn.dat"),
    prop.mature = rd("mo.dat"),
    stock.mean.weight = rd("sw.dat"),
    catch.mean.weight = rd("cw.dat"),
    dis.mean.weight = rd("dw.dat"),
    land.mean.weight = rd("lw.dat"),
    prop.f = rd("pf.dat"),
    prop.m = rd("pm.dat"),
    natural.mortality = rd("nm.dat"),
    land.frac = rd("lf.dat")
  )
  setwd(old_wd)
  # defcon 给默认配置，只在显式给出时覆盖。不覆盖 keyLogFsta / keyLogFpar 这些
  # 编号矩阵：它们决定参数共享结构，随手改会让模型变成另一个模型，
  # 而维度不符的后果是进程崩溃（R03/R04），不是报错。
  conf <- defcon(dat)
  conf$fbarRange <- if (is.null(get_opt("fbar"))) conf$fbarRange else
    as.integer(strsplit(get_opt("fbar"), ",")[[1]])
  conf$corFlag <- if (is.null(get_opt("cor"))) conf$corFlag else as.integer(get_opt("cor"))
  par <- defpar(dat, conf)
  dataset_label <- paste0("user_input:", normalizePath(data_dir, winslash = "/"))
}

# fbarRange 的两条硬约束在 R 侧再拦一次（Python 侧已拦，这里是最后一道）：
# 越界会触发 TMB 的 Eigen 断言使进程崩溃，届时连 error.txt 都写不出来。
# 注意 fbarRange 是**年龄索引**（1 = 该 fleet 的最年轻年龄组），不是绝对年龄；
# 合法上界是年龄组数，取自 keyLogFsta 的列数。
# 第一版写成 dat$minAge..dat$minAge+dat$maxAge-1，结果 nscod 上直接报
# "'length = 3' in coercion to 'logical(1)"——dat$minAge 是按 fleet 的向量（3 个 fleet）。
n_ages <- dim(conf$keyLogFsta)[2]
if (length(conf$fbarRange) != 2 || conf$fbarRange[1] >= conf$fbarRange[2]) {
  fail(paste0("fbarRange 必须是升序的两个年龄索引，当前是 ",
              paste(conf$fbarRange, collapse = ","),
              "。反向区间不报错，但 fbartable() 会整表为零（R02）。"))
}
if (conf$fbarRange[1] < 1 || conf$fbarRange[2] > n_ages) {
  fail(paste0("fbarRange=", paste(conf$fbarRange, collapse = ","),
              " 超出年龄索引范围 [1,", n_ages, "]，会触发 Eigen 断言使进程崩溃（R03）。"))
}
if (!conf$corFlag %in% c(0L, 1L, 2L)) {
  fail(paste0("corFlag=", conf$corFlag, " 不在文档定义的 {0,1,2} 内（R05）。"))
}

# 喂入数据的实际维度写下来，供追溯（不能只写「用了官方示例」）
# 注意：写进 JSON 的字符串必须保持纯 ASCII。
# 实测（R 4.6.1 / l10n_info()$`UTF-8`=FALSE，LC_CTYPE=C）：同一段中文
#   writeLines()  → 正确写出 & 正确读回
#   write_json()  → 变成 "e\x0c\x17f57i3..."（编码被当成原生单字节处理）
# 也就是说乱码出在 jsonlite 这一步，不是源文件编码问题（Rscript 直接跑中文正常）。
# 因此 error.txt 可以用中文（走 writeLines），JSON 一律 ASCII。
input_used <- list(
  dataset = dataset_label,
  n_years = length(dat$years),
  year_range = range(dat$years),
  ages = range(c(dat$minAge, dat$minAge + dat$maxAge - 1)),
  n_fleets = dat$noFleets,
  # fleetTypes 0 = 商业渔获，2 = 调查；实测本示例是 1 个渔获 fleet + 2 条调查
  fleet_types = as.integer(dat$fleetTypes),
  n_catch_fleets = sum(dat$fleetTypes == 0),
  n_surveys = sum(dat$fleetTypes == 2),
  fbar_range = as.integer(conf$fbarRange),
  cor_flag = as.integer(conf$corFlag),
  # 配置矩阵的维度：实测维度不符不会给 R 错误，而是 TMB/Eigen 断言使进程崩溃，
  # 所以把维度记下来，由 Python 侧在下次运行前就能对上。
  key_log_fpar_dim = as.integer(dim(conf$keyLogFpar)),
  key_var_obs_dim = as.integer(dim(conf$keyVarObs))
)
write_json(input_used, file.path(out_dir, "input_used.json"))

# --- 3. 拟合 ---------------------------------------------------------------
t0 <- Sys.time()
res <- tryCatch(
  withCallingHandlers(
    sam.fit(dat, conf, par),
    warning = function(w) invokeRestart("muffleWarning")
  ),
  error = function(e) { fail(paste("sam.fit 失败:", conditionMessage(e))) }
)
fit <- res
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
cat(sprintf("sam.fit 完成，用时 %.2f 秒\n", elapsed))

# --- 4. 取表 ---------------------------------------------------------------
get_table <- function(fn, label, need_ci = TRUE) {
  out <- tryCatch(fn(fit), error = function(e) {
    cat(sprintf("[warn] %s 取表失败: %s\n", label, conditionMessage(e)))
    NULL
  })
  if (is.null(out)) return(NULL)
  out
}

ssb_t <- get_table(ssbtable, "SSB")
fbar_t <- get_table(fbartable, "Fbar")
rec_t <- get_table(rectable, "Recruitment")
catch_t <- get_table(catchtable, "Catch")

if (is.null(ssb_t) || is.null(fbar_t) || is.null(rec_t)) {
  fail("SSB / Fbar / Recruitment 三者至少一个取不到，L1 的「输出可提取」不成立")
}

# 表结构：行=年，列=Estimate/Low/High
to_records <- function(tab, unit, name) {
  yrs <- suppressWarnings(as.integer(rownames(tab)))
  lapply(seq_len(nrow(tab)), function(i) {
    list(year = yrs[[i]],
         estimate = as.numeric(tab[i, "Estimate"]),
         low = as.numeric(tab[i, "Low"]),
         high = as.numeric(tab[i, "High"]))
  })
}

# key_quantities.json 只放**与运行时刻无关**的数：这样两次独立运行可以逐字节比对。
# 时间戳与耗时属于「这次运行怎样」，放 diagnostics.json，不混进结果文件。
key <- list(
  model_id = "sam",
  package_version = pkg_version,
  objective = as.numeric(fit$opt$objective),
  series = list(
    ssb = list(unit = "t", name = "Spawning stock biomass",
               records = to_records(ssb_t, "t", "SSB")),
    fbar = list(unit = "1/yr", name = "Mean F over fbarRange",
                records = to_records(fbar_t, "1/yr", "Fbar")),
    recruitment = list(unit = "1000s", name = "Recruitment at minAge",
                       records = to_records(rec_t, "1000s", "Recruitment"))
  )
)
if (!is.null(catch_t)) {
  key$series$catch <- list(unit = "t", name = "Catch",
                           records = to_records(catch_t, "t", "Catch"))
}
write_json(key, file.path(out_dir, "key_quantities.json"))

# 整齐表（人读 / 快速核对）
tab <- data.frame(
  year = as.integer(rownames(ssb_t)),
  ssb = as.numeric(ssb_t[, "Estimate"]),
  ssb_low = as.numeric(ssb_t[, "Low"]),
  ssb_high = as.numeric(ssb_t[, "High"]),
  fbar = as.numeric(fbar_t[, "Estimate"]),
  fbar_low = as.numeric(fbar_t[, "Low"]),
  fbar_high = as.numeric(fbar_t[, "High"]),
  recruitment = as.numeric(rec_t[, "Estimate"]),
  recruitment_low = as.numeric(rec_t[, "Low"]),
  recruitment_high = as.numeric(rec_t[, "High"])
)
write.csv(tab, file.path(out_dir, "series.csv"), row.names = FALSE)

# --- 5. 与上游参考拟合逐项比对 ---------------------------------------------
# 上游仓库 stockassessment/tests/nscod/fit.expected.Rdata 是官方回归测试的期望对象。
# 拿它比对，比「自己跑两次数值一样」强：那只能证明确定性，证明不了模型实现一致。
#
# 比的是**取出来的表**而不是 fit$sdrep$value：实测两者的 ADREPORT 向量长度不同
# （本机 549，上游存档 393），长度不一致就无法逐元素比对。目标函数一致
# （差 1e-10）、表一致，说明是同一套拟合，差异只在「上报了哪些派生量」。
# 基准对象**不再入库**（2026-11-23）：它是上游测试目录里的副本，把它放进本库
# 就是再分发第三方数据，许可证台账因此停在 review_required 并顶住 agent_ready。
# 现在按候选位置查找，找不到就明确 skipped——不假装比对过。
#   1. FAH_SAM_BASELINE 环境变量（显式指定）
#   2. .vendor/SAM_repo/...（本地 vendored 上游仓库，未入库）
#   3. models/sam/reference/data/...（旧位置，用户若自己放回来仍可用）
# 仓库根的解析：适配器把 cwd 设成运行目录，所以不能用 getwd()。
# 用本脚本自身的路径上溯三级（models/sam/reference/sam_fit.R -> 仓库根），
# 这样无论从哪个目录调用都对。FAH_ROOT 仍可显式覆盖。
this_file <- sub("^--file=", "",
                 grep("^--file=", commandArgs(FALSE), value = TRUE)[1])
root <- Sys.getenv("FAH_ROOT", "")
if (!nzchar(root)) {
  root <- if (!is.na(this_file)) {
    normalizePath(file.path(dirname(this_file), "..", "..", ".."),
                  winslash = "/", mustWork = FALSE)
  } else getwd()
}
baseline_candidates <- c(
  Sys.getenv("FAH_SAM_BASELINE", ""),
  file.path(root, ".vendor", "SAM_repo", "stockassessment", "tests", "nscod",
            "fit.expected.Rdata"),
  file.path(root, "models", "sam", "reference", "data", "fit.expected.Rdata")
)
baseline_candidates <- baseline_candidates[nzchar(baseline_candidates)]
found <- baseline_candidates[file.exists(baseline_candidates)]
upstream_path <- if (length(found) > 0) found[[1]] else NA_character_

# 上游基准只对应 nscod 这一份数据。用自有数据时跑这个比对毫无意义
# （期望值来自官方示例），必须显式跳过而不是留下一个假的「不一致」。
# JSON 必须是纯 ASCII（见本文件头部关于 jsonlite 编码的说明），所以这两个
# 字段写英文，中文解释只走 stdout。
upstream <- list(
  available = !is.na(upstream_path) && official,
  baseline_source = if (is.na(upstream_path)) "" else
    normalizePath(upstream_path, winslash = "/"),
  skipped_reason = if (!official) {
    "user data: the upstream baseline fit.expected.Rdata covers the official example only, not applicable"
  } else if (is.na(upstream_path)) {
    paste0("baseline fit.expected.Rdata not found in: ",
           paste(baseline_candidates, collapse = " ; "),
           ". This library no longer ships that file (it belongs to the upstream tests/nscod dir; ",
           "copying it here would be redistribution). Clone the upstream repo into .vendor/SAM_repo ",
           "or point FAH_SAM_BASELINE at it to re-enable the comparison.")
  } else ""
)
if (!is.na(upstream_path) && !official) {
  cat("[info] 上游基准存在但本跑用的是用户数据，比对不适用：",
      normalizePath(upstream_path, winslash = "/"), "\n")
} else if (is.na(upstream_path)) {
  cat("[warn] 找不到上游基准 fit.expected.Rdata，一致性比对跳过。候选路径：\n")
  cat("       ", paste(baseline_candidates, collapse = "\n        "), "\n")
  cat("       本库不再分发该文件（它属于上游 tests/nscod/）。克隆上游仓库到 .vendor/SAM_repo 可恢复。\n")
}
if (upstream$available) {
  e <- new.env()
  load(upstream_path, envir = e)
  exp_fit <- get(ls(e)[[1]], envir = e)
  upstream$expected_objective <- as.numeric(exp_fit$opt$objective)
  upstream$objective_abs_diff <- abs(upstream$expected_objective - key$objective)

  # 三张表逐一比（Estimate 列为主，区间列一并比）
  cmp_table <- function(fn, ours) {
    ref <- tryCatch(fn(exp_fit), error = function(e) NULL)
    if (is.null(ref)) return(list(ok = FALSE, reason = "上游对象取表失败"))
    if (!identical(dim(ref), dim(ours))) {
      return(list(ok = FALSE, reason = sprintf("维度不同 %s vs %s",
                                               paste(dim(ours), collapse = "x"),
                                               paste(dim(ref), collapse = "x"))))
    }
    d <- abs(as.matrix(ours) - as.matrix(ref))
    list(ok = TRUE,
         max_abs_diff = max(d, na.rm = TRUE),
         max_rel_diff = max(d / pmax(abs(as.matrix(ref)), 1e-12), na.rm = TRUE))
  }
  upstream$ssb <- cmp_table(ssbtable, ssb_t)
  upstream$fbar <- cmp_table(fbartable, fbar_t)
  upstream$recruitment <- cmp_table(rectable, rec_t)
  upstream$compared <- all(vapply(upstream[c("ssb", "fbar", "recruitment")],
                                  function(x) isTRUE(x$ok), logical(1)))
} else {
  upstream$compared <- FALSE
  cat("[warn] 找不到上游参考拟合，跳过一致性比对\n")
}
write_json(upstream, file.path(out_dir, "upstream_check.json"))

# --- 6. 诊断（全部可机检） -------------------------------------------------
grad <- tryCatch(as.numeric(fit$sdrep$gradient.fixed), error = function(e) NULL)
diag <- list(
  model_id = "sam",
  convergence = as.integer(fit$opt$convergence),
  convergence_message = fit$opt$message,
  objective = as.numeric(fit$opt$objective),
  gradient_max_abs = if (is.null(grad)) NA_real_ else max(abs(grad)),
  n_fixed_params = if (is.null(grad)) NA_integer_ else length(grad),
  sdrep_present = !is.null(fit$sdrep),
  n_years = length(nscodData$years),
  ssb_terminal = as.numeric(tail(ssb_t[, "Estimate"], 1)),
  fbar_terminal = as.numeric(tail(fbar_t[, "Estimate"], 1)),
  rec_terminal = as.numeric(tail(rec_t[, "Estimate"], 1)),
  terminal_year = as.integer(tail(rownames(ssb_t), 1)),
  upstream_compared = upstream$compared,
  upstream_objective_abs_diff = if (isTRUE(upstream$compared)) upstream$objective_abs_diff else NA_real_,
  upstream_ssb_max_rel_diff = if (isTRUE(upstream$ssb$ok)) upstream$ssb$max_rel_diff else NA_real_,
  upstream_fbar_max_rel_diff = if (isTRUE(upstream$fbar$ok)) upstream$fbar$max_rel_diff else NA_real_,
  upstream_rec_max_rel_diff = if (isTRUE(upstream$recruitment$ok)) upstream$recruitment$max_rel_diff else NA_real_,
  elapsed_seconds = elapsed
)
write_json(diag, file.path(out_dir, "diagnostics.json"))

# --- 7. 控制台汇总（此刻 sink 已关，只有这一段会回显） ----------------------
close_log()
cat("\n== SAM 官方示例 ==\n")
cat(sprintf("objective      : %.6f\n", diag$objective))
cat(sprintf("max|gradient|  : %.3e\n", diag$gradient_max_abs))
cat(sprintf("终端 SSB (%d)  : %.1f\n", diag$terminal_year, diag$ssb_terminal))
cat(sprintf("终端 Fbar      : %.4f\n", diag$fbar_terminal))
cat(sprintf("终端 Rec       : %.1f\n", diag$rec_terminal))
if (isTRUE(upstream$compared)) {
  cat(sprintf("与上游参考差   : objective %.3e | SSB rel %.3e | Fbar rel %.3e | Rec rel %.3e\n",
              upstream$objective_abs_diff,
              upstream$ssb$max_rel_diff, upstream$fbar$max_rel_diff,
              upstream$recruitment$max_rel_diff))
} else {
  cat("与上游参考比对 : 未完成\n")
}
cat("[done] 产物已写入", out_dir, "\n")
