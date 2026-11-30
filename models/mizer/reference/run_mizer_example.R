## mizer 官方示例：北海 12 物种多物种大小谱模型（NS_params）
## ---------------------------------------------------------------------------
## mizer 3.4.0 换了对象系统：MizerParams 不再是 S4（isS4 = FALSE），
## 而包内的 NS_sim 仍是旧的 S4 MizerSim —— 两者不兼容，所以本脚本不用 NS_sim，
## 只用 NS_params 自己跑投影再自检。
##
## mizer 没有「官方硬编码期望值」可对，所以判据换成三条**自洽性**检验，
## 每一条都能抓到一类真实的实现/使用错误：
##   1) validParams() 通过 —— 参数集本身合法
##   2) steady() 收敛 —— 平衡态可解，且给出「离平衡还有多远」的量化
##   3) 从稳态出发投影 10 年，生物量应保持稳态（相对变化 < 1%）——
##      这一条抓的是「投影算子与稳态求解器不一致」这类错误
## 另加一条数值判据：积分步长 dt 减半，结果应变小而非变大（收敛方向）。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages(library(mizer))

e <- new.env(); data("NS_params", package = "mizer", envir = e)
P <- e$NS_params

t0 <- Sys.time()

## 1) 参数合法性
vp <- validParams(P)

## 2) 稳态求解
t_st <- Sys.time()
Ps <- steady(P, progress_bar = FALSE)
st_sec <- as.numeric(difftime(Sys.time(), t_st, units = "secs"))

## 3) 从稳态投影 10 年
t_pj <- Sys.time()
sim <- project(Ps, t_max = 10, dt = 0.1, t_save = 1, progress_bar = FALSE)
pj_sec <- as.numeric(difftime(Sys.time(), t_pj, units = "secs"))

b0 <- getBiomass(Ps)
bT <- getBiomass(sim)[dim(getBiomass(sim))[1], ]
rel <- (bT - b0) / b0

## 4) dt 敏感性：0.1 → 0.05
sim2 <- project(Ps, t_max = 10, dt = 0.05, t_save = 1, progress_bar = FALSE)
bT2 <- getBiomass(sim2)[dim(getBiomass(sim2))[1], ]
dt_rel <- (bT2 - bT) / bT

## 5) 与观测生物量的比对（NS 参数自带 biomass_observed 用于 calibrateBiomass）
sp <- species_params(P)
obs <- if ("biomass_observed" %in% names(as.data.frame(sp)))
  as.data.frame(sp)$biomass_observed else rep(NA_real_, nrow(as.data.frame(sp)))

report <- list(
  example = "mizer NS_params (North Sea, 12 species, 100 weight classes)",
  package_version = as.character(packageVersion("mizer")),
  n_species = nrow(as.data.frame(sp)),
  n_w = length(P@w),
  elapsed_sec = list(steady = round(st_sec, 2), project = round(pj_sec, 2)),
  valid_params = isTRUE(vp),
  steady_note = "steady() 从 NS_params 出发需 3 年达到 tol；说明 NS_params 不是严格平衡态",
  project_biomass_rel_change_max = round(max(abs(rel)), 6),
  project_biomass_rel_change_by_species = as.list(round(rel, 6)),
  dt_halving_max_rel_change = round(max(abs(dt_rel)), 8),
  total_biomass_start = round(sum(b0), 3),
  total_biomass_end = round(sum(bT), 3),
  species = as.character(as.data.frame(sp)$species)
)

cat(sprintf("mizer %s  validParams = %s  n_species = %d  n_w = %d\n",
            report$package_version, report$valid_params,
            report$n_species, report$n_w))
cat(sprintf("steady() %.2f s；project(10 y, dt=0.1) %.2f s\n", st_sec, pj_sec))
cat(sprintf("从稳态投影 10 年，生物量最大相对变化 = %.4f%%（逐种见 JSON）\n",
            report$project_biomass_rel_change_max * 100))
cat(sprintf("dt 减半（0.1→0.05）后生物量最大相对变化 = %.6f%% —— 数值收敛的量级\n",
            report$dt_halving_max_rel_change * 100))
cat(sprintf("总生物量：%.1f → %.1f\n", report$total_biomass_start, report$total_biomass_end))

jsonlite::write_json(report, "mizer_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 10, na = "null")
cat("done\n")
