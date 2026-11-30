"""探格式用：生成一个单序列、已知真值的 Schaefer 模拟，喂给 aspic7。

只用来确认 .a7inp 的最小字段集，不作为验证证据。
"""
import math
import subprocess
from pathlib import Path

ASPIC = Path(r"D:\ASPIC7 Suite\aspic7.exe")
WORK = Path(r"G:\assess\out\aspic\probe")
WORK.mkdir(parents=True, exist_ok=True)

# 真值
K_TRUE = 1.0e6
R_TRUE = 0.40
Q_TRUE = 1.0e-6
YEARS = list(range(2000, 2021))

# 让渔获先低后高再回落，制造可识别的趋势
F_SEQ = [0.02, 0.03, 0.05, 0.08, 0.12, 0.16, 0.20, 0.24, 0.28, 0.30,
         0.32, 0.33, 0.34, 0.34, 0.33, 0.31, 0.28, 0.25, 0.22, 0.20, 0.18]

B = K_TRUE
rows = []
for i, y in enumerate(YEARS):
    # 年中生物量近似：先用上一年末生物量
    catch = F_SEQ[i] * B
    cpue = Q_TRUE * B
    rows.append((y, cpue, catch))
    B = B + R_TRUE * B * (1 - B / K_TRUE) - catch
    if B <= 0:
        raise SystemExit(f"{y} 生物量跌破 0，参数组合不可行")

msy_true = R_TRUE * K_TRUE / 4.0

lines = []
lines.append("ASPIC-V7")
lines.append('"synthetic Schaefer, single series"')
lines.append("FIT  1")
lines.append("LOGISTIC  YLD  SSE")
lines.append(f"{len(YEARS)}  1")
lines.append("0  0")
lines.append("1.00E-08  3.00E-08  3.00E-05")
lines.append("8.0   8")
lines.append("12345")
lines.append("B1K    9.90E-01  1  0.05  0.999  penalty  0.0")
lines.append(f"MSY    {msy_true*0.6:.6E}  1  {msy_true*1e-3:.6E}  {msy_true*100:.6E}")
lines.append("Fmsy   2.00E-01  1  1.00E-03  1.50E+00")
lines.append("q      1.00E-06  1  1.00E+00  1.00E-09  1.00E-02")
lines.append("DATA")
lines.append('"survey"')
lines.append("CC")
for y, cpue, catch in rows:
    lines.append(f"  {y}  {cpue:.6E}  {catch:.6E}")
inp = WORK / "synth.a7inp"
inp.write_text("\n".join(lines) + "\n", encoding="ascii")

proc = subprocess.run([str(ASPIC), str(inp)], capture_output=True, text=True,
                      cwd=str(WORK), timeout=300)
print("returncode:", proc.returncode)
print((proc.stdout or "")[-1500:])
print("stderr:", (proc.stderr or "")[-500:])
print("files:", [p.name for p in WORK.iterdir()])
