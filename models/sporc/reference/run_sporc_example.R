## SPoRC 官方 case study 的无交互包装器
## ---------------------------------------------------------------------------
## 来源：external/SPoRC/vignettes/e_single_region_sablefish_case_study.Rmd
## 代码块 2–13 逐字照抄，只改四处（全是官方文档自身的缺陷，不改模型设定）：
##
##   1) chunk 4 引用了三个**从未定义**的变量：rtmb_data$WAA、rtmb_data$MatAA、
##      rtmb_data$SizeAgeTrans、ageing_dat$age_error。这些字段其实都在随包数据
##      sgl_rg_sable_data 里，且已经是正确的 4/5 维数组。vignette 里所有 chunk
##      都是 eval=FALSE（只展示、不执行），所以这个错误不会被 knitr 抓出来。
##   2) 删掉 library(here) —— 只用于 Rmd 里定位图片路径，与模型无关。
##   3) 最后的 ggplot 对比图换成数值误差统计。
##
## 这个示例的价值：随包带了 **ADMB 结果**（admb_spbiom / admb_recr）。
## SPoRC 是同一套阿拉斯加黑貂鱼评估的 RTMB 重写，于是这天然是一次
## 跨自动微分后端的实现对照：同数据、同结构、两个引擎。
## ---------------------------------------------------------------------------
.libPaths(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"))
options(repos = c(CRAN = "https://cloud.r-project.org"))
grDevices::pdf(file = NULL)

suppressPackageStartupMessages({
  library(SPoRC)
  library(RTMB)
})
data("sgl_rg_sable_data")
d <- sgl_rg_sable_data

t0 <- Sys.time()

## ===== chunk 2：维度 =====
input_list <- Setup_Mod_Dim(
  years = 1:length(d$years),
  ages = 1:length(d$ages),
  lens = seq(41, 99, 2),
  n_regions = 1,
  n_sexes = d$n_sexes,
  n_fish_fleets = d$n_fish_fleets,
  n_srv_fleets = d$n_srv_fleets,
  verbose = FALSE
)

## ===== chunk 3：补充动态 =====
input_list <- Setup_Mod_Rec(
  input_list = input_list,
  do_rec_bias_ramp = 1,
  bias_year = c(length(1960:1979), length(1960:1989),
                (length(1960:2023) - 5), length(1960:2024) - 2) + 1,
  sigmaR_switch = as.integer(length(1960:1975)),
  dont_est_recdev_last = 1,
  ln_sigmaR = log(c(0.4, 1.2)),
  rec_model = "mean_rec",
  sigmaR_spec = "fix_early_est_late",
  init_age_strc = 1,
  init_F_prop = 0.1
)

## ===== chunk 4：生物学（含文档缺陷的修正） =====
fixed_natmort <- array(0, dim = c(input_list$data$n_regions,
                                  length(input_list$data$years),
                                  length(input_list$data$ages),
                                  input_list$data$n_sexes))
fixed_natmort[, , , 1] <- 0.1134156
fixed_natmort[, , , 2] <- 0.1052175

input_list <- Setup_Mod_Biologicals(
  input_list = input_list,
  WAA = d$WAA,
  MatAA = d$MatAA,
  AgeingError = as.matrix(d$age_error),
  SizeAgeTrans = d$SizeAgeTrans,
  Use_M_prior = 0,
  fit_lengths = 1,
  M_spec = "fix",
  Fixed_natmort = fixed_natmort
)

## ===== chunk 5：移动 =====
input_list <- Setup_Mod_Movement(
  input_list = input_list,
  use_fixed_movement = 1,
  Fixed_Movement = NA,
  do_recruits_move = 0
)

## ===== chunk 6：标记 =====
input_list <- Setup_Mod_Tagging(input_list = input_list, UseTagging = 0)

## ===== chunk 7：渔获与 F =====
input_list <- Setup_Mod_Catch_and_F(
  input_list = input_list,
  ObsCatch = d$ObsCatch,
  Catch_Type = array(1, dim = c(length(input_list$data$years),
                                input_list$data$n_fish_fleets)),
  UseCatch = d$UseCatch,
  Use_F_pen = 1,
  sigmaC_spec = "fix",
  sigmaF_spec = "fix",
  ln_sigmaC = array(log(sqrt(1 / 2)),
                    dim = c(input_list$data$n_regions,
                            length(input_list$data$years),
                            input_list$data$n_fish_fleets)),
  ln_sigmaF = array(log(sqrt(1 / 2)),
                    dim = c(input_list$data$n_regions,
                            input_list$data$n_fish_fleets))
)

## ===== chunk 8：渔业指数与组成 =====
input_list <- Setup_Mod_FishIdx_and_Comps(
  input_list = input_list,
  ObsFishIdx = d$ObsFishIdx,
  ObsFishIdx_SE = d$ObsFishIdx_SE / d$ObsFishIdx,
  UseFishIdx = d$UseFishIdx,
  ObsFishAgeComps = d$ObsFishAgeComps,
  UseFishAgeComps = d$UseFishAgeComps,
  ISS_FishAgeComps = d$ISS_FishAgeComps,
  ObsFishLenComps = d$ObsFishLenComps,
  UseFishLenComps = d$UseFishLenComps,
  ISS_FishLenComps = d$ISS_FishLenComps,
  fish_idx_type = c("biom", "none"),
  FishAgeComps_LikeType = c("Multinomial", "none"),
  FishLenComps_LikeType = c("Multinomial", "Multinomial"),
  FishAgeComps_Type = c("agg_Year_1-terminal_Fleet_1",
                        "none_Year_1-terminal_Fleet_2"),
  FishLenComps_Type = c("spltRspltS_Year_1-terminal_Fleet_1",
                        "spltRspltS_Year_1-terminal_Fleet_2")
)

## ===== chunk 9：调查指数与组成 =====
input_list <- Setup_Mod_SrvIdx_and_Comps(
  input_list = input_list,
  ObsSrvIdx = d$ObsSrvIdx,
  ObsSrvIdx_SE = d$ObsSrvIdx_SE / d$ObsSrvIdx,
  UseSrvIdx = d$UseSrvIdx,
  ObsSrvAgeComps = d$ObsSrvAgeComps,
  ISS_SrvAgeComps = d$ISS_SrvAgeComps,
  UseSrvAgeComps = d$UseSrvAgeComps,
  ObsSrvLenComps = d$ObsSrvLenComps,
  UseSrvLenComps = d$UseSrvLenComps,
  ISS_SrvLenComps = d$ISS_SrvLenComps,
  srv_idx_type = c("abd", "biom", "abd"),
  SrvAgeComps_LikeType = c("Multinomial", "none", "Multinomial"),
  SrvLenComps_LikeType = c("Multinomial", "Multinomial", "Multinomial"),
  SrvAgeComps_Type = c("agg_Year_1-terminal_Fleet_1",
                       "none_Year_1-terminal_Fleet_2",
                       "agg_Year_1-terminal_Fleet_3"),
  SrvLenComps_Type = c("spltRspltS_Year_1-terminal_Fleet_1",
                       "spltRspltS_Year_1-terminal_Fleet_2",
                       "spltRspltS_Year_1-terminal_Fleet_3")
)

## ===== chunk 10：渔业选择性 =====
input_list <- Setup_Mod_Fishsel_and_Q(
  input_list = input_list,
  cont_tv_fish_sel = c("none_Fleet_1", "none_Fleet_2"),
  fish_sel_blocks = c("Block_1_Year_1-35_Fleet_1",
                      "Block_2_Year_36-56_Fleet_1",
                      "Block_3_Year_57-terminal_Fleet_1",
                      "none_Fleet_2"),
  fish_sel_model = c("logist1_Fleet_1", "gamma_Fleet_2"),
  fish_q_blocks = c("Block_1_Year_1-35_Fleet_1",
                    "Block_2_Year_36-56_Fleet_1",
                    "Block_3_Year_57-terminal_Fleet_1",
                    "none_Fleet_2"),
  fish_fixed_sel_pars_spec = c("est_all", "est_all"),
  fish_q_spec = c("est_all", "fix")
)
input_list$map$ln_fish_fixed_sel_pars <-
  factor(c(1:7, 2, 8:11, rep(12:13, 3), rep(c(14, 13), 3)))

## ===== chunk 11：调查选择性 =====
input_list <- Setup_Mod_Srvsel_and_Q(
  input_list = input_list,
  cont_tv_srv_sel = c("none_Fleet_1", "none_Fleet_2", "none_Fleet_3"),
  srv_sel_blocks = c("Block_1_Year_1-56_Fleet_1",
                     "Block_2_Year_57-terminal_Fleet_1",
                     "none_Fleet_2",
                     "none_Fleet_3"),
  srv_sel_model = c("logist1_Fleet_1", "exponential_Fleet_2",
                    "logist1_Fleet_3"),
  srv_q_blocks = c("none_Fleet_1", "none_Fleet_2", "none_Fleet_3"),
  srv_fixed_sel_pars_spec = c("est_all", "est_all", "est_all"),
  srv_q_spec = c("est_all", "est_all", "est_all")
)
input_list$map$ln_srv_fixed_sel_pars <-
  factor(c(1:3, 2, 4:6, 5, rep(7, 4),
           rep(8, 4), rep(c(NA, 2), 2), rep(c(NA, 5), 2)))
input_list$par$ln_srv_fixed_sel_pars[1, , , 1, 3] <- c(0.980660760456, 0.9295241)
input_list$par$ln_srv_fixed_sel_pars[1, , , 2, 3] <- c(1.22224502478, 0.8821623)

## ===== chunk 12：数据权重 =====
nyr <- length(input_list$data$years)
nsx <- input_list$data$n_sexes
nff <- input_list$data$n_fish_fleets
nsf <- input_list$data$n_srv_fleets

Wt_FishAgeComps <- array(NA, dim = c(1, nyr, nsx, nff))
Wt_FishAgeComps[1, , 1, 1] <- 0.826107286513784

Wt_FishLenComps <- array(NA, dim = c(1, nyr, nsx, nff))
Wt_FishLenComps[1, , 1, 1] <- 4.1837057381917
Wt_FishLenComps[1, , 2, 1] <- 4.26969350917589
Wt_FishLenComps[1, , 1, 2] <- 0.316485920691651
Wt_FishLenComps[1, , 2, 2] <- 0.229396580680981

Wt_SrvAgeComps <- array(NA, dim = c(1, nyr, nsx, nsf))
Wt_SrvAgeComps[1, , 1, 1] <- 3.79224544725927
Wt_SrvAgeComps[1, , 1, 3] <- 1.31681114024037

Wt_SrvLenComps <- array(0, dim = c(1, nyr, nsx, nsf))
Wt_SrvLenComps[1, , 1, 1] <- 1.43792019016567
Wt_SrvLenComps[1, , 2, 1] <- 1.07053763450712
Wt_SrvLenComps[1, , 1, 2] <- 0.670883273592302
Wt_SrvLenComps[1, , 2, 2] <- 0.465207132450763
Wt_SrvLenComps[1, , 1, 3] <- 1.27772810174693
Wt_SrvLenComps[1, , 2, 3] <- 0.857519546948587

input_list <- Setup_Mod_Weighting(
  input_list = input_list,
  Wt_Catch = 50, Wt_FishIdx = 0.448, Wt_SrvIdx = 0.448,
  Wt_Rec = 1.5, Wt_F = 0.1, Wt_Tagging = 0,
  Wt_FishAgeComps = Wt_FishAgeComps, Wt_FishLenComps = Wt_FishLenComps,
  Wt_SrvAgeComps = Wt_SrvAgeComps, Wt_SrvLenComps = Wt_SrvLenComps
)

## ===== chunk 13：拟合 =====
t_fit <- Sys.time()
sabie <- fit_model(input_list$data, input_list$par, input_list$map,
                   random = NULL, newton_loops = 3, silent = TRUE)
fit_sec <- as.numeric(difftime(Sys.time(), t_fit, units = "secs"))

sd_rep <- try(RTMB::sdreport(sabie), silent = TRUE)

## ===== chunk 14 的数值版：RTMB vs ADMB =====
ssb_rtmb <- as.numeric(sabie$rep$SSB)
rec_rtmb <- as.numeric(sabie$rep$Rec)
ssb_admb <- as.numeric(d$admb_spbiom)
rec_admb <- as.numeric(d$admb_recr)
yr <- 1960:2024

n <- min(length(ssb_rtmb), length(ssb_admb))
ssb_rtmb <- ssb_rtmb[seq_len(n)]
rec_rtmb <- rec_rtmb[seq_len(n)]
ssb_admb <- ssb_admb[seq_len(n)]
rec_admb <- rec_admb[seq_len(n)]
yr <- yr[seq_len(n)]

summ <- function(a, b) {
  r <- (a - b) / b
  list(max_abs_rel = max(abs(r), na.rm = TRUE),
       mean_abs_rel = mean(abs(r), na.rm = TRUE),
       last_rel = r[length(r)],
       cor = cor(a, b, use = "complete.obs"))
}

report <- list(
  example = "SPoRC vignette e_single_region_sablefish_case_study",
  package_version = as.character(packageVersion("SPoRC")),
  rtmb_version = as.character(packageVersion("RTMB")),
  data = list(years = range(yr), n_year = length(yr),
              n_age = length(d$ages),
              n_fish_fleets = d$n_fish_fleets,
              n_srv_fleets = d$n_srv_fleets),
  patch = list(
    list(what = "rtmb_data$WAA / MatAA / SizeAgeTrans 与 ageing_dat$age_error",
         why = "vignette chunk 4 引用未定义变量；正确来源是随包数据 sgl_rg_sable_data",
         how = "全部改为 d$WAA / d$MatAA / d$SizeAgeTrans / d$age_error（已是正确维度）"),
    list(what = "library(here)", why = "仅用于 Rmd 定位图片", how = "删除"),
    list(what = "最后的 ggplot RTMB-vs-ADMB 对比图",
         why = "Rscript 无交互绘图", how = "换成数值误差统计（同源数据）")
  ),
  elapsed_sec = round(as.numeric(difftime(Sys.time(), t0, units = "secs")), 1),
  fit_sec = round(fit_sec, 1),
  nll = as.numeric(sabie$objective(sabie$par)),
  convergence = sabie$convergence,
  sdreport_ok = !inherits(sd_rep, "try-error"),
  comparison = list(SSB = summ(ssb_rtmb, ssb_admb),
                    Recruitment = summ(rec_rtmb, rec_admb)),
  last = list(year = yr[n],
              SSB_rtmb = round(ssb_rtmb[n], 2),
              SSB_admb = round(ssb_admb[n], 2),
              Depletion_rtmb = round(ssb_rtmb[n] / max(ssb_rtmb), 4),
              Depletion_admb = round(ssb_admb[n] / max(ssb_admb), 4))
)

cat(sprintf("nll = %.6f   convergence = %s   fit %.1f s\n",
            report$nll, format(report$convergence), fit_sec))
cat(sprintf("SSB  RTMB vs ADMB: max|rel| = %.4f%%  mean|rel| = %.4f%%  cor = %.5f\n",
            report$comparison$SSB$max_abs_rel * 100,
            report$comparison$SSB$mean_abs_rel * 100,
            report$comparison$SSB$cor))
cat(sprintf("Rec  RTMB vs ADMB: max|rel| = %.4f%%  mean|rel| = %.4f%%  cor = %.5f\n",
            report$comparison$Recruitment$max_abs_rel * 100,
            report$comparison$Recruitment$mean_abs_rel * 100,
            report$comparison$Recruitment$cor))
cat(sprintf("末 %d 年：SSB RTMB %.1f / ADMB %.1f，耗竭率 %.3f / %.3f\n",
            yr[n], ssb_rtmb[n], ssb_admb[n],
            report$last$Depletion_rtmb, report$last$Depletion_admb))

jsonlite::write_json(report, "sporc_report.json", auto_unbox = TRUE,
                     pretty = TRUE, digits = 8, na = "null")
cat("done\n")
