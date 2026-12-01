#!/usr/bin/env Rscript
# fishbase / FishLife 入口：取物种名、生活史参数与体长-体重关系。
#
# 用法：Rscript run_fishbase_example.R <out_dir> [物种名...]
#
# 为什么这个模型值得单独跑：本库的 LBSPR / LBB / CMSY 都要 r 或 M 的先验，
# 而这些先验的常见来源就是 FishBase（体长-体重、Lmax、K、tmax）与 FishLife（r 的预测）。
# 先验错了，后面所有区间都是错的——所以「这条先验从哪来、版本是什么」必须可查。
#
# 实测注意（写在这里，因为下次一定会再踩）：
#   rfishbase 5.x 改用 duckdb 作为后端，**首次调用会下载整份 FishBase 快照并建库**，
#   冷启动可能要几分钟；之后每次 R 会话仍会重新下载 duckdb 扩展（包自己这么提示）。
#   所以这个脚本不适合放在「一键跑全部」的热路径里。

# ---- locale 守卫 -----------------------------------------------------------
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)

suppressPackageStartupMessages({
  library(rfishbase)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "out/fishbase"
species_in <- if (length(args) >= 2) args[-1] else c("Gadus morhua")

## 也接受 --species=名1,名2 的形式：调度层统一用 --key=value 传参，
## 而位置参数在那种拼法下会把 "--species=..." 当成第二个物种名去查。
## 两种写法都认，避免「脚本收到参数但其实没收到」这种最难查的失败。
.sp_opt <- grep("^--species=", args, value = TRUE)
if (length(.sp_opt)) {
  species_in <- unlist(strsplit(sub("^--species=", "", .sp_opt), "[,;，、]"))
  species_in <- trimws(species_in[nzchar(trimws(species_in))])
}
if (!length(species_in)) species_in <- c("Gadus morhua")
rm(.sp_opt)
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

t0 <- Sys.time()
res <- list()

for (sp in species_in) {
  message("[fishbase] ", sp)
  one <- list(query = sp)

  ## 1) 名称校验：把拼写变体/同物异名解析成当前接受名
  nm <- try(validate_names(sp), silent = TRUE)
  one$validated <- if (inherits(nm, "try-error")) NULL else as.character(nm)

  ## 2) 分类与基础信息
  s <- try(species(sp), silent = TRUE)
  if (!inherits(s, "try-error") && nrow(s)) {
    keep <- intersect(c("Species", "Genus", "Family", "Order", "Class",
                        "Length", "CommonName", "Importance", "PriceCateg"), names(s))
    one$species <- as.list(s[1, keep, drop = FALSE])
  }

  ## 3) 体长-体重关系 W = a * L^b（LBSPR / LBB 直接用）
  lw <- try(length_weight(sp), silent = TRUE)
  if (!inherits(lw, "try-error") && nrow(lw)) {
    keep <- intersect(c("Species", "a", "b", "Type", "Locality", "Sex", "Number"),
                      names(lw))
    top <- lw[order(-ifelse(is.na(lw$Number), 0, lw$Number)), keep, drop = FALSE]
    one$length_weight <- list(
      n = nrow(lw),
      n_type_TL = sum(lw$Type == "TL", na.rm = TRUE),
      top3 = lapply(seq_len(min(3, nrow(top))), function(i) as.list(top[i, , drop = FALSE]))
    )
  }

  ## 4) 生活史：Lmax、K、tmax（M 的经验式要用）
  lh <- try(popgrowth(sp), silent = TRUE)
  if (!inherits(lh, "try-error") && nrow(lh)) {
    keep <- intersect(c("Species", "Loo", "K", "tmax", "to", "M", "Lm"), names(lh))
    one$popgrowth <- lapply(seq_len(min(3, nrow(lh))), function(i) as.list(lh[i, keep, drop = FALSE]))
  }

  res[[sp]] <- one
}

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  rfishbase_version = as.character(packageVersion("rfishbase")),
  backend = "duckdb（rfishbase 5.x）",
  n_queries = length(species_in),
  seconds = round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1),
  results = res,
  ## headline 只放「能直接拿去当先验」的四个量，取首个物种的 popgrowth 第一条。
  ## 不写的话上层会把整份 JSON 扁平化，species$Family、CommonName 这些
  ## 元信息会跟 Linf/K 一起摆到第一屏，看起来像结论。
  headline = local({
    r1 <- res[[1]]
    pg <- if (!is.null(r1$popgrowth) && length(r1$popgrowth)) r1$popgrowth[[1]] else NULL
    if (is.null(pg)) return(list())
    mk <- function(label, label_zh, v, unit) {
      if (is.null(v) || length(v) == 0 || is.na(v)) return(NULL)
      list(label = label, label_zh = label_zh, value = as.numeric(v), lo = NA_real_,
           hi = NA_real_, unit = unit)
    }
    Filter(Negate(is.null), list(
      mk("Linf", "渐近体长 Linf", pg$Loo, "cm"),
      mk("K", "生长系数 K", pg$K, "1/yr"),
      mk("M", "自然死亡系数 M", pg$M, "1/yr"),
      mk("Lm", "50% 成熟体长 Lm", pg$Lm, "cm")
    ))
  }),
  provenance_note = paste(
    "FishBase 是二次汇编：它的 Lmax/K/tmax 来自各文献，FishLife 的 r 是预测值而非观测值。",
    "所以这些数适合做先验，不适合做真值；引用时必须写明 rfishbase 版本与查询日期，",
    "因为 FishBase 会随版本更新而改数。"
  )
)
write_json(payload, file.path(out_dir, "fishbase_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

cat("\n=== FishBase 查询（rfishbase ", as.character(packageVersion("rfishbase")), "）===\n", sep = "")
for (sp in names(res)) {
  r <- res[[sp]]
  cat(sprintf("\n%s\n", sp))
  cat("  接受名：", if (is.null(r$validated)) "—" else paste(r$validated, collapse = ", "), "\n")
  if (!is.null(r$species)) {
    cat(sprintf("  科：%s ｜ 最大体长：%s cm ｜ 俗名：%s\n",
                if (is.null(r$species$Family)) "—" else r$species$Family,
                if (is.null(r$species$Length)) "—" else r$species$Length,
                if (is.null(r$species$CommonName)) "—" else r$species$CommonName))
  }
  if (!is.null(r$length_weight)) {
    cat(sprintf("  体长-体重关系 %d 条（TL %d 条），前 3：\n",
                r$length_weight$n, r$length_weight$n_type_TL))
    for (x in r$length_weight$top3) {
      cat(sprintf("    a=%-9s b=%-6s %-4s %s\n",
                  if (is.null(x$a)) "—" else format(x$a, digits = 4),
                  if (is.null(x$b)) "—" else format(x$b, digits = 4),
                  if (is.null(x$Type)) "—" else x$Type,
                  if (is.null(x$Locality)) "—" else substr(x$Locality, 1, 34)))
    }
  }
}
cat("\n产物：", file.path(out_dir, "fishbase_report.json"), "\n")
