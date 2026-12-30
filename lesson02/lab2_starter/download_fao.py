"""
参考脚本（基础档）：从 FAOSTAT 整包下载作物数据，取出单产。

用法：
    python download_fao.py                      # 下载并提取谷物单产
    python download_fao.py "Maize (corn)"       # 换品类
    python download_fao.py --zip 本地压缩包.zip  # 已经手动下载时

先让智能体自己写，写完再和这份对照。只用 Python 标准库。
"""
import csv, datetime, io, os, sys, urllib.request, zipfile

URL = ("https://bulks-faostat.fao.org/production/"
       "Production_Crops_Livestock_E_All_Data_(Normalized).zip")
AREAS = ["China, mainland", "India", "United States of America", "Brazil", "Viet Nam"]
YEARS = range(1991, 2024)
OUT = os.path.join("data", "processed", "yield_panel.csv")


def main(argv):
    zpath = None
    if "--zip" in argv:
        i = argv.index("--zip"); zpath = argv[i + 1]; del argv[i:i + 2]
    item = argv[0] if argv else "Cereals, primary"
    if zpath is None:
        os.makedirs(os.path.join("data", "raw"), exist_ok=True)
        zpath = os.path.join("data", "raw", f"faostat_qcl_{datetime.date.today():%Y%m%d}.zip")
        print("下载", URL)
        urllib.request.urlretrieve(URL, zpath)
    rows, items = [], set()
    with zipfile.ZipFile(zpath) as z:
        name = max((n for n in z.namelist() if n.endswith("(Normalized).csv")),
                   key=lambda n: z.getinfo(n).file_size)
        with z.open(name) as f:
            for r in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace")):
                items.add(r["Item"])
                if (r["Item"] == item and r["Element"] == "Yield"
                        and r["Area"] in AREAS and int(r["Year"]) in YEARS):
                    rows.append({"area": r["Area"], "item": item, "year": int(r["Year"]),
                                 "unit": r["Unit"], "value": r["Value"]})
    if not rows:
        near = sorted(i for i in items if item.split()[0].strip(",").lower() in i.lower())
        sys.exit(f"没有匹配的记录。相近的品类名：{near[:20]}")
    rows.sort(key=lambda r: (r["area"], r["year"]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
    keys = {(r["area"], r["year"]) for r in rows}
    print(f"已保存 {OUT}：{len(rows)} 行，不重复组合 {len(keys)}，应有 {len(AREAS) * len(YEARS)}")
    print("单位：", sorted({r["unit"] for r in rows}))
    for a in AREAS:
        miss = [y for y in YEARS if (a, y) not in keys]
        print(f"  {a}: 缺失年份 {miss if miss else '无'}")


if __name__ == "__main__":
    main(sys.argv[1:])
