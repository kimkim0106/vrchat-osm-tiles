#!/usr/bin/env python3
"""vmt_terrain.py - 床マップの地形 (標高) を焼いて R2 に置く (ワールド側の Issue #27)。

ワールドは床ごとに 1 本の生データ (.bin) を String Loading で取り、高さのテクスチャ (Texture2D、RGB24) と、Udon で読む
足元の高さに使う。床の範囲は v4 の床の manifest の levels[0] (base のズームとタイルの範囲) と同じ。

  焼く:   python vmt_terrain.py build OUT --public https://tiles.kimkim0106.net [--regions kobe,osaka | all] [--rebuild ...]
  上げる: python vmt_terrain.py upload OUT        (R2_ACCOUNT_ID / AWS_* / R2_BUCKET。r2_upload.py と同じ)

置き方 (R2 の公開 URL の下):
  terrain/v1/data/<SHA-256 の先頭 16 桁>.bin   標高 (下の形式)。名前は中身のハッシュなので、同じ名前なら中身も同じ
                                               (上げるのは R2 に無いものだけ。古いワールドが読むファイルは消さない)
  terrain/v1/floors/<地域>.json                 床の地形の索引 (毎回上げる)。ワールドの床を作るときに読み、bin の URL と寸法を焼き込む

小分け (索引の chunks / chunkRows): 同じ .bin を北から chunkRows 行ずつ (最後は残り) に切ったもの。名前は同じく中身のハッシュで
data/ に置く。iOS の String Loading は約 800 KB から結果を途中で切る (VRChat の Canny、2026-06) ので、ワールドはまとめた 1 本が
切れて届いたら小分けを順に取ってつなぐ。1 本は CHUNK_BYTES (256 KiB) 以下。索引に小分けが無い地域は、R2 の .bin を取って
分けるだけで標高タイルは取り直さない (--rebuild に入れたときだけ焼き直す)。

標高 (.bin) は gzip にしない (Content-Encoding なし、索引の httpEncoding = "identity")。VRChat の String Loading は
受信バッファの大きさを Content-Length で決めるので、gzip (Content-Length = 圧縮後) だと展開した中身が入りきらず
「capacity was less than the current size」で失敗する。iOS では毎回そうなった (2026-11-22 の利用者のログ。PC の実機では
起きなかった)。索引に httpEncoding が無い地域 (前に gzip で上げたもの) は、R2 の .bin を取って同じ名前で gzip なしで
上げ直す (中身は同じなので名前も同じ。ワールドに焼き込んだ URL はそのまま使える)。

.bin の形式: 床の base タイル 1 枚 = SAMPLES x SAMPLES 点 (既定 64)。1 行 = 東西に baseW x SAMPLES 点、行は北から南へ
baseH x SAMPLES 行。1 点 3 バイト (RGB24)。値は国土地理院の dem_png と同じ: x = R·2^16 + G·2^8 + B、x < 2^23 なら x × 0.01 m、
それより大きければ (x − 2^24) × 0.01 m。データなし (海、タイルが無い所) は 0 m。点はそのマスの中心の標高で、取った標高タイルの
画素の平均 (陸の画素が半分未満の点は 0 m。海岸で標高が海に引っぱられて下がるのを防ぐ)。Texture2D.LoadRawTextureData に
そのまま渡せる (行 0 = 北の端が v = 0)。

標高は国土地理院の標高タイル (dem_png、DEM10B。https://maps.gsi.go.jp/development/ichiran.html)。使うときは出典の表示が要る
(ワールドの説明板に書く)。取ったタイルは --cache に残す。取得は curl (Python の urllib はプロキシの後ろで途中で切れることがあった)。

標高タイルの木 (tree / tree-check / tree-upload。ワールド側 Issue #74 の D3、1 枚の地図用): 床ごとの 1 本ではなく、地図と同じ
タイルの一覧 (vmt_v5.py の tiles/japan-L.txt) から、標高を 4 分木のタイルで出す。ワールドは見えている範囲のタイルを取ってつなぐ。
  作る:     python vmt_terrain.py tree OUT [--list tiles/japan-L.txt] [--roots 113/50] [--map-zooms 5-13] [--public URL]
  確かめる: python vmt_terrain.py tree-check OUT
  上げる:   python vmt_terrain.py tree-upload OUT [--dry-run]   (R2 の terrain/v2/ だけ。terrain/v1/ には触れない)
  標高タイル (tz, x, y) = 地図のズーム tz + 2 のタイル 4 x 4 枚分 = 256 x 256 点 (地図のタイル 1 枚 = 64 点。床ごとの .bin と同じ細かさ)。
  1 本 196,608 バイト (小分けの上限 256 KiB 以下なので、iOS でも 1 回で取れる)。形式は床ごとの .bin と同じ (RGB24、0.01 m、行 0 = 北)。
  作るのは、一覧のそのズームのタイルを 1 枚でも含む標高タイルだけ。地図のズーム 5・6 (標高の z3・z4) は地図には無い段で、
  一覧の根 (z7) のタイルの祖先から作る (日本全体のような広い表示を 4 本以下で覆うため)。
  全部 0 m (海だけ) のタイルは置かず、索引の key を "" にする。
  OUT/terrain/v2/tiles/<tz>/<SHA-256 の先頭 16 桁>.bin と OUT/terrain/v2/index.json (段ごとの列 x / y / key / max。北から、西から)。
  索引はワールド側の Assets/VMT/Sample/terrain_v2_index.json に写し、地形の部品に URL を焼き込む (VRChat は URL を実行時に作れない)。

どの地域を焼くか: --public の terrain/v1/floors/<地域>.json がまだ無い地域と、--rebuild に指定した地域 (all で全部)。
国土地理院のデータは更新されることがあるので、焼き直すと中身 (ハッシュ) が変わりうる。そのときは新しい名前で置き、
床の索引だけが新しいものを指す (古い .bin は残るので、古いワールドはそのまま読める)。
"""
import argparse
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import time

import numpy as np
from PIL import Image

DEM_URL = "https://cyberjapandata.gsi.go.jp/xyz/dem_png/{z}/{x}/{y}.png"
TILE_PX = 256
MAX_DEM_ZOOM = 14          # dem_png (DEM10B) は z14 まで
PREFIX = "terrain/v1"
ATTRIBUTION = "国土地理院 標高タイル (DEM10B)"
USER_AGENT = "vrchat-osm-tiles-terrain/1"
CHUNK_BYTES = 256 * 1024   # 小分け 1 本の上限 (iOS の String Loading が切らない大きさ)
HTTP_ENCODING = "identity" # 標高は gzip にしない (上の説明)


def curl(url, out=None):
    """curl で取る。(HTTP の状態コード, 中身 or None)。out を渡すとそこに書く。--compressed で gzip の索引も展開する。"""
    args = ["curl", "-sS", "--compressed", "-A", USER_AGENT, "-w", "%{http_code}"]
    args += ["-o", out] if out else ["-o", "-"]
    r = subprocess.run(args + [url], capture_output=True)
    if out:
        code = r.stdout.decode().strip()[-3:]
        return code, None
    body, code = r.stdout[:-3], r.stdout[-3:].decode(errors="replace")
    return code, body


def fetch_json(url):
    for attempt in range(4):
        code, body = curl(url)
        if code == "200":
            return json.loads(body)
        if code == "404":
            return None
        time.sleep(2 ** attempt)
    sys.exit(f"取れなかった: {url} ({code})")


def fetch_dem(z, x, y, cache):
    """標高タイル 1 枚 (256 x 256 の m、データなしは NaN)。タイルが無ければ None。"""
    path = os.path.join(cache, str(z), str(x), f"{y}.png")
    missing = path + ".404"
    if os.path.exists(missing):
        return None
    if not os.path.exists(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        part = path + ".part"
        for attempt in range(5):
            code, _ = curl(DEM_URL.format(z=z, x=x, y=y), part)
            if code == "404":
                open(missing, "w").close()
                return None
            if code == "200":
                try:
                    Image.open(part).verify()
                    break
                except Exception:
                    pass
            if attempt == 4:
                sys.exit(f"標高タイルを取れなかった: z{z}/{x}/{y} ({code})")
            time.sleep(2 ** attempt)
        os.replace(part, path)
        time.sleep(0.05)  # 相手のサーバーに優しく
    with open(path, "rb") as f:
        img = Image.open(io.BytesIO(f.read())).convert("RGB")
    a = np.asarray(img, dtype=np.int64)
    v = (a[..., 0] << 16) | (a[..., 1] << 8) | a[..., 2]
    h = np.where(v < (1 << 23), v, v - (1 << 24)).astype(np.float64) * 0.01
    h[v == (1 << 23)] = np.nan
    return h


def bake(level, samples, cache):
    """床の base タイルの範囲 (manifest の levels[0]) の標高 (m、北の行から) と、使った標高タイルのズーム。"""
    bz, bx0, by0, bw, bh = level["z"], level["minX"], level["minY"], level["w"], level["h"]
    n = samples
    k = int(math.log2(n)) + 1                 # base タイル 1 枚 = 2n 画素 (平均して n 点にする)
    fz = min(bz + k - 8, MAX_DEM_ZOOM)
    px = TILE_PX << (fz - bz) if fz >= bz else TILE_PX >> (bz - fz)  # base タイル 1 枚の画素数 (一辺)
    if px < n:
        sys.exit(f"z{fz} の標高タイルでは base タイル 1 枚に {px} 画素しかない")
    if fz >= bz:
        s = 1 << (fz - bz)
        tx0, ty0, tx1, ty1 = bx0 * s, by0 * s, (bx0 + bw) * s, (by0 + bh) * s
        off_x = off_y = 0
    else:
        s = 1 << (bz - fz)
        tx0, ty0 = bx0 // s, by0 // s
        tx1, ty1 = -(-(bx0 + bw) // s), -(-(by0 + bh) // s)
        off_x, off_y = (bx0 - tx0 * s) * px, (by0 - ty0 * s) * px
    cols, rows = tx1 - tx0, ty1 - ty0
    big = np.full((rows * TILE_PX, cols * TILE_PX), np.nan)
    got = 0
    for j in range(rows):
        for i in range(cols):
            t = fetch_dem(fz, tx0 + i, ty0 + j, cache)
            if t is not None:
                big[j * TILE_PX:(j + 1) * TILE_PX, i * TILE_PX:(i + 1) * TILE_PX] = t
                got += 1
    area = big[off_y:off_y + bh * px, off_x:off_x + bw * px]
    f = px // n
    blocks = area.reshape(bh * n, f, bw * n, f)
    valid = ~np.isnan(blocks)
    cnt = valid.sum(axis=(1, 3))
    tot = np.where(valid, blocks, 0.0).sum(axis=(1, 3))
    hgt = np.where(cnt * 2 >= f * f, tot / np.maximum(cnt, 1), 0.0)
    return np.maximum(hgt, -100.0), fz, got, cols * rows


def encode(hgt):
    q = np.round(hgt / 0.01).astype(np.int64)
    q = np.where(q < 0, q + (1 << 24), q)
    return np.stack([(q >> 16) & 255, (q >> 8) & 255, q & 255], axis=-1).astype(np.uint8).tobytes()


def write_chunks(data, width, height, datadir, public):
    """data を北から行で切って datadir に置く。(1 本の行数, URL の並び)。"""
    row_bytes = width * 3
    if len(data) != row_bytes * height:
        sys.exit(f"大きさが違う: {len(data)} / {row_bytes * height}")
    n = max(1, math.ceil(len(data) / CHUNK_BYTES))
    rows = math.ceil(height / n)
    while rows * row_bytes > CHUNK_BYTES and rows > 1:
        rows -= 1
    urls = []
    for r0 in range(0, height, rows):
        part = data[r0 * row_bytes:min(height, r0 + rows) * row_bytes]
        key = f"{hashlib.sha256(part).hexdigest()[:16]}.bin"
        with open(os.path.join(datadir, key), "wb") as f:
            f.write(part)
        urls.append(f"{public}/{PREFIX}/data/{key}")
    return rows, urls


def add_chunks(index, datadir, public):
    """R2 にある索引の .bin を取り直して、まとめた 1 本と小分けを手元に置く (gzip なしで上げ直すため)。"""
    tmp = os.path.join(datadir, "_whole.tmp")
    code, _ = curl(index["url"], tmp)
    with open(tmp, "rb") as f:
        data = f.read()
    os.remove(tmp)
    if code != "200" or hashlib.sha256(data).hexdigest() != index["sha256"]:
        sys.exit(f"{index['region']}: {index['url']} を取れなかったか中身が違う ({code}, {len(data)} バイト)")
    with open(os.path.join(datadir, index["url"].rsplit("/", 1)[1]), "wb") as f:
        f.write(data)
    index["chunkRows"], index["chunks"] = write_chunks(data, index["width"], index["height"], datadir, public)
    index["httpEncoding"] = HTTP_ENCODING
    return index


def cmd_build(args):
    public = args.public.rstrip("/")
    with open("regions.json", encoding="utf-8") as f:
        names = [r["name"] for r in json.load(f)["regions"]]
    wanted = names if args.regions == "all" else [s for s in args.regions.split(",") if s]
    unknown = [s for s in wanted if s not in names]
    if unknown:
        sys.exit(f"regions.json に無い地域: {unknown}")
    rebuild = set(names if args.rebuild == "all" else [s for s in args.rebuild.split(",") if s])
    datadir = os.path.join(args.out, PREFIX, "data")
    floordir = os.path.join(args.out, PREFIX, "floors")
    os.makedirs(datadir, exist_ok=True)
    os.makedirs(floordir, exist_ok=True)
    made = 0
    for name in wanted:
        have = None if name in rebuild else fetch_json(f"{public}/{PREFIX}/floors/{name}.json")
        if have is not None:
            if have.get("chunks") and have.get("httpEncoding") == HTTP_ENCODING:
                print(f"{name}: R2 にあるので焼かない", flush=True)
                continue
            index = add_chunks(have, datadir, public)
            with open(os.path.join(floordir, f"{name}.json"), "w", encoding="utf-8") as f:
                json.dump(index, f, ensure_ascii=False, indent=1)
            made += 1
            print(f"{name}: R2 の .bin を gzip なしで置き直す (小分け {len(index['chunks'])} 本、{index['chunkRows']} 行ずつ)", flush=True)
            continue
        manifest = fetch_json(f"{public}/v4/floors/{name}/manifest.json")
        if manifest is None:
            print(f"{name}: 床の manifest が無いので飛ばす", flush=True)
            continue
        level = manifest["levels"][0]
        t0 = time.time()
        hgt, fz, got, total = bake(level, args.samples, args.cache)
        data = encode(hgt)
        digest = hashlib.sha256(data).hexdigest()
        key = f"{digest[:16]}.bin"
        with open(os.path.join(datadir, key), "wb") as f:
            f.write(data)
        land = hgt[hgt > 0]
        index = {
            "version": 1,
            "region": name,
            "url": f"{public}/{PREFIX}/data/{key}",
            "bytes": len(data),
            "sha256": digest,
            "encoding": "gsi-dem-rgb24",  # dem_png と同じ 24 bit、0.01 m。行 0 = 北の端
            "width": int(level["w"] * args.samples),
            "height": int(level["h"] * args.samples),
            "samplesPerTile": args.samples,
            "baseZoom": level["z"], "baseMinX": level["minX"], "baseMinY": level["minY"],
            "baseW": level["w"], "baseH": level["h"],
            "demZoom": fz,
            "max": round(float(hgt.max()), 2), "min": round(float(hgt.min()), 2),
            "p99": round(float(np.percentile(land, 99)), 2) if land.size else 0.0,
            "landFraction": round(float(land.size / hgt.size), 3),
            "attribution": ATTRIBUTION,
        }
        index["chunkRows"], index["chunks"] = write_chunks(data, index["width"], index["height"], datadir, public)
        index["httpEncoding"] = HTTP_ENCODING
        with open(os.path.join(floordir, f"{name}.json"), "w", encoding="utf-8") as f:
            json.dump(index, f, ensure_ascii=False, indent=1)
        made += 1
        print(f"{name}: {index['width']} x {index['height']}、最高 {index['max']} m、標高タイル z{fz} {got}/{total} 枚、"
              f"{len(data)} バイト → {key} ({time.time() - t0:.1f} 秒)", flush=True)
    print(f"焼いた地域 {made}")


TREE_PREFIX = "terrain/v2"
TREE_SPAN = 4              # 標高タイル 1 枚 = 地図のタイル TREE_SPAN x TREE_SPAN 枚 (ズームは 2 つ上)
TREE_SHIFT = 2
TREE_ROOT_ZOOM = 7         # 地図の一覧の根の段 (vmt_v5.ROOT_ZOOM と同じ)。これより粗い段は、根のタイルの祖先から決める


def tree_wanted(tiles, zt):
    """地図のズーム zt の段に要る標高タイル (x, y) の並び (北から、西から)。zt が根の段より粗ければ、根のタイルの祖先。"""
    if zt >= TREE_ROOT_ZOOM:
        cells = {(x, y) for z, x, y in tiles if z == zt}
    else:
        sh = TREE_ROOT_ZOOM - zt
        cells = {(x >> sh, y >> sh) for z, x, y in tiles if z == TREE_ROOT_ZOOM}
    return sorted({(x >> TREE_SHIFT, y >> TREE_SHIFT) for x, y in cells}, key=lambda p: (p[1], p[0]))


def tree_tile(zt, x, y, samples, cache):
    """標高タイル 1 枚を焼く。(中身のバイト列 (全部 0 m なら None), 最高点, 使った標高タイルのズーム)。"""
    level = {"z": zt, "minX": x << TREE_SHIFT, "minY": y << TREE_SHIFT, "w": TREE_SPAN, "h": TREE_SPAN}
    hgt, dem_zoom, _, _ = bake(level, samples, cache)
    return (encode(hgt) if hgt.any() else None), round(float(hgt.max()), 1), dem_zoom


def cmd_tree(args):
    """タイルの一覧から、標高タイルの木を OUT/terrain/v2/ に作る。"""
    from concurrent.futures import ThreadPoolExecutor
    import vmt_v5
    tiles = vmt_v5.read_tiles(args.list)
    if args.roots:
        roots = {tuple(int(v) for v in s.split("/")) for s in args.roots.split(",") if s}
        tiles = {t for t in tiles if (t[1] >> (t[0] - vmt_v5.ROOT_ZOOM), t[2] >> (t[0] - vmt_v5.ROOT_ZOOM)) in roots}
    z0, _, z1 = args.map_zooms.partition("-")
    z0, z1 = int(z0), int(z1 or z0)
    if z0 < TREE_SHIFT + 1:
        sys.exit("--map-zooms の下は 3 以上")
    public = args.public.rstrip("/")
    n = args.samples * TREE_SPAN
    levels, total, made, flat = [], 0, 0, 0
    t0 = time.time()
    for zt in range(z0, z1 + 1):
        tz = zt - TREE_SHIFT
        want = tree_wanted(tiles, zt)
        cols = {"x": [], "y": [], "key": [], "max": []}
        ddir = os.path.join(args.out, TREE_PREFIX, "tiles", str(tz))
        os.makedirs(ddir, exist_ok=True)
        dem_zoom = None
        # 標高タイル 1 枚が使う国土地理院のタイルはほかの標高タイルと重ならないので、並べて取ってよい
        with ThreadPoolExecutor(max(1, args.jobs)) as ex:
            results = list(ex.map(lambda p: tree_tile(zt, p[0], p[1], args.samples, args.cache), want))
        for (x, y), (data, top, dz) in zip(want, results):
            dem_zoom = dz
            key = ""
            if data is not None:
                key = hashlib.sha256(data).hexdigest()[:16]
                path = os.path.join(ddir, f"{key}.bin")
                if not os.path.exists(path) or os.path.getsize(path) != len(data):
                    with open(path + ".part", "wb") as f:
                        f.write(data)
                    os.replace(path + ".part", path)
                made += 1
                total += len(data)
            else:
                flat += 1
            cols["x"].append(x)
            cols["y"].append(y)
            cols["key"].append(key)
            cols["max"].append(top)
        levels.append({"z": tz, "mapZoom": zt, "demZoom": dem_zoom, "count": len(want), **cols})
        print(f"z{tz} (地図の z{zt}): 標高タイル {len(want)} 枚 (うち全部 0 m が {cols['key'].count('')} 枚)、"
              f"{time.time() - t0:.0f} 秒", flush=True)
    index = {"version": 2, "encoding": "gsi-dem-rgb24", "samplesPerTile": args.samples, "tileSamples": n,
             "tileBytes": n * n * 3, "mapZoomShift": TREE_SHIFT, "base": f"{public}/{TREE_PREFIX}/tiles/",
             "httpEncoding": HTTP_ENCODING, "attribution": ATTRIBUTION,
             "tiles": made, "bytes": total, "levels": levels}
    with open(os.path.join(args.out, TREE_PREFIX, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, separators=(",", ":"))
    print(f"標高タイル {made} 枚 ({total / 1e6:.1f} MB)、全部 0 m で置かないもの {flat} 枚 -> {os.path.join(args.out, TREE_PREFIX)}")


def tree_files(out):
    """OUT/terrain/v2/index.json を読み、索引が指すファイルを確かめる。(索引, [(R2 のキー, 手元のパス)])。
    見るもの: ファイルがあるか、大きさ、名前が中身のハッシュか、同じ段に同じ (x, y) が 2 回無いか、段が続いているか。"""
    root = os.path.join(out, TREE_PREFIX)
    with open(os.path.join(root, "index.json"), encoding="utf-8") as f:
        index = json.load(f)
    if index.get("version") != 2 or index["tileBytes"] != index["tileSamples"] ** 2 * 3:
        sys.exit("索引の版か大きさがおかしい")
    files, errors, prev = {}, [], None
    for lv in index["levels"]:
        tz = lv["z"]
        if prev is not None and tz != prev + 1:
            errors.append(f"段がとんでいる: z{prev} の次が z{tz}")
        prev = tz
        cols = [lv["x"], lv["y"], lv["key"], lv["max"]]
        if any(len(c) != lv["count"] for c in cols):
            errors.append(f"z{tz}: 列の長さが count と違う")
            continue
        seen = set()
        for x, y, key in zip(lv["x"], lv["y"], lv["key"]):
            if (x, y) in seen or not (0 <= x < (1 << tz) and 0 <= y < (1 << tz)):
                errors.append(f"z{tz}/{x}/{y}: 重なっているか範囲の外")
            seen.add((x, y))
            if not key:
                continue
            rel = f"tiles/{tz}/{key}.bin"
            path = os.path.join(root, rel)
            if not os.path.exists(path):
                errors.append(f"{rel}: 無い")
                continue
            with open(path, "rb") as f:
                data = f.read()
            if len(data) != index["tileBytes"] or hashlib.sha256(data).hexdigest()[:16] != key:
                errors.append(f"{rel}: 大きさか中身が名前と違う")
            files[f"{TREE_PREFIX}/{rel}"] = path
    if errors:
        sys.exit("標高タイルの木がおかしい:\n  " + "\n  ".join(errors[:20]) + (f"\n  ... ほか {len(errors) - 20} 件" if len(errors) > 20 else ""))
    return index, sorted(files.items())


def cmd_tree_check(args):
    index, files = tree_files(args.out)
    size = sum(os.path.getsize(p) for _, p in files)
    print(f"標高タイルの木: {len(index['levels'])} 段 (z{index['levels'][0]['z']}〜z{index['levels'][-1]['z']})、"
          f"ファイル {len(files)} 個、{size / 1e6:.1f} MB。索引と合っている")
    for lv in index["levels"]:
        n = sum(1 for k in lv["key"] if k)
        print(f"  z{lv['z']} (地図の z{lv['mapZoom']}、国土地理院の z{lv['demZoom']}): {lv['count']} 枚、置くもの {n} 枚、"
              f"最高 {max(lv['max'], default=0)} m")


def cmd_tree_upload(args):
    """OUT/terrain/v2/ を R2 の terrain/v2/ に上げる。tiles/ は R2 に無いものだけ (名前が同じなら中身も同じ)、最後に index.json。
    terrain/v2/ の外 (terrain/v1/、v4/、v5/) には触れない。R2 から消すものも無い。標高は gzip にしない (冒頭の説明)。"""
    index, files = tree_files(args.out)
    size = sum(os.path.getsize(p) for _, p in files)
    if args.dry_run:
        print(f"{TREE_PREFIX}: 標高タイル {len(files)} 個 ({size / 1e6:.1f} MB) と index.json (R2 にあるものとは比べていない。上げていない)")
        return
    import shutil
    import tempfile
    import r2_upload as r
    for k in ("R2_ACCOUNT_ID", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "R2_BUCKET"):
        if not os.environ.get(k):
            sys.exit(f"環境変数 {k} が無い")
    bucket = os.environ["R2_BUCKET"]
    have = r.list_keys(bucket, f"{TREE_PREFIX}/tiles/")
    todo = [(k, p) for k, p in files if k not in have]
    print(f"{TREE_PREFIX}: 標高タイル {len(todo)} 個を上げる (R2 にあるもの {len(have)} 個)", flush=True)
    with tempfile.TemporaryDirectory(dir=args.out) as tmp:
        for key, p in todo:
            dst = os.path.join(tmp, "store", os.path.relpath(key, TREE_PREFIX))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.link(p, dst)
            except OSError:
                shutil.copyfile(p, dst)
        if todo:
            r.aws("s3", "cp", os.path.join(tmp, "store"), f"s3://{bucket}/{TREE_PREFIX}/", "--recursive", "--only-show-errors",
                  "--exclude", "*", "--include", "*.bin", "--content-type", r.TYPES[".bin"], "--cache-control", r.CACHE)
        # 索引はタイルを上げた後で (索引が指すタイルが無い時間を作らない)
        staged = os.path.join(tmp, "index.json")
        r.stage_file(os.path.join(args.out, TREE_PREFIX, "index.json"), staged)
        r.aws("s3", "cp", staged, f"s3://{bucket}/{TREE_PREFIX}/index.json", "--only-show-errors",
              "--content-type", r.TYPES[".json"], "--content-encoding", "gzip", "--cache-control", "no-cache")
    print(f"{TREE_PREFIX}: index.json を上げた", flush=True)


def cmd_upload(args):
    import r2_upload  # aws CLI と gzip の手順は R2 の地域と同じ
    bucket = os.environ["R2_BUCKET"]
    root = os.path.join(args.out, PREFIX)
    staged = os.path.join(args.out, "_staged")
    # 標高は gzip にせず、手元にあるものは R2 にあっても上げ直す (前に gzip で上げたものを置き換えるため。
    # 手元にあるのは、この実行で焼いたか置き直した地域の分だけ)
    datadir = os.path.join(root, "data")
    n = len([s for s in os.listdir(datadir) if s.endswith(".bin")])
    print(f"標高 {n} 本を gzip なしで上げる", flush=True)
    if n:
        r2_upload.aws("s3", "cp", datadir, f"s3://{bucket}/{PREFIX}/data/", "--recursive", "--only-show-errors",
                      "--exclude", "*", "--include", "*.bin",
                      "--content-type", r2_upload.TYPES[".bin"], "--cache-control", r2_upload.CACHE)
    # 索引はデータを上げた後で (索引が指す .bin が無い時間を作らない)
    floors = os.path.join(root, "floors")
    names = sorted(os.listdir(floors))
    for name in names:
        r2_upload.stage_file(os.path.join(floors, name), os.path.join(staged, PREFIX, "floors", name))
    if names:
        r2_upload.put_tree(os.path.join(staged, PREFIX, "floors"), bucket, f"{PREFIX}/floors/", [".json"])
    print(f"床の索引 {len(names)} 個を上げた", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="標高を焼く")
    b.add_argument("out")
    b.add_argument("--public", required=True, help="R2 の公開 URL (床の manifest を取り、索引の URL に使う)")
    b.add_argument("--regions", default="all", help="焼く地域 (カンマ区切り、all で全部)")
    b.add_argument("--rebuild", default="", help="R2 にあっても焼き直す地域 (カンマ区切り、all で全部)")
    b.add_argument("--samples", type=int, default=64, help="base タイル 1 枚の一辺の点の数")
    b.add_argument("--cache", default="build/dem-cache", help="取った標高タイルの置き場所")
    t = sub.add_parser("tree", help="タイルの一覧から標高タイルの木を作る")
    t.add_argument("out")
    t.add_argument("--list", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "tiles", "japan-L.txt"))
    t.add_argument("--roots", default="", help="この根 (z7) のタイル x/y の下だけ (カンマ区切り。試し用)")
    t.add_argument("--map-zooms", default="5-13", help="標高を出す地図のズーム (標高タイルのズームはこれより 2 小さい。"
                   "7 より粗い段は地図には無いが、広い表示を少ない本数で覆うために作る)")
    t.add_argument("--jobs", type=int, default=4, help="並べて焼く標高タイルの数 (国土地理院のサーバーに同時に出す要求の数)")
    t.add_argument("--public", default="https://tiles.kimkim0106.net", help="R2 の公開 URL (索引の base に使う)")
    t.add_argument("--samples", type=int, default=64, help="地図のタイル 1 枚の一辺の点の数")
    t.add_argument("--cache", default="build/dem-cache", help="取った標高タイルの置き場所")
    u = sub.add_parser("upload", help="焼いたものを R2 に上げる")
    u.add_argument("out")
    c = sub.add_parser("tree-check", help="標高タイルの木の索引とファイルが合っているか確かめる")
    c.add_argument("out")
    tu = sub.add_parser("tree-upload", help="標高タイルの木を R2 の terrain/v2/ に上げる")
    tu.add_argument("out")
    tu.add_argument("--dry-run", action="store_true", help="上げずに数だけ出す")
    args = ap.parse_args()
    if args.cmd == "build":
        cmd_build(args)
    elif args.cmd == "tree":
        cmd_tree(args)
    elif args.cmd == "tree-check":
        cmd_tree_check(args)
    elif args.cmd == "tree-upload":
        cmd_tree_upload(args)
    else:
        cmd_upload(args)


if __name__ == "__main__":
    main()
