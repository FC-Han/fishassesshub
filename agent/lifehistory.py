# -*- coding: utf-8 -*-
"""按物种名从 FishBase 取生活史参数——只在用户自己的表推不出来时兜底。

为什么要有这一层：
  ss3 与 sporc 的生物学参数（Linf、K、M、体重-体长）是**输入**，模型不估它们。
  此前这两条链路一律用模板鱼或写死的默认值（Linf=60 / K=0.25 / M=0.2），
  等于「拿别人的鱼跑你的渔获」。后果很具体：SPoRC 直接 singular convergence，
  SS3 的 SSB 掉到起始值的 7e-8、60 个参数里 15 个贴界——错在生物学假设，
  不在数据格式，也不在程序。

  而物种名是用户一句话就能给的（"这是大西洋鳕"），FishBase 里有现成的
  Loo/K/Lmax/体长-体重关系。这条信息本来就在，只是没接进来。

纪律（这一层最容易变成「编一个数让模型跑通」）：
  - **顺序是：用户表里的数据 > FishBase > 不填**。表里能推的（Lmax→Linf、
    tmax→M）优先用，FishBase 只补那些推不出来的。用户自己的表比他更近，
    FishBase 是别的海区、别的年份的鱼。
  - **FishBase 是二次汇编，适合做先验，不适合当真值**。它的 M 常常是空的，
    我们用 tmax 或 K 推出来的 M 只是「跨类群关系的产物」，所以每一条都
    标出是原值还是推的，并写明 rfishbase 版本与查询日期——FishBase 会随
    版本改数，不写版本的话半年后没人能复现。
  - **查不到就不填**，让模型自己报缺参数。不要拿「常见值」顶上。
  - 网络查询冷启动要几分钟（rfishbase 5.x 首次要下行整份 FishBase 快照建
    duckdb，本机实测 276s，首次 1006s），所以查到的原样 JSON 落盘缓存。
    同一物种第二次读缓存是毫秒级——否则每跑一次 ss3 都等五分钟。

三个来源，按顺序取，第一个给出值的就是它：
  1. **本地表** data/fishbase/（tools/import_fishbase.py 从 FishBase 导出裁剪而来）
     —— 毫秒级、可离线、可追溯，是默认来源。
  2. 缓存 out/fishbase_cache/<slug>.json（rfishbase 查询结果原样落盘）。
  3. 网络（rfishbase，冷启动几分钟，仅在本地表查不到时用）。

本地表为什么给「中位数 + 区间」而不是一个数
------------------------------------------
同一物种在 FishBase 里常有多条生长参数，来自不同海区、不同年份：
阿拉斯加鳕（SpecCode 318）有 28 条，L∞ 从 52.2 到 127 cm、M 从 0.25 到 0.6。
取第一条等于让 CSV 的行序决定参数（换一份导出顺序就变，不可复现）；取平均
会造出一条不存在的鱼（52 和 127 平均出来的 90 既不属于白令海也不属于阿拉斯加湾）。
所以取**最接近 L∞ 中位数的那条真实记录**作为代表，并把 n 与 min–max 一并带出来
——报告的读者能看到「这个数是从 28 条里挑的中间那条」，而不是一个孤零零的值。

缓存位置：out/fishbase_cache/<slug>.json（out/ 不进仓库）。
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CACHE_DIR = ROOT / "out" / "fishbase_cache"
TABLES_DIR = ROOT / "data" / "fishbase"

# Hoenig (1983)：ln M = 1.46 − 1.01·ln tmax。这里写成 M = 4.3 / tmax 的等价形式，
# 与 defaults.py 里交叉校验用的那条是同一个式子。
_HOENIG_A, _HOENIG_B = 1.46, -1.01

# Then, Hoenig & Hall (2015)：跨类群 M/K 中位数约 1.5。只在连 tmax 都没有时用。
_MK_MEDIAN = 1.5


@dataclass
class Lookup:
    """一次 FishBase 查询的可用部分。字段为空就是没有，不做任何填充。"""

    species: str
    validated: str | None = None
    linf_cm: float | None = None
    k: float | None = None
    m: float | None = None
    m_basis: str = ""
    tmax: float | None = None
    lmax_cm: float | None = None
    lw_a: float | None = None
    lw_b: float | None = None
    lm_cm: float | None = None
    rfishbase: str = ""
    queried_at: str = ""
    cache_file: str = ""
    # 以下四项只有「本地表」来源才填：同一物种有多少条生长参数记录、
    # 代表记录的出处与海区、以及各参数的跨文献区间。区间不是误差棒，
    # 是「同一物种不同文献差这么多」——写进报告比单个中位数诚实。
    via: str = ""
    n_records: int = 0
    linf_range: tuple[float, float] | None = None
    k_range: tuple[float, float] | None = None
    locality: str = ""
    ref_no: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def source(self) -> str:
        """出处一句话。版本与日期都在里面，便于报告里直接引用。"""
        bits = ["FishBase"]
        if self.via == "table":
            bits.append("本地表 data/fishbase")
            if self.queried_at:
                bits.append(f"导入于 {self.queried_at[:10]}")
        else:
            if self.rfishbase:
                bits.append(f"rfishbase {self.rfishbase}")
            if self.queried_at:
                bits.append(f"查询于 {self.queried_at[:10]}")
        return "，".join(bits)

    @property
    def prior_note(self) -> str:
        """给报告用的一句：这个数是先验，不是本数据源的实测。

        为什么单独写一句：FishBase 的 L∞ 可能来自 1974 年白令海的另一个种群。
        当成「实测」写进报告，等于把别人的鱼算成你的鱼。
        """
        if not self.n_records:
            return "来自 FishBase 的先验值，不是本数据源的实测"
        rng = ""
        if self.linf_range:
            rng = f"，L∞ 跨文献 {self.linf_range[0]:g}–{self.linf_range[1]:g} cm"
        warn = ""
        if self.extra.get("lmax_conflict"):
            warn = (f"。注意中位数低于该物种的最大记录体长 {self.lmax_cm:g} cm，"
                    "说明记录里含小体型种群，先核对海区")
        return (f"来自 FishBase 的**先验**（{self.n_records} 条生长参数记录"
                f"、{self.extra.get('n_refs') or '—'} 篇文献{rng}，"
                f"取最接近中位数的那条，Ref {self.ref_no or '—'}）{warn}。"
                "这不是本数据源的实测值，与你的数据冲突时以数据为准")

    @property
    def any(self) -> bool:
        return any(v is not None for v in (self.linf_cm, self.k, self.m, self.lw_a, self.lw_b))

    def to_dict(self) -> dict[str, Any]:
        return {
            "species": self.species, "validated": self.validated,
            "linf_cm": self.linf_cm, "k": self.k, "m": self.m,
            "m_basis": self.m_basis, "tmax": self.tmax, "lmax_cm": self.lmax_cm,
            "lw_a": self.lw_a, "lw_b": self.lw_b, "lm_cm": self.lm_cm,
            "source": self.source, "queried_at": self.queried_at,
        }


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def slug(species: str) -> str:
    """文件名用的小写短名。物种名里除了字母数字都是分隔符。"""
    s = re.sub(r"[^0-9A-Za-z]+", "_", (species or "").strip().lower()).strip("_")
    return s or "unknown"


def cache_path(species: str) -> Path:
    return CACHE_DIR / f"{slug(species)}.json"


def _first_popgrowth(block: dict[str, Any]) -> dict[str, Any]:
    """popgrowth 是个列表，每条是一份文献的生长参数。取第一条有 Loo 的。

    为什么不取平均：不同文献的 Loo 可能差一倍（不同海区、不同年份），
    平均出来的是一个不存在的鱼。取第一条并写明它是哪条——用户要复核
    能顺着 Locality 找回去。FishBase 自己也是按这个顺序给的。
    """
    pg = block.get("popgrowth") or []
    if isinstance(pg, dict):
        pg = [pg]
    for row in pg:
        if isinstance(row, dict) and _num(row.get("Loo")):
            return row
    return {}


def _first_length_weight(block: dict[str, Any]) -> dict[str, Any]:
    lw = block.get("length_weight") or {}
    top = lw.get("top3") if isinstance(lw, dict) else None
    if isinstance(top, list):
        for row in top:
            if isinstance(row, dict) and _num(row.get("a")) and _num(row.get("b")):
                return row
    return {}


# --------------------------------------------------------------------------- #
# 来源 1：本地 FishBase 表（data/fishbase/）
# --------------------------------------------------------------------------- #

_TABLES: dict[str, Any] = {}


def _read_table(name: str) -> list[dict[str, str]]:
    p = TABLES_DIR / name
    if not p.is_file():
        return []
    with p.open("r", encoding="utf-8", errors="replace", newline="") as f:
        return [{k.lower(): v for k, v in row.items()} for row in csv.DictReader(f)]


def _tables() -> dict[str, Any]:
    """一次载入、模块内复用。三张表合计约 4.8 MB，实测首次 0.6s，之后 0。

    用 mtime 做失效判断：开发时改了 data/fishbase 下的表，下一次调用就能看到，
    不用重启进程——否则「改表没反应」会浪费一堆时间在怀疑代码上。
    """
    mt = tuple((TABLES_DIR / f"{n}.csv").stat().st_mtime if (TABLES_DIR / f"{n}.csv").is_file() else 0
               for n in ("species", "popgrowth", "maturity"))
    if _TABLES.get("_mt") == mt and mt[0]:
        return _TABLES

    species = _read_table("species.csv")
    by_code: dict[str, dict[str, str]] = {r.get("speccode", ""): r for r in species}
    by_name: dict[tuple[str, str], str] = {}
    by_common: dict[str, list[str]] = {}
    by_genus: dict[str, list[str]] = {}
    for r in species:
        code = r.get("speccode", "")
        g, s = (r.get("genus") or "").lower(), (r.get("species") or "").lower()
        if g and s:
            by_name[(g, s)] = code
            by_genus.setdefault(g, []).append(code)
        fb = (r.get("fbname") or "").strip().lower()
        if fb and fb != "na":
            by_common.setdefault(fb, []).append(code)

    pg: dict[str, list[dict[str, str]]] = {}
    for r in _read_table("popgrowth.csv"):
        pg.setdefault(r.get("speccode", ""), []).append(r)
    mt_rows: dict[str, list[dict[str, str]]] = {}
    for r in _read_table("maturity.csv"):
        mt_rows.setdefault(r.get("speccode", ""), []).append(r)

    meta = {}
    mp = TABLES_DIR / "meta.json"
    if mp.is_file():
        try:
            meta = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            meta = {}

    _TABLES.clear()
    _TABLES.update({
        "_mt": mt, "by_code": by_code, "by_name": by_name,
        "by_common": by_common, "by_genus": by_genus,
        "popgrowth": pg, "maturity": mt_rows,
        "imported_at": str(meta.get("imported_at") or ""),
    })
    return _TABLES


def _resolve(name: str) -> str | None:
    """学名或俗名 → SpecCode。找不到返回 None（不猜近缘种）。"""
    t = _tables()
    if not t.get("by_name"):
        return None
    raw = (name or "").strip()
    if not raw:
        return None
    # 「Gadus chalcogrammus」「gadus chalcogrammus」
    parts = re.split(r"[\s_]+", raw)
    if len(parts) >= 2:
        g, s = parts[0].lower(), parts[1].lower()
        if g.endswith("."):
            # 属名缩写「G. chalcogrammus」：只在首字母命中的属唯一时才认，
            # 命中多个就直接放弃——猜错属等于把另一个物种的参数给了用户。
            hits = [c for gg, codes in t["by_genus"].items() if gg.startswith(g[0])
                    for c in codes if t["by_code"].get(c, {}).get("species", "").lower() == s]
            return hits[0] if len(hits) == 1 else None
        code = t["by_name"].get((g, s))
        if code:
            return code
    # 俗名（"Alaska pollock"）：唯一命中才认
    hits = t["by_common"].get(raw.lower()) or []
    return hits[0] if len(hits) == 1 else None


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    if not n:
        return float("nan")
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


def from_tables(name: str) -> Lookup | None:
    """从本地表取先验。查不到返回 None——不拿同属其他种顶上。"""
    code = _resolve(name)
    if not code:
        return None
    t = _tables()
    sp = t["by_code"].get(code) or {}
    rows = t["popgrowth"].get(code) or []

    loo_rows = [r for r in rows if _num(r.get("loo"))]
    loo_vals = [_num(r["loo"]) for r in loo_rows]

    # 两级中位数：**先按文献去重，再跨文献取中位**。
    #
    # 为什么不直接对全部记录取中位数：一篇文献常把一个种群的多个子群体各列一条。
    # 阿拉斯加鳕的 28 条里有 14 条来自同一篇（Ref 97162）的阿留申群岛分组，
    # 单级中位数会被这一篇拉低到 66 cm——而该物种最大记录体长是 91 cm，
    # L∞ 不可能小于它。按文献先各出一条，8 篇文献的中位数是 71 cm，
    # 与 FishBase 主推的阿拉斯加鳕 L∞（约 78 cm）同一量级。
    groups: dict[str, list[float]] = {}
    for r in loo_rows:
        groups.setdefault(str(r.get("popgrowthref") or "—"), []).append(_num(r["loo"]))
    ref_meds = [_median(v) for v in groups.values() if v]
    med = _median(ref_meds) if ref_meds else None

    # 代表记录 = 最接近中位数的那条真实记录。
    # 不取第一条（行序决定参数，不可复现），不取平均（造出不存在的鱼）。
    rep: dict[str, str] = {}
    if loo_rows and med is not None:
        rep = min(loo_rows, key=lambda r: (abs(_num(r["loo"]) - med), _num(r["loo"])))

    k_vals = [_num(r.get("k")) for r in rows if _num(r.get("k"))]
    m_vals = [_num(r.get("m")) for r in rows if _num(r.get("m"))]
    tmax = _num(rep.get("tmax")) if rep else None
    if tmax is None:
        tx = [_num(r.get("tmax")) for r in rows if _num(r.get("tmax"))]
        tmax = _median(tx) if tx else None

    m = _num(rep.get("m")) if rep else None
    m_basis = ""
    if m is not None:
        m_basis = f"FishBase popgrowth 原始值（Ref {rep.get('popgrowthref') or '—'}）"
    elif m_vals:
        # 代表记录没给 M，但同一物种别的记录给了。用这些原值的中位数，
        # 不要跳过它们直接用 tmax 推——原值比「按寿命反推」可靠一档。
        m = round(_median(m_vals), 3)
        m_basis = f"FishBase popgrowth 原始值（同一物种 {len(m_vals)} 条记录的 M 中位数）"
    elif tmax and tmax > 0:
        m = round(math.exp(_HOENIG_A + _HOENIG_B * math.log(tmax)), 3)
        m_basis = f"FishBase 没给 M，由 tmax={tmax:g} 按 Hoenig 1983 推"
    elif k_vals:
        m = round(_median(k_vals) * _MK_MEDIAN, 3)
        m_basis = f"FishBase 没给 M 与 tmax，由 K 中位数乘 M/K={_MK_MEDIAN} 推"

    # 体长成熟：popgrowth 的 Lm 优先（与生长参数同文献），否则 maturity 表的中位数
    lm = _num(rep.get("lm")) if rep else None
    if lm is None:
        lm_vals = [_num(r.get("lm")) for r in (t["maturity"].get(code) or []) if _num(r.get("lm"))]
        lm = _median(lm_vals) if lm_vals else None
    # 表里的长度是 float32 存出来的（63.79500007629395），不 round 会把二进制
    # 噪声一路带进报告，看起来像很精确的实测值。
    lm = round(lm, 2) if lm is not None else None

    # 体重-体长：W∞ 与 b 在同一记录里才用；a 由 W∞/L∞^b 反解，并标明是反解的。
    lw_a = lw_b = None
    if rep:
        winf, bb = _num(rep.get("winfinity")), _num(rep.get("b"))
        loo = _num(rep.get("loo"))
        if winf and bb and loo and loo > 0:
            lw_a = round(winf / (loo ** bb), 8)
            lw_b = bb

    lmax = _num(sp.get("length"))
    # 区间按文献级给：反映的是「不同研究之间差多少」，不是「同一研究内部各分组差多少」。
    span = ref_meds if len(ref_meds) > 1 else loo_vals
    conflict = bool(lmax and med and med < lmax)
    lk = Lookup(
        species=name,
        validated=f"{sp.get('genus', '')} {sp.get('species', '')}".strip() or None,
        linf_cm=round(med, 2) if med is not None else None,
        k=round(_num(rep.get("k")), 4) if rep and _num(rep.get("k"))
        else (round(_median(k_vals), 4) if k_vals else None),
        m=m, m_basis=m_basis, tmax=tmax, lmax_cm=lmax,
        lw_a=lw_a, lw_b=lw_b, lm_cm=lm,
        queried_at=t.get("imported_at") or "",
        via="table", n_records=len(loo_rows),
        linf_range=(round(min(span), 2), round(max(span), 2)) if span else None,
        k_range=(round(min(k_vals), 4), round(max(k_vals), 4)) if k_vals else None,
        locality=str(rep.get("locality") or "") if rep else "",
        ref_no=str(rep.get("popgrowthref") or "") if rep else "",
        extra={"n_refs": len(ref_meds), "lmax_conflict": conflict},
    )
    return lk if lk.any else None



def parse(species: str, payload: dict[str, Any]) -> Lookup | None:
    """把 fishbase_report.json 解析成 Lookup。纯函数，不碰网络，便于单测。"""
    results = payload.get("results") or {}
    if not isinstance(results, dict) or not results:
        return None
    # 键是用户原样的查询串，可能带首尾空格或拼写变体；先精确命中，再退回第一条。
    block = results.get(species)
    if not isinstance(block, dict):
        block = next((v for v in results.values() if isinstance(v, dict)), None)
    if not isinstance(block, dict):
        return None

    pg = _first_popgrowth(block)
    sp = block.get("species") or {}
    lw = _first_length_weight(block)

    linf = _num(pg.get("Loo"))
    k = _num(pg.get("K"))
    m_raw = _num(pg.get("M"))
    tmax = _num(pg.get("tmax"))
    lm = _num(pg.get("Lm"))
    lmax = _num(sp.get("Length")) if isinstance(sp, dict) else None

    m = m_raw
    m_basis = "FishBase popgrowth 原始值" if m_raw else ""
    if m is None and tmax and tmax > 0:
        # Hoenig 1983。与 defaults._m 里那条交叉校验同源，所以这里只给单点，
        # 区间由调用方按 defaults 的两式合并给出——不在这里造第二个区间。
        m = math.exp(_HOENIG_A + _HOENIG_B * math.log(tmax))
        m = round(m, 3)
        m_basis = f"FishBase 没给 M，由 tmax={tmax:g} 按 Hoenig 1983 推"
    if m is None and k:
        m = round(k * _MK_MEDIAN, 3)
        m_basis = f"FishBase 没给 M 与 tmax，由 K={k:g} 乘 M/K 中位数 {_MK_MEDIAN} 推"

    lk = Lookup(
        species=species,
        validated=(block.get("validated") or [None])[0]
        if isinstance(block.get("validated"), list) else block.get("validated"),
        linf_cm=linf, k=k, m=m, m_basis=m_basis, tmax=tmax, lmax_cm=lmax,
        lw_a=_num(lw.get("a")), lw_b=_num(lw.get("b")), lm_cm=lm,
        rfishbase=str(payload.get("rfishbase_version") or ""),
        queried_at=str(payload.get("generated_at") or ""),
    )
    return lk if lk.any else None


def store(species: str, payload: dict[str, Any]) -> Path:
    """原样落盘。存整份 payload 而不是只存解析结果——半年后要复核时，
    需要看到当时 FishBase 到底返回了什么，而不是我挑出来的那几个数。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    p = cache_path(species)
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def from_report_file(species: str, path: str | Path) -> Lookup | None:
    """从一份已有的 fishbase_report.json 建缓存并返回。离线可用的入口。"""
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    lk = parse(species, payload)
    if lk is None:
        return None
    p = store(species, payload)
    lk.cache_file = str(p)
    return lk


def get(species: str, *, allow_network: bool = True, timeout_s: float = 1500.0) -> Lookup | None:
    """查一个物种：本地表 → 缓存 → 网络；都拿不到就返回 None（不编）。"""
    sp = (species or "").strip()
    if not sp:
        return None

    lk = from_tables(sp)
    if lk is not None:
        return lk

    p = cache_path(sp)
    if p.is_file():
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
            lk = parse(sp, payload)
            if lk is not None:
                lk.cache_file = str(p)
                lk.via = "cache"
                return lk
        except Exception:
            pass  # 缓存坏了就当没有，重查一次；不因为一个坏文件让整条链路失败

    if not allow_network:
        return None

    from agent import tools

    outdir = ROOT / "out" / "fishbase_cache" / "_runs" / f"{slug(sp)}-{int(datetime.now().timestamp())}"
    try:
        o = tools.run("fishbase_fishlife", params={"species": sp},
                      outdir=str(outdir), timeout_s=timeout_s)
    except Exception:
        return None
    if not o.ok:
        return None
    rep = Path(str(getattr(o, "run_dir", "") or "")) / "fishbase_report.json"
    if not rep.is_file():
        # 脚本的 out_dir 由 arg_style="outdir" 决定，可能是子目录；扫一层兜底。
        hits = sorted(Path(outdir).rglob("fishbase_report.json"),
                      key=lambda x: x.stat().st_mtime, reverse=True)
        if not hits:
            return None
        rep = hits[0]
    lk = from_report_file(sp, rep)
    if lk is not None:
        lk.via = "network"
    return lk


def check(species: str, *, allow_network: bool = False) -> dict[str, Any]:
    """给「这条链路通不通」用的一句话状态。不联网时不报错，只说本地表里没有。"""
    lk = get(species, allow_network=allow_network)
    if lk is None:
        return {"species": species, "ok": False,
                "why": ("本地表没有这个物种，且未允许联网"
                        if not allow_network else "本地表没有，网络查询也失败或该物种不在 FishBase")}
    return {"species": species, "ok": True, "lookup": lk.to_dict()}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
