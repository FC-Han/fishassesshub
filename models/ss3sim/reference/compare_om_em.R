## ss3sim OM vs EM 回收对照
## ---------------------------------------------------------------------------
## 目的只有一个：把「正演出来的真值」与「从正演数据里重新估出来的值」
## 放在同一条时间轴上比，量出回收误差（recovery error）。
##
## 这是本库此前所有模型都做不到的事——CMSY/SPiCT/JABBA 都只有观测、
## 没有已知真值，只能比「与作者参考值差多少」；ss3sim 第一次给了真值。
##
## 判据在跑之前就定死（见 validation.yaml 的 C01-C04），不看完结果再挑：
##   C01 SSB 末年相对误差          应 < 15%
##   C02 SSB 全程平均 |rel|        应 < 10%
##   C03 Recruitment 末日相对误差  —— 不作为判据，只作记录（见下面的说明）
##   C04 depletion 末年绝对差      应 < 0.05
##
## 关于 C03 为什么不当判据：SS 的补充量在**最后一年的估计是不识别的**。
## 末年的鱼只被采了一次样、还没长到能被年龄组成识别的岁数，
## 所以末年 Rec 几乎是先验（SR 曲线）+ 数据的勉强折中。
## 拿它当质量判据，等于拿一个模型自己也不知道的量去判模型对错。
## 正确做法是把它单独报出来、并同时报「剔除末年后的均值」，
## 让读数的人看清高误差是末梢效应还是系统偏差。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
grDevices::pdf(file = NULL)   # 防止 SS_output 想画图时开设备
suppressPackageStartupMessages(library(r4ss))

## ---- 1. 定位产物 -----------------------------------------------------------
## 不硬编码 scenario id：ss3sim 的 id 是每次跑随机生成的，
## 硬编码会让脚本在下一轮跑完后静默指向旧目录。
find_run <- function(root = file.path(Sys.getenv("FAH_ROOT", "G:/assess"), "out", "ss3sim_work2")) {
  scen <- list.dirs(root, recursive = FALSE)
  scen <- scen[grepl("/s[0-9]+$", scen)]
  if (!length(scen)) stop("在 ", root, " 下没找到 s<id> 场景目录")
  ## 取最新修改的那个
  scen <- scen[order(file.mtime(scen), decreasing = TRUE)][1]
  iter <- list.dirs(scen, recursive = FALSE)
  iter <- iter[grepl("/[0-9]+$", iter)][1]
  list(scenario = basename(scen), iter = basename(iter),
       om = file.path(iter, "om"), em = file.path(iter, "em"))
}
loc <- find_run()
for (d in c(loc$om, loc$em)) {
  if (!file.exists(file.path(d, "Report.sso")))
    stop("缺少 Report.sso：", d)
}

om <- SS_output(loc$om, verbose = FALSE, printstats = FALSE)
em <- SS_output(loc$em, verbose = FALSE, printstats = FALSE)

## ---- 2. 对齐时间轴 ---------------------------------------------------------
## 注意：OM 与 EM 的 TIME 段**长度不一样**。默认场景里 OM 覆盖 1-100 年，
## 而 EM 只有 26-100 年（前 25 年被 ss3sim 写成无数据期）。
## 直接按行号对齐会把第 26 年跟第 1 年比，必须按 Yr 取交集。
ts_om <- om$timeseries[om$timeseries$Era == "TIME", ]
ts_em <- em$timeseries[em$timeseries$Era == "TIME", ]
yr <- intersect(ts_om$Yr, ts_em$Yr)
if (!length(yr)) stop("OM 与 EM 的 TIME 年份无交集")
ts_om <- ts_om[match(yr, ts_om$Yr), ]
ts_em <- ts_em[match(yr, ts_em$Yr), ]

## ---- 3. 逐量对照 -----------------------------------------------------------
## 列名以 Actual 输出为准，不用 intersect 猜：猜错的列会被静默跳过，
## 得到一张「什么都对」的空表。所以下面显式取名 + 断言存在。
compare_one <- function(label, col) {
  if (!col %in% names(ts_om)) stop("OM timeseries 没有列 ", col)
  if (!col %in% names(ts_em)) stop("EM timeseries 没有列 ", col)
  a <- ts_om[[col]]; b <- ts_em[[col]]
  rel <- (b - a) / a                       # 带符号：正=EM 高估
  ## 剔末年再算一遍，用来分辨「末梢效应」还是「系统偏差」
  rel_no_last <- rel[-length(rel)]
  list(
    quantity = label, column = col, n = length(yr),
    yr_first = yr[1], yr_last = yr[length(yr)],
    om_last = a[length(a)], em_last = b[length(b)],
    rel_err_last = rel[length(rel)],
    mean_rel = mean(rel),                    # 带符号均值 → 看有无系统偏差
    mean_abs_rel = mean(abs(rel)),
    max_abs_rel = max(abs(rel)),
    mean_abs_rel_excl_last = mean(abs(rel_no_last)),
    max_abs_rel_excl_last = max(abs(rel_no_last))
  )
}

cmp <- list(
  compare_one("SSB",            "SpawnBio"),
  compare_one("Recruitment",    "Recruit_0"),
  compare_one("Total biomass",  "Bio_all")
)

## ---- 4. depletion ----------------------------------------------------------
## depletion 的正确算法是 SpawnBio / 未开发平衡 SSB（SSB_Virgin），
## 而不是「除以自身峰值」——后者会把峰值年的 depletion 强行定为 1，
## 也完全不能比较 OM 与 EM（两者峰值年不同，比出来永远相等）。
## SS 3.30 的 Report.sso 里**没有**现成的 depletion 列，必须自己算。
vir_om <- om$derived_quants["SSB_Virgin", "Value"]
vir_em <- em$derived_quants["SSB_Virgin", "Value"]
dep_om <- ts_om$SpawnBio / vir_om
dep_em <- ts_em$SpawnBio / vir_em
d <- length(dep_om)
dep <- list(
  om_last = dep_om[d], em_last = dep_em[d],
  abs_diff_last = abs(dep_em[d] - dep_om[d]),
  max_abs_diff = max(abs(dep_em - dep_om)),
  ssb_virgin_om = vir_om, ssb_virgin_em = vir_em,
  ssb_virgin_rel_diff = (vir_em - vir_om) / vir_om
)

## ---- 4b. EM 的收敛诊断 ----------------------------------------------------
## 回收误差必须和收敛状态一起报，否则这个数字没有解释力：
## 一个没收敛的 EM 报出 6% 偏差，读起来像「方法偏 6%」，实际上只是没跑完。
##
## 贴边参数要排除「固定参数」。**权威标记是 Phase == -99**，不是 Min == Max：
## SS 允许 Phase=-99 的参数写成带区间的形式（实测 minage@sel 就是 Min=0 Max=1 但 Phase=-99，
## 即锁死在 0）。只按 Min==Max 判会把它们当成「估计到边界」，进而误判为「模型有问题」。
p <- em$parameters
diag_em <- list(
  max_gradient = em$maximum_gradient_component,   # 收敛判据的原始量
  final_phase = em$Final_phase,
  n_iterations = em$N_iterations,
  log_det_hessian = em$log_det_hessian,           # >0 只是必要条件，不证明正定
  n_parameters = nrow(p),
  n_fixed = sum(p$Phase == -99, na.rm = TRUE),
  n_at_bound = {
    free <- p[!is.na(p$Min) & !is.na(p$Max) & p$Phase != -99, ]
    if (nrow(free) == 0) 0L else
      sum(abs(free$Value - free$Min) < 1e-6 | abs(free$Value - free$Max) < 1e-6)
  },
  n_warnings = em$Nwarnings,
  gradient_ok = (!is.null(em$maximum_gradient_component) &&
                 em$maximum_gradient_component < 1e-4)
)

## ---- 5. 判据 ---------------------------------------------------------------
## 阈值写死在代码里，与 validation.yaml 的 C0x 一一对应。
sbb <- cmp[[1]]; rec <- cmp[[2]]
checks <- list(
  list(check_id = "C01_ssb_last_year",
       value = sbb$rel_err_last, threshold = 0.15,
       pass = abs(sbb$rel_err_last) < 0.15),
  list(check_id = "C02_ssb_mean_abs",
       value = sbb$mean_abs_rel, threshold = 0.10,
       pass = sbb$mean_abs_rel < 0.10),
  list(check_id = "C04_depletion_last_year",
       value = dep$abs_diff_last, threshold = 0.05,
       pass = dep$abs_diff_last < 0.05)
)

## ---- 6. 落盘 ---------------------------------------------------------------
## JSON 只写 ASCII：本机 locale 是 GBK，jsonlite 写 CJK 会产出
## 无法解析的坏字节（"o<\be" 那种）。中文说明放同名 .yml。
out <- list(
  scenario = loc$scenario,
  iter = loc$iter,
  year_range = c(yr[1], yr[length(yr)]),
  n_year = length(yr),
  em_shorter_than_om =
    (length(om$timeseries$Yr[om$timeseries$Era == "TIME"]) !=
     length(em$timeseries$Yr[em$timeseries$Era == "TIME"])),
  comparison = cmp,
  depletion = dep,
  em_diagnostics = diag_em,
  checks = checks,
  all_pass = all(vapply(checks, function(z) z$pass, logical(1)))
)
jsonlite::write_json(out, "ss3sim_om_em.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 6, na = "null")

## ---- 7. 人读摘要 -----------------------------------------------------------
cat(sprintf("scenario %s / iter %s, common years %d-%d (n=%d)\n",
            loc$scenario, loc$iter, yr[1], yr[length(yr)], length(yr)))
for (z in cmp) {
  cat(sprintf(
    "%-14s 末年 OM %.4g / EM %.4g | 末年 rel %+8.4f%% | 全期 mean|rel| %6.4f%% | 剔末年 %6.4f%%\n",
    z$quantity, z$om_last, z$em_last, 100 * z$rel_err_last,
    100 * z$mean_abs_rel, 100 * z$mean_abs_rel_excl_last))
}
cat(sprintf("depletion     末年 OM %.4f / EM %.4f | 差 %.4f\n",
            dep$om_last, dep$em_last, dep$abs_diff_last))
cat(sprintf("SSB_Virgin    OM %.5g / EM %.5g | rel %+.4f%%\n",
            vir_om, vir_em, 100 * dep$ssb_virgin_rel_diff))
cat(sprintf("EM 诊断       最大梯度 %.3e | phase %d | 迭代 %d | ln(det(H)) %.3f | 参数 %d（固定 %d，真贴边 %d）| warning %d\n",
            diag_em$max_gradient, diag_em$final_phase, diag_em$n_iterations,
            diag_em$log_det_hessian, diag_em$n_parameters, diag_em$n_fixed,
            diag_em$n_at_bound, diag_em$n_warnings))
for (k in checks) {
  cat(sprintf("[%s] %s = %.4f (阈值 %.4f) -> %s\n",
              if (k$pass) "PASS" else "FAIL", k$check_id, k$value,
              k$threshold, if (k$pass) "pass" else "fail"))
}
cat("all_pass:", out$all_pass, "\n")
cat("done\n")
