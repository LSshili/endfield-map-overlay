"""按点位 ID 与同类坐标生成实景图索引。只记录公开编号，图片按点击加载。"""
import argparse
import json
import math
from pathlib import Path
import subprocess
import urllib.request


ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'web/data'
ET_MAPS = {
    'map01': 'Valley_4', 'map02': 'Wuling',
    'indie_dg016': 'Wuling', 'dung01_wrdg001': 'Weekraid_1',
}
# 由同区域、同类别的点云拟合，像素坐标 (lng,-lat) = (gs.x,-gs.y) * scale + offset。
# 每套底图有独立的比例与偏移。最后一个数是允许的最大误差（地图单位）。
GS_MAPS = {
    167: ('Valley_4', 682.743, 682.958, 999.958, 989.474, 7.5),
    168: ('Wuling', 713.667, 714.373, 1032.508, 1799.906, 4.5),
    218: ('Wuling', 310.148, 310.682, 1216.232, 1922.800, 6.0),
    219: ('Wuling', 513.847, 513.976, 1148.164, 955.944, 4.5),
    169: ('Weekraid_1', 1196.437, 1204.354, 1543.613, 1649.777, 25.0),
}
GS_TYPES = {
    '储藏箱Ⅰ': 'crate_i', '储藏箱Ⅱ': 'crate_ii', '储藏箱Ⅲ': 'crate_iii',
    '储藏箱Ⅳ': 'cratesurprise', '锁闭储藏箱': 'cratelocked', '醚质': 'aurylene',
    '隐形醚质': 'aurylene', '故障机器人': 'delta_bot', '采录桩': 'protocol_dl',
    '协议采录桩': 'protocol_dl',
}


def gamersky(path, params):
    req = urllib.request.Request(
        'https://mapapi.gamersky.com/' + path, data=json.dumps(params).encode(),
        headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=16) as res:
        data = json.load(res)
    if data.get('error'):
        raise ValueError(f'读取游民星空点位失败 {path}')
    return data


def fetch(folder):
    folder.mkdir(parents=True, exist_ok=True)
    for key in ET_MAPS:
        url = f'https://endfieldtools.dev/localdb/optimized/map/{key}-data.json'
        target = folder / f'et-{key}.json'
        subprocess.run(['curl.exe', '-fsS', '--max-time', '60', url, '-o', str(target)], check=True)
    for number in GS_MAPS:
        config = gamersky('map/getMap', {'gameMapId': number})['map']
        ids = [c['id'] for group in config['landmarkCatalogGroups']
               for c in group['landmarkCatalogs'] if c['name'] in GS_TYPES]
        if not ids:
            raise ValueError(f'无法识别点位类别 {number}')
        data = gamersky('landmark/getLandmarkList',
                         {'gameMapId': number, 'catalogIdsSelected': ids, 'keyword': None})
        (folder / f'list{number}.json').write_text(json.dumps(data), encoding='utf-8')


def build(db, folder):
    markers = {row[0]: row for row in db['markers']}
    result = {}
    for name, region in ET_MAPS.items():
        data = json.loads((folder / f'et-{name}.json').read_bytes())
        for point in data['poiData']:
            mid = str(point.get('levelLogicId'))
            row = markers.get(mid)
            if not row or row[4] != region or not point['id'].endswith('_' + mid):
                continue
            # 仅引用与当前地图 ID 一致的公开点位，不从相邻点猜测截图。
            result[mid] = [point['id'].rsplit('_', 1)[0], 0]

    candidates = {}
    for number, (region, sx, sy, dx, dy, max_error) in GS_MAPS.items():
        by_kind = {}
        for mid, lat, lng, kind, area in db['markers']:
            if area == region:
                kind = 'protocol_dl' if kind == 'protocol_dl_ii' else kind
                by_kind.setdefault(kind, []).append((mid, lng, -lat))
        for remote in json.loads((folder / f'list{number}.json').read_bytes())['landmarks']:
            kind = GS_TYPES.get(remote['landmarkCatalogName'])
            if kind not in by_kind:
                continue
            x, y = remote['x'] * sx + dx, -remote['y'] * sy + dy
            near = sorted((math.hypot(x - a, y - b), mid) for mid, a, b in by_kind[kind])
            err, mid = near[0]
            if err > max_error or (len(near) > 1 and near[1][0] < err * 1.3):
                continue
            candidates.setdefault(mid, []).append((err, remote['id']))
    for mid, choices in candidates.items():
        choices.sort()
        if len(choices) == 1 or choices[0][0] * 1.5 < choices[1][0]:
            result.setdefault(mid, ['', 0])[1] = choices[0][1]
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from-cache', type=Path, help='复用已有的第三方地图数据目录')
    args = parser.parse_args()
    folder = args.from_cache or ROOT / 'cache' / 'scene-sources'
    if not args.from_cache:
        fetch(folder)
    db = json.loads((DATA / 'markers.json').read_bytes())
    refs = build(db, folder)
    (DATA / 'scenes.json').write_text(json.dumps(refs, separators=(',', ':'), sort_keys=True),
                                      encoding='utf-8')
    for name in db['regions']:
        ids = [mid for mid, _, _, kind, region in db['markers']
               if name == region and (kind.startswith('crate') or kind == 'aurylene')]
        print(name, len(ids), '点位，编号对应', sum(bool(refs.get(mid, [''])[0]) for mid in ids),
              '坐标对应', sum(bool(refs.get(mid, ['', 0])[1]) for mid in ids))
