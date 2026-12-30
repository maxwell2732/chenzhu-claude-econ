"""参考脚本：把 data/processed/yield_panel.csv 画成折线图。需要 matplotlib。"""
import csv, os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "PingFang SC", "Noto Sans CJK SC", "SimHei", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
NAMES = {"China, mainland": "中国大陆", "India": "印度", "United States of America": "美国",
         "Brazil": "巴西", "Viet Nam": "越南"}
TO_TONNE = {"kg/ha": 1000, "hg/ha": 10000}   # 换算成吨/公顷的除数

data = {}
with open(os.path.join("data", "processed", "yield_panel.csv"), encoding="utf-8") as f:
    for r in csv.DictReader(f):
        if r["value"]:
            data.setdefault(r["area"], []).append((int(r["year"]), float(r["value"]) / TO_TONNE[r["unit"]]))
fig, ax = plt.subplots(figsize=(7, 4.2), dpi=200)
others = iter(["#3F5468", "#8A9099", "#A8ADB5", "#2A2C30"])
for area, pts in data.items():
    pts.sort()
    main_line = area == "China, mainland"
    color = "#B5452F" if main_line else next(others)
    ax.plot(*zip(*pts), color=color, lw=2.4 if main_line else 1.3)
    ax.text(pts[-1][0] + 0.4, pts[-1][1], NAMES.get(area, area), color=color, va="center", fontsize=9)
ax.set_xlim(min(p[0] for v in data.values() for p in v), 2028)
ax.set_xlabel("年份"); ax.set_ylabel("单产（吨/公顷）")
ax.spines[["top", "right"]].set_visible(False)
os.makedirs("output", exist_ok=True)
fig.tight_layout(); fig.savefig(os.path.join("output", "cereal_yield.png"))
print("已保存 output/cereal_yield.png。线末端的标注如有重叠，请自行调整。")
