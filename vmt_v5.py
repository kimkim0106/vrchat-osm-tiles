#!/usr/bin/env python3
"""vmt_v5.py - VMT-DT v5: 地域の表ではなく「タイルの一覧」から焼く (ワールド側 Issue #74 の D1・D2)。

v4 (vmt_v4.py) は regions.json の地域の四角ごとに焼き、重なったタイルの持ち主を決めていた。v5 は 1 枚の地図
(ワールドの VmtSeamlessFloor) のために、焼くタイルを一覧 (tiles/japan-L.txt) で決め、一覧をまとまり (バッチ) に分けて焼く。
タイルの形式は 5 (vmt_bake.py --tile-format 5)。v4 の焼き方・Release・配信中のファイルには触れない (置き場所は v5/ だけ)。

  - 一覧: 1 行 = "z y x0-x1 x0-x1 ..." (続いた x をまとめる。'#' から後ろはコメント)。z7 (根) から z14 まで、
    兄弟 4 枚と親がそろっていること (check が確かめる)。作り方は README の「v5: タイルの一覧から焼く」。
  - 作り方はズームで決まる (v4 と同じ): z7〜z11 は広域の作り方 (地名は国土数値情報の点、境界は県境だけ、日本語だけ)、
    z12 から上は都市の作り方 (OpenStreetMap の地名と POI、日本語と英語)。
  - バッチ: 一覧のタイルを、祖先のタイルで分けたもの。広域 (z7〜z11) は z5 の祖先ごと (名前 w5-<x>-<y>)、
    都市 (z12〜z14) は z7 の祖先ごと (c7-<x>-<y>)。タイルはちょうど 1 つのバッチに入るので、同じタイルを 2 回焼かない。
    1 バッチ = Actions の 1 job = Release (タグ v5) の <バッチ>.tar.gz。Release にあるバッチは焼かない (途中で止まっても続きから)。
  - 後から一覧を広げたとき: Release にあるバッチの持ち物 (<バッチ>.own.json.gz) は変えない。足したタイルだけを
    同じ祖先の新しいバッチ (c7-113-50.2 のように番号を付ける) にする。ラベルも、前に置いたもの (<バッチ>.labels.json.gz) は
    動かさずに隣を足す (vmt_v4.py と同じ)。
  - 元データ: 一覧の範囲を覆う MBTiles を 1 本作る (source。planetiler を z14 までと、SA・PA と路線名のレイヤー)。
    どのバッチも同じ MBTiles から焼くので、バッチの境目で元データの日付がずれない。
  - 手順は v4 と同じ 3 段: candidates (バッチごとにラベルの候補) → labels (全部合わせて 1 回で置く) → bake (バッチごとに焼いてシートに)。
  - 配る形 (publish): v4 と同じく、中身のハッシュの名前で置く。
      v5/sheets/<z>/<ハッシュ>.png / .bin      シート (.bin は BIN_ZOOMS のズームだけ)
      v5/bingroups/<z>/<ハッシュ>.bin         まとめた .bin
      v5/batches/<バッチ>/manifest.json       バッチのタイルを並べた manifest (シートは R2 の絶対 URL。ワールド側の
                                              Tools/SeamlessIndex/build_index.py --dist v5 が読む形)
      v5/index.json                           バッチの一覧と大きさ、行き先 (regions.json の地域の範囲。ワールドの行き先のボタン用)
    予備の Pages に置くシート (--pages) は、z13 までの全部と、PAGES_Z14_REGIONS の地域の z14 (PNG だけ)。
    manifest のシートに "pages": true が付く。

使い方 (手元。--list を付けなければ tiles/japan-L.txt):
  python vmt_v5.py check                                         # 一覧が木としてそろっているか、バッチの数
  python vmt_v5.py subset --roots 113/50 --out work/test.txt     # 試し用に、根 (z7) を選んだ一覧を作る (tiles/test-kanto-east.txt は 114/50)
  python vmt_v5.py source --list L --area japan --tools TOOLS --work WORK          # MBTiles (WORK/v5-source.mbtiles)
  python vmt_v5.py candidates --list L --mbtiles M --tools TOOLS --out WORK/cands  # --part k/n で分けられる
  python vmt_v5.py labels --list L --cands WORK/cands --plans WORK/plans --tools TOOLS
  python vmt_v5.py bake --list L --batch c7-113-50 --mbtiles M --plans WORK/plans --site SITE --tools TOOLS --out WORK/pack
  python vmt_v5.py publish --site SITE --r2 R2DIR --pages PAGESDIR --r2-url https://tiles.kimkim0106.net
  python vmt_v5.py upload R2DIR [--dry-run]                      # R2 の v5/ にだけ上げる (r2_upload.py と同じ環境変数)
--inventory には Release にあるバッチの持ち物の一覧 ({バッチ: [[z, x, y], ...]}。inventory コマンドが作る) を渡す。
"""
import argparse
import datetime
import glob
import gzip
import json
import math
import os
import shutil
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_site as b  # noqa: E402
import vmt_v4 as v4     # noqa: E402

DIST = "v5"
TILE_FORMAT = 5             # vmt_bake.py --tile-format (STRIP_FORMAT)
MANIFEST_VERSION = 3        # vmt_pack.py の STREAM_VERSION
DEFAULT_LIST = os.path.join(HERE, "tiles", "japan-L.txt")
ROOT_ZOOM = 7               # 木の根の段
MAX_ZOOM = 14
WIDE_MAX_ZOOM = v4.WIDE_MAX_ZOOM
BATCH_ZOOM = {"wide": 5, "city": 7}   # バッチを分ける祖先のズーム
BATCH_PREFIX = {"wide": "w", "city": "c"}
LANGS = b.GLYPH_LANGS       # ラベルの言語の塊 (広域は vmt_bake.py が ja だけにする)
# 作り方 (v4 の regions.json の広域・都市の地域と同じ値。同じズームのタイルは、どのバッチが焼いても同じ中身にする)
STYLES = {
    "wide": {"wide": True, "lang": "ja", "wideLabels": "labels/wide_japan.json", "boundaryLevels": [4], "labelVerts": 98280},
    "city": {"lang": "ja"},
}
BIN_ZOOMS = (13,)           # シートごとの .bin も置くズーム (ほかはまとめた .bin と PNG)
PAGES_MAX_ZOOM = 13         # 予備の Pages に全部置くズーム (これ以下)
PAGES_Z14_REGIONS = ("tokyo",)   # それより細かいズームも Pages に置く地域 (regions.json の名前)
# 配る manifest のタイルに残す欄 (ワールド側の Tools/SeamlessIndex/build_index.py が読むもの)
TILE_KEYS = ("z", "x", "y", "vertices", "labelVertices", "chunks", "texels", "glyphsByLang", "sheet", "row", "col")
SOURCE_NAME = "v5-source"   # MBTiles の名前 (WORK/v5-source.mbtiles)


# ---------------------------------------------------------------- 一覧

def read_tiles(path):
    """一覧を読む。{(z, x, y)}。.gz でもよい。"""
    opener = gzip.open if path.endswith(".gz") else open
    out = set()
    with opener(path, "rt", encoding="utf-8") as f:
        for n, line in enumerate(f, 1):
            parts = line.split("#", 1)[0].split()
            if not parts:
                continue
            try:
                z, y = int(parts[0]), int(parts[1])
                for run in parts[2:]:
                    x0, _, x1 = run.partition("-")
                    for x in range(int(x0), int(x1 or x0) + 1):
                        out.add((z, x, y))
            except ValueError:
                sys.exit(f"{path}:{n}: 読めない行 ({line.strip()[:40]})")
    return out


def write_tiles(path, tiles, header=()):
    """一覧を書く (z、y、x の順。続いた x は x0-x1)。"""
    rows = {}
    for z, x, y in tiles:
        rows.setdefault((z, y), []).append(x)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "wt", encoding="utf-8", newline="\n") as f:
        for line in header:
            f.write(f"# {line}\n")
        for (z, y) in sorted(rows):
            xs, runs, i = sorted(rows[(z, y)]), [], 0
            while i < len(xs):
                j = i
                while j + 1 < len(xs) and xs[j + 1] == xs[j] + 1:
                    j += 1
                runs.append(f"{xs[i]}-{xs[j]}" if j > i else str(xs[i]))
                i = j + 1
            f.write(f"{z} {y} {' '.join(runs)}\n")


def check_tree(tiles):
    """一覧が木としてそろっているか。食い違いの文の並びを返す (無ければ空)。"""
    out = []
    zs = sorted({z for z, _, _ in tiles})
    if not zs:
        return ["タイルが 1 枚も無い"]
    if zs[0] != ROOT_ZOOM or zs[-1] > MAX_ZOOM or zs != list(range(zs[0], zs[-1] + 1)):
        out.append(f"ズームが z{ROOT_ZOOM} から続いていない ({zs})")
    no_parent = no_sibling = 0
    for z, x, y in tiles:
        if z == ROOT_ZOOM:
            continue
        if (z - 1, x >> 1, y >> 1) not in tiles:
            no_parent += 1
        if any((z, (x & ~1) + i, (y & ~1) + j) not in tiles for j in (0, 1) for i in (0, 1)):
            no_sibling += 1
    if no_parent:
        out.append(f"親の無いタイルが {no_parent} 枚")
    if no_sibling:
        out.append(f"兄弟 4 枚がそろわないタイルが {no_sibling} 枚")
    return out


def kind_of(z):
    return "wide" if z <= WIDE_MAX_ZOOM else "city"


def base_batch(t):
    """タイルが入るバッチの名前 (番号なし)。"""
    z, x, y = t
    kind = kind_of(z)
    az = BATCH_ZOOM[kind]
    return f"{BATCH_PREFIX[kind]}{az}-{x >> (z - az)}-{y >> (z - az)}"


def batch_kind(name):
    return {v: k for k, v in BATCH_PREFIX.items()}[name[0]]


def tile_order(t):
    """vmt_bake.py が焼く順 (ズーム、行、列)。"""
    return (t[0], t[2], t[1])


def batches(tiles, inventory=None):
    """{バッチ: [(z, x, y), ...]}。inventory ({バッチ: [[z, x, y], ...]}) にあるタイルはそのバッチのまま。
    残りは祖先のタイルで分け、その名前のバッチがもう inventory にあれば番号を付けた新しいバッチにする。"""
    inventory = inventory or {}
    out, taken = {}, {}
    for name, ts in sorted(inventory.items()):
        for t in ts:
            t = tuple(t)
            if t in taken:
                sys.exit(f"v5 のタイル {t} が {taken[t]} と {name} の両方の持ち物の一覧にある")
            taken[t] = name
        out[name] = sorted((tuple(t) for t in ts), key=tile_order)
    fresh = {}
    for t in tiles:
        if t not in taken:
            fresh.setdefault(base_batch(t), []).append(t)
    for base, ts in fresh.items():
        name, n = base, 1
        while name in inventory:
            n += 1
            name = f"{base}.{n}"
        out[name] = sorted(ts, key=tile_order)
    return out


def load_list(args):
    tiles = read_tiles(args.list)
    problems = check_tree(tiles)
    if problems:
        sys.exit(f"{args.list}: " + "、".join(problems))
    return tiles


def tile_lonlat(x, y, z):
    """タイルの座標 (小数でもよい) の経度と緯度。"""
    n = 1 << z
    return x / n * 360.0 - 180.0, math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))


def batch_region(name, tiles):
    """バッチを vmt_bake.py に渡す形 (地域の定義と同じ欄)。範囲は祖先のタイルの全体で、焼くのは --tiles の分だけ。"""
    kind = batch_kind(name)
    az = BATCH_ZOOM[kind]
    z0, z1 = min(t[0] for t in tiles), max(t[0] for t in tiles)
    anc = {(x >> (z - az), y >> (z - az)) for z, x, y in tiles}
    if len(anc) != 1 or {kind_of(z) for z, _, _ in tiles} != {kind}:
        sys.exit(f"{name}: 祖先のタイルか作り方の違うタイルが混ざっている")
    az_x, az_y = anc.pop()
    s = z1 - az
    x0, y0, x1, y1 = az_x << s, az_y << s, ((az_x + 1) << s) - 1, ((az_y + 1) << s) - 1
    # 角のタイルの真ん中の経緯度を渡す (vmt_bake.py は bbox の角を含むタイルから範囲を決める)
    w, n_ = tile_lonlat(x0 + 0.5, y0 + 0.5, z1)
    e, s_ = tile_lonlat(x1 + 0.5, y1 + 0.5, z1)
    return dict(STYLES[kind], name=name, bbox=f"{w:.7f},{s_:.7f},{e:.7f},{n_:.7f}", zooms=f"{z0}-{z1}")


def source_region(tiles, area):
    """一覧の範囲を覆う MBTiles を作るための定義 (build_site.build_mbtiles に渡す)。範囲は根の段のタイルの四角。"""
    roots = {(x >> (z - ROOT_ZOOM), y >> (z - ROOT_ZOOM)) for z, x, y in tiles}
    x0, x1 = min(x for x, _ in roots), max(x for x, _ in roots)
    y0, y1 = min(y for _, y in roots), max(y for _, y in roots)
    # 端のタイルの内側の点を渡す (build_site.tile_bounds が、かかる根のタイルの全体 + 余白に広げる)
    w, n_ = tile_lonlat(x0 + 0.25, y0 + 0.25, ROOT_ZOOM)
    e, s_ = tile_lonlat(x1 + 0.75, y1 + 0.75, ROOT_ZOOM)
    zmax = max(z for z, _, _ in tiles)
    return {"name": SOURCE_NAME, "area": area, "wide": True, "bbox": f"{w:.6f},{s_:.6f},{e:.6f},{n_:.6f}",
            "zooms": f"{ROOT_ZOOM}-{zmax}"}


def load_inventory(path):
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------- 1. 候補

def candidates(name, tiles, mbtiles, tools):
    """バッチのタイルのラベルの候補 (vmt_v4.candidates と同じ形)。"""
    kind = batch_kind(name)
    style = STYLES[kind]
    langs = v4.label_setup(style, tools)
    vb = v4._vb()
    db = sqlite3.connect(f"file:{mbtiles}?mode=ro", uri=True)
    zooms = {}
    for z in sorted({t[0] for t in tiles}):
        mine = [(x, y) for (tz, x, y) in tiles if tz == z]
        per_lang = []
        for lang in langs:
            vb.LABEL_CONFIG["lang"] = lang
            per_lang.append(vb.wide_candidates(db, z, mine) if kind == "wide" else vb.label_candidates(db, z, mine))
        zooms[str(z)] = per_lang
        print(f"{name} z{z}: {len(mine)} tiles, candidates {[len(c) for c in per_lang]}", flush=True)
    db.close()
    return {"region": name, "wide": kind == "wide", "langs": langs, "zooms": zooms}


# ---------------------------------------------------------------- 2. 配置

def place_all(own, cand_files, frozen_files, tools):
    """候補をすべて合わせてズーム・言語ごとに置き、{バッチ: {"z/x/y": [言語ごとのラベルのリスト]}} を返す (この実行で焼くバッチの分)。
    own は {(z, x, y): バッチ}。frozen_files は Release にあるバッチの置いたラベルで、動かさずに先に置いてあるものとして扱う。
    (vmt_v4.place_all と同じ手順。持ち主の決め方だけが違う)"""
    vb = v4._vb()
    groups, baking = {}, set()
    for path in cand_files:
        c = v4.load_gz(path)
        baking.add(c["region"])
        for z, per_lang in c["zooms"].items():
            if c["wide"] != (int(z) <= WIDE_MAX_ZOOM):
                sys.exit(f"{c['region']}: z{z} の候補の作り方がズームと合わない")
            for li, cands in enumerate(per_lang):
                groups.setdefault((c["wide"], int(z), li), []).extend(cands)
    fixed = {}
    for path in frozen_files:
        name = os.path.basename(path)[:-len(".labels.json.gz")]
        if name in baking:
            continue
        for key, per_lang in v4.load_gz(path).items():
            z = int(key.split("/")[0])
            for li, labs in enumerate(per_lang):
                fixed.setdefault((z <= WIDE_MAX_ZOOM, z, li), []).extend(labs)
    plans = {n: {} for n in baking}
    for key in sorted(set(groups) | set(fixed)):
        wide, z, li = key
        cands, fx = groups.get(key, []), fixed.get(key, [])
        v4.label_setup(STYLES["wide" if wide else "city"], tools)
        if wide:
            # 国土数値情報の点と同名・先に出た同名の OpenStreetMap の島・海・湖は出さない (バッチをまたいで)
            names = {c["name"] for c in cands if not c.get("osm")} | {c["name"] for c in fx}
            merged, seen = [], set()
            for c in sorted(cands, key=lambda c: (c["pri"], c["rank"], c["name"], c["x"], c["y"])):
                if c.get("osm"):
                    if c["name"] in names or c["name"] in seen:
                        continue
                    seen.add(c["name"])
                merged.append(c)
        else:
            merged = vb.merge_labels(cands, None, z, fixed=fx)
        placed = vb.place_labels(merged, fixed=fx)
        count = dropped = 0
        for c in placed:
            t = (z, int(c["x"] // vb.EXTENT), int(c["y"] // vb.EXTENT))
            owner = own.get(t)
            if owner not in plans:  # 一覧の外か、Release にあるバッチのタイル (動かさない)
                dropped += 1
                continue
            per_lang = plans[owner].setdefault(f"{t[0]}/{t[1]}/{t[2]}", [[] for _ in range(li + 1)])
            while len(per_lang) <= li:
                per_lang.append([])
            lab = {k: c[k] for k in v4.LABEL_FIELDS}
            lab.update({k: c[k] for k in v4.LABEL_OPTIONAL_FIELDS if k in c})
            per_lang[li].append(lab)
            count += 1
        print(f"{'wide' if wide else 'city'} z{z} lang {li}: candidates {len(cands)}, fixed {len(fx)}, "
              f"placed {count} (dropped {dropped})", flush=True)
    return plans


# ---------------------------------------------------------------- 3. 焼く

def bake(name, tiles, mbtiles, plan_path, site, tools, work, jobs):
    """バッチのタイルを形式 5 で焼いて site/v5/<バッチ>/own/ にシートでまとめ、持ち物の一覧を返す。"""
    region = batch_region(name, tiles)
    out_dir = os.path.join(site, DIST, name)
    own_dir = os.path.join(out_dir, "own")
    if os.path.exists(out_dir):
        shutil.rmtree(out_dir)
    plan = v4.load_gz(plan_path) if os.path.exists(plan_path) else {}
    tw = os.path.join(work, DIST, "tiles", name)
    lists = os.path.join(work, DIST, "lists")
    os.makedirs(lists, exist_ok=True)
    tiles_json = os.path.join(lists, f"{name}.tiles.json")
    plan_json = os.path.join(lists, f"{name}.plan.json")
    with open(tiles_json, "w", encoding="utf-8") as f:
        json.dump([list(t) for t in tiles], f)
    with open(plan_json, "w", encoding="utf-8") as f:
        json.dump(plan, f, ensure_ascii=False)
    if os.path.exists(tw):
        shutil.rmtree(tw)
    cmd = [sys.executable, os.path.join(HERE, "vmt_bake.py"), mbtiles, tw, "--bbox", region["bbox"], "--zooms", region["zooms"],
           "--font", os.path.join(tools, "NotoSansCJK-Regular.ttc"), "--no-bin", "--jobs", str(jobs),
           "--lang", region["lang"], "--tile-format", str(TILE_FORMAT), "--langs", LANGS,
           "--tiles", tiles_json, "--plan", plan_json]
    if region.get("wideLabels"):
        cmd += ["--wide-labels", os.path.join(HERE, region["wideLabels"])]
    if region.get("boundaryLevels"):
        cmd += ["--boundary-levels", ",".join(str(v) for v in region["boundaryLevels"])]
    if region.get("labelVerts"):
        cmd += ["--label-verts", str(region["labelVerts"])]
    b.run(cmd)
    shutil.rmtree(os.path.join(tw, "_parts"), ignore_errors=True)
    path = os.path.join(tw, "manifest.json")
    with open(path, encoding="utf-8") as f:
        m = json.load(f)
    if m.get("tileFormat") != TILE_FORMAT or len(m["tiles"]) != len(tiles):
        sys.exit(f"{name}: 焼いた manifest が違う (形式 {m.get('tileFormat')}、タイル {len(m['tiles'])} / {len(tiles)})")
    m["labelConfig"]["font"] = os.path.basename(m["labelConfig"].get("font") or "")  # 焼いた環境のパスを出さない
    with open(path, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    zooms = ",".join(str(z) for z in BIN_ZOOMS)
    b.run([sys.executable, os.path.join(HERE, "vmt_pack.py"), tw, own_dir, "--bin-zooms", zooms])
    shutil.rmtree(tw)
    path = os.path.join(own_dir, "manifest.json")
    with open(path, encoding="utf-8") as f:
        m = json.load(f)
    if m.get("version") != MANIFEST_VERSION:
        sys.exit(f"{name}: シートの manifest の version が {MANIFEST_VERSION} ではない")
    m["sourceBatch"] = {"name": name, "kind": batch_kind(name), "bbox": region["bbox"], "zooms": region["zooms"],
                        "built": b.now(), "commit": os.environ.get("GITHUB_SHA", "")}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)
    v4.dump_gz(os.path.join(own_dir, "labels.json.gz"), plan)
    print(f"{name}: v5 の {len(tiles)} タイル -> {own_dir}", flush=True)
    return {"region": name, "tiles": [list(t) for t in tiles]}


# ---------------------------------------------------------------- 4. 配る形

def own_dirs(site):
    out = {}
    for path in sorted(glob.glob(os.path.join(site, DIST, "*", "own", "manifest.json"))):
        d = os.path.dirname(path)
        out[os.path.basename(os.path.dirname(d))] = d
    return out


def put_file(src, root, key):
    """src を root/v5/<key> に置く (同じファイルシステムならハードリンク。中身で名前が決まるので、あれば同じもの)。"""
    dst = os.path.join(root, DIST, key)
    if os.path.exists(dst):
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def destinations(regions):
    """行き先 (regions.json の v4 の地域の範囲)。ワールドの索引の regions と同じ形。"""
    out = []
    for r in v4.v4_regions(regions):
        lv = v4.levels_of(r)[0]
        w, s, e, n = (float(v) for v in r["bbox"].split(","))
        out.append({"name": r["name"], "z": lv["z"], "minX": lv["minX"], "minY": lv["minY"], "w": lv["w"], "h": lv["h"],
                    "lon": (w + e) / 2, "lat": (s + n) / 2})
    return sorted(out, key=lambda d: d["name"])  # ワールド側の今の索引 (seamless_index_v4.json) と同じ並び


def pages_tiles(regions):
    """PAGES_MAX_ZOOM より細かいズームで、予備の Pages にも置くタイル {(z, x, y)}。"""
    out = set()
    for r in regions:
        if r["name"] in PAGES_Z14_REGIONS:
            out.update(t for t in v4.tiles_of(r) if t[0] > PAGES_MAX_ZOOM)
    return out


def publish(site, r2, pages, r2_url, regions, keep=False):
    """site/v5/<バッチ>/own/ (焼いた直後か Release から戻したもの) から、配る形を r2/v5/ に作る。pages を渡すと、
    予備の Pages に置くシート (PNG だけ) を pages/v5/sheets/ に置く。作り終えたら own/ は消す (keep なら残す)。"""
    dirs = own_dirs(site)
    if not dirs:
        sys.exit(f"{site}/{DIST}/ に焼いたバッチが無い")
    base = r2_url.rstrip("/") + f"/{DIST}/"
    spare = pages_tiles(regions)
    cache, where, entries = {}, {}, []
    common = None
    zstat = {}
    pages_bytes = 0
    for name, d in dirs.items():
        with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
            m = json.load(f)
        if m["sheets"]:
            # まとめた .bin (どのズームも)。中身はシートから決まるので、作り直しても同じものができる
            zs = ",".join(str(z) for z in sorted({s["z"] for s in m["sheets"]}))
            b.run([sys.executable, os.path.join(HERE, "vmt_bingroup.py"), d, "--zooms", zs, "--base-url", base, "--bins", d])
            with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
                m = json.load(f)
        # どのバッチでも同じはずの項目 (ラベルの設定と styles は、広域と都市で違う)
        c = {k: m.get(k) for k in ("format", "version", "width", "vertsPerChunk", "tileVersion", "tileFormat", "attribution",
                                   "palette")}
        if common is None:
            common = c
        elif c != common:
            sys.exit(f"{name}: manifest の {', '.join(k for k in c if c[k] != common[k])} がほかのバッチと違う")
        for i, t in enumerate(m["tiles"]):
            k = (t["z"], t["x"], t["y"])
            if k in where:
                sys.exit(f"v5 のタイル {k} を {where[k]} と {name} の両方が持っている")
            where[k] = name
        groups = []
        for g in m.get("binGroups") or []:
            key = v4.content_key("bingroups", g["z"], os.path.join(d, g["bin"]), cache)
            put_file(os.path.join(d, g["bin"]), r2, key)
            groups.append(dict(g, bin=base + key))
            zstat.setdefault(g["z"], {}).setdefault("groupBytes", 0)
            zstat[g["z"]]["groupBytes"] += g["binBytes"]
        sheets = []
        for s in m["sheets"]:
            e = dict(s)
            key = v4.content_key("sheets", s["z"], os.path.join(d, s["png"]), cache)
            put_file(os.path.join(d, s["png"]), r2, key)
            e["png"] = base + key
            st = zstat.setdefault(s["z"], {})
            for k2, v in (("sheets", 1), ("tiles", len(s["tiles"])), ("rows", s["height"]), ("pngBytes", s["pngBytes"]),
                          ("binBytes", s.get("binBytes", 0))):
                st[k2] = st.get(k2, 0) + v
            if s.get("bin"):
                bkey = v4.content_key("sheets", s["z"], os.path.join(d, s["bin"]), cache)
                put_file(os.path.join(d, s["bin"]), r2, bkey)
                e["bin"] = base + bkey
            on_pages = s["z"] <= PAGES_MAX_ZOOM or any(
                (m["tiles"][i]["z"], m["tiles"][i]["x"], m["tiles"][i]["y"]) in spare for i in s["tiles"])
            if on_pages:
                e["pages"] = True
                st["pagesBytes"] = st.get("pagesBytes", 0) + s["pngBytes"]
                pages_bytes += s["pngBytes"]
                if pages:
                    put_file(os.path.join(d, s["png"]), pages, key)
            sheets.append(e)
        # タイルは、ワールド側の索引が使う欄だけにする (全国で 16 万枚あるので)
        out = dict(m, sheets=sheets, tiles=[{k: t[k] for k in TILE_KEYS} for t in m["tiles"]])
        if groups:
            out["binGroupBase"] = ""  # binGroups[g].bin は絶対 URL
            out["binGroups"] = groups
        bdir = os.path.join(r2, DIST, "batches", name)
        os.makedirs(bdir, exist_ok=True)
        with open(os.path.join(bdir, "manifest.json"), "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        entries.append({"name": name, "kind": batch_kind(name), "manifest": f"batches/{name}/manifest.json",
                        "zooms": m.get("sourceBatch", {}).get("zooms", ""), "tiles": len(m["tiles"]), "sheets": len(sheets),
                        "pngBytes": sum(s["pngBytes"] for s in sheets), "binBytes": sum(s.get("binBytes", 0) for s in sheets),
                        "groupBytes": sum(g["binBytes"] for g in groups),
                        "built": m.get("sourceBatch", {}).get("built", ""), "commit": m.get("sourceBatch", {}).get("commit", "")})
        print(f"{name}: {len(m['tiles'])} タイル、シート {len(sheets)} 枚、まとめた .bin {len(groups)} 本", flush=True)
    index = {"format": b.FORMAT, "dist": DIST, "tileFormat": TILE_FORMAT, "generated": b.now(),
             "commit": os.environ.get("GITHUB_SHA", ""), "tiles": len(where), "batches": entries,
             "levels": [dict(z=z, **zstat[z]) for z in sorted(zstat)],
             "pages": {"maxZoom": PAGES_MAX_ZOOM, "regions": list(PAGES_Z14_REGIONS), "pngBytes": pages_bytes},
             "destinations": destinations(regions)}
    with open(os.path.join(r2, DIST, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print("  段   タイル  シート      行     PNG MB   .bin MB  まとめ MB  Pages MB")
    tot = {}
    for lv in index["levels"]:
        print(f"  z{lv['z']:<3} {lv.get('tiles', 0):>7} {lv.get('sheets', 0):>6} {lv.get('rows', 0):>8} {lv.get('pngBytes', 0) / 1e6:>9.1f} "
              f"{lv.get('binBytes', 0) / 1e6:>9.1f} {lv.get('groupBytes', 0) / 1e6:>9.1f} {lv.get('pagesBytes', 0) / 1e6:>9.1f}")
        for k, v in lv.items():
            tot[k] = tot.get(k, 0) + v
    print(f"  合計 {tot.get('tiles', 0):>7} {tot.get('sheets', 0):>6} {tot.get('rows', 0):>8} {tot.get('pngBytes', 0) / 1e6:>9.1f} "
          f"{tot.get('binBytes', 0) / 1e6:>9.1f} {tot.get('groupBytes', 0) / 1e6:>9.1f} {tot.get('pagesBytes', 0) / 1e6:>9.1f}")
    if pages_bytes > b.SITE_LIMIT:
        print(f"::warning::予備の Pages に置くシートが {pages_bytes / 1e6:.0f} MB で、上限 {b.SITE_LIMIT / 1e6:.0f} MB を超える", flush=True)
    if not keep:
        for name in dirs:
            shutil.rmtree(os.path.join(site, DIST, name))
    return index


# ---------------------------------------------------------------- 5. R2 に上げる

def upload(r2dir, dry_run):
    """r2dir/v5/ を R2 の v5/ に上げる。sheets/ と bingroups/ は R2 に無いものだけ (名前が同じなら中身も同じ)、
    その後で batches/ の manifest、最後に index.json。v5/ の外には触れない。R2 から消すものも無い。
    .bin は gzip にしない (iOS の String Loading は gzip の .bin を受け取れない。標高と同じ)。JSON は gzip。"""
    import r2_upload as r
    import tempfile
    root = os.path.join(r2dir, DIST)
    todo = []
    for kind in r.STORE:
        for d, _, files in os.walk(os.path.join(root, kind)):
            todo += [os.path.join(d, n) for n in files if os.path.splitext(n)[1] in (".png", ".bin")]
    manifests = sorted(glob.glob(os.path.join(root, "batches", "*", "manifest.json")))
    if dry_run:
        print(f"{DIST}: シートとまとめた .bin {len(todo)} 個 ({sum(os.path.getsize(p) for p in todo) / 1e6:.1f} MB)、"
              f"manifest {len(manifests)} 個、index.json (R2 にあるものとは比べていない)")
        return
    for k in ("R2_ACCOUNT_ID", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "R2_BUCKET"):
        if not os.environ.get(k):
            sys.exit(f"環境変数 {k} が無い")
    bucket = os.environ["R2_BUCKET"]
    have = set()
    for kind in r.STORE:
        have |= r.list_keys(bucket, f"{DIST}/{kind}/")
    todo = [p for p in todo if f"{DIST}/{os.path.relpath(p, root)}" not in have]
    print(f"{DIST}: 中身のハッシュの名前のファイル {len(todo)} 個を上げる (R2 にあるもの {len(have)} 個)", flush=True)
    with tempfile.TemporaryDirectory(dir=r2dir) as tmp:
        for p in todo:
            dst = os.path.join(tmp, "store", os.path.relpath(p, root))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                os.link(p, dst)
            except OSError:
                shutil.copyfile(p, dst)
        if todo:
            for ext in (".png", ".bin"):
                r.aws("s3", "cp", os.path.join(tmp, "store"), f"s3://{bucket}/{DIST}/", "--recursive", "--only-show-errors",
                      "--exclude", "*", "--include", f"*{ext}", "--content-type", r.TYPES[ext], "--cache-control", r.CACHE)
        for p in manifests + [os.path.join(root, "index.json")]:
            rel = os.path.relpath(p, root)
            r.stage_file(p, os.path.join(tmp, "json", rel))
            r.aws("s3", "cp", os.path.join(tmp, "json", rel), f"s3://{bucket}/{DIST}/{rel}", "--only-show-errors",
                  "--content-type", r.TYPES[".json"], "--content-encoding", "gzip",
                  "--cache-control", "no-cache" if rel == "index.json" else r.CACHE)
    print(f"{DIST}: manifest {len(manifests)} 個と index.json を上げた", flush=True)


# ---------------------------------------------------------------- コマンド

def plan(tiles, inventory, assets, parts):
    """Actions の plan job 用。Release のファイル名 (assets) から、焼くバッチを決める。"""
    done = {a[:-len(".tar.gz")] for a in assets if a.endswith(".tar.gz")}
    all_b = batches(tiles, inventory)
    todo = sorted(n for n in all_b if n not in done)
    weight = lambda n: len(all_b[n])
    # 大きいバッチから始める (最後に長い job だけが残らないように)
    order = sorted(todo, key=lambda n: -weight(n))
    n_parts = max(1, min(parts, len(todo)))
    return {
        "count": len(todo), "done": len(done & set(all_b)), "tiles": sum(weight(n) for n in todo),
        "bake_matrix": {"include": [{"name": n, "tiles": weight(n)} for n in order]},
        "cand_matrix": {"include": [{"part": f"{k}/{n_parts}"} for k in range(n_parts)]} if todo else {"include": []},
    }


def part_names(names, part):
    """名前の並びを n 組に分けた k 番目 ("k/n")。"""
    if not part:
        return names
    k, n = (int(v) for v in part.split("/"))
    return sorted(names)[k::n]


def main():
    ap = argparse.ArgumentParser(description="VMT-DT v5 をタイルの一覧から焼く")
    ap.add_argument("mode", choices=["check", "subset", "plan", "inventory", "source", "candidates", "labels", "bake",
                                     "publish", "upload"])
    ap.add_argument("dir", nargs="?", help="upload: 上げるディレクトリ (publish の --r2)")
    ap.add_argument("--list", default=DEFAULT_LIST, help="タイルの一覧")
    ap.add_argument("--regions", default=os.path.join(HERE, "regions.json"), help="publish: 行き先と Pages の範囲に使う")
    ap.add_argument("--inventory", default=None, help="Release にあるバッチの持ち物の一覧。inventory: 書き出す先")
    ap.add_argument("--owns", default=None, help="inventory: <バッチ>.own.json.gz のあるディレクトリ")
    ap.add_argument("--assets", default=None, help="plan: Release (v5) のファイル名を 1 行ずつ書いたファイル")
    ap.add_argument("--parts", type=int, default=8, help="plan: 候補を集める job の数")
    ap.add_argument("--batch", action="append", default=[], help="candidates / bake: バッチの名前 (candidates は複数可)")
    ap.add_argument("--part", default=None, help="candidates: k/n。焼くバッチを n 組に分けた k 番目")
    ap.add_argument("--skip", default=None, help="candidates: このファイル (1 行 1 つ) にある名前のバッチは飛ばす (焼いたもの)")
    ap.add_argument("--roots", default="", help="subset: 残す根 (z7) のタイル x/y (カンマ区切り)")
    ap.add_argument("--area", default="japan", help="source: OSM の元データの地域 (japan か Geofabrik の地方)")
    ap.add_argument("--mbtiles", default=None, help="candidates / bake: MBTiles")
    ap.add_argument("--tools", default="build/tools")
    ap.add_argument("--work", default="build")
    ap.add_argument("--java-mem", default="8g")
    ap.add_argument("--jobs", type=int, default=os.cpu_count() or 1)
    ap.add_argument("--site", default="site")
    ap.add_argument("--cands", default=None, help="labels: 候補のディレクトリ")
    ap.add_argument("--frozen", default=None, help="labels: Release にあるバッチの置いたラベル (<バッチ>.labels.json.gz) のディレクトリ")
    ap.add_argument("--plans", default=None, help="labels: 書き出す / bake: 読むディレクトリ")
    ap.add_argument("--out", default=None, help="candidates / bake / subset: 書き出す先")
    ap.add_argument("--r2", default=None, help="publish: 配る形を作るディレクトリ")
    ap.add_argument("--pages", default=None, help="publish: 予備の Pages に置くシートを作るディレクトリ")
    ap.add_argument("--r2-url", default=os.environ.get("R2_PUBLIC_URL") or "https://tiles.kimkim0106.net")
    ap.add_argument("--keep", action="store_true", help="publish: site/v5/<バッチ>/own/ を消さない")
    ap.add_argument("--dry-run", action="store_true", help="upload: 上げずに数だけ出す")
    args = ap.parse_args()

    if args.mode == "upload":
        if not args.dir:
            ap.error("upload には上げるディレクトリが要る")
        return upload(args.dir, args.dry_run)
    if args.mode == "publish":
        with open(args.regions, encoding="utf-8") as f:
            regions = json.load(f)["regions"]
        if not args.r2:
            ap.error("publish には --r2 が要る")
        return publish(args.site, args.r2, args.pages, args.r2_url, regions, args.keep)
    if args.mode == "inventory":
        inv = {}
        for path in sorted(glob.glob(os.path.join(args.owns, "*.own.json.gz"))):
            o = v4.load_gz(path)
            inv[o["region"]] = o["tiles"]
        batches(set(), inv)  # 一覧どうしが重なっていないか
        with open(args.inventory, "w", encoding="utf-8") as f:
            json.dump(inv, f, separators=(",", ":"))
        print(f"持ち物の一覧: {len(inv)} バッチ、{sum(len(v) for v in inv.values())} タイル -> {args.inventory}")
        return

    tiles = load_list(args)
    inventory = load_inventory(args.inventory)
    all_b = batches(tiles, inventory)

    if args.mode == "check":
        by_z = {}
        for z, _, _ in tiles:
            by_z[z] = by_z.get(z, 0) + 1
        print(f"{args.list}: {len(tiles)} タイル ({', '.join(f'z{z} {n}' for z, n in sorted(by_z.items()))})")
        for kind in BATCH_ZOOM:
            sizes = sorted(len(ts) for n, ts in all_b.items() if batch_kind(n) == kind)
            if sizes:
                print(f"  {kind}: バッチ {len(sizes)} 個、タイルは少ないもので {sizes[0]}、中央値 {sizes[len(sizes) // 2]}、多いもので {sizes[-1]}")
        print("  " + source_region(tiles, args.area)["bbox"] + " (MBTiles を作る範囲の元の四角)")
    elif args.mode == "subset":
        roots = {tuple(int(v) for v in s.split("/")) for s in args.roots.split(",") if s}
        keep = {t for t in tiles if (t[1] >> (t[0] - ROOT_ZOOM), t[2] >> (t[0] - ROOT_ZOOM)) in roots}
        write_tiles(args.out, keep, [f"{os.path.basename(args.list)} のうち、根 (z{ROOT_ZOOM}) {args.roots} の下だけ (試し用)"])
        print(f"{len(keep)} タイル -> {args.out}")
    elif args.mode == "plan":
        assets = []
        if args.assets and os.path.exists(args.assets):
            with open(args.assets, encoding="utf-8") as f:
                assets = [s.strip() for s in f if s.strip()]
        print(json.dumps(plan(tiles, inventory, assets, args.parts)))
    elif args.mode == "source":
        region = source_region(tiles, args.area)
        print(f"{SOURCE_NAME}: {region['area']} の {region['bbox']} を z{region['zooms']}", flush=True)
        b.build_mbtiles(region, args.tools, args.work, args.java_mem)
    elif args.mode == "candidates":
        skip = set()
        if args.skip and os.path.exists(args.skip):
            with open(args.skip, encoding="utf-8") as f:
                skip = {s.strip() for s in f}
        names = args.batch or part_names([n for n in all_b if n not in skip], args.part)
        for name in names:
            if name not in all_b:
                sys.exit(f"{name}: 一覧に無いバッチ")
            v4.dump_gz(os.path.join(args.out, f"{name}.json.gz"), candidates(name, all_b[name], args.mbtiles, args.tools))
    elif args.mode == "labels":
        cand_files = sorted(glob.glob(os.path.join(args.cands, "*.json.gz")))
        frozen = sorted(glob.glob(os.path.join(args.frozen, "*.labels.json.gz"))) if args.frozen else []
        named = lambda paths, tail: {os.path.basename(p)[:-len(tail)] for p in paths}
        missing = set(inventory) - named(frozen, ".labels.json.gz") - named(cand_files, ".json.gz")
        if missing:
            sys.exit(f"Release にあるバッチの置いたラベルが無い: {', '.join(sorted(missing))}")
        own = {t: name for name, ts in all_b.items() for t in ts}
        for name, p in place_all(own, cand_files, frozen, args.tools).items():
            v4.dump_gz(os.path.join(args.plans, f"{name}.json.gz"), p)
    elif args.mode == "bake":
        if len(args.batch) != 1 or args.batch[0] not in all_b:
            sys.exit(f"bake には一覧にあるバッチを 1 つ (--batch): {args.batch}")
        name = args.batch[0]
        own = bake(name, all_b[name], args.mbtiles, os.path.join(args.plans, f"{name}.json.gz"), args.site, args.tools,
                   args.work, args.jobs)
        if args.out:  # 持ち物の一覧 (Release の <バッチ>.own.json.gz)
            v4.dump_gz(os.path.join(args.out, f"{name}.own.json.gz"), own)


if __name__ == "__main__":
    main()
