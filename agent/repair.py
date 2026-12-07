# -*- coding: utf-8 -*-
"""有边界的自动修复：只修「原因确定、改法唯一」的错。

为什么要有边界
--------------
「运行出错自动纠正」听着像该做，但渔业资源评估里绝大多数失败**不能**自动纠正：

  · 目标函数不收敛 → 改初值再试一次，可能收敛出一个数，但那个数是不是你这条
    资源的情况，没人知道。自动重试等于把「调参调出来的结果」包装成「拟合结果」。
  · 诊断不过（SPR 贴在 0、B/Bmsy 到 1e16）→ 自动换参数直到诊断过，就是在用
    结果反选输入。这条线跨过去，整份报告的可信度归零。

所以这里只修三类「技术上确定、语义上无歧义」的错：

  1. R 包没装（`there is no package called 'X'`）——装它，然后重跑。
     这不是调参，是把环境补齐。
  2. 用户说的参数这个模型不认、但它认一个语义相同的近亲（m → m_prior）
     ——换成近亲，并在答复里明说「我用了 X 代替 Y」。
  3. 预处理按文件名猜错了角色（index 的表其实是渔获）导致找不到数值列
     ——换另一个角色再整理一次，两次都失败就如实报。

每次修复都记进 attempts：第几次、看到什么、做了什么、结果。这份记录进 trace，
也进答复。「悄悄修好了」和「没修」一样不可接受——用户有权知道数是怎么来的。

三条纪律
--------
· 有界：每类最多一次，总尝试次数上限 MAX_RUNS。
· 不猜值：修复动作里没有任何「试几个数看看」。
· 失败不静默：修完还失败，原错误和修复记录一起返回。
"""

from __future__ import annotations

import re
import subprocess
import time
from typing import Any

from core import r_env

# 首次 + 最多两次修复。再多就不是「修」而是「撞运气」了。
MAX_RUNS = 3

# R 报「没有这个包」的几种说法。实测见过前两种，后两种是 R 不同版本/加载路径的措辞。
_PKG_PATTERNS = (
    re.compile(r"there is no package called\s*[‘'\"`]([A-Za-z0-9._\-]+)"),
    re.compile(r"package or namespace load failed for\s*[‘'\"`]([A-Za-z0-9._\-]+)"),
    re.compile(r"unable to find installed package called\s*[‘'\"`]([A-Za-z0-9._\-]+)"),
    re.compile(r"could not find function\s*[‘'\"`]?([A-Za-z0-9._]+)[’'\"`]?\s*$", re.M),
)

# 只在 CRAN 装不到时才用的来源。GitHub 包编译慢，且可能连带改依赖版本，
# 所以排在 CRAN 之后——不是首选。
GITHUB_ONLY = {
    "wham": "timjmiller/wham",
}

# 一次装包的时限。R 源码包编译动辄几分钟，但超过这个数说明编译链有问题，
# 与其让用户干等，不如快速告诉他要手工装。
INSTALL_TIMEOUT_S = 420


def detect(outcome: Any) -> dict[str, Any] | None:
    """从一次失败的 Outcome 里认出「可以安全修」的那一类。

    返回 None 表示不该修——绝大多数失败都走这条路。这不是遗漏，是判定。
    """
    if getattr(outcome, "ok", False):
        return None
    text = str(getattr(outcome, "error", "") or "")
    if not text:
        return None

    for pat in _PKG_PATTERNS:
        m = pat.search(text)
        if m:
            pkg = m.group(1)
            # 函数名（could not find function）不一定是包名，只有它确实是个已知包
            # 才好装；这里只收窄到「点了名且不像内部函数」的形态。
            if pat is _PKG_PATTERNS[-1] and not pkg[:1].isupper() and "." not in pkg:
                continue
            return {
                "kind": "r_pkg",
                "pkg": pkg,
                "why": f"R 环境里没有 {pkg} 这个包",
                "action": f"装 {pkg}，装好再跑一次",
            }
    return None


def install_r_package(pkg: str, *, timeout_s: int = INSTALL_TIMEOUT_S) -> tuple[bool, str]:
    """把包装进私有库 .rlib。先 CRAN，再（仅少数几个）GitHub。"""
    rscript = r_env.resolve_rscript(None)
    rlib = r_env.resolve_rlib(None)
    if not rscript:
        return False, "本机找不到 Rscript，装不了"

    def _run(expr: str) -> tuple[bool, str]:
        try:
            proc = subprocess.run(
                [rscript, "-e", expr], capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout_s,
                env=r_env.build_env(rlib),
            )
        except subprocess.TimeoutExpired:
            return False, f"超过 {timeout_s} 秒没装完"
        tail = " ".join((proc.stdout or "").strip().splitlines()[-3:]
                        + (proc.stderr or "").strip().splitlines()[-3:])
        return proc.returncode == 0, tail.strip()

    cr = _run(
        f'.libPaths("{rlib}"); '
        f'install.packages("{pkg}", lib="{rlib}", repos="https://cloud.r-project.org", quiet=TRUE); '
        f'cat(requireNamespace("{pkg}", quietly=TRUE))'
    )
    if cr[0] and "TRUE" in cr[1]:
        return True, f"{pkg} 已装入私有库"

    gh = GITHUB_ONLY.get(pkg)
    if gh:
        got = _run(
            f'.libPaths("{rlib}"); '
            f'if (!requireNamespace("remotes", quietly=TRUE)) '
            f'  install.packages("remotes", lib="{rlib}", repos="https://cloud.r-project.org", quiet=TRUE); '
            f'remotes::install_github("{gh}", lib="{rlib}", upgrade="never", quiet=TRUE); '
            f'cat(requireNamespace("{pkg}", quietly=TRUE))'
        )
        if got[0] and "TRUE" in got[1]:
            return True, f"{pkg} 已从 GitHub({gh}) 编译装入"

    return False, (f"CRAN 上装不到 {pkg}（{cr[1][:160] or '无输出'}）。"
                   "它可能需要编译工具链或只能手工安装")


def run(model_id: str, *, log: Any = None, **kwargs: Any) -> Any:
    """带修复重试的执行。签名与 tools.run 一致，多一个 log 回调。

    log(kind, why, action, ok, note) 在每次修复后调用一次；调用方负责把它写进
    turn.log 与 trace。默认什么也不做——批处理场景不需要人看。
    """
    from agent import tools

    attempts: list[dict[str, Any]] = []
    out = tools.run(model_id, **kwargs)
    if out.ok:
        return _with_attempts(out, attempts)

    tried: set[str] = set()
    while len(attempts) + 1 < MAX_RUNS:
        fix = detect(out)
        if not fix:
            break                      # 认不出可修项就停：不猜、不试
        pkg = str(fix.get("pkg") or "")
        if pkg in tried:
            break                      # 同一个包试过一次还不行，再说就是循环
        tried.add(pkg)
        started = time.monotonic()
        ok, note = install_r_package(pkg)
        rec = {
            "n": len(attempts) + 1, "kind": fix["kind"],
            "why": fix["why"], "action": fix["action"],
            "done": ok, "note": note,
            "seconds": round(time.monotonic() - started, 1),
        }
        attempts.append(rec)
        if callable(log):
            try:
                log(fix["kind"], fix["why"], fix["action"], ok, note)
            except Exception:          # 记录失败不该把重跑也拦掉
                pass
        if not ok:
            break                      # 装不上就别再跑一遍，那只会浪费一次超时
        out = tools.run(model_id, **kwargs)
        if out.ok:
            break

    return _with_attempts(out, attempts)


def _with_attempts(out: Any, attempts: list[dict[str, Any]]) -> Any:
    """把修复记录挂回 Outcome。字段名固定，trace 与答复都按它读。"""
    try:
        out.repairs = attempts
    except Exception:                  # Outcome 若被替换成别的结构，不因此崩掉
        pass
    return out


# ---------------- 参数名纠偏 ----------------
# 与「运行出错」分开：这一条发生在开跑之前，纯粹是把写法认回来。
#
# 为什么只管写法、不管语义：`m`（点值）和 `m_prior`（先验区间）在大多数入口里
# 是两个不同的东西，自动拿后者顶替前者等于偷改用户的话。所以这里只认
# 「拼写不同、指向同一个参数」这一种——`l_inf` / `linfinity` / `L-inf` 都收成
# `linf`。语义相近但不同的（m → m_prior）仍走 param_gate 的「给出路」，
# 由用户点头，不替他决定。

def _norm(key: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key or "").lower())


# 「用默认值」是一种意愿，不是一个取值。
#
# 执行智能体重试时想让脚本走内置默认，于是把 `startbio` 这类参数显式传成
# `"defaulted"`——本意是对的（别让脚本自己推断），落到命令行上却是字面量
# `--startbio defaulted`，argparse 解析失败，退出码 5，重试也白重试。用户看到
# 「连续两次退出码 5」，会去怀疑数据和模型，而错在一串说明文字被当成了数值。
#
# 只认「整串就是个占位词」这一种形状：`0.2,0.6`、`Low`、`绝对` 都不受影响。
_PLACEHOLDER = re.compile(
    r"^(?:defaulted?|defaults?|auto|automatic|builtin|built-in|inferred|n/?a|none|null)$"
    r"|^(?:内置)?默认(?:值)?(?:[（(][^）)]*[）)])?$"
    r"|^显式传入", re.I)


def _is_placeholder(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    return bool(_PLACEHOLDER.match(val.strip()))


def normalize_params(model_id: str, params: dict[str, Any] | None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """把参数名按入口声明的写法归一。返回 (新参数, 改动记录)。

    只动「归一后能精确对上某个已声明参数」的键；对不上的原样留着，
    交给 param_gate 去解释为什么不认。
    """
    from agent import tools

    given = dict(params or {})
    if not given:
        return given, []
    try:
        ex = tools.load_exec().get(model_id) or {}
    except Exception:
        return given, []
    allowed = tools.allowed_params(ex)
    if not allowed:
        return given, []
    table = {_norm(a): a for a in allowed}

    out: dict[str, Any] = {}
    fixes: list[dict[str, Any]] = []
    for key, val in given.items():
        if _is_placeholder(val):
            # 不传，让脚本自己用默认值。这里丢掉比传下去安全：传下去是保证失败。
            fixes.append({
                "kind": "param_placeholder", "from": key, "to": key, "value": val,
                "note": f"「{key}」的值是一句说明（{val}），不是它能读的数；"
                        f"这一项不传，交给脚本内置默认",
            })
            continue
        if key in allowed:
            out[key] = val
            continue
        hit = table.get(_norm(key))
        if hit and hit not in given:
            out[hit] = val
            fixes.append({
                "kind": "param_spelling", "from": key, "to": hit, "value": val,
                "note": f"参数名写成「{key}」，按 {hit} 收下并送进模型",
            })
        else:
            out[key] = val
    return out, fixes
