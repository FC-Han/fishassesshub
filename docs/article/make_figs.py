"""生成推文配图。数字全部来自真实运行，没有一张是摆拍的。

两类图：
  · matplotlib —— 曲线与矩阵（fig-cmp / fig-sweep / fig-matrix）
  · HTML + Chromium 截图 —— 终端答复与流程图（fig-cover / fig-pipeline / fig-reply / fig-diag）

用法：python docs/article/make_figs.py
产物：docs/article/img/*.png
"""
from __future__ import annotations

import json
import pathlib
import tempfile

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

IMG = pathlib.Path(__file__).parent / "img"
IMG.mkdir(parents=True, exist_ok=True)

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "sans-serif"]
plt.rcParams["axes.unicode_minus"] = False

INK = "#12303a"
MUTED = "#6b8189"
TEAL = "#0f766e"
TEAL_L = "#4fb3a5"
AMBER = "#c2762a"
RED = "#b5453a"
LINE = "#dfe8e9"


# ---------------------------------------------------------------- 1) 参数对比
def fig_cmp() -> None:
    """同一份数据、同一段代码，只换参数来源。"""
    hand = {"SPR": 0.611, "F/M": 28.15}
    auto = {"SPR": 0.905, "F/M": 3.33}

    fig, axes = plt.subplots(1, 2, figsize=(9.2, 3.6), dpi=200)
    for ax, k in zip(axes, ("SPR", "F/M")):
        vals = [hand[k], auto[k]]
        bars = ax.bar(["手填参数", "从数据推"], vals, width=0.52,
                      color=[RED, TEAL], edgecolor="none")
        for b, v in zip(bars, vals):
            ax.text(b.get_x() + b.get_width() / 2, v, f"{v:g}",
                    ha="center", va="bottom", fontsize=13, color=INK,
                    fontweight="bold")
        ax.set_title({"SPR": "产卵潜力比 SPR", "F/M": "捕捞 / 自然死亡"}[k],
                     fontsize=12, color=INK, pad=10)
        ax.set_ylim(0, max(vals) * 1.28)
        ax.spines[["top", "right"]].set_visible(False)
        ax.spines[["left", "bottom"]].set_color(LINE)
        ax.tick_params(colors=MUTED, labelsize=11)
        ax.grid(axis="y", color=LINE, lw=0.8, alpha=0.7)
        ax.set_axisbelow(True)
        if k == "F/M":
            ax.axhline(5, color=AMBER, ls="--", lw=1.2)
            ax.text(1.48, 8.2, "F/M 过 5 已经算压得狠了", ha="right", fontsize=9,
                    color=AMBER)

    fig.suptitle("同一份体长表、同一段代码，只有参数的来源不同",
                 fontsize=12.5, color=MUTED, y=1.0)
    fig.tight_layout()
    fig.savefig(IMG / "fig-cmp.png", bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- 2) 扫描曲线
def fig_sweep() -> None:
    """M/K 在 0.8~2.4 之间扫一遍：SPR 动多少，哪一端站不住。"""
    rows = [(0.8, 0.733, 6.68), (1.2, 0.852, 4.30),
            (1.6, 0.918, 3.08), (2.0, 0.955, 2.34), (2.4, 0.975, 1.84)]
    xs = [r[0] for r in rows]
    spr = [r[1] for r in rows]
    fm = [r[2] for r in rows]

    fig, ax = plt.subplots(figsize=(9.2, 4.0), dpi=200)
    ax.plot(xs, spr, "o-", color=TEAL, lw=2.2, ms=7, label="SPR（左轴）")
    ax.set_xlabel("推出来的 M/K 取值", fontsize=11, color=MUTED)
    ax.set_ylabel("SPR", fontsize=11, color=TEAL)
    ax.tick_params(colors=MUTED, labelsize=10)
    ax.set_ylim(0.68, 1.02)
    ax.grid(color=LINE, lw=0.8, alpha=0.7)
    ax.set_axisbelow(True)
    for x, y in zip(xs, spr):
        ax.annotate(f"{y:.3f}", (x, y), textcoords="offset points",
                    xytext=(0, 10), ha="center", fontsize=9, color=TEAL)

    ax2 = ax.twinx()
    ax2.plot(xs, fm, "s--", color=AMBER, lw=1.8, ms=6, label="F/M（右轴）")
    ax2.set_ylabel("F / M", fontsize=11, color=AMBER)
    ax2.tick_params(colors=MUTED, labelsize=10)
    ax2.set_ylim(1.2, 8.0)
    for x, y in zip(xs, fm):
        ax2.annotate(f"{y:.2f}", (x, y), textcoords="offset points",
                     xytext=(0, -16), ha="center", fontsize=9, color=AMBER)

    # 诊断判不可用的那一段：不是「数字难看」，是模型自己说这组算不出来
    ax.axvspan(0.68, 1.3, color=RED, alpha=0.07)
    ax.text(0.72, 1.005, "这一段诊断判「不可用」\nF/M 数值顶到模型上界",
            fontsize=9.5, color=RED, va="top", linespacing=1.5)

    # 推断值本身
    ax.axvline(1.5, color=INK, ls=":", lw=1.2)
    ax.text(1.52, 0.695, "推出来的值 1.5", fontsize=9.5, color=INK)

    ax.spines[["top"]].set_visible(False)
    ax2.spines[["top"]].set_visible(False)
    fig.suptitle("把 M/K 从 0.8 扫到 2.4：SPR 从 0.733 走到 0.975，变化 33%",
                 fontsize=12, color=MUTED, y=1.02)
    fig.tight_layout()
    fig.savefig(IMG / "fig-sweep.png", bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- 3) 实测矩阵
def fig_matrix() -> None:
    """25 个能吃用户数据的模型，一格一个，逐个真跑过。

    名单直接读 out/probe_result.json（探针的真实产物），不在这里手抄——
    手抄过一次，抄出三个不存在的名字。图上的每个格子都得能对回一次运行。
    """
    src = pathlib.Path(__file__).parents[2] / "out" / "probe_result.json"
    if not src.is_file():
        raise SystemExit(
            f"缺 {src}，先跑 tools/probe_models.py。"
            "这张图必须来自真实运行，没有就宁可不出图。")
    probe = json.loads(src.read_text(encoding="utf-8"))
    good = [k for k, v in probe.items() if v.get("ok") and v.get("usable")]
    bad = [k for k, v in probe.items() if v.get("ok") and not v.get("usable")]
    names = good + bad

    fig, ax = plt.subplots(figsize=(9.6, 3.2), dpi=200)
    ax.set_xlim(0, 5)
    ax.set_ylim(0, 5)
    ax.axis("off")
    for i, name in enumerate(names):
        r, c = divmod(i, 5)
        y = 4 - r
        ok = i < len(good)
        face = "#e6f4f2" if ok else "#fbeee4"
        edge = TEAL if ok else AMBER
        ax.add_patch(FancyBboxPatch((c + 0.04, y + 0.08), 0.92, 0.84,
                                    boxstyle="round,pad=0.01,rounding_size=0.06",
                                    facecolor=face, edgecolor=edge, lw=1.2))
        ax.text(c + 0.5, y + 0.58, name, ha="center", va="center",
                fontsize=9.6, color=INK if ok else "#8a4b16",
                fontweight="normal" if ok else "bold")
        ax.text(c + 0.5, y + 0.28, "跑通·数可用" if ok else "跑通·判不可用",
                ha="center", va="center", fontsize=7.6,
                color=TEAL if ok else AMBER)
    ax.text(0, 5.12, f"{len(names)} 个能吃用户数据的模型，逐个喂真数据跑过一遍",
            fontsize=12, color=MUTED)
    ax.text(0, -0.18,
            f"绿色 {len(good)} 个：诊断全过，数可以引用　"
            f"橙色 {len(bad)} 个：跑通了，但模型自己的诊断说这组数不能引用",
            fontsize=9.5, color=MUTED)
    fig.tight_layout()
    fig.savefig(IMG / "fig-matrix.png", bbox_inches="tight", facecolor="white")
    plt.close(fig)


# ---------------------------------------------------------------- 4) HTML 图
def _shot(html: str, out: pathlib.Path, height: int) -> None:
    from playwright.sync_api import sync_playwright

    tmp = pathlib.Path(tempfile.mkdtemp()) / "f.html"
    tmp.write_text(html, encoding="utf-8")
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1080, "height": height},
                        device_scale_factor=2)
        pg.goto(tmp.as_uri())
        pg.wait_for_timeout(320)
        pg.screenshot(path=str(out), full_page=True)
        b.close()


BASE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:'Microsoft YaHei','PingFang SC',sans-serif;
     width:1080px;background:#fff;-webkit-font-smoothing:antialiased}
</style></head><body>%s</body></html>"""


def fig_cover() -> None:
    html = """<div style="width:1080px;height:608px;background:linear-gradient(135deg,#0c2b31,#124e52 62%,#177a6d);
 padding:64px 72px;color:#eaf7f4;position:relative;overflow:hidden">
 <div style="position:absolute;right:-70px;top:70px;width:430px;height:250px;
  background:radial-gradient(circle at 30% 50%, #2f8f85 0%, #1b6b66 55%, rgba(23,122,109,0) 72%);
  border-radius:50%;filter:blur(2px);opacity:.85"></div>
 <div style="position:relative">
  <div style="font-size:15px;letter-spacing:3px;color:#7fd8c8;font-weight:700">
   FISHASSESSHUB · 多智能体渔业资源评估</div>
  <div style="font-size:60px;font-weight:800;line-height:1.18;margin-top:34px;letter-spacing:-1px">
   一份糙表进去<br>一句能写进报告的话出来</div>
  <div style="font-size:22px;line-height:1.8;margin-top:30px;color:#bfe6de">
   认表、挑模型、推参数、判能不能用——<br>跑评估前那堆脏活，它全包了。</div>
  <div style="margin-top:44px;display:flex;gap:14px;font-size:15px">
   <span style="padding:9px 18px;border:1px solid #3f8f84;border-radius:999px;color:#cdeee7">25 个模型逐个实测</span>
   <span style="padding:9px 18px;border:1px solid #3f8f84;border-radius:999px;color:#cdeee7">数字全由程序算</span>
   <span style="padding:9px 18px;border:1px solid #3f8f84;border-radius:999px;color:#cdeee7">每一步可查</span>
  </div>
 </div>
 <div style="position:absolute;left:72px;bottom:40px;font-size:13px;color:#5fa79c">
  参数推不出来就说推不出来 · 诊断不过就标不可用</div>
</div>"""
    _shot(BASE % html, IMG / "fig-cover.png", 608)


def fig_pipeline() -> None:
    steps = [
        ("01", "认表", "GBK、竖线分隔、表头前压着说明行、合计行混在年份里", "原文件一个字节不动"),
        ("02", "体检", "认出来是 39 年渔获序列，没有指数，没有年龄结构", "数据形态定死候选范围"),
        ("03", "选模型", "按每个模型声明的输入清点，缺哪项就说缺哪项", "排除了谁也写明理由"),
        ("04", "推参数", "Linf 从体长上分位推、M 从最大年龄推", "带区间、带文献、带把握"),
        ("05", "跑", "R / Python / 编译好的 exe，统一一个执行层", "超时、退出码、日志全留"),
        ("06", "判", "模型自己的诊断 + 通用检查，两边取与", "不过就标不可用"),
    ]
    rows = "".join(
        f"""<div style="display:flex;align-items:flex-start;gap:20px;padding:17px 0;
         border-bottom:1px solid #e8eef0">
         <div style="width:46px;flex:0 0 46px;font-size:13px;font-weight:800;
          color:#0f766e;letter-spacing:1px;padding-top:3px">{n}</div>
         <div style="width:96px;flex:0 0 96px;font-size:19px;font-weight:800;color:#12303a">{t}</div>
         <div style="flex:1;font-size:15px;line-height:1.65;color:#40565e">{d}</div>
         <div style="width:196px;flex:0 0 196px;font-size:13.5px;line-height:1.6;
          color:#0f766e;text-align:right;padding-top:4px">{s}</div>
        </div>"""
        for n, t, d, s in steps)
    html = f"""<div style="width:1080px;padding:56px 64px 48px;background:#fff">
 <div style="font-size:14px;letter-spacing:2px;color:#0f766e;font-weight:700">一轮到底发生了什么</div>
 <div style="font-size:33px;font-weight:800;color:#12303a;margin-top:12px;line-height:1.3">
  这六步，以前每一步都是手工做的</div>
 <div style="margin-top:26px">{rows}</div>
 <div style="margin-top:22px;font-size:13px;color:#8899a0;line-height:1.7">
  每一步都落进 trace：看到哪些文件、为什么挑这个模型、算了多久、哪一步是自动修的。</div>
</div>"""
    _shot(BASE % html, IMG / "fig-pipeline.png", 640)


TERM = """<div style="width:1080px;background:#0e1f24;padding:34px 38px;color:#d5e6e3;
 font-family:Consolas,'Cascadia Mono',monospace;font-size:15px;line-height:1.85">
 <div style="display:flex;gap:7px;margin-bottom:22px">
  <span style="width:11px;height:11px;border-radius:50%%;background:#e05c4f"></span>
  <span style="width:11px;height:11px;border-radius:50%%;background:#e0b04f"></span>
  <span style="width:11px;height:11px;border-radius:50%%;background:#5fbf8a"></span>
  <span style="margin-left:14px;color:#5f7d80;font-size:12.5px">%s</span></div>
 %s</div>"""


def fig_reply() -> None:
    body = """<div style="color:#8fe3cf">lbspr 跑通了（2.6 秒）。</div>
<div style="margin-top:12px;color:#8fa9ac">它产出的量：</div>
<div style="color:#e8f3f1">  · 最新年 SPR（产卵潜力比）: 0.905</div>
<div style="color:#e8f3f1">  · 最新年 F/M（捕捞/自然死亡）: 3.33</div>
<div style="margin-top:16px;color:#f0c98a">有 5 个参数是你没给、我从数据里推的：</div>
<div style="margin-top:10px;color:#9fc0c3">· linf = 362.79，合理区间 308.37~417.21（mm）</div>
<div style="color:#7f9ba0;padding-left:14px">依据：你表里体长的上分位（P99）是 360，12 条记录</div>
<div style="color:#7f9ba0;padding-left:14px">出处：Froese &amp; Binohlan 2000, J. Fish Biol. 56:758（把握：中）</div>
<div style="color:#9fc0c3;margin-top:6px">· mk = 1.5，合理区间 1~2</div>
<div style="color:#7f9ba0;padding-left:14px">依据：跨鱼类 M/K 比的中位数（约 200 个种群）</div>
<div style="color:#7f9ba0;padding-left:14px">出处：Then, Hoenig &amp; Hall 2015（把握：低）</div>
<div style="color:#9fc0c3;margin-top:6px">· l50 = 166.0　· l95 = 182.6　· unit = mm</div>
<div style="margin-top:16px;color:#c9dbd8">这些是推断值，不是你的参数。改哪个直接说一句。</div>
<div style="color:#f0c98a;margin-top:10px">其中 mk、l50、l95 的把握偏低，建议扫一遍看结论会不会翻：</div>
<div style="color:#8fe3cf">  --sweep mk=1:2</div>"""
    _shot(BASE % (TERM % ("python -m agent.chat \"用 lbspr 看这份体长数据的 SPR\"",
                         body)), IMG / "fig-reply.png", 600)


def fig_diag() -> None:
    body = """<div style="color:#8fa9ac">你：为什么不能用</div>
<div style="margin-top:14px;color:#e8f3f1">逐条差在这里：</div>
<div style="color:#f0a08f">  · boundary：实测 0.6114，判据 0.01 &lt; SPR &lt; 0.999，
  <br>&nbsp;&nbsp;触发项 FM at maxFM bound</div>
<div style="margin-top:12px;color:#c9dbd8">共 3 项诊断，1 项没过。只要有一项没过，这一轮的数
<br>就不该写进结论——不是「大致还行」，是「不能用」。</div>
<div style="margin-top:18px;color:#8fa9ac">你：这个数怎么来的</div>
<div style="margin-top:12px;color:#e8f3f1">SPR 就是产卵群体生物量占未捕捞时的比例。
<br>0.611 的意思是，现在这个种群还能产卵的量，只剩没捕过时的六成。</div>
<div style="margin-top:16px;color:#7f9ba0">——这些数字来自这一轮的 run 目录，
<br>&nbsp;&nbsp;不是重新算一遍，也不会换个说法重编一遍。</div>"""
    _shot(BASE % (TERM % ("python -m agent.chat \"为什么不能用\"", body)),
          IMG / "fig-diag.png", 460)


if __name__ == "__main__":
    fig_cmp()
    fig_sweep()
    fig_matrix()
    fig_cover()
    fig_pipeline()
    fig_reply()
    fig_diag()
    print("done:", sorted(p.name for p in IMG.glob("fig-*.png")))
