"""造一份「信息量足够」的自检数据，只为回答一句话：
「模型不可用，是数据的问题，还是模型本身的问题？」

做法：先用已知参数（B0、F 路径、M、生长、成熟、选择性）向前投影出一个年龄结构
种群，把渔获、调查指数、年龄组成三样导出成 CSV。真值留在 true_values.json 里。
然后把模型跑上去，看它能不能把这套真值找回来、并且诊断全过。

**这份数据不参与任何报告、论文或库存评估**，只写到 out/selftest/ 下。
它不是「伪造的观测」，是「已知真值的模拟」——资源评估里叫 operating model，
用途是检验估计器有没有能力，而不是代替真实数据。

关键差异（对比 BS2017SS pollock 那份 fixture）：
  · 渔获有 6 倍以上的变化，不是 40 年基本恒定；
  · 指数有 4 倍以上的下降段，不是只有 3.7 倍的无趋势波动；
  · 年龄组成每年 200 尾的抽样，不是「总尾数」。
也就是说：这里信息量是**给够的**。如果模型还是过不了，才是模型的问题。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "out" / "selftest"

YEARS = np.arange(1981, 2021)
AGES = np.arange(1, 13)          # 1..12，12 为 plus group
NA = len(AGES)

LINF, K_GROW, T0 = 71.12, 0.14, -0.5     # 阿拉斯加鳕，与本地 FishBase 一致
A_W, B_W = 4.5e-6, 3.0                   # W(kg) = a·L(cm)^b
M = 0.20
MAT_A50, MAT_SLOPE = 4.5, 0.60
SEL_A50, SEL_SLOPE = 4.0, 0.70           # 渔业选择性
SURV_A50, SURV_SLOPE = 2.0, 0.70         # 调查选择性（幼鱼也进网）
STEEPNESS = 0.70
SIGMA_R = 0.40
Q = 1.0e-6                                # 指数可观测率
COMP_N = 200                              # 每年年龄组成的抽样尾数

# F 路径：先平稳、再爬升、高位维持 —— 制造一段明确的下降
def f_path(year: int) -> float:
    if year <= 1995:
        return 0.05
    if year <= 2008:
        return 0.05 + (0.45 - 0.05) * (year - 1995) / (2008 - 1995)
    return 0.45


def logistic(x: np.ndarray, a50: float, slope: float) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-(x - a50) / slope))


def weight(a: np.ndarray) -> np.ndarray:
    L = LINF * (1.0 - np.exp(-K_GROW * (a - T0)))
    return A_W * L ** B_W


W = weight(AGES)
MAT = logistic(AGES, MAT_A50, MAT_SLOPE)
SEL = logistic(AGES, SEL_A50, SEL_SLOPE)
SURV = logistic(AGES, SURV_A50, SURV_SLOPE)
SURV = SURV / SURV.max()

# 每补充量：virgin 产卵生物量与 virgin 生物量
surv_v = np.exp(-M * (AGES - AGES[0]))          # 未捕捞存活到各年龄
spr0 = float(np.sum(surv_v * MAT * W))          # 每补充量的 virgin SSB
# plus group：把 12 龄以后按几何级数并进 12 龄
plus = np.exp(-M) / (1.0 - np.exp(-M))
surv_v_plus = surv_v.copy()
surv_v_plus[-1] *= plus
spr0 = float(np.sum(surv_v_plus * MAT * W))

# BH 补充量函数：R = S / (alpha + beta·S)，S0 = R0·spr0 时 R 回到 R0
R0 = 1.2e9                                     # 尾
S0 = R0 * spr0
alpha = S0 * (1.0 - STEEPNESS) / (4.0 * STEEPNESS * R0)
beta = (5.0 * STEEPNESS - 1.0) / (4.0 * STEEPNESS * R0)

def recruits(ssb: float) -> float:
    """ssb 用「尾·kg」。陡度 0.7 时，SSB→0 也不会补出负值。"""
    return ssb / (alpha + beta * ssb)


rng = np.random.default_rng(20261204)
recdev = rng.normal(0.0, SIGMA_R, len(YEARS))
recdev[0] = 0.0

N = np.zeros((len(YEARS), NA))
catch_age = np.zeros((len(YEARS), NA))
index = np.zeros(len(YEARS))
ssb = np.zeros(len(YEARS))

# 初始：virgin 年龄结构
N[0] = R0 * np.exp(-M * (AGES - AGES[0]))
N[0, -1] *= plus
ssb[0] = float(np.sum(N[0] * MAT * W))

for t, yr in enumerate(YEARS):
    if t > 0:
        # 上一年的捕捞死亡也要扣掉——只扣 M 等于渔业没发生过。
        z_prev = f_path(int(YEARS[t - 1])) * SEL + M
        # 补充量由上一年的 SSB 决定
        N[t, 0] = recruits(ssb[t - 1]) * np.exp(recdev[t] - 0.5 * SIGMA_R ** 2)
        for a in range(1, NA):
            N[t, a] = N[t - 1, a - 1] * np.exp(-z_prev[a - 1])
        N[t, -1] += N[t - 1, -1] * np.exp(-z_prev[-1])   # plus group 累加
        ssb[t] = float(np.sum(N[t] * MAT * W))

    F = f_path(int(yr))
    Z = F * SEL + M
    catch_age[t] = F * SEL / Z * (1.0 - np.exp(-Z)) * N[t] * W
    index[t] = Q * float(np.sum(SURV * N[t]))

catch = catch_age.sum(axis=1)

# 指数加 20% 对数正态观测误差
index_obs = index * np.exp(rng.normal(0.0, 0.20, len(YEARS)) - 0.5 * 0.20 ** 2)

# 年龄组成：按真实比例做 200 尾的多项抽样
comp_rows = []
for t, yr in enumerate(YEARS):
    p = catch_age[t] / catch_age[t].sum()
    n = rng.multinomial(COMP_N, p)
    for a, cnt in zip(AGES, n):
        comp_rows.append((int(yr), int(a), int(cnt)))

depletion = ssb / ssb.max()
OUT.mkdir(parents=True, exist_ok=True)
import csv

with (OUT / "catch.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "catch"])
    for yr, c in zip(YEARS, catch):
        w.writerow([int(yr), round(float(c) / 1000.0, 3)])   # kg -> t，与模型默认单位一致

with (OUT / "index.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "index"])
    for yr, i in zip(YEARS, index_obs):
        w.writerow([int(yr), round(float(i), 3)])

with (OUT / "comp.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "age", "n"])
    for row in comp_rows:
        w.writerow(row)

# ---------------------------------------------------------------- 派生形态
# 各模型吃的数据形状不同（渔获序列 / 体长频率 / 逐年逐龄 …）。这些表**都从同一套
# 动力学派生**，不是各造一份：否则「模型 A 通过、模型 B 不通过」就分不清是模型
# 差异还是数据差异——那正是这一轮要排除的东西。

# 1) 逐年逐龄渔获（重量，吨）。合计必须与 catch.csv 一致，否则 XSA 这类
#    「按龄再加总」的模型会认为渔获总量对不上。
caa_rows = []
for t, yr in enumerate(YEARS):
    for a, w_kg in zip(AGES, catch_age[t]):
        caa_rows.append((int(yr), int(a), round(float(w_kg) / 1000.0, 4)))
with (OUT / "catch_at_age.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "age", "catch"])
    w.writerows(caa_rows)

# 2) 体长频率：按渔获的**尾数**比例抽 400 尾，体长取 L(a) 加 10% 的个体变异，
#    再按 2 cm 分档。世代随捕捞变稀，样品里的平均体长会逐年上升——
#    这与「生长参数固定」并不矛盾，是选择性的结果，LBB/LBSPR 都靠它估 F/M。
L_AT_AGE = LINF * (1.0 - np.exp(-K_GROW * (AGES - T0)))
LEN_N = 400
len_rows, mean_rows = [], []
for t, yr in enumerate(YEARS):
    nums = catch_age[t] / W
    p = nums / nums.sum()
    picks = rng.choice(NA, size=LEN_N, p=p)
    lens = np.clip(L_AT_AGE[picks] * (1.0 + rng.normal(0.0, 0.10, LEN_N)), 1.0, None)
    bins = (np.floor(lens / 2.0) * 2.0).astype(int)
    for b, c in zip(*np.unique(bins, return_counts=True)):
        len_rows.append((int(yr), int(b), int(c)))
    mean_rows.append((int(yr), round(float(lens.mean()), 2), LEN_N,
                      round(float(index_obs[t]) / 1e6, 3)))
with (OUT / "length.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "length", "count"])
    w.writerows(len_rows)
with (OUT / "mean_length.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "mean_length", "sample_size", "cpue"])
    w.writerows(mean_rows)

# 3) 空间记录：每年 150 个站点，密度与 SSB 成正比 + 30% 的站点间变异。
#    重心故意不设漂移——这一轮只验证「模型能不能跑、能不能把下降读出来」，
#    不测它能不能追踪空间位移（那要另一套真值）。
#    **必须有零值**：VAST 这类 δ（delta）模型把观测拆成「遇到率 × 正密度」，
#    全靠零与非零的比例估遇到率。全站为正时它会直接报
#    「Some years and/or categories have 100% encounters」，那不是它坏了，
#    是数据里没有「没捕到」这件事。真实拖网数据通常三到五成是空网。
#    **还必须有空间结构**：站点均匀撒、密度与位置无关时，空间随机场无从估计，
#    VAST 的 check_fit 会判「参数估计有问题」并停掉。真实资源本来就有热点。
HOT_LON, HOT_LAT, HOT_SD = 176.0, 57.0, 1.6
ENCOUNTER = 0.62
geo_rows = []
for t, yr in enumerate(YEARS):
    lon = rng.uniform(170.0, 180.0, 150)
    lat = rng.uniform(54.0, 60.0, 150)
    # 固定的空间热点（不漂移）：给空间模型一个能估的场，同时不引入「位移」这个真值
    spatial = np.exp(-(((lon - HOT_LON) ** 2 + (lat - HOT_LAT) ** 2) / (2 * HOT_SD ** 2)))
    dens = (ssb[t] / ssb.max()) * 500.0 * (0.35 + 0.65 * spatial) * np.exp(rng.normal(0.0, 0.30, 150))
    # 遇到率随资源密度下降：鱼少的时候更容易空网（比常数遇到率更真实）
    p_hit = ENCOUNTER * (0.55 + 0.45 * float(ssb[t] / ssb.max())) * (0.5 + 0.5 * spatial)
    hit = rng.random(150) < p_hit
    dens = dens * hit                      # 空网记 0，不是删掉——删掉等于改取样设计
    for x, y, d in zip(lon, lat, dens):
        geo_rows.append((int(yr), round(float(x), 3), round(float(y), 3), round(float(d), 3)))
with (OUT / "geo.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "lon", "lat", "density"])
    w.writerows(geo_rows)

# 十年级别的小样本，专给 VAST 判结论用。6000 行那份单次要 45 分钟以上，
# 而「跑不完」不是结论；这份能跑到它自己的 check_fit。
# 抽样是**固定种子**的，不能每次生成不一样——否则今天判「空间场没信息」、
# 明天判别的，就成了换个随机数换一个结论。
SMALL_YEARS, SMALL_N = 10, 45
by_year: dict[int, list[tuple]] = {}
for row in geo_rows:
    by_year.setdefault(row[0], []).append(row)
geo_small_rows = []
for yr in sorted(by_year)[-SMALL_YEARS:]:
    pts = by_year[yr]
    pick = rng.permutation(len(pts))[:SMALL_N]
    geo_small_rows.extend(pts[i] for i in sorted(pick))
with (OUT / "geo_small.csv").open("w", newline="", encoding="utf-8") as f:
    w = csv.writer(f)
    w.writerow(["year", "lon", "lat", "density"])
    w.writerows(geo_small_rows)

truth = {
    "years": [int(YEARS[0]), int(YEARS[-1])],
    "R0": R0,
    "B0_t": round(float(R0 * spr0), 1),
    "M": M,
    "Linf": LINF, "K": K_GROW, "t0": T0,
    "steepness": STEEPNESS,
    "F_first": f_path(int(YEARS[0])), "F_last": f_path(int(YEARS[-1])),
    "catch_first_t": round(float(catch[0]) / 1000, 1), "catch_last_t": round(float(catch[-1]) / 1000, 1),
    "catch_max_over_min": round(float(catch.max() / catch.min()), 2),
    "index_max_over_min": round(float(index_obs.max() / index_obs.min()), 2),
    "ssb_max": round(float(ssb.max()), 1), "ssb_last": round(float(ssb[-1]), 1),
    "depletion_last": round(float(depletion[-1]), 4),
    "depletion_min": round(float(depletion.min()), 4),
}
(OUT / "true_values.json").write_text(
    json.dumps(truth, ensure_ascii=False, indent=1), encoding="utf-8")

print(json.dumps(truth, ensure_ascii=False, indent=1))
print("\n写在", OUT)
