"""
从开源项目 Open Endfield Map (Terra-Online/Atlos, AGPL-3.0) 下载点位数据并转换为本软件使用的精简格式。

用法:  python tools/build_data.py            # 自动从 GitHub 下载最新数据
       python tools/build_data.py <Atlos解压目录>
输出:  web/data/markers.json
"""
import io
import json
import os
import sys
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "web", "data", "markers.json")
ZIP_URL = "https://codeload.github.com/Terra-Online/Atlos/zip/refs/heads/main"

CATEGORY_ZH = {
    "poi/collection": "收集品",
    "poi/exploration": "探索",
    "poi/combat": "战斗挑战",
    "resource/natural": "自然资源",
    "resource/valuable": "珍贵资源",
    "general/facility": "设施",
    "enemy/mob": "敌人",
    "enemy/boss": "首领",
    "npc/npc": "NPC",
    "files/archives": "档案",
}
CATEGORY_ORDER = list(CATEGORY_ZH.keys())

REGION_ZH = {
    "Valley_4": "四号谷地",
    "Wuling": "武陵",
    "Dijiang": "帝江号",
    "Weekraid_1": "危境预演",
}

# 高亮显示（默认开启）的类型
DEFAULT_ON = ["aurylene", "crate_i", "crate_ii", "crate_iii", "cratesurprise", "cratelocked"]


def load_source(arg):
    """返回一个 read(relpath)->bytes 的函数"""
    if arg and os.path.isdir(arg):
        base = arg
        for cand in (arg, os.path.join(arg, "Atlos-main")):
            if os.path.isdir(os.path.join(cand, "talos")):
                base = cand
        return lambda p: open(os.path.join(base, p), "rb").read(), lambda d: os.listdir(os.path.join(base, d))

    print("下载数据:", ZIP_URL)
    data = urllib.request.urlopen(ZIP_URL, timeout=120).read()
    zf = zipfile.ZipFile(io.BytesIO(data))
    prefix = zf.namelist()[0].split("/")[0] + "/"
    names = zf.namelist()

    def read(p):
        return zf.read(prefix + p.replace("\\", "/"))

    def listdir(d):
        d = prefix + d.replace("\\", "/").rstrip("/") + "/"
        return sorted({n[len(d):].split("/")[0] for n in names if n.startswith(d) and n != d})

    return read, listdir


def main():
    read, listdir = load_source(sys.argv[1] if len(sys.argv) > 1 else None)
    j = lambda p: json.loads(read(p).decode("utf-8"))

    types = j("talos/src/data/marker/type.json")
    zh = j("talos/src/locale/data/game/zh-CN.json")["markerType"]["key"]
    regions = j("talos/src/data/map/region.json")
    coverage = j("talos/src/data/map/tileCoverage.json")["regions"]

    sub2region = {s: r for r, cfg in regions.items() for s in cfg["subregions"]}

    out_types = {}
    out_markers = []
    counts = {}
    data_dir = "talos/src/data/marker/data"
    for fn in listdir(data_dir):
        if not fn.endswith(".json"):
            continue
        sub = fn[:-5]
        region = sub2region.get(sub)
        if not region:
            continue
        for raw in j(f"{data_dir}/{fn}"):
            if isinstance(raw, list):
                mid, z, x, _y, _tier, tkey = raw[:6]
            else:
                pos = raw.get("pos") or [0, 0, 0]
                mid, z, x, tkey = raw["id"], raw.get("z", pos[0]), raw.get("x", pos[1]), raw.get("type")
            t = types.get(tkey or "")
            if not t:
                continue
            cat = f'{t["category"]["main"]}/{t["category"]["sub"]}'
            if cat == "files/archives":
                key = "archive"
                if key not in out_types:
                    out_types[key] = {"name": "档案", "cat": cat}
            else:
                key = tkey
                if key not in out_types:
                    out_types[key] = {"name": zh.get(tkey) or t.get("name") or tkey, "cat": cat}
            out_markers.append([str(mid), round(z, 2), round(x, 2), key, region])
            counts[key] = counts.get(key, 0) + 1

    for k, v in out_types.items():
        v["count"] = counts.get(k, 0)
        v["on"] = k in DEFAULT_ON

    out_regions = {}
    for r, cfg in regions.items():
        cov = coverage.get(r, {})
        zooms = [int(z) for z, layers in cov.items() if any(layers.get("", {}).values())]
        out_regions[r] = {
            "name": REGION_ZH.get(r, r),
            "center": [cfg["initialCenter"]["lat"], cfg["initialCenter"]["lng"]],
            "zoom": cfg["initialZoom"],
            "maxNativeZoom": max(zooms) if zooms else 3,
        }

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    result = {
        "source": "Open Endfield Map / Terra-Online/Atlos (AGPL-3.0) https://github.com/Terra-Online/Atlos",
        "regions": out_regions,
        "categories": [{"key": c, "name": CATEGORY_ZH[c]} for c in CATEGORY_ORDER],
        "types": out_types,
        "markers": out_markers,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
    print(f"完成: {len(out_markers)} 个点位, {len(out_types)} 种类型 -> {OUT}")
    for k in DEFAULT_ON:
        if k in out_types:
            print(f"  {out_types[k]['name']}: {out_types[k]['count']}")


if __name__ == "__main__":
    main()
