#!/usr/bin/env Rscript
# r4ss 入口：读 SS3 模型目录，抽出结构化诊断量，并跨迭代汇总。
#
# 用法：
#   Rscript run_r4ss_example.R <model_root> <out_dir> [--plots]
#
#   <model_root> 可以是
#     (a) 单个 SS3 模型目录（直接含 Report.sso），或
#     (b) 一个根目录，下面每个子目录各是一个模型目录（ss3sim 的 s<id>/<iter>/em 就属于这种）
#
# 为什么入口长这样：r4ss 不是评估模型，是**SS3 的后处理与诊断层**。
# 它的「官方示例」在 r4ss 包里是 `simple_small`（一个随包分发的 SS3 运行目录），
# 但本库已有一份真跑出来的 SS3 输出（ss3sim 的 OM/EM 五次迭代），
# 直接读它比再复制一份包内示例更有价值——同一份输出能被 r4ss 独立解析，
# 且解析出的量与 Report.sso 里的原始行可以逐条对账。

# ---- locale 守卫（本机 R 常以 C locale 启动，见下方注释） -------------------
# 现象：Git Bash 下 Rscript 启动时报 "Setting LC_CTYPE=C.UTF-8 failed"，回落到 C locale。
# 后果：源文件里的中文字面量被当成「一堆单字节字符」（nchar("按体长") 返回 15 而不是 5），
#       console 打印看着正常（字节原样输出），但 jsonlite 写 JSON 时会把它们转义成乱码。
# 修法：显式把 LC_CTYPE 设成 UTF-8。必须放在 library() 之前，否则字符串已被按字节解读。
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(r4ss)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) {
  stop("用法: run_r4ss_example.R <model_root> <out_dir> [--plots]")
}
model_root <- normalizePath(args[1], mustWork = TRUE)
out_dir    <- args[2]
do_plots   <- "--plots" %in% args

dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

## ---- 找出所有模型目录（含 Report.sso 的那一层） --------------------------
find_models <- function(root) {
  if (file.exists(file.path(root, "Report.sso"))) {
    return(setNames(root, basename(root)))
  }
  subs <- list.dirs(root, recursive = TRUE, full.names = TRUE)
  hit  <- subs[file.exists(file.path(subs, "Report.sso"))]
  if (!length(hit)) stop("在 ", root, " 下没有找到任何 Report.sso")
  # 用相对路径当名字，避免不同迭代同名
  nm <- sub(paste0("^", root, "/?"), "", hit)
  nm <- gsub("[/\\\\]", "_", nm)
  setNames(hit, nm)
}

models <- find_models(model_root)
message(sprintf("[r4ss] 找到 %d 个模型目录", length(models)))

## ---- 逐目录 SS_output ------------------------------------------------------
# 只取「派生的参考点 + 逐年序列 + 收敛诊断」这几类，
# 不把整个 replist 塞进 JSON（那个有几十 MB）。
KEY_LABELS <- c(
  "SSB_Virgin", "SSB_Initial", "SSB_MSY", "Dead_Catch_MSY", "SPR_MSY",
  "Recr_MSY", "Fstd_MSY", "B_MSY", "TotBio_MSY", "InitAge_1"
)

read_one <- function(dir, name) {
  t0 <- Sys.time()
  r <- try(
    SS_output(dir = dir, verbose = FALSE, printstats = FALSE,
              hidewarn = TRUE, NoCompOK = TRUE),
    silent = TRUE
  )
  if (inherits(r, "try-error")) {
    return(list(name = name, dir = dir, ok = FALSE,
                error = as.character(r)[1],
                seconds = round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)))
  }

  dq <- r$derived_quants
  pick <- function(lab) {
    hit <- dq[dq$Label == lab, , drop = FALSE]
    if (!nrow(hit)) return(NULL)
    list(value = hit$Value[1], sd = hit$StdDev[1])
  }
  refpts <- lapply(KEY_LABELS, pick)
  names(refpts) <- KEY_LABELS
  refpts <- refpts[!vapply(refpts, is.null, logical(1))]

  ## 收敛诊断：不同 r4ss 版本字段名不一样，全试一遍并记录命中的那个
  grad <- NULL
  for (f in c("maximum_gradient_component", "crit")) {
    if (!is.null(r[[f]])) { grad <- r[[f]]; break }
  }
  nll <- NULL
  for (f in c("NLL", "likelihoods")) {
    if (!is.null(r[[f]])) { nll <- r[[f]]; break }
  }

  ## 逐年序列：取 SpawnBio / Recruit_0 / 总渔获率的汇总年代
  ts <- r$timeseries
  series <- NULL
  if (!is.null(ts) && nrow(ts)) {
    keep <- ts$Era == "TIME" & ts$Seas == 1
    sub <- ts[keep, , drop = FALSE]
    # SpawnBio 可能分 GP 列，取第一列
    spawn_col <- grep("^SpawnBio$", names(sub), value = TRUE)
    if (!length(spawn_col)) spawn_col <- grep("^SpawnBio", names(sub), value = TRUE)[1]
    rec_col <- grep("^Recruit_0$", names(sub), value = TRUE)
    if (!length(rec_col)) rec_col <- grep("^Recruit_0", names(sub), value = TRUE)[1]
    series <- data.frame(
      year    = sub$Yr,
      spawnbio = if (!is.na(spawn_col)) sub[[spawn_col]] else NA_real_,
      recruit  = if (!is.na(rec_col)) sub[[rec_col]] else NA_real_,
      stringsAsFactors = FALSE
    )
  }

  ## 参数表里的关键量（R0 / steepness / M）
  par <- r$parameters
  parp <- list()
  if (!is.null(par) && nrow(par)) {
    lab <- par$Label
    getp <- function(p) {
      h <- par[grepl(p, lab), , drop = FALSE]
      if (!nrow(h)) return(NULL)
      list(label = h$Label[1], value = h$Value[1], phase = h$Phase[1])
    }
    for (p in c("^SR_LN", "^SR_BH_steep", "^NatM_p_1_Fem")) {
      v <- getp(p); if (!is.null(v)) parp[[gsub("\\^", "", p)]] <- v
    }
  }

  list(
    name = name, dir = dir, ok = TRUE,
    seconds = round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1),
    n_derived_quants = nrow(dq),
    refpoints = refpts,
    gradient = if (is.null(grad)) NULL else grad,
    nll = if (is.null(nll)) NULL else nll,
    params = parp,
    series = series,
    ss_version = r$SS_version
  )
}

results <- list()
plots_ok <- NULL
for (nm in names(models)) {
  message(sprintf("[r4ss] SS_output(%s)", nm))
  results[[nm]] <- read_one(models[[nm]], nm)
}

## ---- 跨迭代汇总 ------------------------------------------------------------
# 分组规则：目录名的最后一段（按 `_` 或 `-` 切）如果出现两种以上取值，
# 就按它分组分别汇总。ss3sim 的场景正好是 `.../1/em` 与 `.../1/om`，
# 于是 em（估计模型）与 om（运作模型）各得一张表。
# 这一步不是装饰：把两者混在一起算 CV 会得到 ~4.5% 的「迭代间变异」，
# 实际那是「估计值与真值的差别」——两回事，混着报就是错的。
group_of <- function(nm) {
  tok <- strsplit(nm, "[_-]")[[1]]
  if (length(tok) >= 2) tok[length(tok)] else "all"
}
grp <- vapply(names(results), group_of, character(1))
use_group <- length(unique(grp[grp != "all"])) >= 2

run_summary <- function(sel) {
  if (length(sel) < 2) return(NULL)
  replists <- lapply(sel, function(nm) {
    SS_output(dir = models[[nm]], verbose = FALSE, printstats = FALSE,
              hidewarn = TRUE, NoCompOK = TRUE)
  })
  s <- try(SSsummarize(replists, verbose = FALSE), silent = TRUE)
  if (inherits(s, "try-error")) return(list(error = as.character(s)[1]))
  dqs <- s$quants
  keep <- dqs$Label %in% c("SSB_Virgin", "SSB_MSY", "Dead_Catch_MSY",
                           "SPR_MSY", "Recr_MSY", "SSB_Initial")
  d2 <- dqs[keep, , drop = FALSE]
  if (!nrow(d2)) return(NULL)
  val_cols <- grep("^replist[0-9]+$|^Y[0-9]{4}$", names(d2), value = TRUE)
  if (!length(val_cols)) val_cols <- setdiff(names(d2), c("Label", "StdDev"))
  mat <- as.matrix(d2[, val_cols, drop = FALSE])
  rows <- lapply(seq_len(nrow(mat)), function(i) {
    v <- mat[i, ]
    m <- mean(v, na.rm = TRUE); s_ <- sd(v, na.rm = TRUE)
    list(label = d2$Label[i], mean = m, sd = s_, cv = s_ / m,
         min = min(v, na.rm = TRUE), max = max(v, na.rm = TRUE))
  })
  names(rows) <- d2$Label
  list(n_replists = length(replists), quants = rows)
}

summ <- NULL
if (use_group) {
  summ <- list(grouped_by = "目录名末段", groups = list())
  for (g in sort(unique(grp))) {
    summ$groups[[g]] <- run_summary(names(models)[grp == g])
  }
} else {
  summ <- run_summary(names(models))
}

## ---- 绘图（可选，慢） ------------------------------------------------------
ok_names <- names(results)[vapply(results, function(x) isTRUE(x$ok), logical(1))]
if (do_plots && length(ok_names)) {
  pd <- file.path(out_dir, "plots")
  dir.create(pd, showWarnings = FALSE)
  first <- ok_names[1]
  plots_ok <- try({
    r <- SS_output(dir = models[[first]], verbose = FALSE, printstats = FALSE,
                   hidewarn = TRUE, NoCompOK = TRUE)
    SS_plots(r, plotdir = pd, png = TRUE, html = FALSE, verbose = FALSE,
             printf = FALSE)
    length(list.files(pd, pattern = "\\.png$"))
  }, silent = TRUE)
  if (inherits(plots_ok, "try-error")) plots_ok <- as.character(plots_ok)[1]
}

## ---- 落地 ------------------------------------------------------------------
## headline：把 SS3 报告里能直接当结论的四个量挑出来。
## 不挑的话上层只能扁平化整份 JSON，n_models / n_ok / gradient 会跟 SSB 一起
## 摆到第一屏——「模型读了几份」和「资源有多少」看起来同样重要，那是错的。
hl <- list()
`%||%` <- function(a, b) if (is.null(a)) b else a
if (length(ok_names)) {
  m1 <- results[[ok_names[1]]]
  rp <- m1$refpoints %||% list()
  ser <- m1$series %||% list()
  # 逐年记录有三种可能形状：list、list of list、data.frame。
  # 直接 ser[[length(ser)]] 在 data.frame 上取到的是最后一**列**（原子向量），
  # 于是 term$spawnbio 恒为 NULL —— headline 里少了 SSB 却不报错。
  term <- if (is.data.frame(ser) && nrow(ser)) {
    as.list(ser[nrow(ser), , drop = FALSE])
  } else if (length(ser)) {
    as.list(ser[[length(ser)]])
  } else {
    list()
  }
  mk <- function(label, label_zh, v, unit, lo = NA_real_, hi = NA_real_) {
    if (is.null(v) || length(v) == 0 || !is.finite(suppressWarnings(as.numeric(v)))) return(NULL)
    list(label = label, label_zh = label_zh, value = as.numeric(v),
         lo = lo, hi = hi, unit = unit)
  }
  ssb_t <- term$spawnbio
  ssb_msy <- (rp$SSB_MSY %||% list())$value
  yr_lab <- if (is.null(term$year)) "末期" else as.character(term$year)
  hl <- Filter(Negate(is.null), list(
    mk("SSB_terminal", paste0("末期产卵亲体量 SSB（", yr_lab, "）"), ssb_t, "t"),
    mk("SSB_MSY", "SSB_MSY（模型参考点）", ssb_msy, "t"),
    ## 这个比值是**相除算出来的**，不是 SS3 直接输出的 Bratio：
    ## SS3 的 Bratio 依赖 F_report_basis 与年份选择，口径与这里不同。
    ## 标清「由 SSB/SSB_MSY 相除」，避免被当成模型原生的 B/Bmsy。
    mk("SSB_over_SSB_MSY", "SSB 末端 / SSB_MSY（相除所得）",
       if (!is.null(ssb_t) && !is.null(ssb_msy) && is.finite(ssb_msy) && ssb_msy > 0)
         ssb_t / ssb_msy else NULL, "ratio"),
    mk("gradient", "最大梯度（收敛判据）", m1$gradient, "—")
  ))
}

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  r4ss_version = as.character(packageVersion("r4ss")),
  model_root = model_root,
  n_models = length(results),
  n_ok = length(ok_names),
  models = results,
  summary = summ,
  headline = hl,
  n_plots = if (is.null(plots_ok)) NULL else plots_ok
)
write_json(payload, file.path(out_dir, "r4ss_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

## 逐年序列单独一份 CSV，方便和真值对齐
ok <- Filter(function(x) isTRUE(x$ok) && !is.null(x$series), results)
if (length(ok)) {
  s <- do.call(rbind, lapply(names(ok), function(nm) {
    d <- ok[[nm]]$series; d$model <- nm; d
  }))
  write.csv(s, file.path(out_dir, "r4ss_timeseries.csv"), row.names = FALSE)
}

## ---- 控制台小结 ------------------------------------------------------------
cat("\n=== r4ss 解析结果 ===\n")
for (nm in names(results)) {
  r <- results[[nm]]
  if (!isTRUE(r$ok)) { cat(sprintf("%-22s FAILED  %s\n", nm, r$error)); next }
  g <- function(k) if (is.null(r$refpoints[[k]])) NA_real_ else r$refpoints[[k]]$value
  cat(sprintf("%-22s SSB0=%.4g  SSB_MSY=%.4g  MSY=%.4g  SPR_MSY=%.3f  grad=%.3g  %.1fs\n",
              nm, g("SSB_Virgin"), g("SSB_MSY"), g("Dead_Catch_MSY"),
              g("SPR_MSY"), if (is.null(r$gradient)) NA_real_ else r$gradient,
              r$seconds))
}
if (!is.null(summ) && is.null(summ$error)) {
  show_tab <- function(tab, title) {
    if (is.null(tab) || !is.null(tab$error)) return(invisible(NULL))
    cat(sprintf("\n%s（%d 次实现）：\n", title, tab$n_replists))
    for (q in tab$quants) {
      cat(sprintf("  %-16s mean=%.5g  sd=%.3g  CV=%.2f%%  [%.5g, %.5g]\n",
                  q$label, q$mean, q$sd, 100 * q$cv, q$min, q$max))
    }
  }
  if (!is.null(summ$groups)) {
    for (g in names(summ$groups)) show_tab(summ$groups[[g]], paste0("组 ", g))
  } else {
    show_tab(summ, "跨迭代")
  }
}
cat("\n产物：", file.path(out_dir, "r4ss_report.json"), "\n")
