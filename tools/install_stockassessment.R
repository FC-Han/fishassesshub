#!/usr/bin/env Rscript
# ---------------------------------------------------------------------------
# 把 stockassessment（ICES SAM）装进项目私有库
#
# 为什么不并进 tools/install_r_deps.R：这条路径与「从 CRAN 取二进制」完全不同。
#   1. 包不在 CRAN。CRAN 上的 `SAM` 是 "Sparse Additive Modelling"，与本模型无关。
#   2. 官方主分发在 r-universe，但 2026-11-21 实测其源码下载会 302 到
#      r2.ropensci.org 并返回 HTTP 403，本机走不通。
#   3. 因此只能取 GitHub 源码，用 Rtools 现场编译（TMB 工程，约 11 分钟）。
# 把这种「非标准路径」塞进通用脚本，会让「装了什么、从哪来」变得不可追溯，
# 所以单独一支脚本，并在 install-log.json 里另记一条。
#
# 用法：
#   Rscript tools/install_stockassessment.R [项目根目录]
#
# 前置：
#   - Rtools 的 gcc / g++ / make 必须在 PATH 里（本机 Rtools45，非默认安装位置，
#     R 自己找不到，必须显式加）：
#       export PATH="/d/rtools45/x86_64-w64-mingw32.static.posix/bin:/d/rtools45/usr/bin:$PATH"
#   - 依赖 plot.matrix 从 CRAN 取（r-universe 对它的镜像同样 403）。
#
# 环境变量：
#   FAH_SAM_SRC  源码目录，默认 <root>/.vendor/SAM_repo（仓库根，包在其 stockassessment/ 子目录）
#   FAH_SAM_REPO git 地址，缺省时若不指定 FAH_SAM_SRC 则自动浅克隆
# ---------------------------------------------------------------------------

args <- commandArgs(trailingOnly = TRUE)
pos <- args[!grepl("^--", args)]
root <- if (length(pos) >= 1) pos[[1]] else getwd()
root <- normalizePath(root, winslash = "/", mustWork = TRUE)
lib <- file.path(root, ".rlib")
dir.create(lib, recursive = TRUE, showWarnings = FALSE)

cat("== 安装 stockassessment（ICES SAM）==\n")
cat("R:      ", R.version.string, "\n")
cat("私有库: ", lib, "\n")

# --- 1. 工具链检查：没有编译器就不要开始，否则会在 TMB 编译到一半才失败 -----
need <- c("gcc", "g++", "make")
found <- vapply(need, function(x) nzchar(Sys.which(x)), logical(1))
cat("工具链: ", paste(sprintf("%s=%s", need, Sys.which(need)), collapse = "  "), "\n")
if (!all(found)) {
  stop("缺少编译工具: ", paste(need[!found], collapse = ", "),
       "\n请把 Rtools 的 bin 目录加进 PATH 后重试。", call. = FALSE)
}

# --- 2. 依赖：plot.matrix 走 CRAN 二进制 -------------------------------------
.libPaths(c(lib, .libPaths()))
options(repos = c(CRAN = "https://cloud.r-project.org"), timeout = 1800)
if (!requireNamespace("plot.matrix", quietly = TRUE)) {
  cat("[dep] 安装 plot.matrix ...\n")
  utils::install.packages("plot.matrix", lib = lib, type = "binary")
}
if (!requireNamespace("TMB", quietly = TRUE)) {
  stop("私有库里没有 TMB。请先跑 tools/install_r_deps.R。", call. = FALSE)
}

# --- 3. 源码位置 ------------------------------------------------------------
src_env <- Sys.getenv("FAH_SAM_SRC", "")
src <- if (nzchar(src_env)) src_env else file.path(root, ".vendor", "SAM_repo")
if (!dir.exists(file.path(src, "stockassessment"))) {
  repo <- Sys.getenv("FAH_SAM_REPO", "https://github.com/fishfollower/SAM.git")
  cat("[src] 未找到源码，浅克隆 ", repo, "\n", sep = "")
  dir.create(dirname(src), recursive = TRUE, showWarnings = FALSE)
  st <- system2("git", c("clone", "--depth", "1", repo, src))
  if (st != 0) stop("git clone 失败，退出码 ", st, call. = FALSE)
}
pkg_dir <- file.path(src, "stockassessment")
if (!file.exists(file.path(pkg_dir, "DESCRIPTION"))) {
  stop("源码目录里没有 stockassessment/DESCRIPTION: ", pkg_dir, call. = FALSE)
}

# 记下源头：装完再说「从哪来」就晚了
git_head <- tryCatch(
  system2("git", c("-C", shQuote(src), "rev-parse", "HEAD"), stdout = TRUE, stderr = FALSE),
  error = function(e) NA_character_
)

# --- 4. 编译安装 ------------------------------------------------------------
cat("[build] R CMD INSTALL ", pkg_dir, " （TMB 工程，约 11 分钟）\n", sep = "")
# R CMD INSTALL 是子进程，不会继承上面设的 .libPaths()，只认 R_LIBS。
# 不设它，编译到 lazyload 阶段会报 "there is no package called 'plot.matrix'"
# （2026-11-21 实测踩过，装了一半被回滚）。
r_libs_now <- Sys.getenv("R_LIBS")
Sys.setenv(R_LIBS = if (nzchar(r_libs_now)) paste(lib, r_libs_now, sep = .Platform$path.sep) else lib)
cat("[env] R_LIBS=", Sys.getenv("R_LIBS"), "\n", sep = "")
r_exe <- file.path(R.home("bin"), "R.exe")
st <- system2(r_exe, c("CMD", "INSTALL", shQuote(pkg_dir),
                       "--library", shQuote(lib), "--no-multiarch"))
if (st != 0) stop("R CMD INSTALL 失败，退出码 ", st, call. = FALSE)

# --- 5. 装完断言：包名、版本、位置 ------------------------------------------
if (!requireNamespace("stockassessment", quietly = TRUE)) {
  stop("安装命令返回 0，但 stockassessment 仍不可加载", call. = FALSE)
}
ver <- as.character(utils::packageVersion("stockassessment"))
loc <- system.file(package = "stockassessment")
inside <- startsWith(normalizePath(loc, winslash = "/"),
                     normalizePath(lib, winslash = "/"))
cat("\n版本: ", ver, "\n位置: ", loc, "\n在私有库内: ", inside, "\n", sep = "")
if (!inside) {
  stop("stockassessment 解析到私有库之外：", loc, call. = FALSE)
}

# --- 6. 写审计记录 ----------------------------------------------------------
rec <- c(
  sprintf("# stockassessment 安装记录  %s", format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z")),
  sprintf("package_version: %s", ver),
  sprintf("package_dir: %s", loc),
  sprintf("source_dir: %s", pkg_dir),
  sprintf("git_head: %s", ifelse(is.na(git_head), "<未能读取>", git_head)),
  "install_type: source (Rtools)",
  "reason: 不在 CRAN；r-universe 源码下载返回 403（2026-11-21 实测）",
  sprintf("TMB: %s", as.character(utils::packageVersion("TMB")))
)
writeLines(rec, file.path(lib, "install-log-stockassessment.txt"), useBytes = TRUE)
cat("审计记录: ", file.path(lib, "install-log-stockassessment.txt"), "\n", sep = "")
cat("== 完成 ==\n")
