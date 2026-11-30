#!/usr/bin/env Rscript
# MLZ 入口：平均体长（mean length）估总死亡率 Z 的两个变体。
#
# 用法：Rscript run_mlz_example.R <out_dir>
#
# 官方示例用包内 `MuttonSnapper`（波多黎各羊鱼，24 年、1983–2006，含 mean length、
# 样本量与 1990 年起的 CPUE）。这是 Gedamke & Hoenig (2006) 方法的原始演示数据。
#
# 为什么 ML 与 MLCR 都要跑：
#   ML  只用平均体长 → 估 Z，假定补充量恒定、选择性与渔获量不变。
#   MLCR 再加上 CPUE → 允许渔获率变化，多一个信息来源。
#   两者给出同一个 Z 才算交叉印证；给不出就说明这份数据只能支撑其中一个。
#
# 这个模型没有真值：它估的是「那年总死亡是多少」，不是「相对某个真值偏多少」。
# 所以本入口只登记「跑通 + 两个变体是否一致 + F=Z−M 是否落在合理区间」，
# 真值回收要另找正演器（见 validation.yaml 的 truth_recovery）。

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
  library(MLZ)
  library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[1] else "out/mlz"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

data(MuttonSnapper)
d <- MuttonSnapper

meta <- list(
  stock = d@Stock,
  years = c(min(d@Year), max(d@Year)),
  n_years = length(d@Year),
  vbLinf = d@vbLinf, vbK = d@vbK, vbt0 = d@vbt0,
  M = d@M, Lc = d@Lc,
  length_units = d@length.units,
  has_cpue = any(!is.na(d@CPUE)),
  cpue_years = if (any(!is.na(d@CPUE))) range(d@Year[!is.na(d@CPUE)]) else NULL
)

run_case <- function(tag, expr) {
  t0 <- Sys.time()
  fit <- try(eval(expr), silent = TRUE)
  secs <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 2)
  if (inherits(fit, "try-error")) {
    return(list(case = tag, ok = FALSE, error = as.character(fit)[1], seconds = secs))
  }
  s <- summary(fit)$Estimates
  # 行名形如 Z[1]、Z[2]（ncp≥1）或裸 Z（ncp=0）——两种都要收，否则 ncp=0 会静默缺项
  zrows <- grep("^Z(\\[[0-9]+\\])?$", rownames(s))
  list(
    case = tag, ok = TRUE, seconds = secs,
    model = summary(fit)$Model,
    n_changepoint = fit@n.changepoint,
    negLL = unname(fit@negLL),
    Z = setNames(as.list(s[zrows, "Estimate"]), rownames(s)[zrows]),
    Z_se = setNames(as.list(s[zrows, "Std. Error"]), rownames(s)[zrows]),
    changepoint_year = if ("yearZ[1]" %in% rownames(s))
      unname(s["yearZ[1]", "Estimate"]) else NULL,
    sigma = if ("sigma" %in% rownames(s)) unname(s["sigma", "Estimate"]) else NULL
  )
}

message("[MLZ] ML ncp=1")
ml1 <- run_case("ML_ncp1", quote(ML(d, ncp = 1, figure = FALSE)))
message("[MLZ] ML ncp=0")
ml0 <- run_case("ML_ncp0", quote(ML(d, ncp = 0, figure = FALSE)))
message("[MLZ] MLCR ncp=1 (CPUE = WPUE)")
mlcr <- run_case("MLCR_ncp1", quote(MLCR(d, ncp = 1, CPUE.type = "WPUE", figure = FALSE)))

## ---- 与 M 对照：F = Z − M ------------------------------------------------
# 重要：MuttonSnapper **没有 M**（`M` 槽长度为 0），也没有体长频率矩阵，
# 只有逐年平均体长、样本数与 1990 年起的 CPUE。所以这份数据上只能得到 Z，
# F = Z − M 算不出来。这不是代码问题，是数据集边界——不要拿 0.27 之类的
# 常见值去补，那会把「估出来的 Z」变成「用假设值堆出来的 F」。
M_available <- length(d@M) > 0 && !is.na(d@M[1])
f_of <- function(case) {
  if (!isTRUE(case$ok) || !M_available) return(NULL)
  lapply(case$Z, function(z) list(Z = z, F = z - d@M[1], F_over_M = (z - d@M[1]) / d@M[1]))
}
fvals <- if (M_available) list(ML_ncp1 = f_of(ml1), MLCR_ncp1 = f_of(mlcr)) else NULL

## ---- 一致性：两个变体的 Z 差多少 ----------------------------------------
agree <- NULL
if (isTRUE(ml1$ok) && isTRUE(mlcr$ok) &&
    length(ml1$Z) == length(mlcr$Z)) {
  agree <- mapply(function(a, b) {
    list(ML = a, MLCR = b, diff = b - a, rel_diff = b / a - 1)
  }, unlist(ml1$Z), unlist(mlcr$Z), SIMPLIFY = FALSE)
  names(agree) <- names(ml1$Z)
}

payload <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  mlz_version = as.character(packageVersion("MLZ")),
  dataset = "MuttonSnapper（MLZ 包内，波多黎各羊鱼 1983–2006）",
  meta = meta,
  cases = list(ML_ncp1 = ml1, ML_ncp0 = ml0, MLCR_ncp1 = mlcr),
  F_from_Z_minus_M = fvals,
  M_available = M_available,
  ML_vs_MLCR = agree,
  truth_available = FALSE,
  note = paste(
    "本数据集没有真值，也没有 M：MuttonSnapper 的 M 槽为空，只有平均体长/样本数/CPUE。",
    "所以这里能得到 Z，得不到 F=Z-M，更得不到「Z 偏了多少」。",
    "两个变体的 Z 若接近，只说明「对同一份平均体长序列的两种读法一致」，",
    "不能说明 Z 本身正确——MLZ 假定补充量恒定、选择性不变，这两条在这份数据上都可能不成立。"
  )
)
write_json(payload, file.path(out_dir, "mlz_report.json"),
           auto_unbox = TRUE, digits = 10, pretty = TRUE, na = "null")

cat("\n=== MLZ（MuttonSnapper）===\n")
cat(sprintf("Linf=%.1f K=%.3f M=%.3f Lc=%.1f  %d 年（%d–%d）\n",
            meta$vbLinf, meta$vbK, meta$M, meta$Lc, meta$n_years,
            meta$years[1], meta$years[2]))
for (nm in c("ML_ncp0", "ML_ncp1", "MLCR_ncp1")) {
  c_ <- payload$cases[[nm]]
  if (!isTRUE(c_$ok)) { cat(sprintf("%-10s FAILED %s\n", nm, c_$error)); next }
  z <- paste(sprintf("%s=%.4f(SE %.3f)", names(c_$Z), unlist(c_$Z), unlist(c_$Z_se)),
             collapse = "  ")
  cat(sprintf("%-10s %s  拐点=%s  negLL=%.2f  %.2fs\n", nm, z,
              if (is.null(c_$changepoint_year)) "—" else sprintf("%.1f", c_$changepoint_year),
              c_$negLL, c_$seconds))
}
if (!is.null(agree)) {
  cat("\nML 与 MLCR 的 Z 对比：\n")
  for (nm in names(agree)) {
    a <- agree[[nm]]
    cat(sprintf("  %s  ML=%.4f  MLCR=%.4f  diff=%+.4f (%+.1f%%)\n",
                nm, a$ML, a$MLCR, a$diff, 100 * a$rel_diff))
  }
}
cat("\n产物：", file.path(out_dir, "mlz_report.json"), "\n")
