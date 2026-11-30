#!/usr/bin/env Rscript
# ---------------------------------------------------------------------------
# Rpath（Ecopath 的 R 实现）驱动脚本
#
# 设计原则与项目其他驱动一致：只负责「把参数喂进去、把结果掏出来」，
# 不做任何模型层面的判断。所有判断（平衡与否、EE 是否在范围内）都原样输出，
# 由 Python 侧决定算不算失败。
#
# 输入：一个 JSON 模型规格（见 models/rpath/reference/spec_schema.md）
# 输出：一个 JSON 结果（逐功能群 B/PB/QB/EE/TL + 质量平衡残差 + 诊断）
#
# 三个容易踩的坑，都在下面代码里显式处理：
#   1. Rpath 的 diet 矩阵是 **prey × predator**（行=被捕食者，列=捕食者），
#      与直觉相反。转置不报错，只会让「谁吃谁」整体反过来。
#   2. detfate 列（每个碎屑组一列）必须是 1 才表示「全部死体进入该碎屑池」。
#      NA 会被 rowSums(na.rm=TRUE) 静默当成 0，碎屑输入凭空消失。
#   3. EE 输入 NA 表示「要解」，输入数值表示「已知」。Rpath 用同一个字段
#      表达两种语义，所以这里同时输出 EE_input 与 EE_solved，避免事后分不清。
# ---------------------------------------------------------------------------

suppressPackageStartupMessages({
  library(jsonlite)
  library(data.table)
  library(Rpath)
})

args <- commandArgs(trailingOnly = TRUE)
if (length(args) < 2) {
  stop("usage: rpath_run.R <spec.json> <out.json>")
}
spec_path <- args[1]
out_path  <- args[2]

spec <- fromJSON(spec_path, simplifyVector = FALSE)

group_names <- vapply(spec$groups, function(g) g$name, character(1))
group_types <- vapply(spec$groups, function(g) as.numeric(g$type), numeric(1))
fleets      <- if (is.null(spec$fleets)) character(0) else as.character(unlist(spec$fleets))

params <- create.rpath.params(
  group = c(group_names, fleets),
  type  = c(group_types, rep(3, length(fleets)))
)

# ---- 基本参数 -------------------------------------------------------------
num_or_na <- function(g, key) {
  v <- g[[key]]
  if (is.null(v) || (length(v) == 1 && is.na(v))) NA_real_ else as.numeric(v)
}

for (i in seq_along(spec$groups)) {
  g <- spec$groups[[i]]
  set(params$model, i, "Biomass",  num_or_na(g, "B"))
  set(params$model, i, "PB",       num_or_na(g, "PB"))
  set(params$model, i, "QB",       num_or_na(g, "QB"))
  set(params$model, i, "EE",       num_or_na(g, "EE"))
  set(params$model, i, "BioAcc",   if (is.null(g$biomass_accumulation)) 0 else as.numeric(g$biomass_accumulation))
  set(params$model, i, "Unassim",  if (is.null(g$unassim)) 0.2 else as.numeric(g$unassim))
}

# 碎屑组：DetInput（外部输入）+ detfate 列（全部设为 1）
det_idx <- which(group_types == 2)
for (i in seq_along(spec$groups)) {
  g <- spec$groups[[i]]
  if (group_types[i] == 2) {
    set(params$model, i, "DetInput", if (is.null(g$det_input)) 0 else as.numeric(g$det_input))
  }
}
for (d in det_idx) {
  params$model[[group_names[d]]] <- 1
}

# ---- 渔获 -----------------------------------------------------------------
if (length(fleets) > 0) {
  for (f in fleets) {
    for (i in seq_along(spec$groups)) {
      params$model[[f]][i] <- 0
      params$model[[paste0(f, ".disc")]][i] <- 0
    }
  }
  land <- spec$landings
  if (!is.null(land)) {
    for (f in names(land)) {
      if (!(f %in% fleets)) stop(sprintf("landings 引用了未声明的渔具: %s", f))
      for (sp in names(land[[f]])) {
        idx <- match(sp, group_names)
        if (is.na(idx)) stop(sprintf("landings 引用了未声明的功能群: %s", sp))
        params$model[[f]][idx] <- as.numeric(land[[f]][[sp]])
      }
    }
  }
  disc <- spec$discards
  if (!is.null(disc)) {
    for (f in names(disc)) {
      col <- paste0(f, ".disc")
      if (!(col %in% names(params$model))) stop(sprintf("discards 引用了未声明的渔具: %s", f))
      for (sp in names(disc[[f]])) {
        idx <- match(sp, group_names)
        if (is.na(idx)) stop(sprintf("discards 引用了未声明的功能群: %s", sp))
        params$model[[col]][idx] <- as.numeric(disc[[f]][[sp]])
      }
    }
  }
}

# ---- 食物矩阵（行=被捕食者，列=捕食者）------------------------------------
# create.rpath.params 已按这个方向建好空表，这里只填数，不转置。
params$diet[, (2:ncol(params$diet)) := lapply(.SD, function(x) 0), .SDcols = 2:ncol(params$diet)]
if (!is.null(spec$diet)) {
  for (pred in names(spec$diet)) {
    if (!(pred %in% names(params$diet))) stop(sprintf("diet 的列不是已声明的捕食者: %s", pred))
    total <- 0
    for (prey in names(spec$diet[[pred]])) {
      idx <- match(prey, params$diet$Group)
      if (is.na(idx)) stop(sprintf("diet 引用了未声明的被捕食者: %s", prey))
      v <- as.numeric(spec$diet[[pred]][[prey]])
      set(params$diet, idx, pred, v)
      total <- total + v
    }
    # 不再自行归一化：和不为 1 是要报出来的事实，不是要悄悄修掉的毛病
    if (abs(total - 1) > 1e-8) {
      warning(sprintf("diet[%s] 合计 = %.10f，不等于 1", pred, total))
    }
  }
}

check_msgs <- character(0)
withCallingHandlers(
  check.rpath.params(params),
  warning = function(w) {
    check_msgs <<- c(check_msgs, conditionMessage(w))
    invokeRestart("muffleWarning")
  },
  message = function(m) {
    check_msgs <<- c(check_msgs, conditionMessage(m))
    invokeRestart("muffleMessage")
  }
)

# ---- 求解 -----------------------------------------------------------------
fit <- rpath(params, eco.name = if (is.null(spec$ecosystem)) NA else spec$ecosystem)

cat_text <- capture.output(print(fit))
unbalanced <- grep("not balanced|unbalanced", cat_text, value = TRUE, ignore.case = TRUE)

# ---- 质量平衡残差（用输出重算，不用求解器内部量）--------------------------
# 对每个活体组 i：生产 = B_i*PB_i*EE_i；损失 = Σ_j DC_ij*B_j*QB_j + 渔获 + BA
nliving <- sum(group_types < 2)
ndead   <- sum(group_types == 2)
living_names <- group_names[group_types < 2]
det_names    <- group_names[group_types == 2]

B  <- as.numeric(fit$Biomass)
PB <- as.numeric(fit$PB)
QB <- as.numeric(fit$QB)
EE <- as.numeric(fit$EE)
TL <- as.numeric(fit$TL)

diet_mat <- as.matrix(params$diet[, 2:ncol(params$diet), with = FALSE])
diet_mat[is.na(diet_mat)] <- 0
# 去掉 Import 行的影响：Import 不是模型内的组，不参与残差
diet_mat <- diet_mat[1:(nliving + ndead), , drop = FALSE]

resid <- numeric(nliving)
for (i in seq_len(nliving)) {
  production <- B[i] * PB[i] * EE[i]
  predation  <- sum(diet_mat[i, ] * B[seq_len(nliving)] * QB[seq_len(nliving)])
  catch_i    <- sum(unlist(lapply(fleets, function(f) params$model[[f]][i] + params$model[[paste0(f, ".disc")]][i])))
  ba_i       <- params$model$BioAcc[i]
  resid[i]   <- production - (predation + catch_i + ba_i)
}

groups_out <- lapply(seq_along(group_names), function(i) {
  type <- group_types[i]
  catch_i <- if (type < 2) {
    sum(unlist(lapply(fleets, function(f) params$model[[f]][i] + params$model[[paste0(f, ".disc")]][i])))
  } else 0
  list(
    group = group_names[i],
    type = type,
    TL = TL[i],
    B = B[i],
    PB = PB[i],
    QB = QB[i],
    EE_solved = EE[i],
    EE_input = num_or_na(spec$groups[[i]], "EE"),
    GE = if (!is.na(QB[i]) && QB[i] > 0) PB[i] / QB[i] else NA,
    landings = catch_i,
    mass_balance_residual = if (type < 2) resid[i] else NA
  )
})

result <- list(
  ecosystem = if (is.null(spec$ecosystem)) NA else spec$ecosystem,
  n_groups = length(group_names),
  n_living = nliving,
  n_detritus = ndead,
  n_fleets = length(fleets),
  balanced = length(unbalanced) == 0,
  unbalanced_notes = unbalanced,
  checker_messages = as.list(check_msgs),
  groups = groups_out,
  totals = list(
    total_biomass = sum(B[seq_len(nliving)]),
    total_catch = sum(vapply(seq_len(nliving), function(i)
      sum(unlist(lapply(fleets, function(f) params$model[[f]][i] + params$model[[paste0(f, ".disc")]][i]))), numeric(1))),
    total_production = sum(B[seq_len(nliving)] * PB[seq_len(nliving)] * EE[seq_len(nliving)]),
    primary_production = sum(B[group_types == 1] * PB[group_types == 1] * EE[group_types == 1])
  ),
  max_abs_residual = if (length(resid) > 0) max(abs(resid)) else 0,
  package_version = as.character(packageVersion("Rpath"))
)

write_json(result, out_path, auto_unbox = TRUE, digits = NA, pretty = TRUE, na = "null")
cat("WROTE", out_path, "\n")
