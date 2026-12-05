# -*- coding: utf-8 -*-
"""通用脚本适配器：把「一个写好的 R/Python 参考脚本」包装成可调度对象。

为什么需要它：
  本库已有 9 个手写 adapter（spict/cmsy/ss3/…），它们吃用户 CSV、产出统一的
  `quantities` 结构。但另外 20 个模型跑通时的形态是 `models/<id>/reference/run_*.R`
  ——能跑、有 JSON 报告，却没有统一入口。上层（多智能体）没法调用它们，
  只能靠人记着「这个要 Rscript 传输出目录、那个要 cd 进去跑」。

  这层不做科学解释，也不重排各模型的结论结构。它只负责三件事：
  可靠地跑起来、把报告原样取回、把「这是一次软件复现，不是对你数据的评估」
  这件事写进结果里。**后者比前两者重要**：这 20 个里绝大多数只跑包内示例数据，
  一旦被当成「能分析你的数据」，产出的每个数都是假的。

刻意不做的事：
  · 不吞掉非零退出码去读一个残留报告（基类已保证 run_dir 每次重建）；
  · 不把 report 里的数搬到统一的 `quantities`——各模型语义不同，
    硬对齐会制造「看起来能比、其实不可比」的假象；
  · 不在 repro_only 模型上接受用户数据。给了就报错，不静默忽略。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import yaml

from core.assessment_adapter import (
    AdapterError,
    AssessmentAdapter,
    EnvironmentNotReady,
    InputValidationError,
    Issue,
    ModelRunError,
    RunArtifact,
)

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "registry" / "executables.yaml"

# 报告里不值得当作「结论量」展示的键：元信息、版本、耗时、路径
_META_KEYS = {
    "generated_at", "elapsed_sec", "version", "r_version", "package_version",
    "script", "out_dir", "note", "notes", "disclaimer", "schema",
    "seconds", "duration", "timing",
}
# 键名命中这些片段的也不进 headline：它们是「在哪跑的」，不是「跑出了什么」。
# 不滤掉的话，报表第一屏会变成版本号与路径墙，真正的结论量被挤下去。
_META_HINTS = ("version", "root", "_dir", "dir_", "path", "file", "commit", "sha", "timestamp", "platform")


def _read_tail(path: Path, limit: int = 1500) -> str:
    """读日志尾部。超时时用：这时子进程已经不在，但日志已经落盘了。"""
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except Exception:
        return ""


def _looks_like_meta(key: str, value: Any) -> bool:
    k = key.lower()
    if any(h in k for h in _META_HINTS):
        return True
    # 布尔值不是「结论量」。`ok: True` 摆进关键量表只会挤掉真正的数。
    if isinstance(value, bool):
        return True
    # meta.* 描述的是「跑的是哪份数据」，不是「跑出了什么」
    if k.startswith("meta.") or ".meta." in k:
        return True
    # 同理：input.* 记录的是喂进去了什么（记录数、年份跨度、体长档数），
    # 把它们当关键量展示，等于把「我读了多少行」说成结论。
    if k.startswith("input.") or ".input." in k:
        return True
    if isinstance(value, str):
        if len(value) > 90:
            return True
        # 路径：别把 "G:\assess\..." 当成一条结论展示
        if ":/" in value or ":\\" in value:
            return True
    return False


def load_manifest() -> dict[str, Any]:
    return yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))


def entries() -> dict[str, dict[str, Any]]:
    m = load_manifest()
    return {e["model_id"]: e for e in m.get("models") or []}


def schedulable() -> list[str]:
    """能被自动调度的模型：排除 pool=manual/excluded。"""
    return [k for k, v in entries().items() if (v.get("pool") or "auto") == "auto" and v.get("kind") != "none"]


def _flatten(obj: Any, prefix: str = "", depth: int = 0, out: list[tuple[str, Any]] | None = None,
             max_depth: int = 2) -> list[tuple[str, Any]]:
    """把报告里能直接展示的标量摊平。只走两层，避免把嵌套表全倒出来。"""
    if out is None:
        out = []
    if depth > max_depth:
        return out
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in _META_KEYS or str(k).startswith("_"):
                continue
            path = f"{prefix}.{k}" if prefix else str(k)
            if isinstance(v, (dict, list)):
                _flatten(v, path, depth + 1, out, max_depth)
            elif isinstance(v, (int, float, str, bool)) and v is not None:
                out.append((path, v))
    elif isinstance(obj, list) and obj:
        # 列表只摊第一个元素。多物种 / 多迭代的报告是 list of dict，
        # 完全不进就等于「报告里明明有结果、页面上一片空」。取第一个并标出下标，
        # 剩下的留给原始报告，避免把上百个元素全倒出来。
        first = obj[0]
        if isinstance(first, dict):
            _flatten(first, f"{prefix}[0]", depth + 1, out, max_depth)
    return out


class ScriptAdapter(AssessmentAdapter):
    """按 registry/executables.yaml 的契约执行一个参考脚本。

    与手写 adapter 的区别只有一点：它不解释结果。`extract_results` 返回的是
    `result_kind = software_repro` + 原始报告，而不是 `quantities`。
    """

    adapter_version = "0.1.0"

    def __init__(self, workdir: str | Path, model_id: str) -> None:
        # 必须 resolve：脚本自己是按 cwd 解析相对路径的，而我们把 cwd 设成 run_dir。
        # 若 run_dir 还是相对路径（out/x/runs/y），脚本写出的路径会变成
        # run_dir/out/x/runs/y —— 文件确实写成功，但落在嵌套目录里，
        # 上面找报告就会「退出码 0 却说没有产物」。这个坑本轮踩过一次。
        super().__init__(Path(workdir).resolve())
        self.model_id = model_id
        ents = entries()
        if model_id not in ents:
            raise InputValidationError(f"{model_id} 不在 registry/executables.yaml 里，无法调度")
        self.spec = ents[model_id]
        if (self.spec.get("pool") or "auto") != "auto":
            raise InputValidationError(
                f"{model_id} 的 pool={self.spec.get('pool')}，不能自动调度：{self.spec.get('note') or ''}"
            )
        self.entry = ROOT / str(self.spec["entry"])
        self.report_name = self.spec.get("report")
        # 双入口：给了用户数据就走 entry_user，否则仍走 entry（跑包内示例）。
        # 两种入口的 arg_style 也常常不同，各自记一份。
        self._style: str | None = None
        # 这一轮到底喂的是用户数据还是包内示例。报表用什么口吻陈述结论
        # 全看这个标记，所以它必须在 run 里定死，不能在 extract 时再猜。
        self._user_input = False

    def run(self, data: Any, config: dict[str, Any] | None = None, **kwargs: Any):
        """带用户数据时切到 entry_user。

        为什么不在 __init__ 里决定：适配器是先构造、后拿 config 的。构造时
        还不知道这一轮有没有数据，只能等到 run。
        """
        cfg = config or {}
        de = self.spec.get("data_entry") or {}
        # 「这一轮有没有用户输入」的判定要覆盖三种形态：文件、目录、查询串/参数。
        # 少了最后一项，fishbase 这类「输入就是一个物种名」的模型永远走示例入口，
        # 跑完给你大西洋鳕的数据，而报告上一切正常。
        has_input = any(cfg.get(k) for k in ("input_csv", "input_dir", "input_query", "extra_args"))
        if has_input and de.get("script"):
            self.entry = (ROOT / str(de["script"])).resolve()
            self.report_name = de.get("report") or self.report_name
            self._style = de.get("arg_style")
            self._user_input = True
        return super().run(data, config, **kwargs)

    # ---------------- 环境 ----------------
    def preflight(self) -> dict[str, Any]:
        if not self.entry.exists():
            raise EnvironmentNotReady(f"入口脚本不存在: {self.entry}")

        if self.entry.suffix == ".R":
            rscript = self._rscript()
            if not rscript:
                raise EnvironmentNotReady("找不到 Rscript，检查 config/r_env.json 的 rscript 字段")
            return {"runner": rscript, "entry": str(self.entry), "exists": True}

        return {"runner": "python", "entry": str(self.entry), "exists": True}

    @staticmethod
    def _r_config() -> dict[str, Any]:
        cfg = ROOT / "config" / "r_env.json"
        if cfg.exists():
            try:
                return json.loads(cfg.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    @classmethod
    def _rscript(cls) -> str | None:
        p = cls._r_config().get("rscript")
        if p and Path(p).exists():
            return str(p)
        import shutil
        return shutil.which("Rscript")

    @classmethod
    def _utf8_locale(cls) -> str | None:
        """挑一个 R 认得的 UTF-8 locale，结果缓存。

        为什么要这一步：本机 R 启动时 LC_CTYPE 是 `C`（bash 里带进去的
        `C.UTF-8` 在 Windows 上设不进，R 会警告并退回 C）。在 C locale 下，
        R 把 UTF-8 源码里的中文当成 latin1 字节读进来，写 JSON 时再转一次
        UTF-8 —— 结果是 `脚本` 变成 `e884 9a...` 解码后的乱码，
        连 `B/Bmsy` 这种标签都会被截断成 `d8-f\\u0016\\u0007f5`。

        这一步只影响「字符串怎么解释」，不影响任何数值与算法。
        """
        if cls.__dict__.get("_utf8_checked"):
            return cls._utf8_locale_cache

        rscript = cls._rscript()
        cands = ["Chinese_China.utf8", "Chinese_China.65001", "en_US.UTF-8", "C.UTF-8"]
        found = None
        if rscript:
            probe = (
                "for (l in c('Chinese_China.utf8','Chinese_China.65001',"
                "'en_US.UTF-8','C.UTF-8')) {"
                " r <- suppressWarnings(try(Sys.setlocale('LC_CTYPE', l), silent=TRUE));"
                " if (!inherits(r,'try-error') && nzchar(r)) { cat(l); quit(save='no') } };"
                " cat('')"
            )
            try:
                out = subprocess.run([rscript, "-e", probe], capture_output=True, text=True,
                                     encoding="utf-8", errors="replace", timeout=90)
                got = (out.stdout or "").strip()
                if got in cands:
                    found = got
            except Exception:
                found = None
        type(cls)._utf8_locale_cache = found   # type: ignore[attr-defined]
        type(cls)._utf8_checked = True         # type: ignore[attr-defined]
        return found

    @classmethod
    def _env(cls) -> dict[str, str]:
        """显式把私有库与 UTF-8 locale 塞进子进程环境。

        为什么不靠脚本里的 `.libPaths()`：那 20 个参考脚本里，一部分写了、
        一部分没写（r4ss / rceattle 就没写），当初能跑是因为人手工在 R 会话里
        设过库路径。挪到自动调度后，「有的脚本能找到包、有的不能」会变成
        最难查的一类失败——报错是 `there is no package called 'r4ss'`，
        看起来像没装，其实是没找对库。用环境变量统一，比逐个改脚本稳。

        同理，locale 也不逐个脚本改：26 个脚本各加一行 `Sys.setlocale()`
        既啰嗦又容易漏，而且以后新加的脚本还会漏。在启动环境里定，
        所有 R 子进程一视同仁。
        """
        env = dict(os.environ)
        # 配置文件没写 r_libs 时退回 <root>/.rlib（core.r_env 的默认值）。
        # 原来只读配置文件，缺了就不设——新机器上会退化成「R 找得到、包找不到」。
        from core.r_env import resolve_rlib
        libs = cls._r_config().get("r_libs") or str(resolve_rlib())
        if libs:
            env["R_LIBS"] = str(libs)
            env["R_LIBS_USER"] = str(libs)
        # 参考脚本里的项目路径一律写 file.path(Sys.getenv("FAH_ROOT", ...), ...)，
        # 由这里注入真实根目录。否则脚本只能靠写死的 G:/assess 找 external/ 与 SS3/。
        env["FAH_ROOT"] = str(ROOT).replace("\\", "/")
        # 不让 R 去写用户级 library，避免装包时静默落到别处
        env.setdefault("R_LIBS_SITE", "")

        loc = cls._utf8_locale()
        if loc:
            # 三个都设：不同 R 版本读的变量不一样，只设一个是赌博
            for k in ("LC_ALL", "LC_CTYPE", "LANG"):
                env[k] = loc
        return env

    # ---------------- 输入 ----------------
    def validate_input(self, data: Any, config: dict[str, Any] | None = None) -> list[Issue]:
        issues: list[Issue] = []
        payload = data or {}
        cfg = config or {}
        de = self.spec.get("data_entry") or {}
        needs = [x for x in ((self.spec.get("data_input") or de.get("data_input") or [])) if x]
        # 「给了输入」有三种形态：文件、目录、以及参数形式送来的查询串
        # （fishbase 的 --species=）。只认前两种的话，query 类模型会被判成
        # 「没把数据交给它」而拒绝，尽管参数已经拼进 argv 了。
        given = bool(cfg.get("input_csv") or cfg.get("input_dir") or cfg.get("input_query")
                     or cfg.get("extra_args"))
        # manifest 里有 data_entry 的模型不是「只能跑示例」——它只是默认入口是示例。
        # 这类必须放行用户数据，否则刚接好的入口永远走不到。
        repro = bool(self.spec.get("repro_only")) and not (
            (self.spec.get("data_entry") or {}).get("script") and given)

        # repro_only 的脚本吃的是包内示例数据。用户数据塞进来只会被忽略，
        # 然后产出一份「跟你无关」的报告——这比报错危险得多。
        if repro and (payload or given):
            issues.append(Issue(
                rule_id="R01",
                severity="block",
                message=(
                    f"{self.model_id} 没有接用户数据的入口（只跑自带示例）。"
                    "它的报告证明的是「本库能跑这个模型」，不是「这个资源处于什么状态」。"
                ),
                location=str(self.spec.get("entry")),
            ))

        # 声明了 data_input 却不 repro_only，就必须真拿到数据。
        # 不查这一条，脚本会带着空输入跑起来，然后在模型内部报一个
        # 看起来像「模型有问题」的错——实际是上游没把数据交到它手上。
        if (not repro) and needs and not given:
            issues.append(Issue(
                rule_id="R03",
                severity="block",
                message=(f"{self.model_id} 需要用户数据（{'、'.join(needs)}），"
                         "但这一轮没有把数据交给它。"),
                location=str(self.spec.get("entry")),
            ))
        return issues

    # ---------------- 执行 ----------------
    def _argv(self, run_dir: Path, config: dict[str, Any]) -> list[str]:
        style = self._style or self.spec.get("arg_style") or "cwd"
        if self.entry.suffix == ".py":
            import sys
            base = [sys.executable, str(self.entry)]
        else:
            base = [self._rscript() or "Rscript", str(self.entry)]

        def tail_args() -> list[str]:
            """把 config['extra_args'] 接到最后。

            为什么要抽出来：原先只有 csv_plus_outdir 会拼这批参数，其余风格
            （outdir / prefix_outdir）直接丢掉。于是 fishbase 这种「位置参数只要
            输出目录、真正的输入是 --species=」的模型，参数永远送不到——
            脚本退回自己的默认值（Gadus morhua）照常跑完，报告上写着大西洋鳕，
            用户以为查的是自己要的那个种。
            只收标量，避免把 list/dict 拼进命令行。
            """
            extra = (config or {}).get("extra_args") or []
            return [str(a) for a in extra if isinstance(a, (str, int, float))]

        if style == "outdir":
            # 显式传绝对路径：脚本里对相对路径的处理各写各的，别赌
            base.append(str(run_dir))
        elif style == "csv_plus_outdir":
            # 形如 <输入.csv> <输出目录> [--key=value …]
            # 用户数据从 config['input_csv'] 来；额外开关走 config['extra_args']，
            # 由编排层按 manifest 的 data_input 组装（如 --index=<path>）。
            src = (config or {}).get("input_csv")
            if not src:
                raise InputValidationError(
                    f"{self.model_id} 需要一个输入 CSV（config['input_csv']）"
                )
            src_path = Path(str(src))
            if not src_path.is_absolute():
                src_path = (ROOT / src_path).resolve()
            if not src_path.exists():
                raise InputValidationError(f"{self.model_id} 的输入文件不存在: {src_path}")
            base.extend([str(src_path), str(run_dir)])

        elif style == "query_outdir":
            # 输入端不是文件而是查询串（物种名、stock id）：<q1> <q2> … <out_dir>
            qs = (config or {}).get("input_query") or []
            if isinstance(qs, str):
                qs = [qs]
            if not qs:
                raise InputValidationError(f"{self.model_id} 需要一个查询串（config['input_query']）")
            base.extend(str(q) for q in qs)
            base.append(str(run_dir))

        elif style == "prefix_outdir":
            # 形如 r4ss/ss3diags：<输入目录> <输出目录>。
            # 输入目录只能由调用方给，或退回 manifest 里的 default_input_dir
            # （通常是包自带的示例模型目录）——不能猜，猜错就是读错模型。
            src = (config or {}).get("input_dir") or self.spec.get("default_input_dir")
            if not src:
                raise InputValidationError(
                    f"{self.model_id} 需要一个输入目录（config['input_dir']），manifest 里也没给默认值"
                )
            src_path = Path(str(src))
            if not src_path.is_absolute():
                src_path = (ROOT / src_path).resolve()
            if not src_path.exists():
                raise InputValidationError(f"{self.model_id} 的输入目录不存在: {src_path}")
            base.extend([str(src_path), str(run_dir)])

        base.extend(tail_args())
        return base

    def _invoke(self, data: Any, config: dict[str, Any], run_dir: Path,
                timeout_s: float) -> tuple[int, list[str]]:
        argv = self._argv(Path(run_dir).resolve(), config or {})
        # cwd 型的脚本把报告写在当前目录，所以两种模式都让 cwd = run_dir
        started = time.monotonic()
        # 输出**落到文件**而不是管道。原因是一次真实的卡死：LBB 的脚本用 parallel
        # 起了 3 个 worker，worker 继承了父进程的 stdout 管道；父进程退出后管道
        # 仍有写端开着（worker 还活着），于是 capture_output=True 永远等不到 EOF，
        # 明明脚本 3 秒就报错退出了，这边却一直挂到超时才松手——报出来的还是
        # 「超过 N 秒未结束」，与真相（脚本已经失败）完全不符。
        # 落文件没有这个问题：子进程一退出，run 就返回。
        out_file = Path(run_dir) / "stdout.log"
        err_file = Path(run_dir) / "stderr.log"
        try:
            with out_file.open("w", encoding="utf-8", errors="replace") as fo, \
                 err_file.open("w", encoding="utf-8", errors="replace") as fe:
                proc = subprocess.run(
                    argv,
                    cwd=str(Path(run_dir).resolve()),
                    env=self._env(),
                    stdout=fo,
                    stderr=fe,
                    timeout=timeout_s,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
        except subprocess.TimeoutExpired as exc:
            raise ModelRunError(
                f"{self.model_id} 超过 {timeout_s:.0f} 秒未结束（脚本耗时随数据规模变化，"
                "不是偶发问题，故不重试）",
                detail={"argv": argv, "timeout_s": timeout_s,
                        "stdout_tail": _read_tail(out_file)},
            ) from exc
        except OSError as exc:
            raise EnvironmentNotReady(f"无法启动 {argv[0]}: {exc}") from exc

        stdout = out_file.read_text(encoding="utf-8", errors="replace") if out_file.exists() else ""
        stderr = err_file.read_text(encoding="utf-8", errors="replace") if err_file.exists() else ""
        out = stdout + (("\n[stderr]\n" + stderr) if stderr.strip() else "")
        out_file.write_text(out, encoding="utf-8", errors="replace")
        tail = out.splitlines()[-40:]

        if proc.returncode != 0:
            raise ModelRunError(
                f"{self.model_id} 以退出码 {proc.returncode} 结束",
                detail={"argv": argv, "duration_s": round(time.monotonic() - started, 2),
                        "tail": tail},
            )
        return proc.returncode, tail

    # ---------------- 取结果 ----------------
    def _find_report(self, run_dir: Path) -> Path | None:
        named = self.report_name
        if named and (run_dir / named).exists():
            return run_dir / named
        # 兜底：包名与模型 ID 不一致的情况（fishbase_fishlife → fishbase_report.json）
        hits = sorted(run_dir.glob("*_report.json"))
        return hits[0] if hits else None

    def extract_results(self, artifact: RunArtifact) -> dict[str, Any]:
        rp = self._find_report(artifact.run_dir)
        if rp is None:
            raise ModelRunError(
                f"E_OUTPUT_MISSING：{artifact.run_dir} 下没有找到报告 JSON。"
                "脚本退出码为 0 却没有产物，属于脚本自身缺陷，不是环境问题。",
                detail=artifact.to_dict(),
            )
        try:
            report = json.loads(rp.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ModelRunError(f"报告不是合法 JSON（{rp.name}）: {exc}") from exc

        # 结论量优先用驱动脚本自己声明的 headline：脚本作者知道哪些是结论、
        # 哪些是元信息，扁平化 + 关键词过滤只能猜（会把 stock / unit_in /
        # n_records 这类一起端上来）。没有声明才退回扁平化。
        raw_head = report.get("headline") if isinstance(report, dict) else None
        if isinstance(raw_head, list) and raw_head:
            headline = []
            for h in raw_head:
                if not isinstance(h, dict) or "value" not in h:
                    continue
                headline.append({
                    "name": h.get("label") or h.get("name") or "",
                    "name_zh": h.get("label_zh") or h.get("name_zh") or "",
                    "value": h.get("value"),
                    "lo": h.get("lo"),
                    "hi": h.get("hi"),
                    "unit": h.get("unit"),
                })
        else:
            # 没声明 headline 时的兜底。两条口径都是实测踩出来的：
            #   1) input.* / env.* / engine.* 说的是「这次跑了什么数据」，不是
            #      「跑出了什么」。lbb 的报告里 n_records/n_length_classes 排在
            #      最前面，扁平化后关键量第一条是「120.0 条记录」，而真正要看的
            #      B/Bmsy 被挤到第 7 条之后——用户看到的关键量全是元信息。
            #   2) 有 metrics/results/estimates 这类子树时只取它们，别和
            #      input 混在一张表里排序。
            prefer = ("metrics.", "results.", "estimates.", "values.",
                      "quantities.", "summary.")
            flat = [(p, v) for p, v in _flatten(report) if not _looks_like_meta(p, v)]
            picked = [pv for pv in flat if pv[0].lower().startswith(prefer)]
            headline = [{"label": p, "value": v} for p, v in (picked or flat)[:14]]

        # 脚本可以对自己的产出自评（usable / why_not）。像 rceattle、sporc 这种
        # 「跑得完，但这批数据分辨不出模型」的情况，通用检查看不出来——收敛了、
        # 参数没超范围，可 36 个 log_F 全贴在下界。只有脚本自己知道哪些数是顶在
        # 边界上的。它的自评与通用诊断取**与**（任一说不可用就不可用），不取或：
        # 两者守的是同一件事的不同侧面，一个说「跑得动」不代表另一个说「能引用」。
        self_verdict: dict[str, Any] = {}
        if isinstance(report, dict) and "usable" in report:
            self_verdict = {
                "usable": bool(report.get("usable")),
                "why_not": [str(x) for x in (report.get("why_not") or [])],
                # 脚本还可以说「能用，但有件事你得知道」。它与 why_not 的区别
                # 是致命与否：比如 nlminb 收敛码 1（末期 Hessian 秩亏）——
                # 点估计照用，标准误不能用。以前这类话只打到控制台，报告里
                # 没有字段可放，于是「能用」就等于「没有任何保留」，太过干净。
                "notes": [str(x) for x in (report.get("warnings") or [])],
            }

        user_data = bool(self._user_input)
        # 默认：吃了用户数据 = 资源评估。但有模型天然不是这一档（rpath 是生态
        # 系统质量平衡，没有 B/Bmsy、没有时间维度），它自己的 data_entry 里
        # 声明的 result_kind 优先——否则报表会把「生态系统总生物量」标成资源量。
        declared_kind = (self.spec.get("data_entry") or {}).get("result_kind")
        return {
            "status": "ok",
            "model_id": self.model_id,
            # 这个字段决定了报表能说什么。software_repro 只能陈述「跑通了、这些是它
            # 自己示例数据上的产出」，不能翻译成「你的资源处于 X 状态」。
            # 真正喂了用户数据（entry_user）才允许说成 stock_assessment。
            "result_kind": (declared_kind if (user_data and declared_kind)
                            else "stock_assessment" if (user_data or not self.spec.get("repro_only"))
                            else "software_repro"),
            "report_file": rp.name,
            "report": report,
            "headline": headline,
            "self_verdict": self_verdict,
            "provenance": {
                "adapter": f"script_adapter/{self.adapter_version}",
                # 记实际跑的那个入口，不是默认入口：双入口模型上，
                # 「跑的是示例脚本还是用户数据脚本」是事后核对的第一件事。
                "entry": str(getattr(self, "entry", self.spec.get("entry"))),
                "arg_style": self._style or self.spec.get("arg_style"),
                "data_input": self.spec.get("data_input") or [],
                "user_data": user_data,
                "elapsed_s": round(artifact.duration_s, 2),
                "trace_id": artifact.trace_id,
                "run_dir": str(artifact.run_dir),
            },
        }

    def diagnose(self, artifact: RunArtifact) -> dict[str, Any]:
        rp = self._find_report(artifact.run_dir)
        checks: list[dict[str, Any]] = [
            {"check": "process_exit_zero", "passed": artifact.exit_code == 0},
            {"check": "report_written", "passed": rp is not None},
        ]
        if rp is not None:
            try:
                json.loads(rp.read_text(encoding="utf-8"))
                checks.append({"check": "report_valid_json", "passed": True})
            except json.JSONDecodeError:
                checks.append({"check": "report_valid_json", "passed": False})

        return {
            "model_id": self.model_id,
            "checks": checks,
            "all_passed": all(c["passed"] for c in checks),
            # 明确写出「诊断通过 ≠ 结论可用」。跑通脚本只说明工程链路通。
            "scope": ("software_repro_only"
                      if (self.spec.get("repro_only") and not self._user_input)
                      else "assessment"),
        }
