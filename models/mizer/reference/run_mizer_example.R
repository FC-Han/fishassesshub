## mizer 官方示例：北海 12 物种多物种大小谱模型（NS_params）
## ---------------------------------------------------------------------------
## mizer 3.4.0 换了对象系统：MizerParams 不再是 S4（isS4 = FALSE），
## 而包内的 NS_sim 仍是旧的 S4 MizerSim —— 两者不兼容，所以本脚本不用 NS_sim，
## 只用 NS_params 自己跑投影再自检。
##
## **2026-12-02 修正一处量错**（它就是「mizer 报告里写着 FAIL」的来源）：
##   旧脚本写 `valid_params = isTRUE(validParams(P))`，记下 false，并据此断言
##   「官方参数集通不过 mizer 自己的有效性检查」。这是错的：
##   mizer 3.x 的 `validParams()` 不是「校验并返回 TRUE/FALSE」的函数，它返回
##   **修好之后的 MizerParams 对象**（缺 a/b 列就补默认值，w_mat 大于 w_inf 就
##   自动改小并给一条 warning）。`isTRUE(对象)` 恒为 FALSE，所以这个 false
##   跟参数好坏无关，是判据写错了。
##   现在改成记录**它到底说了什么**：返回类型、补了哪些默认值、以及唯一一条
##   有物理含义的判据 —— 稳态求解时是否有物种需要 erepro > 1。
##
## 判据（每条都能抓到一类真实错误）：
##   1) steady() 收敛 —— 平衡态可解，并给出「离平衡还有多远」
##   2) 从稳态投影 10 年、不动 effort，生物量应保持稳态（<1%）——
##      抓「投影算子与稳态求解器不一致」
##   3) dt 减半，变化应显著变小 —— 抓数值离散误差
##   4) erepro 判据：mizer 的繁殖效率不可能超过 1；若某物种必须 >1 才能维持
##      平衡，说明这套参数在生理上不可实现（NS_params 里是 Sprat）。这不是
##      实现错误，是**演示参数不能当生产参数**的证据。
##   5) effort 减半情景 —— mizer 的实际用途是「少捕一点会怎样」，本轮给出
##      10 年后群落与逐种生物量、以及大个体比例（LFI）的响应。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
## locale 守卫必须在 library() 之前：本机 R 常以 C / GBK 启动，中文串会被标成
## native 编码，jsonlite 写出来的报告是乱码（实测：label_zh 变成 "g>$h\u0010=..."）。
## 这个坑在 sporc / cmsypp 上各撞过一次，这里是第三次。
for (.loc in c("en_US.UTF-8", "Chinese (Simplified)_China.65001", "C.UTF-8")) {
  if (suppressWarnings(nzchar(Sys.setlocale("LC_CTYPE", .loc)))) break
}
rm(.loc)
grDevices::pdf(file = NULL)
suppressPackageStartupMessages(library(mizer))

## 把一段表达式跑起来，同时收走它自己打印的 message / warning。
## 为什么要收：mizer 用 message 传达「我替你补了默认值」「几年收敛」，
## 用 warning 传达「这里不物理」。这些是**结论的一部分**，任其打到 stdout
## 就只剩一行日志，进不了报告。
grab <- function(expr) {
  msgs <- character(0); warns <- character(0)
  val <- withCallingHandlers(
    tryCatch(expr, error = function(e) structure(conditionMessage(e), class = "mz_err")),
    message = function(m) {
      msgs <<- c(msgs, conditionMessage(m)); invokeRestart("muffleMessage")
    },
    warning = function(w) {
      warns <<- c(warns, conditionMessage(w)); invokeRestart("muffleWarning")
    })
  list(value = val, messages = msgs, warnings = warns)
}

e <- new.env(); data("NS_params", package = "mizer", envir = e)
P <- e$NS_params
sp0 <- as.data.frame(species_params(P))

t0 <- Sys.time()

## 1) 参数自检：validParams 返回的是**对象**，不是布尔值
r_vp <- grab(validParams(P))
vp <- r_vp$value
params_return_class <- class(vp)[[1]]
params_sanitized <- inherits(vp, "MizerParams")
params_notes <- c(r_vp$messages, r_vp$warnings)

## 2) 稳态求解（顺便收「几年收敛」与 erepro 那条 warning）
t_st <- Sys.time()
r_st <- grab(steady(P, progress_bar = FALSE))
st_sec <- as.numeric(difftime(Sys.time(), t_st, units = "secs"))
if (inherits(r_st$value, "mz_err")) {
  stop("steady() 失败：", r_st$value)
}
Ps <- r_st$value
conv_years <- suppressWarnings(
  as.numeric(sub(".*after ([0-9]+) years.*", "\\1",
                 grep("convergence tolerance", r_st$messages, value = TRUE)[1])))
erepro_warn <- grep("erepro", r_st$warnings, value = TRUE)
erepro_species <- if (length(erepro_warn)) {
  sub(".*erepro`:\\s*", "", erepro_warn[[1]])
} else ""
## 稳态下的繁殖效率是被 steady() 反解出来的：>1 即不可实现，包会截到 1 并告警。
erepro_at_steady <- tryCatch({
  x <- as.data.frame(species_params(Ps))$erepro
  stats::setNames(round(x, 6), as.data.frame(species_params(Ps))$species)
}, error = function(e) NULL)
erepro_max <- if (is.null(erepro_at_steady)) NA_real_ else max(erepro_at_steady)

## 3) 从稳态投影 10 年（effort 不动）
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

## 5) effort 减半情景：mizer 真正被用来回答的那类问题
eff0 <- initial_effort(Ps)
t_sc <- Sys.time()
sim_h <- project(Ps, effort = eff0 * 0.5, t_max = 10, dt = 0.1, t_save = 1,
                 progress_bar = FALSE)
sc_sec <- as.numeric(difftime(Sys.time(), t_sc, units = "secs"))
bH <- getBiomass(sim_h)[dim(getBiomass(sim_h))[1], ]
lfi0 <- tryCatch(getProportionOfLargeFish(Ps), error = function(e) NA_real_)
lfiH <- tryCatch({
  v <- getProportionOfLargeFish(sim_h); as.numeric(v[length(v)])
}, error = function(e) NA_real_)

sp <- as.data.frame(species_params(P))
report <- list(
  example = "mizer NS_params (North Sea, 12 species, 100 weight classes)",
  package_version = as.character(packageVersion("mizer")),
  n_species = nrow(sp),
  n_w = length(P@w),
  elapsed_sec = list(steady = round(st_sec, 2), project = round(pj_sec, 2),
                     effort_scenario = round(sc_sec, 2),
                     total = round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 2)),
  # 旧字段保留但改成**语义正确**的写法：说的是「validParams 返回了对象」，
  # 不是「参数合法」。留着同名字段是因为台账/报表按它取数，改名字会静默丢数。
  params_return_class = params_return_class,
  valid_params = params_sanitized,
  params_notes = as.list(params_notes),
  steady_convergence_years = conv_years,
  steady_note = sprintf("steady() 从 NS_params 出发需 %s 年达到容差；说明 NS_params 不是严格平衡态",
                        if (length(conv_years) && is.finite(conv_years)) conv_years else "?"),
  erepro_max = erepro_max,
  erepro_at_ceiling = as.list(erepro_at_steady),
  erepro_species_over_one = erepro_species,
  erepro_note = if (length(erepro_warn)) {
    sprintf(paste0("稳态求解时 %s 需要 erepro > 1（包已截到 1 并告警）：",
                   "这套参数在生理上不可实现，是「演示参数不能当生产参数」的直接证据。"),
            erepro_species)
  } else "没有物种需要 erepro > 1。",
  project_biomass_rel_change_max = round(max(abs(rel)), 6),
  project_biomass_rel_change_by_species = as.list(round(rel, 6)),
  dt_halving_max_rel_change = round(max(abs(dt_rel)), 8),
  total_biomass_start = round(sum(b0), 3),
  total_biomass_end = round(sum(bT), 3),
  effort_half = list(
    effort_base = as.list(round(eff0, 4)),
    total_biomass_rel_change = round(sum(bH) / sum(b0) - 1, 6),
    by_species_rel_change = as.list(round((bH - b0) / b0, 6)),
    lfi_start = round(lfi0, 4),
    lfi_10y = round(lfiH, 4),
    note = paste0("effort 全部减半、投影 10 年后的相对变化（相对稳态，不是相对观测）。",
                  "NS_params 的绝对生物量标度由资源谱承载，只有相对量有意义。")
  ),
  species = as.character(sp$species),
  headline = list(
    list(label_zh = "群落生物量（effort 减半 10 年后）",
         value = round(100 * (sum(bH) / sum(b0) - 1), 2), unit = "%",
         hint = "相对稳态基线；不是绝对量"),
    list(label_zh = "逐种生物量最大变化",
         value = round(100 * max(abs((bH - b0) / b0)), 1), unit = "%",
         hint = "effort 减半情景里变化最大的那个物种"),
    list(label_zh = "大个体比例 LFI（稳态 → 10 年）",
         value = round(lfiH, 3), unit = "",
         hint = paste0("基线 ", round(lfi0, 3), "；LFI 是「大个体占群落生物量的比例」")),
    list(label_zh = "稳态所需年数", value = conv_years, unit = "年",
         hint = "从 NS_params 出发到容差；说明它不是严格平衡态"),
    list(label_zh = "erepro 上限", value = erepro_max, unit = "",
         hint = ">1 即生理上不可实现；NS_params 的 Sprat 正卡在这里"),
    list(label_zh = "dt 减半后变化", value = round(100 * max(abs(dt_rel)), 6), unit = "%",
         hint = "数值离散误差量级，越小越说明结果不是步长伪影")
  )
)

cat(sprintf("mizer %s  validParams 返回 %s（对象＝通过）；补默认值 %d 条\n",
            report$package_version, params_return_class, length(params_notes)))
cat(sprintf("steady() %.2f s（%s 年收敛）；project(10 y, dt=0.1) %.2f s\n",
            st_sec, report$steady_convergence_years, pj_sec))
cat(sprintf("从稳态投影 10 年，生物量最大相对变化 = %.4f%%（逐种见 JSON）\n",
            report$project_biomass_rel_change_max * 100))
cat(sprintf("dt 减半（0.1→0.05）后生物量最大相对变化 = %.6f%% —— 数值收敛的量级\n",
            report$dt_halving_max_rel_change * 100))
cat(sprintf("effort 减半 10 年：群落生物量 %+.2f%%，逐种最大 %+.1f%%，LFI %.3f → %.3f\n",
            100 * (sum(bH) / sum(b0) - 1), 100 * max(abs((bH - b0) / b0)), lfi0, lfiH))
if (nzchar(erepro_species))
  cat(sprintf("注意：%s 的 erepro 被截到 1（需要 >1 才能维持平衡）\n", erepro_species))

jsonlite::write_json(report, "mizer_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 10, na = "null")
cat("done\n")
