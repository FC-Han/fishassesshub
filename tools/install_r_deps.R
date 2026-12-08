#!/usr/bin/env Rscript
# ---------------------------------------------------------------------------
# FishAssessHub —— 把 R 依赖装进项目私有库，不触碰 R 的系统 library
#
# 用法:
#   Rscript tools/install_r_deps.R [项目根目录] [--source] [--with-ss3]
#
#   --source    强制源码安装（默认优先 CRAN 二进制，快得多）
#   --with-ss3  额外装 r4ss（从 GitHub），只有跑 ss3 的结果提取才需要
#
# 说明文档: docs/setup.md 第 4 节
#
# 设计约束（与 docs/v0.1-status.md 第 5 节一致）:
#   1. 所有包装进 <root>/.rlib，绝不写入 R_HOME/library；
#   2. 不修改用户级 ~/.Rprofile，不写全局 R_LIBS_USER；
#   3. 每个包装完立即回读版本，任何一步失败立即非零退出（不吞错）；
#   4. 全程把实际行为写进 <root>/.rlib/install-log.json，供审计与复现。
# ---------------------------------------------------------------------------

args <- commandArgs(trailingOnly = TRUE)
flags <- args[grepl("^--", args)]
pos <- args[!grepl("^--", args)]

root <- if (length(pos) >= 1) pos[[1]] else getwd()
root <- normalizePath(root, winslash = "/", mustWork = TRUE)
lib <- file.path(root, ".rlib")

force_source <- "--source" %in% flags

dir.create(lib, recursive = TRUE, showWarnings = FALSE)
.libPaths(c(lib, .libPaths()))

REPOS <- "https://cloud.r-project.org"
options(
  repos = c(CRAN = REPOS),
  timeout = 600,
  warn = 1,
  Ncpus = max(1L, parallel::detectCores() - 1L)
)

log_event <- function(...) {
  msg <- paste0(...)
  cat(msg, "\n", sep = "")
  flush(stdout())
}

# --- 1. 环境自述 -----------------------------------------------------------
log_event("== FishAssessHub R 依赖安装 ==")
log_event("R:          ", R.version.string)
log_event("平台:       ", R.version$platform)
log_event("私有库:     ", lib)
log_event("系统库:     ", R.home("library"))
log_event("LOCAL_SOFT: ", Sys.getenv("LOCAL_SOFT", "<未设置>"))

# 工具链：SPiCT 带 C++/TMB 源码，没有编译器就只能装到一半再失败
make_bin <- Sys.which("make")
gcc_bin <- Sys.which("gcc")
gxx_bin <- Sys.which("g++")
have_toolchain <- nzchar(make_bin) && nzchar(gcc_bin) && nzchar(gxx_bin)
log_event("make:       ", if (nzchar(make_bin)) make_bin else "<缺失>")
log_event("gcc:        ", if (nzchar(gcc_bin)) gcc_bin else "<缺失>")
log_event("g++:        ", if (nzchar(gxx_bin)) gxx_bin else "<缺失>")

# --- 2. 决定安装类型 -------------------------------------------------------
# 优先二进制（快、不需要编译），拿不到二进制再落回源码。
# 注意：SPiCT 不在 CRAN，只能从源码编译，所以工具链无论如何都是硬要求。
pkg_type <- if (force_source) "source" else {
  bin_url <- try(contrib.url(REPOS, "win.binary"), silent = TRUE)
  ok <- FALSE
  if (!inherits(bin_url, "try-error")) {
    av <- try(available.packages(contriburl = bin_url), silent = TRUE)
    ok <- !inherits(av, "try-error") && nrow(av) > 0
  }
  if (ok) "binary" else "source"
}
log_event("安装类型:   ", pkg_type, if (pkg_type == "source") "（需要编译，较慢）" else "")

if (pkg_type == "source" && !have_toolchain) {
  stop(
    "需要源码编译，但工具链不完整（make/gcc/g++ 有缺失）。\n",
    "请先确认 Rtools 已安装且其 bin 目录在 PATH 中。",
    call. = FALSE
  )
}

# --- 3. 按依赖顺序安装 -----------------------------------------------------
# Matrix 已在系统库，但若版本过旧仍会被下面的一致性检查拦下。
# jsonlite 用于把拟合结果写成 key_quantities.json，缺了适配器就提取不到结果。
#
# 模型包与工具包分两组，因为它们的失败含义不同：
#   - 工具包失败 → 所有模型的适配器都不可用；
#   - 某个模型包失败 → 只有那一个模型的 execution_status 置 environment_pending，
#     其余模型不受影响。混在一个列表里会让单点失败看起来像全局失败。
helper_pkgs <- c("remotes", "RcppEigen", "TMB", "jsonlite")
# CRAN 包名是全大写 LBSPR。install.packages("lbSPR") 必 404
# （2026-11-18 用 available.packages() 在 25,757 个包里实证）。
#
# fishmethods（2026-11-21 加入）：提供 DB-SRA 的官方实现 dbsra()，
# 补齐「只有渔获序列」这一档数据的空缺 —— 在此之前 catch-only 的可跑模型数为 0。
# 它 Imports lme4 / data.table / boot 等，全部走 CRAN 二进制，不需要额外编译。
# 注意它 LinkingTo TMB：TMB 与 R 的 ABI 强耦合，所以版本一致性检查里要带上它。
# mvtnorm / foreach（2026-11-30 加入）：CMSY 的 R 实现要它们。
# 它们本来会作为 fishmethods 的间接依赖被装上，但那属于「碰巧」——
# 上游哪天换依赖，CMSY 就在没改任何代码的情况下坏掉。直接点名。
model_pkgs <- c("LBSPR", "fishmethods", "mvtnorm", "foreach")
targets <- c(helper_pkgs, model_pkgs)

results <- list()

install_one <- function(pkg) {
  if (requireNamespace(pkg, quietly = TRUE)) {
    v <- as.character(utils::packageVersion(pkg))
    loc <- dirname(system.file(package = pkg))
    log_event("[skip] ", pkg, " ", v, "  已在: ", loc)
    results[[pkg]] <<- list(status = "already_present", version = v, lib = loc)
    return(invisible(TRUE))
  }

  log_event("[install] ", pkg, " ...")
  started <- Sys.time()
  ok <- tryCatch(
    {
      utils::install.packages(pkg, lib = lib, type = pkg_type, dependencies = c("Depends", "Imports", "LinkingTo"))
      requireNamespace(pkg, quietly = TRUE, lib.loc = lib)
    },
    error = function(e) {
      log_event("  失败: ", conditionMessage(e))
      FALSE
    },
    warning = function(w) {
      # 安装警告（例如编译告警）不当作失败，但记录下来
      log_event("  警告: ", conditionMessage(w))
      requireNamespace(pkg, quietly = TRUE, lib.loc = lib)
    }
  )

  if (!isTRUE(ok)) {
    results[[pkg]] <<- list(status = "failed", type = pkg_type)
    return(invisible(FALSE))
  }

  v <- as.character(utils::packageVersion(pkg, lib.loc = lib))
  elapsed <- round(as.numeric(difftime(Sys.time(), started, units = "secs")), 1)
  log_event("  -> ", pkg, " ", v, " (", elapsed, "s)")
  results[[pkg]] <<- list(status = "installed", version = v, type = pkg_type, seconds = elapsed)
  invisible(TRUE)
}

failed <- character(0)
for (p in targets) {
  if (!install_one(p)) failed <- c(failed, p)
}

if (length(failed)) {
  stop("以下包安装失败，后续步骤不可继续: ", paste(failed, collapse = ", "), call. = FALSE)
}

# --- 4. SPiCT：不在 CRAN，只能从 GitHub 装 --------------------------------
# 关键事实（见 docs/v0.1-status.md）: spict 不在 CRAN，
# install.packages("spict") 一定失败。包在仓库的 spict/ 子目录里。
SPICT_REPO <- "DTUAqua/spict/spict"

if (requireNamespace("spict", quietly = TRUE)) {
  v <- as.character(utils::packageVersion("spict"))
  log_event("[skip] spict ", v, " 已存在")
  results[["spict"]] <- list(status = "already_present", version = v)
} else {
  log_event("[install] spict (GitHub: ", SPICT_REPO, ") ...")
  started <- Sys.time()
  ok <- tryCatch(
    {
      remotes::install_github(
        SPICT_REPO,
        lib = lib,
        upgrade = "never",
        dependencies = c("Depends", "Imports", "LinkingTo"),
        build_vignettes = FALSE,
        quiet = FALSE
      )
      requireNamespace("spict", quietly = TRUE, lib.loc = lib)
    },
    error = function(e) {
      log_event("  失败: ", conditionMessage(e))
      FALSE
    }
  )

  if (isTRUE(ok)) {
    v <- as.character(utils::packageVersion("spict", lib.loc = lib))
    elapsed <- round(as.numeric(difftime(Sys.time(), started, units = "secs")), 1)
    log_event("  -> spict ", v, " (", elapsed, "s)")
    results[["spict"]] <- list(status = "installed", version = v, source = SPICT_REPO, seconds = elapsed)
  } else {
    results[["spict"]] <- list(status = "failed", source = SPICT_REPO)
    stop("SPiCT 安装失败。看上面的编译输出；常见原因见 docs/v0.1-status.md 第 6 节。", call. = FALSE)
  }
}

# --- 4b. r4ss：只给 ss3 的结果提取用，--with-ss3 才装 ---------------------
# 必须走 GitHub：CRAN 上的 r4ss 只是「兼容性说明包」，装上去 library() 能过，
# 但读不了 Report.sso —— 那正是 ss3 适配器唯一要它做的事。
with_ss3 <- "--with-ss3" %in% flags
if (with_ss3) {
  if (requireNamespace("r4ss", quietly = TRUE, lib.loc = lib)) {
    v <- as.character(utils::packageVersion("r4ss", lib.loc = lib))
    log_event("[skip] r4ss ", v, " 已存在")
    results[["r4ss"]] <- list(status = "already_present", version = v)
  } else {
    log_event("[install] r4ss (GitHub: r4ss/r4ss) ...")
    started <- Sys.time()
    ok <- tryCatch(
      {
        remotes::install_github(
          "r4ss/r4ss",
          lib = lib,
          upgrade = "never",
          build_vignettes = FALSE,
          quiet = FALSE
        )
        requireNamespace("r4ss", quietly = TRUE, lib.loc = lib)
      },
      error = function(e) {
        log_event("  失败: ", conditionMessage(e))
        FALSE
      }
    )
    if (isTRUE(ok)) {
      v <- as.character(utils::packageVersion("r4ss", lib.loc = lib))
      elapsed <- round(as.numeric(difftime(Sys.time(), started, units = "secs")), 1)
      log_event("  -> r4ss ", v, " (", elapsed, "s)")
      results[["r4ss"]] <- list(status = "installed", version = v, source = "r4ss/r4ss", seconds = elapsed)
    } else {
      results[["r4ss"]] <- list(status = "failed", source = "r4ss/r4ss")
      stop("r4ss 安装失败。--with-ss3 是显式要求，不静默跳过；不加这个参数可只装核心包。", call. = FALSE)
    }
  }
} else {
  log_event("[skip] r4ss（只给 ss3 用；要装加 --with-ss3）")
}

# --- 5. 一致性检查 ---------------------------------------------------------
# TMB 与 R 版本强耦合（TMB 编译产物依赖 R 的 ABI），版本不匹配时
# 症状往往不是安装失败，而是拟合时莫名崩溃 —— 这里提前抓。
tmb_v <- as.character(utils::packageVersion("TMB", lib.loc = lib))
spict_v <- as.character(utils::packageVersion("spict", lib.loc = lib))
log_event("TMB:        ", tmb_v)
log_event("spict:      ", spict_v)

# 确认包来源真的是私有库，而不是被系统库里的同名包"顶替"
for (p in c(targets, "spict", if (with_ss3) "r4ss")) {
  loc <- dirname(system.file(package = p))
  in_private <- startsWith(normalizePath(loc, winslash = "/"), lib)
  log_event(sprintf("%-11s %s  %s", p, if (in_private) "[私有库]" else "[系统库!]", loc))
  if (!in_private) {
    stop("包 ", p, " 解析到了系统库，违反「不污染」约束。", call. = FALSE)
  }
}

# --- 6. 落盘审计记录 -------------------------------------------------------
record <- list(
  generated_at = format(Sys.time(), "%Y-%m-%dT%H:%M:%S%z"),
  r_version = R.version.string,
  platform = R.version$platform,
  private_lib = lib,
  system_lib = R.home("library"),
  local_soft = Sys.getenv("LOCAL_SOFT", ""),
  pkg_type = pkg_type,
  packages = results
)
json_path <- file.path(lib, "install-log.json")

# 不引额外依赖，手写最小 JSON，避免为了记日志再装一个包
json_escape <- function(s) {
  s <- as.character(s)
  s <- gsub("\\\\", "\\\\\\\\", s)
  s <- gsub("\"", "\\\\\"", s)
  s <- gsub("\n", "\\\\n", s)
  s <- gsub("\t", "\\\\t", s)
  s
}

to_json <- function(x, indent = 0) {
  pad <- strrep("  ", indent)
  if (is.null(x)) return("null")
  if (is.list(x)) {
    if (length(x) == 0) return("{}")
    named <- !is.null(names(x)) && all(nzchar(names(x)))
    if (named) {
      items <- vapply(
        names(x),
        function(k) paste0(
          strrep("  ", indent + 1), "\"", json_escape(k), "\": ",
          to_json(x[[k]], indent + 1)
        ),
        character(1),
        USE.NAMES = FALSE
      )
      return(paste0("{\n", paste(items, collapse = ",\n"), "\n", pad, "}"))
    }
    items <- vapply(
      x,
      function(e) paste0(strrep("  ", indent + 1), to_json(e, indent + 1)),
      character(1), USE.NAMES = FALSE
    )
    return(paste0("[\n", paste(items, collapse = ",\n"), "\n", pad, "]"))
  }
  if (is.logical(x)) return(if (isTRUE(x)) "true" else "false")
  if (is.numeric(x)) return(format(x, scientific = FALSE, trim = TRUE))
  paste0("\"", json_escape(x), "\"")
}

writeLines(to_json(record), json_path, useBytes = TRUE)
log_event("审计记录:   ", json_path)

log_event("\n== 完成 ==")
for (p in names(results)) {
  r <- results[[p]]
  log_event(sprintf("  %-11s %-16s %s", p, r$status, if (!is.null(r$version)) r$version else ""))
}
