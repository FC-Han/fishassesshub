#!/usr/bin/env Rscript
# =============================================================================
# 从 stockassessment 包内置的 nscodData 还原上游 tests/nscod/ 的 11 个 .dat。
#
# 为什么是「运行时还原」而不是随仓库发布副本：
#   那 11 个 .dat 是北海鳕鱼的 ICES 数据，包的 GPL-2 覆盖代码，不覆盖数据背后的
#   原始权利人（ICES 的条款未逐条核）。把它们复制进本库就是真实再分发，
#   许可证台账因此停在 review_required，而 review_required 直接顶住 agent_ready。
#   台账 obligations 写明的出路正是「移出仓库、改为运行时获取」——本脚本就是这一步：
#   数据来自**用户自己装的包**，本库不再含第三方数据。
#
# 还原映射（2026-11-23 逐项核对，见 .scratch/sam_rt/probe_reverse.R）：
#   cn      = fleet1 的 exp(logobs)（整行全 NA 的年份要截掉：fleet1 只到 2014）
#   cw/dw/lw/lf = catch/dis/landMeanWeight[, , 1] 与 landFrac[, , 1]
#   mo/nm/sw    = propMat / natMor / stockMeanWeight
#   pf/pm       = propF[, , 1] / propM
#   survey      = fleet2 / fleet3 的 exp(logobs)，**一个多调查文件**
#   与上游副本的最大绝对差：cn 9.3e-10（exp/log 往返），其余 0，survey 1.3e-11。
#
# 为什么不用 write.ices：它只写 7 位有效数字（实测 2630.382136937 → 2630.382），
# 还原出的矩阵与上游有 1e-7 相对差，那就把「与上游逐位比对」这件事做坏了。
# 这里自带一个 15 位有效数字的写出器；实测与上游副本**逐字节相同**（lf.dat 只差
# 头部行的尾部空白，read.ices 不读那些空白）。
#
# survey.dat 是 read.surveys 的多调查格式（不是矩阵），格式细节来自
# stockassessment:::read.surveys：名称行 / 年范围 / twofirst+times 四个数 / 年龄范围 /
# 数据行（首列是缩放因子，读取时用 ret[, -1] / ret[, 1]），所以首列写 1 即原值。
#
# 用法：Rscript tools/export_sam_official_data.R [输出目录]
# =============================================================================

args <- commandArgs(trailingOnly = TRUE)
out_dir <- if (length(args) >= 1) args[[1]] else "runs/inputs/sam_official"
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)

if (!requireNamespace("stockassessment", quietly = TRUE)) {
  stop("stockassessment 未安装：Rscript tools/install_r_deps.R", call. = FALSE)
}
suppressPackageStartupMessages(library(stockassessment))

data(nscodData, envir = environment())
d <- nscodData

# 15 位有效数字。少于 15 会让「与上游逐位比对」失真；多于 15 只是把浮点的
# 噪声写出来。这一条是实测出来的：15 位能把上游副本复现到逐字节。
fmt_row <- function(x) paste(sprintf("%.15g", x), collapse = " ")

# 标题行沿用上游的措辞（read.ices 只要求「不以数字开头」，内容纯属注释）：
# 保持它能让导出物与上游副本逐字节相同，比对时不必先归一化。
TITLES <- c(
  cn = "catch.no in ICES format", cw = "catch.mean.weight in ICES format",
  dw = "dis.mean.weight in ICES format", lw = "land.mean.weight in ICES format",
  lf = "land.frac in ICES format", mo = "prop.mature in ICES format",
  nm = "natural.mortality in ICES format", sw = "stock.mean.weight in ICES format",
  pf = "prop.f in ICES format", pm = "prop.m in ICES format"
)

write_matrix <- function(m, name) {
  yrs <- as.integer(rownames(m))
  ags <- as.integer(colnames(m))
  con <- file(file.path(out_dir, name), open = "wt")
  on.exit(close(con), add = TRUE)
  # 头部五行固定：标题 / 占位 / 年范围 / 年龄范围 / datatype。
  # datatype=1 表示「年 x 年龄」矩阵；read.ices 用 scan(skip=2, n=5) 读这四个数加 datatype。
  writeLines(unname(TITLES[[sub("\\.dat$", "", name)]]), con)
  writeLines("1  2", con)
  writeLines(sprintf(" %d %d ", min(yrs), max(yrs)), con)
  writeLines(sprintf(" %d %d ", min(ags), max(ags)), con)
  writeLines("1", con)
  for (i in seq_len(nrow(m))) writeLines(fmt_row(m[i, ]), con)
  cat(sprintf("  %-11s %dx%d\n", name, nrow(m), ncol(m)))
}

# 一个 fleet 的观测矩阵：nscodData$logobs 在对数尺度，还原要取 exp。
# 年轴用 d$years 全段再截掉整行全 NA 的年份——不截会多出一整行 NA，
# SAM 会把它当成「那年确实没有渔获」，而不是「没有记录」。
fleet_mat <- function(k) {
  ages <- d$minAgePerFleet[k]:d$maxAgePerFleet[k]
  m <- matrix(NA_real_, length(d$years), length(ages),
              dimnames = list(d$years, ages))
  for (i in which(d$aux[, 2] == k)) {
    yi <- match(d$aux[i, 1], d$years)
    if (is.na(yi)) next
    m[yi, d$aux[i, 3] - min(ages) + 1] <- exp(d$logobs[i])
  }
  m[rowSums(!is.na(m)) > 0, , drop = FALSE]
}

cat("导出 nscod 官方示例到", out_dir, "\n")
write_matrix(fleet_mat(1), "cn.dat")
write_matrix(drop(d$catchMeanWeight[, , 1]), "cw.dat")
write_matrix(drop(d$disMeanWeight[, , 1]), "dw.dat")
write_matrix(drop(d$landMeanWeight[, , 1]), "lw.dat")
write_matrix(drop(d$landFrac[, , 1]), "lf.dat")
write_matrix(d$propMat, "mo.dat")
write_matrix(d$natMor, "nm.dat")
write_matrix(d$stockMeanWeight, "sw.dat")
write_matrix(drop(d$propF[, , 1]), "pf.dat")
write_matrix(d$propM, "pm.dat")

# survey：两条调查写进同一个文件（上游就是这个形态，read.ices 会自动分派到 read.surveys）
# time/twofirst 必须还原：它们决定调查在年内的位置，缺了会静默退回默认时点，
# 模型随之改变而不报错。
surveys <- list(
  list(name = "IBTS_Q1_gam", m = fleet_mat(2), twofirst = c(1, 1), time = c(0, 0.25)),
  list(name = "IBTS_Q3_gam", m = fleet_mat(3), twofirst = c(1, 1), time = c(0.5, 0.75))
)
con <- file(file.path(out_dir, "survey.dat"), open = "wt")
writeLines("surveys ", con)
writeLines("666", con)
for (s in surveys) {
  yrs <- as.integer(rownames(s$m)); ags <- as.integer(colnames(s$m))
  writeLines(s$name, con)
  writeLines(sprintf(" %d %d ", min(yrs), max(yrs)), con)
  writeLines(sprintf(" %g %g %g %g ", s$twofirst[1], s$twofirst[2], s$time[1], s$time[2]), con)
  writeLines(sprintf(" %d %d ", min(ags), max(ags)), con)
  for (i in seq_len(nrow(s$m))) writeLines(paste("1", fmt_row(s$m[i, ])), con)
}
close(con)
cat(sprintf("  %-11s %s\n", "survey.dat",
            paste(vapply(surveys, function(s) paste(dim(s$m), collapse = "x"), ""), collapse = " | ")))

# 自检：把刚写出的文件读回来，与源对象比。写出器是自写的，不自检就等于
# 「文件存在」当成了「文件正确」——本项目已经因此栽过一次（参见 v0.1-status §10.1）。
back <- list(
  cn = read.ices(file.path(out_dir, "cn.dat")),
  cw = read.ices(file.path(out_dir, "cw.dat")),
  dw = read.ices(file.path(out_dir, "dw.dat")),
  lw = read.ices(file.path(out_dir, "lw.dat")),
  lf = read.ices(file.path(out_dir, "lf.dat")),
  mo = read.ices(file.path(out_dir, "mo.dat")),
  nm = read.ices(file.path(out_dir, "nm.dat")),
  sw = read.ices(file.path(out_dir, "sw.dat")),
  pf = read.ices(file.path(out_dir, "pf.dat")),
  pm = read.ices(file.path(out_dir, "pm.dat"))
)
src <- list(cn = fleet_mat(1), cw = drop(d$catchMeanWeight[, , 1]),
            dw = drop(d$disMeanWeight[, , 1]), lw = drop(d$landMeanWeight[, , 1]),
            lf = drop(d$landFrac[, , 1]), mo = d$propMat, nm = d$natMor,
            sw = d$stockMeanWeight, pf = drop(d$propF[, , 1]), pm = d$propM)
worst <- 0
for (k in names(src)) {
  dif <- max(abs(back[[k]] - src[[k]]), na.rm = TRUE)
  worst <- max(worst, dif)
}
sv <- read.ices(file.path(out_dir, "survey.dat"))
cat(sprintf("自检：10 个矩阵最大绝对差 %.3e；调查 %d 条（%s）\n",
            worst, length(sv), paste(names(sv), collapse = ", ")))
if (worst > 1e-8) stop("自检失败：写出后回读与源对象的差超过 1e-8", call. = FALSE)
cat(sprintf("包版本 %s；共 %d 个 .dat\n",
            as.character(utils::packageVersion("stockassessment")),
            length(list.files(out_dir, pattern = "\\.dat$"))))
