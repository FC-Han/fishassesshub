.libPaths(c(file.path(Sys.getenv("FAH_ROOT", "G:/assess"), ".rlib"), .libPaths()))
suppressPackageStartupMessages({library(TropFishR)})
set.seed(20261128)
Linf <- 80; K <- 0.6; t0 <- -0.2
bins <- seq(10, 84, by = 2); years <- 2001:2008
lfq <- matrix(0, nrow=length(bins), ncol=length(years))
rec <- exp(rnorm(length(years), 0, 0.6))          # 年际补充量波动：这是 ELEFAN 的信息来源
for (j in seq_along(years)) {
  age <- seq(0.5, 8, by = 0.25)
  L <- Linf*(1-exp(-K*(age-t0))); L <- L[L>=min(bins) & L<=max(bins)]
  sel <- 1/(1+exp(-(L-24)/3.6)); n <- rpois(length(L), 40*sel*rec[j])
  idx <- pmax(1, pmin(length(bins), round((L-min(bins))/2)+1))
  for (i in seq_along(idx)) lfq[idx[i], j] <- lfq[idx[i], j] + n[i]
}
res <- list(dates=as.Date(paste0(years,"-07-01")), midLengths=bins, catch=lfq)
fit <- ELEFAN(res, Linf_range=c(60,110), K_range=exp(seq(log(0.2),log(1.2),length.out=60)),
              MA=5, method="optimise", plot=FALSE)
cat(sprintf("ELEFAN: Linf=%.3f (true 80)  K=%.3f (true 0.6)  Rn_max=%.4f\n",
            fit$par["Linf"], fit$par["K"], fit$Rn_max))
M <- M_empirical(Linf=fit$par["Linf"], method="Then_growth", K=fit$par["K"], temp=20)
cat(sprintf("M (Then_growth, temp=20) = %.4f\n", M))
