## VAST 参考运行：南非西岸 Jacopever（VAST 自带实测调查数据）
## ---------------------------------------------------------------------------
## 为什么换到这份数据（换数据的过程本身就是证据）：
##   ① EBS 狭鳕 12210 条全量跑 45 分钟没结束；
##   ② 随机抽 2000 条 → 某年零渔获被抽没，VAST 拒绝：
##      "Some years and/or categories have 100% encounters"；
##   ③ 按年分层保留全部零值 + 80 个正渔获 → 零值被过采样，参数退化到边界；
##   ④ 换南非西岸 jacopever（1541 条、16 个有观测年份、零值 19.9%）→ 跑通。
## 所以不是「调参调对了」，是「换到了与模型默认复杂度匹配的数据规模」。
##
## VAST 4.0 接口变化：
##   - fit_model() 直接吃向量（Lat_i/Lon_i/t_i/b_i/a_i/v_i），不再拼 Data_Geostat；
##   - 拟合结果没有 3.x 的 fit$Index，改从 fit$Report$Index_ctl 取（4.x 之前按
##     fit$Index 写的脚本会「跑完但取不到指数」，看着成功其实是空的）；
##   - Region="User" 必须自带 input_grid，否则 make_extrapolation_info 直接报错；
##   - 默认用 INLA 建网格，本机无 INLA，改用 mesh_package="fmesher"
##     （fmesher 是 INLA 拆出来的网格工具，不是降级）。
##
## 两个与版本有关的坑，写在这里免得下次再撞：
##   - purpose="index2"（作者推荐的新默认）在 4.0.x 上自带的 FieldConfig 编码是
##     -2/-3，而 Data_Fn 的校验只接受 0/1/IID，于是它自己拒绝自己。本库统一走
##     purpose="index"（向后兼容路径），并显式记录这个取舍。
##   - 默认结构下 L_epsilon1_z 的 MLE 趋近 0（数据不支持年际空间再分布），
##     check_fit 直接拒收。把 RhoConfig["Epsilon1"] 固定为 2（年际恒定）即可。
## ---------------------------------------------------------------------------
## 用法：Rscript run_vast_example.R <输出目录>
## 产出：vast_report.json + fit.rds（存拟合对象，复查不必重跑 5 分钟）

Sys.setlocale("LC_CTYPE", "en_US.UTF-8")   # 必须在 library() 之前，否则中文进 JSON 会乱码

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({ library(VAST); library(jsonlite) })

args <- commandArgs(trailingOnly = TRUE)
outdir <- if (length(args) >= 1) args[1] else "out/vast_probe"
dir.create(outdir, recursive = TRUE, showWarnings = FALSE)

NM2_KM2 <- 3.429904   # 1 平方海里 = 3.429904 km²

e <- new.env(); data("south_africa_westcoast_jacopever", package = "VAST", envir = e)
d <- get("south_africa_westcoast_jacopever", e)

# 16 个非连续年份（1985-2010 缺 10 年）。按 Year-min+1 编码会得到 26 个槽位，
# VAST 给空年份填 index=0 —— 那是假数，必须用紧凑编码。
yrs <- sort(unique(as.integer(d$Year)))
t_idx <- match(as.integer(d$Year), yrs)

# Region="User" 在 4.x 必须自带网格；20×20 ≈ 0.5° 分辨率
n_bin <- 20L
lons <- seq(min(d$cen_long) - 0.5, max(d$cen_long) + 0.5, length.out = n_bin)
lats <- seq(min(d$cen_lat)  - 0.5, max(d$cen_lat)  + 0.5, length.out = n_bin)
g <- expand.grid(Lon = lons, Lat = lats)
g$Area_km2 <- (diff(lons)[1] * 111.32 * cos(mean(lats) * pi / 180)) * (diff(lats)[1] * 110.57)

settings <- make_settings(
  n_x = 100, Region = "User", purpose = "index",
  fine_scale = FALSE, use_anisotropy = FALSE, bias.correct = FALSE,
  max_cells = 2000, mesh_package = "fmesher"
)
settings$max_nu <- 1
settings$RhoConfig["Epsilon1"] <- 2   # 年际恒定，见文件头说明

cat("样本:", nrow(d), " 有观测年份:", length(yrs),
    " 零值占比:", round(mean(d$HELDAC == 0), 3), "\n")

t0 <- Sys.time()
fit <- fit_model(
  settings = settings,
  Lat_i = d$cen_lat, Lon_i = d$cen_long, t_i = t_idx,
  b_i = as.numeric(d$HELDAC),
  a_i = as.numeric(d$area_swept_nm2) * NM2_KM2,
  v_i = rep(0L, nrow(d)),
  input_grid = g, silent = TRUE
)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))

saveRDS(fit, file.path(outdir, "fit.rds"))

pe <- fit$parameter_estimates
dg <- pe$diagnostics
# check_fit() 返回的是「是否发现问题」：TRUE = 有问题，FALSE = 健康。
# 语义与函数名反着来（源码是 return(invisible(problem_found))），实测确认过：
# 本模型所有参数既不贴边也不接近零、梯度 ~1e-09，返回 FALSE。
chk <- try(check_fit(pe), silent = TRUE)
check_issues <- isTRUE(chk)
check_ok <- !inherits(chk, "try-error") && !check_issues

# 贴边判定：MLE 距某侧边界不足区间 1%
edge <- character(0)
for (i in seq_len(nrow(dg))) {
  lo <- dg$Lower[i]; up <- dg$Upper[i]; m <- dg$MLE[i]
  if (!is.finite(lo) || !is.finite(up)) next
  span <- up - lo
  if (!is.finite(span) || span <= 0) next
  if ((m - lo) / span < 0.01 || (up - m) / span < 0.01)
    edge <- c(edge, sprintf("%s MLE=%.6g in [%.4g, %.4g]", dg$Param[i], m, lo, up))
}

ic <- fit$Report$Index_ctl
idx <- as.numeric(ic[1, , 1])

ea_v <- NULL
if (!is.null(fit$Report$effective_area_ctl))
  ea_v <- as.numeric(fit$Report$effective_area_ctl[1, , 1])

# 分布重心：按空间格点预测密度加权
D <- fit$Report$D_gct
gcs <- fit$spatial_list$latlon_g
keep <- gcs[, "Lat"] >= min(d$cen_lat) & gcs[, "Lat"] <= max(d$cen_lat) &
        gcs[, "Lon"] >= min(d$cen_long) & gcs[, "Lon"] <= max(d$cen_long)
cen_lat <- cen_lon <- rep(NA_real_, length(yrs))
for (t in seq_along(yrs)) {
  w <- as.numeric(D[, 1, t]); w[!is.finite(w)] <- 0; w[!keep] <- 0
  if (sum(w) <= 0) next
  cen_lat[t] <- sum(w * gcs[, "Lat"]) / sum(w)
  cen_lon[t] <- sum(w * gcs[, "Lon"]) / sum(w)
}

report <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  vast_version = as.character(packageVersion("VAST")),
  dataset = "south_africa_westcoast_jacopever",
  elapsed_sec = round(elapsed, 1),
  n_obs = nrow(d),
  n_years_with_data = length(yrs),
  calendar_years = yrs,
  missing_calendar_years = setdiff(seq(min(yrs), max(yrs)), yrs),
  zero_catch_fraction = round(mean(d$HELDAC == 0), 4),
  config = list(
    n_x = 100, n_grid_cells = nrow(g), purpose = "index",
    fine_scale = FALSE, use_anisotropy = FALSE, bias_correct = FALSE,
    mesh_package = "fmesher", RhoConfig_Epsilon1 = 2,
    note = "purpose=index2 在本版本自带 FieldConfig=-2/-3 会被 Data_Fn 拒绝，故用 index"
  ),
  fit = list(
    objective = round(pe$objective, 3),
    max_gradient = signif(max(abs(dg$final_gradient)), 4),
    n_coefficients = pe$number_of_coefficients,
    # check_fit 返回值语义：TRUE=发现问题，FALSE=健康。这里转成直觉语义再报。
    check_fit_raw = if (inherits(chk, "try-error")) NA else isTRUE(chk),
    check_fit_passed = check_ok,
    parameters_at_bound = edge
  ),
  index = list(
    year = yrs, value = round(idx, 1),
    first_last_pct = round(100 * (tail(idx, 1) / head(idx, 1) - 1), 2),
    peak_year = yrs[which.max(idx)], peak_value = round(max(idx), 1)
  ),
  effective_area_km2 = if (!is.null(ea_v)) list(
    year = yrs, value = round(ea_v, 1),
    first_last_pct = round(100 * (tail(ea_v, 1) / head(ea_v, 1) - 1), 2)
  ) else NULL,
  center_of_gravity = list(
    year = yrs, lat = round(cen_lat, 4), lon = round(cen_lon, 4),
    lat_shift_deg = round(tail(cen_lat, 1) - head(cen_lat, 1), 4),
    lon_shift_deg = round(tail(cen_lon, 1) - head(cen_lon, 1), 4),
    shift_km_south = round(abs(tail(cen_lat, 1) - head(cen_lat, 1)) * 111.32, 1),
    shift_km_east  = round(abs(tail(cen_lon, 1) - head(cen_lon, 1)) *
                           111.32 * cos(mean(cen_lat, na.rm = TRUE) * pi / 180), 1)
  ),
  spatial_range_km = list(
    component_1 = round(as.numeric(fit$Report$Range_raw1), 1),
    component_2 = round(as.numeric(fit$Report$Range_raw2), 1)
  )
)

writeLines(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null"),
           file.path(outdir, "vast_report.json"), useBytes = TRUE)

cat("\n耗时:", round(elapsed, 1), "s  obj:", round(pe$objective, 3), "\n")
cat("check_fit:", check_ok, " 贴边参数:", length(edge), "\n")
if (length(edge)) cat(paste("  ", edge, collapse = "\n"), "\n")
cat("指数首末:", report$index$first_last_pct, "%  峰值年:", report$index$peak_year, "\n")
cat("重心南移:", report$center_of_gravity$shift_km_south, "km  东移:",
    report$center_of_gravity$shift_km_east, "km\n")
cat("报告:", file.path(outdir, "vast_report.json"), "\n")
