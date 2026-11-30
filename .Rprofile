# FishAssessHub —— 项目级 R 环境
#
# 作用范围：仅在本目录（或其子目录）启动的 R 会话。
# 不写用户级 ~/.Rprofile（C:\Users\<user>\Documents\.Rprofile），
# 所以对这台机器上其它 R 项目零影响。
#
# 目的：让手动在终端跑 R 时，也能解析到项目私有库 <root>/.rlib，
# 与 Python 适配器（core/r_env.py）走同一套包。

local({
  find_root <- function(start = getwd()) {
    d <- tryCatch(normalizePath(start, winslash = "/", mustWork = FALSE),
                  error = function(e) start)
    for (i in seq_len(8)) {
      if (file.exists(file.path(d, "registry", "models.yaml"))) return(d)
      parent <- dirname(d)
      if (identical(parent, d)) break
      d <- parent
    }
    Sys.getenv("FISHASSESS_ROOT", unset = start)
  }

  root <- find_root()
  lib <- file.path(root, ".rlib")

  # 参考脚本用 FAH_ROOT 拼 external/、SS3/ 这类项目内路径（见 models/**/reference/*.R）。
  # 适配器起子进程时会显式注入，但手工在终端跑 Rscript 时没人注入——
  # 不设就会退回脚本里写死的默认值。在这里补上，手工跑和调度跑走同一条路。
  if (!nzchar(Sys.getenv("FAH_ROOT"))) {
    Sys.setenv(FAH_ROOT = root)
  }

  if (dir.exists(lib)) {
    # 前置而非追加：保证私有库优先于任何系统/用户库
    .libPaths(c(lib, .libPaths()))
  }

  invisible(NULL)
})
