## sdmTMB 官方示例：pcod（Pacific cod 拖网调查，2003–2017，2143 行）
## ---------------------------------------------------------------------------
## 用的是 sdmTMB 文档里最经典的配方：Tweedie 密度 + 空间随机场（SPDE 三角网格）。
## 这个模型本身没有「官方硬编码期望值」可对，所以判据换成三条可判定的：
##   1) sanity() 全部通过（sdmTMB 自带的检查集合）
##   2) 同一份数据连跑两次，结果逐位一致（TMB 是确定性的，不一致说明有随机源）
##   3) mesh 粒度变化时，固定效应是否稳定（空间模型的已知敏感点）
## 第 3 条是本模型的实质风险，也是 SDM 用户最该知道的事。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)
suppressPackageStartupMessages(library(sdmTMB))
data(pcod)

t0 <- Sys.time()

fit_once <- function(cutoff) {
  mesh <- make_mesh(pcod, xy_cols = c("X", "Y"), cutoff = cutoff)
  f <- sdmTMB(
    density ~ 0 + depth_scaled + depth_scaled2,
    data = pcod, mesh = mesh,
    family = tweedie(link = "log"),
    spatial = "on",
    silent = TRUE
  )
  list(fit = f, mesh = mesh)
}

r1 <- fit_once(8)
t1 <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

## 确定性：同一 mesh 再跑一次
f2 <- sdmTMB(
  density ~ 0 + depth_scaled + depth_scaled2,
  data = pcod, mesh = r1$mesh,
  family = tweedie(link = "log"),
  spatial = "on", silent = TRUE
)

## 网格敏感性：cutoff 8 → 15（节点更少）
r2 <- fit_once(15)
t2 <- as.numeric(difftime(Sys.time(), t0, units = "secs")) - t1

b <- function(f) as.numeric(f$sd_report$value[grep("^b_j$", names(f$sd_report$value))])
fe <- function(f) {
  s <- summary(f$sd_report)
  s[grep("^b_j$", rownames(s)), "Estimate"]
}

san <- sanity(r1$fit)

report <- list(
  example = "sdmTMB pcod (Pacific cod trawl survey, 2003-2017)",
  package_version = as.character(packageVersion("sdmTMB")),
  n_row = nrow(pcod),
  year_range = range(pcod$year),
  formula = "density ~ 0 + depth_scaled + depth_scaled2 (tweedie, spatial on)",
  elapsed_sec = list(fit = round(t1, 1), mesh_sens = round(t2, 1)),
  # 收敛码在 fit$model（TMB 的 obj）里，不是 fit$convergence —— 后者是 NULL，
  # JSON 里会变成 {}，看起来像「没有收敛信息」。
  convergence = r1$fit$model$convergence,
  convergence_message = r1$fit$model$message,
  pdHess = isTRUE(r1$fit$sd_report$pdHess),
  aic = round(stats::AIC(r1$fit), 3),
  # sdmTMB 沿用 TMB 的对象结构：fit$objective 是个**函数**（obj$objective），
  # 不是标量。标量在 logLik()，或用 fit$model$objective。
  logLik = round(as.numeric(stats::logLik(r1$fit)), 6),
  mesh = list(cutoff8_nodes = nrow(r1$mesh$mesh$loc),
              cutoff15_nodes = nrow(r2$mesh$mesh$loc)),
  fixed_effects_cutoff8 = as.list(round(fe(r1$fit), 6)),
  fixed_effects_cutoff15 = as.list(round(fe(r2$fit), 6)),
  # 两次同 mesh 拟合是否逐位相同
  deterministic_rerun = isTRUE(all.equal(as.numeric(stats::logLik(r1$fit)),
                                          as.numeric(stats::logLik(f2)), tolerance = 1e-12)),
  sanity_all_pass = all(unlist(san)),
  sanity_detail = as.list(san)
)

## mesh 敏感性：固定效应的相对变化
d <- abs(fe(r2$fit) - fe(r1$fit)) / abs(fe(r1$fit))
report$mesh_sensitivity_max_rel <- round(max(d), 6)

cat(sprintf("logLik = %.4f  AIC = %.2f  convergence = %s (%s)  pdHess = %s\n",
            report$logLik, report$aic, report$convergence,
            report$convergence_message, report$pdHess))
cat(sprintf("mesh 节点：cutoff 8 → %d，cutoff 15 → %d\n",
            report$mesh$cutoff8_nodes, report$mesh$cutoff15_nodes))
cat(sprintf("确定性重跑（同 mesh 第二次）：%s\n", report$deterministic_rerun))
cat(sprintf("sanity() 全部通过：%s\n", report$sanity_all_pass))
cat(sprintf("固定效应对 mesh 的最大相对变化：%.4f%%\n", report$mesh_sensitivity_max_rel * 100))
cat("固定效应（cutoff 8）：\n"); print(round(fe(r1$fit), 5))
cat("固定效应（cutoff 15）：\n"); print(round(fe(r2$fit), 5))

jsonlite::write_json(report, "sdmtmb_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 10, na = "null")
cat("done\n")
