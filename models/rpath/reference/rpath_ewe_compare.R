#!/usr/bin/env Rscript
# ---------------------------------------------------------------------------
# Rpath vs EwE 一致性检验（L1 证据）
#
# 做法来自 Rpath 官方 vignette「Convert EwE to Rpath」：把 EwE 导出的 .eiixml
# 读进 Rpath，平衡后与 EwE 自己「Outputs > Basic estimates > Save to csv」
# 的结果逐组比对。
#
# 为什么这条比对算 L1 而不是自娱自乐
# ----------------------------------
# 这里的参照值不是 Rpath 的产物，而是 EwE 这个另一套独立 C# 实现对同一模型的
# 平衡结果。两个实现、同一组输入，输出如果一致，说明「Rpath 算的就是 Ecopath」，
# 而不是「Rpath 算的是它自己的一套东西」。
#
# 输出：逐组的 B / EE 相对偏差、整体最大偏差、参与比对的组数。
# 不通过就在 Python 侧判 failed，不在这里悄悄放宽容差。
# ---------------------------------------------------------------------------

suppressPackageStartupMessages({
  library(jsonlite)
  library(Rpath)
  library(dplyr)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 1) stop("usage: rpath_ewe_compare.R <out.json>")
out_path <- args[1]

eiifile  <- system.file("extdata/xml", "Western_Bering_Sea.eiixml", package = "Rpath")
zip_path <- system.file("extdata", "xml", "western_bering.zip", package = "Rpath")
if (eiifile == "" || zip_path == "") stop("Rpath 包内未找到 Western Bering Sea 示例")

unbal <- create.rpath.from.eiixml(eiifile)
unbal <- rpath.stanzas(unbal)
invisible(capture.output(check.rpath.params(unbal)))
bal <- rpath(unbal, eco.name = "Western Bering Sea")

csv_file <- unz(zip_path, "Western Bering Sea-Basic estimates.csv")
# EwE 导出的组名含 Å/Ø/æ 等拉丁字符；不指定 latin1 会变成 <U+00C5>，
# 与 Rpath 侧的组名对不上，join 之后整列变成 NA —— 表现为「没有一个组可比」，
# 而不是报错。
csv.out <- read.csv(csv_file, stringsAsFactors = FALSE, fileEncoding = "latin1")

# EwE 的 CSV 列数随是否有 multistanza 而变，缺列时补一列总死亡率
if (length(csv.out) < 13) {
  csv.out <- data.frame(append(csv.out, list(tm = NA), after = 6))
}
names(csv.out) <- c(
  "X", "Group.name", "Trophic.level", "Hab.area", "Biomass.in.habitat.area",
  "Biomass", "Total.mortality", "Production.biomass", "Consumption.biomass",
  "Ecotrophic.Efficiency", "Production.consumption", "Biomass.accumulation",
  "BA.rate"
)
csv.out <- csv.out[!is.na(csv.out$X), ]
csv.out$group <- janitor::make_clean_names(csv.out$Group.name)

rpath.dat <- data.frame(
  group = bal$Group,
  type = bal$type,
  tl = bal$TL,
  biomass = bal$Biomass,
  pb = bal$PB,
  qb = bal$QB,
  EE = bal$EE,
  pc = bal$GE,
  ba = bal$BA
)
rpath.dat <- rpath.dat[c(rpath.living(bal), rpath.detrital(bal)), ]

cmp <- rpath.dat %>%
  left_join(csv.out, by = "group") %>%
  mutate(
    biomass_rel_dev = abs(biomass - Biomass) / Biomass,
    ee_abs_dev = abs(EE - Ecotrophic.Efficiency),
    tl_abs_dev = abs(tl - Trophic.level)
  )

compared <- cmp[!is.na(cmp$Biomass) & !is.na(cmp$Ecotrophic.Efficiency), ]
detail <- lapply(seq_len(nrow(cmp)), function(i) {
  r <- cmp[i, ]
  list(
    group = r$group,
    rpath_biomass = r$biomass,
    ewe_biomass = if (is.na(r$Biomass)) NULL else r$Biomass,
    rpath_ee = r$EE,
    ewe_ee = if (is.na(r$Ecotrophic.Efficiency)) NULL else r$Ecotrophic.Efficiency,
    rpath_tl = r$tl,
    ewe_tl = if (is.na(r$Trophic.level)) NULL else r$Trophic.level,
    biomass_rel_dev = if (is.na(r$biomass_rel_dev)) NULL else r$biomass_rel_dev,
    ee_abs_dev = if (is.na(r$ee_abs_dev)) NULL else r$ee_abs_dev,
    tl_abs_dev = if (is.na(r$tl_abs_dev)) NULL else r$tl_abs_dev,
    matched = !is.na(r$Biomass)
  )
})

result <- list(
  ecosystem = "Western Bering Sea",
  source = "Rpath inst/extdata/xml/Western_Bering_Sea.eiixml vs EwE Basic estimates csv",
  n_rpath_groups = nrow(rpath.dat),
  n_compared = nrow(compared),
  n_unmatched = nrow(cmp) - nrow(cmp[!is.na(cmp$Biomass), ]),
  max_biomass_rel_dev = if (nrow(compared) > 0) max(compared$biomass_rel_dev, na.rm = TRUE) else NA,
  max_ee_abs_dev = if (nrow(compared) > 0) max(compared$ee_abs_dev, na.rm = TRUE) else NA,
  median_biomass_rel_dev = if (nrow(compared) > 0) median(compared$biomass_rel_dev, na.rm = TRUE) else NA,
  groups = detail,
  package_version = as.character(packageVersion("Rpath"))
)

write_json(result, out_path, auto_unbox = TRUE, digits = NA, pretty = TRUE, na = "null")
cat("WROTE", out_path, " compared=", nrow(compared), "\n")
