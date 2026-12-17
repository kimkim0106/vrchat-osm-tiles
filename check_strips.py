#!/usr/bin/env python3
"""check_strips.py - 同じ元データから焼いた形式 2 (v4) と形式 5 (v5) のシートを読み戻して、中身が同じか確かめる。

  python check_strips.py <形式 2 の vmt_pack.py の出力> <形式 5 の vmt_pack.py の出力>

形式 5 は描く側 (ワールドのシェーダー VmtCore.cginc) と同じ式で解く。確かめること:
  - 種類 (色と線幅で比べる) の並び = 描く順
  - 面: 面積 0 でない三角形の集まりが同じ (地色だけは別。形式 2 はタイルの縁まで、形式 5 は余白まで。ワールド側 Issue #55)
  - 線: 端が違う区間の集まりが同じ。隣とつながる端も同じ (形式 2 では、続く区間の端の法線が同じこと)
  - 字レコードが同じ
"""
import json
import os
import sys

import numpy as np
from PIL import Image

import vmt_bake as vb

W = vb.TEX_W


def load(d):
    with open(os.path.join(d, "manifest.json"), encoding="utf-8") as f:
        m = json.load(f)
    sheets = [vb.rows_to_texels(np.asarray(Image.open(os.path.join(d, s["png"])).convert("RGB"))) for s in m["sheets"]]
    return m, {(t["z"], t["x"], t["y"]): (t, sheets[t["sheet"]]) for t in m["tiles"]}


def decode5(tex, t, pal):
    """[(色, 線幅, 面なら三角形 / 線なら区間)] と字レコード。点は x << 12 | y。"""
    at = t["row"] * W + t["col"]
    v = tex[at:at + t["texels"]]
    quads = t["quads"]
    assert v[0] == (5 << 16 | t["z"] << 8) and v[1] == quads and (v[2], v[3]) == (t["x"], t["y"]) and v[4] == len(v)
    glyphs = [int(g) for g in v[5:7] if g != vb.NO_BLOCK]
    assert glyphs == t["glyphsByLang"]
    nb = quads // vb.STRIP_QUADS
    table = v[vb.STRIP_HEAD:vb.STRIP_HEAD + 2 * nb].reshape(-1, 2)
    at = vb.STRIP_HEAD + 2 * nb
    labels = []
    for g in glyphs:
        labels.append(v[at:at + 4 * g].reshape(4, -1).T)
        at += 4 * g
    assert at == table[0, 1]  # 点は字レコードのすぐ後から始まる
    pts = ((v >> 16) << 16) | (((v >> 4) & 15) << 12) | (((v >> 8) & 255) << 4) | (v & 15)
    q = np.tile(np.arange(vb.STRIP_QUADS), nb)
    flags = np.repeat(table[:, 0] & 0x1FFFF, vb.STRIP_QUADS)
    base = np.repeat(table[:, 1], vb.STRIP_QUADS)
    style = np.repeat(table[:, 0] >> vb.STRIP_STYLE_SHIFT, vb.STRIP_QUADS)
    runs = sum((((flags & ~1) & ((2 << q) - 1)) >> i) & 1 for i in range(vb.STRIP_QUADS + 1))
    cuts = np.concatenate([[0], np.flatnonzero(np.diff(style)) + 1, [quads]])
    out = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        p = pal[style[a]]
        if p["line"]:
            f = base[a:b] + q[a:b] + runs[a:b]
            p0, p1 = pts[f], pts[f + 1]
            prev, nxt = (flags[a:b] >> q[a:b]) & 1 == 0, (flags[a:b] >> (q[a:b] + 1)) & 1 == 0
            live = p0 != p1
            out.append((p["color"], p["width"], np.stack([p0, p1, np.where(prev, pts[f - 1], -1),
                                                          np.where(nxt, pts[np.minimum(f + 2, len(pts) - 1)], -1)], 1)[live]))
        else:
            f = base[a:b] + 2 * (q[a:b] + runs[a:b])
            out.append((p["color"], 0, np.concatenate([np.stack([pts[f], pts[f + 1], pts[f + 2]], 1),
                                                       np.stack([pts[f + 1], pts[f + 2], pts[f + 3]], 1)])))
    return out, labels


def decode2(tex, t):
    v = tex[t["row"] * W:]
    n = int(v[3])
    rec = v[vb.DATA_ROW * W:vb.DATA_ROW * W + 2 * n]
    pos, attr = rec[0::2], rec[1::2]
    style = attr >> 16
    cuts = np.concatenate([[0], np.flatnonzero(np.diff(style)) + 1, [n]])
    out = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        s = style[a]
        width = int(v[2 * W + s] >> 16)
        if width:
            p0, p1 = pos[a:b:6], pos[a + 2:b:6]
            n0, n1 = attr[a:b:6], attr[a + 2:b:6]
            keep = p0 != p1
            joined = np.zeros(len(p0), bool)  # 次の区間とつながる
            joined[:-1] = (p1[:-1] == p0[1:]) & (n1[:-1] == n0[1:])
            out.append((f"#{v[W + s]:06x}", width, np.stack([p0, p1, joined], 1)[keep]))
        else:
            out.append((f"#{v[W + s]:06x}", 0, pos[a:b].reshape(-1, 3)))
    labels = [v[int(v[r]) * W:][:4 * int(v[c])].reshape(-1, 4) for c, r in ((9, 10), (13, 14)) if v[r]]
    return out, labels


def tris(a):
    x, y = a >> 12, a & 4095
    area = (x[:, 1] - x[:, 0]) * (y[:, 2] - y[:, 0]) - (y[:, 1] - y[:, 0]) * (x[:, 2] - x[:, 0])
    a = np.sort(a[area != 0], axis=1)
    return a[np.lexsort(a.T[::-1])]


def main():
    (m2, t2), (m5, t5) = load(sys.argv[1]), load(sys.argv[2])
    assert t2.keys() == t5.keys(), "タイルの集まりが違う"
    assert m2["sharedGlyphs"] == m5["sharedGlyphs"]
    pal = m5["palette"]
    count = dict(tris=0, segments=0, joints=0, looser=0, glyphs=0)
    for key in sorted(t2):
        g2, l2 = decode2(t2[key][1], t2[key][0])
        g5, l5 = decode5(t5[key][1], t5[key][0], pal)
        g2 = [g for g in g2 if g[1] or len(tris(g[2]))]
        assert [g[:2] for g in g2] == [g[:2] for g in g5], (key, "種類の並びが違う")
        for i, ((color, width, a), (_, _, b)) in enumerate(zip(g2, g5)):
            if i == 0:  # 地色 (スタイルの先頭)
                lo, hi = (int(vb.quantize_pos(np.array(v))) for v in (vb.QMIN, vb.QMIN + vb.QRANGE - 2.0))
                want = np.array([[lo, lo], [hi, lo], [lo, hi], [hi, hi]])
                want = want[:, 0] << 12 | want[:, 1]
                assert np.array_equal(tris(b), tris(want[[[0, 1, 2], [1, 2, 3]]])), (key, "地色の四角が余白まで無い")
                count["tris"] += 2
            elif width:
                assert len(a) == len(b) and (a[:, :2] == b[:, :2]).all(), (key, color, "線の区間が違う")
                joined = b[:-1, 3] == b[1:, 1]
                count["segments"] += len(a)
                count["joints"] += int(a[:, 2].sum())
                count["looser"] += int((a[:-1, 2].astype(bool) != ((b[:-1, 3] >= 0) & joined)).sum())
            else:
                ta, tb = tris(a), tris(b)
                assert ta.shape == tb.shape and (ta == tb).all(), (key, color, "面の三角形が違う")
                count["tris"] += len(ta)
        assert len(l2) == len(l5) and all(np.array_equal(a, b) for a, b in zip(l2, l5)), (key, "字レコードが違う")
        count["glyphs"] += sum(len(a) for a in l5)
    print(f"{len(t2)} タイル: 三角形 {count['tris']}、線の区間 {count['segments']}、つなぎ目 {count['joints']}、字 {count['glyphs']} が同じ。"
          f"つなぎ目の有無が違う所 {count['looser']}")
    rows = [sum(s["height"] for s in m["sheets"]) for m in (m2, m5)]
    png = [sum(s["pngBytes"] for s in m["sheets"]) for m in (m2, m5)]
    print(f"行 {rows[0]} -> {rows[1]} ({rows[1] / rows[0]:.3f})、PNG {png[0] / 1e6:.2f} -> {png[1] / 1e6:.2f} MB ({png[1] / png[0]:.3f})")


if __name__ == "__main__":
    main()
