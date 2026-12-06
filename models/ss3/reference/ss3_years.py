"""把 SS3 模板的年份窗口整体搬到另一段年份上。

为什么需要这个
--------------
SS3 的年份不是集中管理的。同一批年份散落在四个文件的十余个字段里，语义各不相同：

- data.ss       StartYr / EndYr，以及每个观测段数据行的首列年份
- control.ss    time-vary block 的起止年（示例里是 styr-1）、recdev 起止年、
                last_yr_fullbias_adj_in_MPD
- forecast.ss   Bmark_years 的 10 个字段（bio/selex/relF/recr_dist/SRparm 各一对）
- starter.ss    minyr_sdreport / maxyr_sdreport

只改 data.ss 的 StartYr/EndYr 会让 control 里的 block 边界落在 styr 之前，
SS3 会先 warning 再 fatal（"Block ends before it starts"）；只做全文数字替换
则会误伤参数值。所以必须按字段语义逐处改，改完用 -999 之外的真实数据行数核对。

为什么不做「年份重映射」
------------------------
另一种思路是保留模板年份、把用户数据映到 1971..2001 上。这样能让时间序列
长度不同也能跑，但输出里的年份是假年份，报告会写"2001 年 B/Bmsy=..."而用户
的数据其实到 2023 年。宁可改窗口，也不伪造年份。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

# data.ss 里以年份开头的观测段，从段首注释定位到下一个 #_ 段标记
# 顺序即文件顺序，段之间不能交叉
_DATA_SECTIONS = (
    ("catch", "#_Catch data:"),
    ("index", "#_CPUE_and_surveyabundance_and_index_observations"),
    ("length_comp", "#_mintailcomp: upper and lower distribution for females"),
    ("age_comp", None),  # 第二个 mintailcomp 段，靠序号区分
)


@dataclass(frozen=True)
class YearWindow:
    start: int
    end: int

    @property
    def n_years(self) -> int:
        return self.end - self.start + 1

    def shift_from(self, other: "YearWindow") -> int:
        return self.start - other.start


def read_window(model_dir: Path | str) -> YearWindow:
    """从 data.ss 前两行读出年份窗口。"""
    lines = Path(model_dir, "data.ss").read_text(encoding="utf-8", errors="replace").split("\n")
    start = end = None
    for ln in lines[:40]:
        body = ln.split("#")[0].strip()
        if start is None and re.fullmatch(r"-?\d{4}", body):
            start = int(body)
        elif start is not None and end is None and re.fullmatch(r"-?\d{4}", body):
            end = int(body)
            break
    if start is None or end is None:
        raise ValueError(f"无法从 {model_dir}/data.ss 读出 StartYr/EndYr")
    return YearWindow(start, end)


def _split_comment(line: str) -> tuple[str, str]:
    """把 '1971 1 1 0 0.01' 与尾部注释分开；保留原样的注释。"""
    if "#" in line:
        head, _, tail = line.partition("#")
        return head, "#" + tail
    return line, ""


def _bmark_data_lines(lines: list[str]) -> set[int]:
    """定位 forecast.ss 里 Bmark_years 注释行下面那行纯年份。"""
    hold: set[int] = set()
    for i, ln in enumerate(lines):
        if "Bmark_years:" not in ln:
            continue
        j = i + 1
        while j < len(lines) and (not lines[j].strip() or lines[j].lstrip().startswith("#")):
            j += 1
        if j < len(lines):
            hold.add(j)
    return hold


def _remap_year_fields(line: str, old: YearWindow, new: YearWindow) -> str:
    """把数据行**行首的年份列**按 old→new 平移。

    只改第一列，且只在该列是四位年份、落在 old 窗口内时才改。

    为什么不能「把整行落在窗口内的四位数都换」——这是本模块踩过的最贵的坑：
    simple 模板的渔获序列里有一条 `1975 1 1 2000 0.01`，其中 2000 是**渔获量**，
    不是年份。按数值范围替换会把它改成 2019，模型照样收敛，只是结果对了 1.5e-4
    的偏差——不拿 echoinput.sso 逐行比根本看不出来。

    结论：数据文件里「四位数且落在年份区间」不等于年份。定位必须靠位置和语义，
    不能靠取值范围。
    """
    head, comment = _split_comment(line)
    lead_len = len(head) - len(head.lstrip())
    body = head.strip()
    if not body:
        return line
    parts = body.split(None, 1)
    first = parts[0]
    if not re.fullmatch(r"-?\d{4}", first):
        return line
    val = int(first)
    if val <= 0 or not (old.start <= val <= old.end):
        return line
    rest = (" " + parts[1].rstrip()) if len(parts) > 1 else ""
    trail = " " if head.endswith((" ", "\t")) else ""
    return f"{head[:lead_len]}{new.start + (val - old.start)}{rest}{trail}{comment}"


def retarget(
    model_dir: Path | str,
    new: YearWindow,
    dest: Path | str,
    *,
    retime_data: bool = True,
) -> dict[str, int]:
    """把 model_dir 的配置文件改写成新的年份窗口，写到 dest。

    retime_data
        True  同时平移 data.ss 里的观测行（要求新旧跨度相等）。适用于
              「只想换个年份标签、数据不动」的对照实验。
        False 只改 data.ss 的 StartYr/EndYr，观测行原样保留。适用于「观测
              数据会被整段替换」的真实流程——模板的观测值本来就要被用户
              数据覆盖，平移它们没有意义，反而会因为跨度不同而丢行。

    返回每个文件被改动的行数，便于核对（改了 0 行往往说明定位失败）。
    """
    import shutil

    src = Path(model_dir)
    dst = Path(dest)
    dst.mkdir(parents=True, exist_ok=True)
    old = read_window(src)
    if retime_data and old.n_years != new.n_years:
        raise ValueError(
            f"模板跨度 {old.n_years} 年，目标跨度 {new.n_years} 年。"
            "retime_data=True 只搬窗口不改跨度；跨度不同请用 retime_data=False，"
            "让观测行由调用方整段替换。"
        )
    counts: dict[str, int] = {}
    for name in ("data.ss", "control.ss", "starter.ss", "forecast.ss"):
        text = src.joinpath(name).read_text(encoding="utf-8", errors="replace")
        lines_in = text.split("\n")
        # Bmark_years 下面那行是「整行绝对年份」，交给 _fix_semantic_years 按对
        # 处理。先让它过 _remap_year_fields 只会平移行首那一个值，把 2001 推到
        # 2037；后面再想夹回窗口，就分不清「模板本来写的未来年」和「映射溢出
        # 的年」了——保留原始值才能一次算对。
        hold = _bmark_data_lines(lines_in) if name == "forecast.ss" else set()
        out: list[str] = []
        changed = 0
        for idx, ln in enumerate(lines_in):
            if name == "data.ss" and not retime_data and idx > 20:
                # 只看头部两行年份，观测段交给 ss3_data
                out.append(ln)
                continue
            if idx in hold:
                out.append(ln)
                continue
            new_ln = _remap_year_fields(ln, old, new)
            if new_ln != ln:
                changed += 1
            out.append(new_ln)
        dst.joinpath(name).write_text("\n".join(out), encoding="utf-8")
        counts[name] = changed

    if not retime_data:
        # 头部两行单独确认（前 20 行里第一个/第二个纯年份行）
        dpath = dst / "data.ss"
        lines = dpath.read_text(encoding="utf-8", errors="replace").split("\n")
        done = 0
        for i in range(min(20, len(lines))):
            body = lines[i].split("#")[0].strip()
            if re.fullmatch(r"-?\d{4}", body):
                lines[i] = lines[i].replace(body, str(new.start if done == 0 else new.end), 1)
                done += 1
                if done == 2:
                    break
        dpath.write_text("\n".join(lines), encoding="utf-8")
        counts["data.ss"] = done

    _fix_semantic_years(dst, old, new)
    return counts


def _fix_semantic_years(dst: Path, old: YearWindow, new: YearWindow) -> None:
    """处理「不在旧窗口内、但语义上是年份」的字段。

    这类字段是年份同步最阴的部分：它们的数值看起来像无关参数，实际是
    `styr-1`、`endyr+1` 这种相对年份。示例模板里正好落到窗口外一步，
    所以「窗口内平移」的规则抓不到，而 SS3 只在 warning.sso 里提一句，
    主控台仍然一路跑到收敛——结果差 1e-4，不查数字根本发现不了。

    已确认的字段（simple 模板，v3.30.26）：
      control.ss   block 边界            = styr-1
      control.ss   _last_yr_fullbias...  = endyr
      control.ss   _end_yr_for_ramp      = endyr+1
      control.ss   F ballpark year       = -endyr
      forecast.ss  Rebuilder Yinit       = endyr+1
      starter.ss   minyr/maxyr_sdreport  = styr-2 / endyr+10
    """
    # ---- control.ss ----
    ctl = dst / "control.ss"
    lines = ctl.read_text(encoding="utf-8", errors="replace").split("\n")
    for i, ln in enumerate(lines):
        # block 边界
        if "begin and end years of blocks" in ln:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if re.fullmatch(r"\s*(-?\d{4}\s*)+", lines[j]):
                nums = [int(x) for x in lines[j].split()]
                shifted = [
                    new.start - 1 if v == old.start - 1
                    else new.start + (v - old.start) if old.start <= v <= old.end
                    else v
                    for v in nums
                ]
                lines[j] = " ".join(str(v) for v in shifted)
            continue
        head, comment = _split_comment(ln)
        body = head.strip()
        if not re.fullmatch(r"-?\d{4}", body):
            continue
        val = int(body)
        newval: int | None = None
        tag = comment.lower()
        if "_end_yr_for_ramp" in tag:
            newval = new.end + 1
        elif "_last_yr_fullbias_adj" in tag:
            newval = new.end
        elif "f ballpark year" in tag and val < 0:
            newval = -new.end
        if newval is not None and newval != val:
            lines[i] = f"{newval} #" + ln.split("#", 1)[1] if "#" in ln else str(newval)

        # recdev 主段必须**覆盖整个窗口**，不能跟着平移。
        # 模板 31 年（1971–2001）、用户 39 年（1979–2017）时，平移给的是
        # 1979–2009：后 8 年被当成「补充量没有偏离」——SS3 不报错、照样收敛，
        # 但那 8 年的补充量是替用户假设成完美的，比不跑更糟。
        # 所以这两行直接锚到窗口两端，而不是 old+偏移。
        if "first year of main recr_devs" in tag:
            lines[i] = (f"{new.start} # first year of main recr_devs; "
                        "early devs can precede this era")
        elif "last year of main recr_devs" in tag:
            lines[i] = (f"{new.end} # last year of main recr_devs; "
                        "forecast devs start in following year")
    ctl.write_text("\n".join(lines), encoding="utf-8")

    # ---- forecast.ss ----
    fc = dst / "forecast.ss"
    lines = fc.read_text(encoding="utf-8", errors="replace").split("\n")
    for i, ln in enumerate(lines):
        if "Rebuilder" in ln and "year for current age structure" in ln:
            head, _ = _split_comment(ln)
            if re.fullmatch(r"\s*-?\d{4}\s*", head):
                lines[i] = f"{new.end + 1} #" + ln.split("#", 1)[1]
        # Bmark_years 的下一行是 10 个年份（bio/selex/relF/recr_dist/SRparm 各一对），
        # 整行都是年份，行首规则只改第一个，剩下 9 个要在这里补。
        #
        # 逐个映射后必须夹回新窗口：模板 1971–2001 搬到 2007–2020 时，按 start
        # 偏移会把 2001 推成 2037，比窗口末端还晚 17 年。旧写法只在「落在旧窗口
        # 内」时平移，溢出值原样留着 —— SS3 自检读到就会 fatal，而报错文本只说
        # 「Bmark_years 含窗口外年份」，看上去像模板写死了未来年，其实是映射推出去
        # 的。夹回窗口后每对 (beg, end) 若倒挂就把 beg 收到 end（退化成单年合法）。
        if "Bmark_years:" in ln:
            j = i + 1
            while j < len(lines) and (not lines[j].strip() or lines[j].lstrip().startswith("#")):
                j += 1
            toks = lines[j].split("#")[0].split()
            if len(toks) >= 8 and all(re.fullmatch(r"-?\d+", t) for t in toks):
                fixed: list[str] = []
                for t in toks:
                    v = int(t)
                    if v <= 0:
                        fixed.append(t)  # 0 / -n 是相对 endyr，与窗口无关
                        continue
                    mapped = new.start + (v - old.start)
                    fixed.append(str(max(new.start, min(new.end, mapped))))
                for p in range(0, len(fixed) - 1, 2):
                    if int(fixed[p]) > int(fixed[p + 1]):
                        fixed[p] = fixed[p + 1]
                comment = ("#" + lines[j].split("#", 1)[1]) if "#" in lines[j] else ""
                lines[j] = " " + " ".join(fixed) + (" " + comment if comment else "")
    fc.write_text("\n".join(lines), encoding="utf-8")

    # ---- starter.ss 的 sdreport 年份 ----
    # 必须保持与原模板相同的「相对偏移」，不能图省事改成 -1/-1。
    # 实测：把 2011（endyr+10）改成 -1（endyr+1）后，参考点出现 1e-4 量级差异
    # ——不是随机噪声（同配置重跑是逐位相同的），而是 sdreport 的年份范围真的
    # 影响了派生量的计算窗口。改配置时「看起来等价」不等于等价，必须对着数字核。
    st = dst / "starter.ss"
    lines = st.read_text(encoding="utf-8", errors="replace").split("\n")
    for i, ln in enumerate(lines):
        if "_minyr_sdreport" in ln:
            body = ln.split("#")[0].strip()
            try:
                old_y = int(float(body))
            except ValueError:
                old_y = None
            new_y = (new.start - (old.start - old_y)) if old_y is not None and old_y > 0 else -1
            lines[i] = f"{new_y} #_minyr_sdreport: min year for sdreport outputs ({new_y})"
        elif "_maxyr_sdreport" in ln:
            body = ln.split("#")[0].strip()
            try:
                old_y = int(float(body))
            except ValueError:
                old_y = None
            new_y = (new.end + (old_y - old.end)) if old_y is not None and old_y > 0 else -1
            lines[i] = f"{new_y} #_maxyr_sdreport: max year for sdreport outputs ({new_y})"
    st.write_text("\n".join(lines), encoding="utf-8")


def audit(model_dir: Path | str, window: YearWindow) -> list[str]:
    """核对四个文件里的年份是否都落在 expected 窗口（或允许的相对值）。"""
    problems: list[str] = []
    d = Path(model_dir)
    got = read_window(d)
    if got != window:
        problems.append(f"data.ss 窗口是 {got}，期望 {window}")

    # control.ss：recdev 起止必须在窗口内
    ctl = d.joinpath("control.ss").read_text(encoding="utf-8", errors="replace").split("\n")
    for i, ln in enumerate(ctl):
        if "first year of main recr_devs" in ln:
            y = int(ln.split()[0])
            if y != window.start:
                problems.append(f"control.ss recdev 起始年 {y} != {window.start}")
        elif "last year of main recr_devs" in ln:
            y = int(ln.split()[0])
            if y != window.end:
                problems.append(f"control.ss recdev 结束年 {y} != {window.end}")

    # forecast.ss：Bmark_years 的绝对年必须在窗口内
    fc = d.joinpath("forecast.ss").read_text(encoding="utf-8", errors="replace").split("\n")
    for i, ln in enumerate(fc):
        if "Bmark_years:" in ln:
            body = fc[i + 1].split("#")[0].split()
            for tok in body:
                v = int(float(tok))
                if v > 0 and not (window.start <= v <= window.end):
                    problems.append(f"forecast.ss Bmark_years 含窗口外年份 {v}")
            break

    # block 边界必须 ≥ styr-1
    for i, ln in enumerate(ctl):
        if "begin and end years of blocks" in ln:
            j = i + 1
            while j < len(ctl) and not ctl[j].strip():
                j += 1
            nums = [int(x) for x in ctl[j].split()]
            if nums and min(nums) < window.start - 1:
                problems.append(f"control.ss block 边界 {nums} 落在 styr-1 之前")
            break
    return problems
