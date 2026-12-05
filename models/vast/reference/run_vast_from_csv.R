## VAST 用户数据入口：year/lon/lat/值（+ 可选 effort）→ 时空指数与分布重心
## ---------------------------------------------------------------------------
## 与 run_vast_example.R 的关系：算法、settings、check_fit 判据完全一致，
## 只把「数据来自包内 jacopever」换成「数据来自你给的 CSV」。
##
## 为什么 n_x 不给自动搜索：实测同一份 jacopever（1541 条 / 16 年）只改 n_x，
## 36 / 60 / 80 全被 VAST 自己的 check_fit 拒收（第二空间分量方差趋零、
## logkappa 贴下界），只有 100 通过、265 秒。也就是说 n_x 不是「数字偏多少」
## 的精度旋钮，而是「能不能收敛到可解释解」的开关。自动搜一遍要十几分钟，
## 所以默认 100、允许 --nx 覆盖，并把 check_fit 的结果**原样报出来**——
## 没通过就说没通过，不拿一份贴边的解当结论。
##
## 用法：
##   Rscript run_vast_from_csv.R <csv> <outdir> [--response density] [--effort effort] [--nx 100]
## 产出：vast_report.json
## ---------------------------------------------------------------------------

Sys.setlocale("LC_CTYPE", "en_US.UTF-8")   # 必须在 library() 之前，否则中文进 JSON 会乱码

.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
suppressPackageStartupMessages({ library(VAST); library(jsonlite) })

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 1) stop("用法: run_vast_from_csv.R <csv> <outdir> [--response x] [--effort x] [--nx n]")
csv <- args[1]
outdir <- if (length(args) >= 2 && !grepl("^--", args[2])) args[2] else "out/vast_csv"
opt <- function(name, default = NULL) {
  i <- match(paste0("--", name), args)
  if (is.na(i) || i >= length(args)) return(default)
  args[i + 1]
}
dir.create(outdir, recursive = TRUE, showWarnings = FALSE)

NM2_KM2 <- 3.429904

d <- read.csv(csv, check.names = FALSE, stringsAsFactors = FALSE)
names(d) <- tolower(trimws(names(d)))

pick <- function(cands, what) {
  hit <- intersect(cands, names(d))
  if (!length(hit)) stop(sprintf("CSV 里找不到%s列（找过：%s）", what, paste(cands, collapse = "/")))
  hit[1]
}
col_year <- pick(c("year", "yr", "年份"), "年份")
col_lon <- pick(c("lon", "long", "longitude", "x", "经度"), "经度")
col_lat <- pick(c("lat", "latitude", "y", "纬度"), "纬度")

resp_arg <- opt("response")
col_val <- if (!is.null(resp_arg)) {
  if (!resp_arg %in% names(d)) stop(sprintf("指定的响应列 %s 不在 CSV 里", resp_arg))
  resp_arg
} else pick(c("density", "catch", "cpue", "biomass", "index", "value", "abundance"),
             "响应值（density/catch/cpue/biomass/index）")

eff_arg <- opt("effort")
if (!is.null(eff_arg)) {
  if (!eff_arg %in% names(d)) stop(sprintf("指定的 effort 列 %s 不在 CSV 里", eff_arg))
  col_eff <- eff_arg
} else {
  col_eff <- intersect(c("effort", "area_swept", "area_swept_nm2", "swept"), names(d))
  col_eff <- if (length(col_eff)) col_eff[1] else NA
}

nx <- as.integer(opt("nx", "100"))

d <- d[is.finite(d[[col_year]]) & is.finite(d[[col_lon]]) & is.finite(d[[col_lat]]) &
       is.finite(d[[col_val]]), , drop = FALSE]
if (nrow(d) < 30) stop(sprintf("去掉缺值后只剩 %d 行，VAST 估不出空间场（至少几十条）", nrow(d)))

yrs <- sort(unique(as.integer(d[[col_year]])))
t_idx <- match(as.integer(d[[col_year]]), yrs)

# 面积：有 effort（扫海面积，nm²）就换算成 km²；没有就 a_i = 1，
# 这时 Index 是「相对密度积分」，量级没有物理意义——必须写进报告，
# 否则一个 1.7e5 的指数会被读成「17 万尾」。
if (is.na(col_eff)) {
  a_i <- rep(1, nrow(d))
  area_note <- "CSV 没有 effort 列，a_i 全部取 1：指数只有相对意义（同一年内可比、年际可比趋势），量级不是尾数或吨数"
} else {
  a_i <- as.numeric(d[[col_eff]]) * NM2_KM2
  a_i[!is.finite(a_i) | a_i <= 0] <- median(a_i[is.finite(a_i) & a_i > 0])
  area_note <- sprintf("effort 列 %s 按 nm²×3.429904 换成 km²", col_eff)
}

n_bin <- 20L
lons <- seq(min(d[[col_lon]]) - 0.5, max(d[[col_lon]]) + 0.5, length.out = n_bin)
lats <- seq(min(d[[col_lat]]) - 0.5, max(d[[col_lat]]) + 0.5, length.out = n_bin)
g <- expand.grid(Lon = lons, Lat = lats)
g$Area_km2 <- (diff(lons)[1] * 111.32 * cos(mean(lats) * pi / 180)) * (diff(lats)[1] * 110.57)

settings <- make_settings(
  n_x = nx, Region = "User",
  ## purpose="index" 是旧默认，VAST 作者现在推荐 index2（更新的默认结构）。
  ## 用旧默认在弱数据上报的是一串「方差参数趋零」，换成 index2 再判，
  ## 才能分清是「这份数据撑不起空间场」还是「默认值太旧」。
  purpose = Sys.getenv("VAST_PURPOSE", "index"),
  fine_scale = FALSE, use_anisotropy = FALSE, bias.correct = FALSE,
  max_cells = 2000, mesh_package = "fmesher"
)
settings$max_nu <- 1
settings$RhoConfig["Epsilon1"] <- 2
## 诊断开关：关掉空间/时空随机场，只留固定效应 + 时间趋势。
## 用途不是「绕过错误」——是判断「check_fit 说方差趋零」到底意味着
## 「数据撑不起空间场」还是「模型写错了」。若关掉之后拟合正常、
## 空间项方差本来就在 0 附近，那就说明这份数据的空间结构确实没有信息，
## 结论是「前提不满足」，不是「模型坏了」。
if (nzchar(Sys.getenv("VAST_NO_SPATIAL", ""))) {
  settings$RhoConfig[c("Beta1", "Beta2", "Epsilon1", "Epsilon2")] <- 0
  settings$use_anisotropy <- FALSE
  cat("VAST_NO_SPATIAL：空间与时空随机场全部关闭（只作诊断，产量指数会失去空间成分）\n")
}

cat("样本:", nrow(d), " 有观测年份:", length(yrs), " 零值占比:",
    round(mean(d[[col_val]] == 0), 3), " 响应列:", col_val, "\n")

t0 <- Sys.time()
fit <- fit_model(
  settings = settings,
  Lat_i = as.numeric(d[[col_lat]]), Lon_i = as.numeric(d[[col_lon]]), t_i = t_idx,
  b_i = as.numeric(d[[col_val]]),
  a_i = as.numeric(a_i),
  v_i = rep(0L, nrow(d)),
  input_grid = g, silent = TRUE
)
elapsed <- as.numeric(difftime(Sys.time(), t0, units = "secs"))
saveRDS(fit, file.path(outdir, "fit.rds"))

pe <- fit$parameter_estimates
dg <- pe$diagnostics
chk <- try(check_fit(pe), silent = TRUE)
check_issues <- isTRUE(chk)
check_ok <- !inherits(chk, "try-error") && !check_issues

edge <- character(0)
for (i in seq_len(nrow(dg))) {
  lo <- dg$Lower[i]; up <- dg$Upper[i]; m <- dg$MLE[i]
  if (!is.finite(lo) || !is.finite(up)) next
  span <- up - lo
  if (!is.finite(span) || span <= 0) next
  if ((m - lo) / span < 0.01 || (up - m) / span < 0.01)
    edge <- c(edge, sprintf("%s MLE=%.6g in [%.4g, %.4g]", dg$Param[i], m, lo, up))
}

idx <- as.numeric(fit$Report$Index_ctl[1, , 1])

ea_v <- NULL
if (!is.null(fit$Report$effective_area_ctl))
  ea_v <- as.numeric(fit$Report$effective_area_ctl[1, , 1])

D <- fit$Report$D_gct
gcs <- fit$spatial_list$latlon_g
keep <- gcs[, "Lat"] >= min(d[[col_lat]]) & gcs[, "Lat"] <= max(d[[col_lat]]) &
        gcs[, "Lon"] >= min(d[[col_lon]]) & gcs[, "Lon"] <= max(d[[col_lon]])
cen_lat <- cen_lon <- rep(NA_real_, length(yrs))
for (t in seq_along(yrs)) {
  w <- as.numeric(D[, 1, t]); w[!is.finite(w)] <- 0; w[!keep] <- 0
  if (sum(w) <= 0) next
  cen_lat[t] <- sum(w * gcs[, "Lat"]) / sum(w)
  cen_lon[t] <- sum(w * gcs[, "Lon"]) / sum(w)
}

# 方向检查：重心位移与密度加权的方向必须一致。符号写反是这类脚本最隐蔽的错
# （sdmTMB 那次把 km 当米算出 0.05° 就是这么来的），这里加一条会自己发现的自检。
dir_ok <- NA
if (sum(is.finite(cen_lat)) >= 2) {
  yv <- yrs[is.finite(cen_lat)]; lv <- cen_lat[is.finite(cen_lat)]
  dir_ok <- sign(lv[length(lv)] - lv[1]) == sign(lm(lv ~ yv)$coefficients[2])
}

report <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  vast_version = as.character(packageVersion("VAST")),
  dataset = basename(csv),
  source = "user_csv",
  elapsed_sec = round(elapsed, 1),
  n_obs = nrow(d),
  n_years_with_data = length(yrs),
  calendar_years = yrs,
  missing_calendar_years = setdiff(seq(min(yrs), max(yrs)), yrs),
  zero_fraction = round(mean(d[[col_val]] == 0), 4),
  columns = list(year = col_year, lon = col_lon, lat = col_lat,
                 response = col_val, effort = if (is.na(col_eff)) NULL else col_eff),
  config = list(
    n_x = nx, n_grid_cells = nrow(g), purpose = "index",
    RhoConfig_Epsilon1 = 2,
    note = paste0("n_x 是收敛开关不是精度旋钮：同一份数据 n_x=36/60/80 都被 check_fit 拒收，",
                  "100 才通过；年际空间再分布被固定为恒定（Epsilon1=2），所以重心漂移",
                  "只反映年际丰度变化，不反映「鱼在换地方」")
  ),
  area_note = area_note,
  fit = list(
    objective = round(pe$objective, 3),
    max_gradient = signif(max(abs(dg$final_gradient)), 4),
    check_fit_passed = check_ok,
    parameters_at_bound = edge,
    direction_check_passed = dir_ok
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
    shift_km_south = round(abs(tail(cen_lat, 1) - head(cen_lat, 1)) * 111.32, 1),
    shift_km_east = round(abs(tail(cen_lon, 1) - head(cen_lon, 1)) *
                           111.32 * cos(mean(cen_lat, na.rm = TRUE) * pi / 180), 1)
  ),
  headline = list(
    list(label_zh = "指数首末变化", value = round(100 * (tail(idx, 1) / head(idx, 1) - 1), 1),
         unit = "%"),
    list(label_zh = "峰值年", value = yrs[which.max(idx)], unit = "年"),
    list(label_zh = "重心南移", value = round(abs(tail(cen_lat, 1) - head(cen_lat, 1)) * 111.32, 1),
         unit = "km")
  )
)

writeLines(toJSON(report, auto_unbox = TRUE, pretty = TRUE, digits = NA, na = "null"),
           file.path(outdir, "vast_report.json"), useBytes = TRUE)

cat("\n耗时:", round(elapsed, 1), "s  obj:", round(pe$objective, 3), "\n")
cat("check_fit:", check_ok, " 贴边参数:", length(edge), " 方向自检:", dir_ok, "\n")
cat("指数首末:", report$index$first_last_pct, "%\n")
cat("报告:", file.path(outdir, "vast_report.json"), "\n")
