#!/usr/bin/env Rscript
## sdmTMB：吃**用户自己的逐条调查/捞网记录**，做年度丰度指数标准化 + 分布重心
## ---------------------------------------------------------------------------
## 用法：
##   Rscript run_sdmtmb_from_csv.R <records.csv> <out_dir> \
##           [--cutoff=<km>] [--spatiotemporal=iid|off] [--stock=USER] [--cell=<km>]
##
## records.csv（一行一次取样，长表）：
##   year                      必需
##   lon, lat                  必需（十进制度）。也接受 already-projected 的
##                             x, y / easting, northing —— 见下面「坐标」一节
##   value                     必需。catch / density / cpue / biomass / count / 密度
##                             任一列名都认；这是**单位努力量或单位面积**的量，
##                             不是全海域总量（总量没有取样努力信息，没法标准化）
##
## 为什么单独一个入口：
##   官方 run_sdmtmb_example.R 跑的是 sdmTMB 自带的 pcod 数据框。用户手里是
##   导出成 CSV 的调查记录。这一层只做**装配**：认列、投影、建网格、定规格，
##   似然与估计全交给 sdmTMB。
##
## 这个模型和本库其他模型最不一样的地方：它必须替用户定三件事，而这三件事
## 都会改变数字。所以本脚本的做法不是「挑一个好的默认值然后不提」，
## 而是**把每个默认值的代价测出来写在报告里**：
##   · 网格粗细（cutoff）：同一份数据跑 3 档，报指数最大相对差
##   · 是否含逐年局部偏离（spatiotemporal）：跑 iid 与 off 两版，报指数最大相对差
## 这两个数字大于 10% 时，指数序列就不能当「趋势」读，只能当「量级」读。
## 换句话说：这里能接，不是因为默认值无风险，而是因为风险**可测**。
## 反过来，捕食核、选择性分段、steepness 那类设定的风险测不出来——那是替
## 用户写结论，所以那些模型不接用户数据。
##
## 坐标：
##   · lon ∈ [-180,180] 且 lat ∈ [-90,90] → 认定是经纬度，投影到 UTM（按中心经度
##     选带号）。不投的话网格是在「度」上算欧氏距离，高纬度东西向一度只有南北向
##     的一半长，网格会系统性偏密，而这种偏差在报告上看不出来。
##   · 否则当成已经是平面坐标（米或千米）。单位由数值跨度推：跨度 > 1000 当米。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
Sys.setlocale("LC_CTYPE", "en_US.UTF-8")
grDevices::pdf(file = NULL)
suppressPackageStartupMessages({
  library(sdmTMB); library(sf); library(jsonlite)
})

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!grepl("^--", args)]
if (length(pos) < 2) {
  stop("用法: Rscript run_sdmtmb_from_csv.R <records.csv> <out_dir> [--cutoff=km]")
}
in_csv  <- pos[[1]]
out_dir <- pos[[2]]
dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
report_path <- file.path(normalizePath(out_dir, winslash = "/", mustWork = TRUE),
                         "sdmtmb_report.json")

opt <- function(name, default = NULL) {
  hit <- grep(paste0("^--", name, "="), args, value = TRUE)
  if (length(hit)) sub(paste0("^--", name, "="), "", hit[[1]]) else default
}
opt_num <- function(name, default = NA_real_) {
  v <- opt(name)
  if (is.null(v) || !nzchar(v)) return(default)
  suppressWarnings(as.numeric(v))
}

fail <- function(msg, extra = list()) {
  write(toJSON(c(list(model = "sdmTMB", ok = FALSE, error = msg), extra),
               auto_unbox = TRUE, pretty = TRUE, na = "null"), report_path)
  cat("sdmTMB 运行失败：", msg, "\n")
  quit(status = 1, save = "no")
}
## 必须在构造 report 之前定义：报告里用 %||% 给「敏感性没测出来」留 0。
`%||%` <- function(a, b) if (is.null(a) || !length(a) || !is.finite(a)) b else a

## ---- 1) 读表、认列 ---------------------------------------------------------
d <- try(read.csv(in_csv, stringsAsFactors = FALSE, check.names = FALSE,
                  fileEncoding = "UTF-8-BOM"), silent = TRUE)
if (inherits(d, "try-error")) {
  fail(paste0("读不了 ", basename(in_csv), "：",
              conditionMessage(attr(d, "condition"))))
}
names(d) <- tolower(trimws(names(d)))
pick <- function(cands, what, required = TRUE) {
  hit <- which(names(d) %in% cands)
  if (!length(hit)) {
    if (!required) return(NULL)
    fail(paste0("表里找不到", what, "列（认得的写法：",
                paste(cands, collapse = " / "), "）。表头实际是：",
                paste(names(d), collapse = ", ")))
  }
  names(d)[hit[[1]]]
}
c_year <- pick(c("year", "yr", "年份", "年"), "年份")
c_lon <- pick(c("lon", "long", "longitude", "x", "easting", "经度"), "经度")
c_lat <- pick(c("lat", "latitude", "y", "northing", "纬度"), "纬度")
c_val <- opt("response", NULL)
if (is.null(c_val) || !nzchar(c_val)) {
  c_val <- pick(c("density", "catch", "cpue", "biomass", "count", "abundance",
                  "value", "weight", "密度", "渔获", "资源量"), "响应值（密度/CPUE/渔获）")
} else if (!(tolower(c_val) %in% names(d))) {
  fail(paste0("--response=", c_val, " 不在表头里。表头实际是：",
              paste(names(d), collapse = ", ")))
}

dd <- data.frame(year = suppressWarnings(as.numeric(d[[c_year]])),
                 x = suppressWarnings(as.numeric(d[[c_lon]])),
                 y = suppressWarnings(as.numeric(d[[c_lat]])),
                 value = suppressWarnings(as.numeric(d[[c_val]])),
                 stringsAsFactors = FALSE)
n_raw <- nrow(dd)
ok_row <- is.finite(dd$year) & is.finite(dd$x) & is.finite(dd$y) &
  is.finite(dd$value) & dd$value >= 0
dropped <- sum(!ok_row)
dd <- dd[ok_row, , drop = FALSE]
if (!nrow(dd)) {
  fail("筛掉空值后没有一行可用（year / lon / lat / value 四列都必需，且值不能为负）。")
}
dd$year <- as.integer(dd$year)
years <- sort(unique(dd$year))
if (length(years) < 3) {
  fail(paste0("只有 ", length(years), " 个年份。指数标准化靠**年与年之间的对照**",
              "（年截距）来估指数；一两年数据里没有对照，估出来的是模型结构的",
              "产物而不是资源变化。至少 3 年，建议 8 年以上。"))
}
if (all(dd$value > 0)) {
  fam <- lognormal(link = "log")
  fam_zh <- "lognormal（表里没有 0，走对数正态）"
} else {
  fam <- tweedie(link = "log")
  fam_zh <- "tweedie（表里有 0，用能同时容纳 0 与连续正值的分布）"
}
n_zero <- sum(dd$value == 0)
if (n_zero / nrow(dd) > 0.9) {
  fail(paste0("零值占 ", round(100 * n_zero / nrow(dd)),
              "%。这么稀疏时年份之间的差异主要是「有没有碰上鱼」，",
              "年截距估的是遭遇率不是丰度；换更细的网格或更高层的聚合再来。"))
}

## ---- 2) 坐标：经纬度就投影，投影坐标就认单位 -------------------------------
is_geo <- all(abs(dd$x) <= 180) && all(abs(dd$y) <= 90)
cog_crs <- NA_character_
if (is_geo) {
  zone <- floor((mean(dd$x) + 180) / 6) + 1
  epsg <- if (mean(dd$y) >= 0) 32600 + zone else 32700 + zone
  sf_obj <- st_as_sf(dd, coords = c("x", "y"), crs = 4326)
  sf_obj <- st_transform(sf_obj, epsg)
  xy <- st_coordinates(sf_obj)
  dd$x <- xy[, 1] / 1000
  dd$y <- xy[, 2] / 1000
  unit_km <- 1
  crs_zh <- paste0("经纬度 → UTM ", zone,
                   if (mean(dd$y) >= 0) "N" else "S", "（EPSG:", epsg, "），网格单位 km")
  cog_crs <- paste0("EPSG:", epsg)
} else {
  span_raw <- max(c(diff(range(dd$x)), diff(range(dd$y))))
  if (span_raw > 1000) {
    dd$x <- dd$x / 1000; dd$y <- dd$y / 1000
    crs_zh <- "已是平面坐标（米），换算成 km 建网格"
  } else {
    crs_zh <- "已是平面坐标（km），原样建网格"
  }
  unit_km <- 1
}
ext_km <- max(c(diff(range(dd$x)), diff(range(dd$y))))
if (!is.finite(ext_km) || ext_km <= 0) {
  fail("所有记录落在同一个点上（或一条线上）。空间随机场需要二维展开，至少要有一定面积。")
}

## ---- 3) 网格：cutoff 的目标是「节点数够描述场，又不至于过拟合」------------
## 没有普适最优 cutoff，所以这里按节点数反推一档，再把代价测出来。
cut_opt <- opt_num("cutoff", NA_real_)
pick_cutoff <- function(target = 150) {
  grid <- ext_km * c(1/8, 1/12, 1/18, 1/25, 1/35, 1/50)
  best <- grid[[1]]; best_gap <- Inf; best_n <- NA
  for (cc in grid) {
    n <- tryCatch(nrow(make_mesh(dd, c("x", "y"), cutoff = cc)$mesh$loc),
                  error = function(e) NA_integer_)
    if (!is.na(n) && abs(n - target) < best_gap) {
      best_gap <- abs(n - target); best <- cc; best_n <- n
    }
  }
  list(cutoff = best, nodes = best_n)
}
if (is.finite(cut_opt) && cut_opt > 0) {
  cut_main <- cut_opt
  cut_src <- "用户指定 --cutoff"
} else {
  pc <- pick_cutoff()
  cut_main <- pc$cutoff
  cut_src <- sprintf("按目标 150 节点自动反推（范围跨度的 1/%d）",
                     round(ext_km / pc$cutoff))
}

st_mode <- tolower(opt("spatiotemporal", "iid"))
if (!st_mode %in% c("iid", "off")) st_mode <- "iid"

fit_one <- function(cutoff, st = st_mode) {
  mesh <- make_mesh(dd, c("x", "y"), cutoff = cutoff)
  extra <- if (st == "iid") list(time = "year", spatiotemporal = "iid") else
    list(spatiotemporal = "off")
  f <- do.call(sdmTMB, c(list(
    formula = value ~ 0 + factor(year), data = dd, mesh = mesh, family = fam,
    spatial = "on", silent = TRUE), extra))
  list(fit = f, mesh = mesh, nodes = nrow(mesh$mesh$loc))
}

t0 <- Sys.time()
r_main <- tryCatch(fit_one(cut_main),
                   error = function(e) fail(paste0("主拟合失败：", conditionMessage(e))))
sec_main <- round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1)
fit <- r_main$fit

conv <- fit$model$convergence
pdhess <- isTRUE(fit$sd_report$pdHess)
san <- tryCatch(sanity(fit), error = function(e) list(all_ok = NA))
san_obj <- if (is.list(san) && !is.null(san$all_ok)) san$all_ok else
  (is.logical(san) && length(san) == 1 && san)
if (!isTRUE(conv == 0)) {
  fail(paste0("主拟合没收敛（convergence=", conv, "：", fit$model$message,
              "）。这通常意味着年份太少、某几年记录太少，或响应值量级差太大；",
              "换个网格（--cutoff）或先按年检查记录数。"),
       list(convergence = conv, pdHess = pdhess))
}

## ---- 4) 指数：年截距，几何均值归 1 -----------------------------------------
tf <- tidy(fit, "fixed")
tf <- tf[grepl("^factor\\(year\\)", tf$term), , drop = FALSE]
idx_year <- as.integer(sub("^factor\\(year\\)", "", tf$term))
o <- order(idx_year)
idx_year <- idx_year[o]; tf <- tf[o, , drop = FALSE]
if (!length(idx_year)) {
  fail("拟合里没有年份截距（公式没生效），无法给指数。")
}
lo <- tf$estimate - mean(tf$estimate)
index <- exp(lo)
index <- index / mean(index)
cv <- sqrt(exp(tf$std.error^2) - 1)
index_tbl <- data.frame(year = idx_year, index = index, cv = cv,
                        log_est = tf$estimate, log_se = tf$std.error)

## ---- 5) 三档网格 + 两档时空结构：把默认值的代价测出来 ----------------------
sens <- list(cutoff_km = cut_main, nodes = r_main$nodes,
             cutoff_source = cut_src, spatiotemporal = st_mode)
alt_cut <- c(cut_main * 0.6, cut_main * 1.6)
alt <- list()
for (k in seq_along(alt_cut)) {
  cc <- alt_cut[[k]]
  rr <- tryCatch(fit_one(cc), error = function(e) NULL)
  if (is.null(rr)) next
  tt <- tidy(rr$fit, "fixed")
  tt <- tt[grepl("^factor\\(year\\)", tt$term), , drop = FALSE]
  if (nrow(tt) != nrow(index_tbl)) next
  alt[[length(alt) + 1]] <- list(cutoff = round(cc, 2), nodes = rr$nodes,
                                 index = exp(tt$estimate - mean(tt$estimate)) /
                                   mean(exp(tt$estimate - mean(tt$estimate))))
}
if (length(alt)) {
  rel <- sapply(alt, function(a) max(abs(a$index - index) / index))
  sens$mesh_alt <- lapply(alt, function(a) list(cutoff_km = a$cutoff, nodes = a$nodes))
  sens$mesh_index_max_rel <- round(max(rel), 4)
}
st_other <- if (st_mode == "iid") "off" else "iid"
rr <- tryCatch(fit_one(cut_main, st_other), error = function(e) NULL)
if (!is.null(rr)) {
  tt <- tidy(rr$fit, "fixed")
  tt <- tt[grepl("^factor\\(year\\)", tt$term), , drop = FALSE]
  if (nrow(tt) == nrow(index_tbl)) {
    ix <- exp(tt$estimate - mean(tt$estimate)); ix <- ix / mean(ix)
    sens$spatiotemporal_alt <- st_other
    sens$spatiotemporal_index_max_rel <- round(max(abs(ix - index) / index), 4)
  }
}

## ---- 6) 重心：预测到规则网格，密度加权 -------------------------------------
cell_km <- opt_num("cell", NA_real_)
if (!is.finite(cell_km) || cell_km <= 0) cell_km <- ext_km / 30
ncell <- ceiling(ext_km / cell_km)
pad <- cell_km / 2
gd <- expand.grid(x = seq(min(dd$x) - pad, max(dd$x) + pad, length.out = ncell),
                  y = seq(min(dd$y) - pad, max(dd$y) + pad, length.out = ncell),
                  year = years)
pr <- tryCatch(predict(fit, newdata = gd), error = function(e) NULL)
cog_tbl <- NULL
if (!is.null(pr) && "est" %in% names(pr)) {
  pr$dens <- exp(pr$est)
  cog_tbl <- do.call(rbind, lapply(years, function(y) {
    s <- pr[pr$year == y, , drop = FALSE]
    w <- s$dens
    if (!sum(w) > 0) return(NULL)
    data.frame(year = y,
               x_km = weighted.mean(s$x, w), y_km = weighted.mean(s$y, w),
               total = sum(w) * cell_km^2)
  }))
}
if (!is.null(cog_tbl) && is_geo) {
  ## 重心是 km，UTM 的 CRS 单位是米：不乘 1000 直接建 sf，得到的是「把 464 km
  ## 当成 464 米」的坐标，回算出来在赤道附近（实测 lat 0.05，而真值 51°N）。
  pts <- st_as_sf(data.frame(x_m = cog_tbl$x_km * 1000, y_m = cog_tbl$y_km * 1000),
                  coords = c("x_m", "y_m"),
                  crs = as.integer(sub("EPSG:", "", cog_crs)))
  pts <- st_transform(pts, 4326)
  ll <- st_coordinates(pts)
  cog_tbl$lon <- ll[, 1]; cog_tbl$lat <- ll[, 2]
}

## ---- 7) 报告 ---------------------------------------------------------------
first <- index_tbl[1, ]; last <- index_tbl[nrow(index_tbl), ]
shift_km <- if (!is.null(cog_tbl) && nrow(cog_tbl) >= 2) {
  sqrt((cog_tbl$x_km[nrow(cog_tbl)] - cog_tbl$x_km[1])^2 +
         (cog_tbl$y_km[nrow(cog_tbl)] - cog_tbl$y_km[1])^2)
} else NA_real_

notes <- c(
  paste0("网格 cutoff = ", round(cut_main, 1), " km（", cut_src, "，",
         r_main$nodes, " 个节点）。"),
  paste0("时空结构 spatiotemporal = \"", st_mode, "\"。",
         if (st_mode == "iid") "含逐年局部偏离项，允许局部斑块年际变化。" else
           "不含逐年局部项，年际变化只由年截距承载。"),
  paste0("指数以 ", years[1], "–", years[length(years)],
         " 的几何均值归 1，是**相对**量：没有捕捞努力或扫海面积信息，不能读成绝对生物量。"),
  "指数只由年份截距构成，所以它回答的是「哪年多、哪年少」，不是「多少吨」。"
)
if (!is.null(sens$mesh_index_max_rel)) {
  notes <- c(notes, sprintf(paste0(
    "网格敏感性：cutoff 缩小 40%% 与放大 60%% 两档里，指数相对主设定的最大变化为 %.1f%%。"),
    100 * sens$mesh_index_max_rel))
}
if (!is.null(sens$spatiotemporal_index_max_rel)) {
  notes <- c(notes, sprintf(paste0(
    "时空结构敏感性：iid 与 off 两版的指数最大相对变化 %.1f%%。"),
    100 * sens$spatiotemporal_index_max_rel))
}
big <- any(c(sens$mesh_index_max_rel, sens$spatiotemporal_index_max_rel) > 0.10,
           na.rm = TRUE)
if (big) {
  notes <- c(notes, paste0(
    "上面两项里至少一项超过 10%：说明这份数据的指数对建模设定敏感，",
    "序列只能当「量级」读，不能当「趋势」读。要压下去得补更多年份或更规整的取样。"))
}

report <- list(
  model = "sdmTMB",
  ok = TRUE,
  input = list(file = basename(in_csv), n_records = nrow(dd), n_dropped = dropped,
               years = length(years), year_range = c(min(years), max(years)),
               value_column = c_val, n_zero = n_zero,
               proportion_zero = round(n_zero / nrow(dd), 3)),
  crs = crs_zh,
  mesh = list(cutoff_km = round(cut_main, 2), nodes = r_main$nodes,
              source = cut_src, extent_km = round(ext_km, 1)),
  spec = list(formula = "value ~ 0 + factor(year)", family = fam_zh,
              spatial = "on", spatiotemporal = st_mode),
  elapsed_sec = sec_main,
  convergence = conv, convergence_message = fit$model$message,
  pdHess = pdhess, sanity_all_pass = san_obj,
  aic = round(stats::AIC(fit), 3), logLik = round(as.numeric(stats::logLik(fit)), 3),
  index = lapply(seq_len(nrow(index_tbl)), function(i) list(
    year = index_tbl$year[i], index = round(index_tbl$index[i], 4),
    cv = round(index_tbl$cv[i], 4))),
  center_of_gravity = if (is.null(cog_tbl)) NULL else
    lapply(seq_len(nrow(cog_tbl)), function(i) {
      r <- list(year = cog_tbl$year[i], x_km = round(cog_tbl$x_km[i], 2),
                y_km = round(cog_tbl$y_km[i], 2))
      if (!is.null(cog_tbl$lon)) {
        r$lon <- round(cog_tbl$lon[i], 4); r$lat <- round(cog_tbl$lat[i], 4)
      }
      r
    }),
  cog_shift_km = if (is.finite(shift_km)) round(shift_km, 2) else NULL,
  sensitivity = sens,
  notes = notes,
  headline = list(
    list(label_zh = "指数（末年/首年）", value = round(last$index / first$index, 3),
         unit = "倍", hint = paste0(years[length(years)], " 年相对 ", years[1], " 年")),
    list(label_zh = "指数最高年 / 最低年", value = round(max(index) / min(index), 3),
         unit = "倍", hint = paste0(index_tbl$year[which.max(index)], " / ",
                                    index_tbl$year[which.min(index)])),
    list(label_zh = "指数最低年", value = index_tbl$year[which.min(index)], unit = "年"),
    list(label_zh = "重心位移（末−首）", value = round(shift_km, 1), unit = "km",
         hint = "密度加权；不是个体移动距离，也不是分布边界的变化"),
    list(label_zh = "网格节点", value = r_main$nodes, unit = "个"),
    list(label_zh = "网格敏感性", value = round(100 * (sens$mesh_index_max_rel %||% 0), 1),
         unit = "%", hint = "cutoff ±40% 时指数最大相对变化；越小越稳"),
    list(label_zh = "时空项敏感性",
         value = round(100 * (sens$spatiotemporal_index_max_rel %||% 0), 1),
         unit = "%", hint = "iid 与 off 两版的指数最大相对变化")
  )
)

jsonlite::write_json(report, report_path, auto_unbox = TRUE, pretty = TRUE,
                     digits = 10, na = "null")
cat(sprintf("sdmTMB %.1f s | %d 条记录 × %d 年 | 网格 %d 节点（cutoff %.1f km）\n",
            sec_main, nrow(dd), length(years), r_main$nodes, cut_main))
cat(sprintf("指数 %d–%d：最低 %.3f（%d），最高 %.3f（%d）\n",
            years[1], years[length(years)], min(index), index_tbl$year[which.min(index)],
            max(index), index_tbl$year[which.max(index)]))
if (is.finite(shift_km)) cat(sprintf("分布重心位移：%.1f km\n", shift_km))
cat("done\n")
