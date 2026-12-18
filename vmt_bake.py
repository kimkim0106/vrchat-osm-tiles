#!/usr/bin/env python3
"""vmt_bake.py - ベクタタイル (MVT) を VRChat 向けデータテクスチャに焼くオフラインベイカー。

入力 : .mbtiles (OpenMapTiles スキーマ、gzip 圧縮の MVT)
出力 : タイルごとに
         tiles/{z}/{x}/{y}.png  8bit RGB の PNG   (Image Loading 用)
         tiles/{z}/{x}/{y}.bin  生の RGBA32       (String Loading + LoadRawTextureData 用)
       と manifest.json、selftest.png / selftest.bin

依存 : numpy, Pillow, mapbox_earcut, scipy   (pip install numpy pillow mapbox-earcut scipy)

データテクスチャの形式 (VMT-DT v1)。幅は常に 2048、論理行 r = 0..H-1。
  行 0      ヘッダ
              列 0        マーカー TOP  = (0x56, 0x4D, 0x54)
              列 1        (形式バージョン, 0, 0)
              列 2        プローブ      = (128, 128, 128)
              列 3        頂点レコード数 (24bit: R 上位, G 中位, B 下位)
              列 4        (z, 0, 0)
              列 5 / 6    タイル x / y (24bit)
              列 7 / 8    テクスチャの高さ / 幅 (24bit)。リサイズ検出用
              列 16..271  較正ランプ i -> (i, 255 - i, (7 i + 3) & 255)
  行 1      パレット色      列 s = スタイル s の色 (sRGB バイト)
  行 2      パレット設定    列 s = (線幅 [1/8 px @512px タイル], 種別 0=面 1=線, 0)
            行 1 と行 2 の列 2047 は行タグ (0xA5, 行番号, 0x5A)。行ずれ検出用
  行 3..    頂点レコード。1 レコード = 2 テクセル、三角形は 3 レコード (インデックスなし)
              T0 = 12bit x, 12bit y を RGB 24bit に詰める
              T1 = (スタイル, nx * 63 + 128, ny * 63 + 128)   面は nx = ny = 0
  ラベル (任意)。頂点レコードの次の行から:
            ラベル頂点  1 頂点 = 4 テクセル (ヘッダ列 12。0 なら古い形式の 3)。文字 1 つが四角形 1 枚 (6 頂点)。
                        縁取り用、本体用の順に並ぶ
              T0 = 基準点 (地名の位置) の x, y。頂点レコードと同じ 12bit × 2
              T1 = 基準点からのずれ (タイル単位 + 2048) の x, y
              T2 = 文字アトラス内の位置。上位 12bit = 縁取りフラグ × 2048 + u、下位 12bit = v
              T3 = (kmin, kmax, 種類)  表示する文字の倍率 s の範囲。k = 8 log2(s) + 128 が kmin..kmax のとき表示する
                   (0 / 255 は下限 / 上限なし)。倍率を変えても重ならないよう、ベイク時に倍率ごとに配置を決めてある。
                   種類は 0 = 地名、1.. = POI (POI_CATEGORIES)。シェーダーは _LabelMask のビットで種類ごとに出し入れし、
                   種類ごとの色で描く。0 しか無い古いタイルもそのまま読める
            文字アトラス  32 × 32 の距離画像 (SDF) を横に 63 個ずつ並べる (古いタイルは 48 × 48 を 42 個)。R チャンネルのみ使う
            ヘッダの列 9 / 10 / 11 / 12 にラベル頂点数 / ラベル開始行 / アトラス開始行 (24bit) / ラベル頂点のテクセル数
  行 H-1    列 0 にマーカー BOTTOM = (0x62, 0x6F, 0x74)。他は未使用

形式 2 (--tile-format 2。VMT-DT v4 の配信で使う。Issue #19)。形式 1 からラベルだけが変わる (ヘッダ列 1 = 2):
  ラベルの字の形はタイルに持たず、ワールドが実行時に作る共有の字のアトラスから読む。字はどれも Unicode の文字コードで持ち、
  ワールドが「文字コード → アトラスのマス」の表で引く (どの字を描けるかはワールドのフォント (VRChat のクライアントの TMP の
  フォールバック) が決める。中国語・韓国語や JIS の外の字 (麵、𠮷 など) もそのまま載せる。2026-11-20 までは字の一覧
  (glyphs_v4.txt) に無い字だけタイルの小さなアトラスに入れていた)。manifest の sharedGlyphs = タイルが指す字 (ワールドはこれだけを作る)。
  字の幅とインクの真ん中はベイカーのフォント (Noto Sans CJK JP) で測る。フォントに無い字 (タイ文字など) は全角の幅で、
  送り幅の箱の真ん中に置く。1 字ずつ同じ幅のマスに描くので、字をつなげたり形を変えたりする文字 (アラビア文字・タイ文字・
  デーヴァナーガリーなど) は正しく描けない (対象外)。
  ラベルは言語ごとの塊 (--langs の順。最大 2) に分かれ、シェーダーが選ぶ。
  字レコード  1 字 = 4 テクセル。縁取りと本体の 2 枚の四角形 (12 頂点) を、シェーダーが頂点の番号から作る
              (塊の字数 N のとき、頂点 v < 6N は字 v / 6 の縁取り、残りは字 (v - 6N) / 6 の本体。縁取りを先に全部描く)
              T0 = 基準点 (地名の位置) の x, y。頂点レコードと同じ 12bit × 2
              T1 = 字の箱の中心の、基準点からの横のずれ (タイル単位 + 2048。北が上の向きで右が正) と、字の箱の一辺
                   (タイル単位、10bit)。頂点レコードと同じ 12bit × 2。縦のずれは無い (箱の中心は基準点の高さ)
              T2 = 字 24bit (R = 上位 8bit)。最上位のビット (0x800000) が 0 なら Unicode の文字コード (21bit)、
                   1 なら残りの 23bit がタイルのアトラスの番号 (2026-11-20 より前に焼いたタイル。今のベイカーは書かない)
                   0x400000 のビットが立っていれば道路番号の看板 (Issue #83。字ではない): ビット 20..21 = 形 (0 角の丸い長方形 /
                   1 おにぎり / 2 六角形 / 3 下が丸い形)、ビット 10..17 = 看板の中心の縦のずれ / 高さ x 128 + 128、ビット 0..9 = 幅 / 高さ x 128。
                   箱の一辺 (T1) は看板の高さ。看板は縁取りの段で描き (同じラベルの字の縁取りは描かない)、字は白で描く。
                   看板を知らないシェーダーは表に無い文字コードとして描かない
              T3 = (kmin, kmax, 種類)。形式 1 と同じ
              字の箱はアトラスの 1 マス (32 px) 全体。字の形は箱の横の真ん中にインクの箱の真ん中、縦は基準線を
              (32 - (ascent + descent)) / 2 + ascent の高さに置く (TextMeshPro の <mspace> と同じ。共有のアトラスもこの置き方)
  ヘッダ      列 9 / 10  塊 0 の字数 / 開始行 (24bit)
              列 11      タイルのアトラスの開始行 (無ければ 0。今のベイカーはいつも 0)。32 × 32 のマスを 1 段 63 個 (形式 1 と同じ)
              列 12      字レコードのテクセル数 (4)
              列 13 / 14 塊 1 の字数 / 開始行 (塊 1 が無ければ開始行 0。字数 0 でも開始行があれば「その言語のラベルは無い」)

形式 5 (--tile-format 5。VMT-DT v5。vrchat-osm の Issue #50・#74、docs/notes/34-tile-format-v5.md)。ラベルの字レコードの中身は形式 2 と同じで、
面と線の持ち方と、タイルの外側が変わる。1 タイル = テクセルの 1 本の列 (行の途中から始まり、途中で終わる。番号はタイルの先頭から)。
1 テクセル = 24 bit (R = 上位 8 bit):
  0..15     ヘッダ。描く側は読まない (索引から渡す) が、焼いたものを確かめるのに使う
              0 = (5, z, 0) / 1 = 四角形の数 / 2, 3 = タイル x, y / 4 = テクセルの総数 / 5, 6 = 言語の塊 0, 1 の字数 (0xFFFFFF = 塊が無い)
  16..      表。四角形 16 個のかたまりごとに 2 テクセル
              T0 = 種類 << 17 | 印 17 bit。印 k (0..15) = 四角形 k から新しい帯 (線なら折れ線) が始まる。
                   印 16 = 次のかたまりの最初の四角形は、このかたまりの続きではない
              T1 = かたまりの最初の点のテクセルの番号
            かたまりは種類の順 (描く順) に並び、種類をまたがない。余った四角形は最後の点を繰り返して面積 0 にする
  次に      字レコード。言語の塊ごとに、字数 N として T0 を N 個、T1 を N 個、T2、T3 (形式 2 の 4 テクセルを区画に分けたもの)
  最後に    点。1 点 = 1 テクセル。12 bit の x, y を R = x の上位 8 bit、G = y の上位 8 bit、B = x の下位 4 bit << 4 | y の下位 4 bit
              面: 四角形 q の 4 点 = 始まり + 2 (q + 印 1..q の数) から続く 4 点。三角形は (0, 1, 2) と (1, 2, 3)
              線: 区間 q の端 a = 始まり + q + 印 1..q の数、b = a + 1。前の点は印 q が 0、次の点は印 q + 1 が 0 のときだけある。
                  太さとつなぎ目 (miter。長さは MITER_LIMIT まで) は描く側が作る
  種類の色と線幅はタイルに持たない。manifest の palette (種類の番号 = 内蔵のスタイルの並び。広域の地図でも同じ番号) に書く。
  tiles/z/x/y.png は、この列を幅 2048 に折り返して最後の行を 0 で埋めたもの (vmt_pack.py が texels の分だけをシートに続けて詰める)

座標は MVT のタイル単位 (extent 4096)。[-256, 4352) を 12bit に量子化する。
アルファは使わない (PNG は RGB、.bin は A = 255 固定)。
"""
import argparse
import gzip
import json
import math
import os
import sqlite3
import re
import struct
import sys
import unicodedata

import numpy as np

# ---------------------------------------------------------------- 形式の定数

TEX_W = 2048
MAX_H = 2048
FORMAT_VERSION = 1
MARK_TOP = (0x56, 0x4D, 0x54)
MARK_BOTTOM = (0x62, 0x6F, 0x74)
PROBE = (128, 128, 128)
RAMP_COL = 16
DATA_ROW = 3
EXTENT = 4096
QMIN = -256.0
QRANGE = 4608.0
NORMAL_SCALE = 63.0
MITER_LIMIT = 2.0
VERTS_PER_CHUNK = 196608  # プールメッシュ 1 枚で描ける頂点レコード数 (65536 三角形)

# ラベル
# アトラスはタイルごとに持つので、POI を入れるとタイルの高さの多くを占める (z14 で 1 枚 300 字ほど)。
# 48 px (30 px の字) から 32 px (20 px の字) に下げて、行数を半分以下にした
LABEL_CELL = 32          # アトラスの 1 文字のマス (px)
LABEL_FONT_PX = 20       # マスに描くときの文字サイズ (px)
LABEL_SPREAD = 4.0       # 距離画像が表す距離の幅 (px)。字の大きさとの比は 48 px のときと同じ
# 1 段に並べる字数。u (マスの右端を含む) は 2048 未満でなければならない (2048 以上は縁取りフラグと区別できない) ので、
# マスが 2048 をちょうど割り切るときは 1 つ減らす (32 px なら 63 字)
LABEL_COLS = (TEX_W - 1) // LABEL_CELL
# 形式 5
STRIP_FORMAT = 5
STRIP_HEAD = 16            # タイルのヘッダのテクセル数
STRIP_QUADS = 16           # 1 かたまりの四角形の数
STRIP_STYLE_SHIFT = 17     # 表の T0 で、種類の番号の下にある印のビット数
STRIP_MAX_STYLES = 64      # 描く側の色の配列の大きさ
STRIP_VERTS_PER_CHUNK = 131072  # プールメッシュ 1 枚で描ける頂点数 (四角形 32768 個。VERTS_PER_CHUNK と同じ 65536 三角形)
NO_BLOCK = 0xFFFFFF        # 言語の塊が無い
LABEL_VERTS_PER_POOL = 16380  # ラベル用プールメッシュの頂点数の既定 (Unity の地名の入れ物の段階が 15 なので 90 の倍数。--label-verts で変える)
LABEL_STRIDE = 4         # ラベル頂点 1 つのテクセル数 (形式 2 では字レコード 1 つのテクセル数)
MAX_LANGS = 2            # 形式 2 の言語の塊の数の上限 (ヘッダ列 9..10 と 13..14)
LABEL_SCALE_MIN = -24    # 重なりを調べる倍率は 2^(k/8)、k = LABEL_SCALE_MIN..LABEL_SCALE_STEPS (1/8 倍から 8 倍)
LABEL_SCALE_STEPS = 24   # 1 倍未満は床を拡大したとき (文字の倍率を zoom で割る) に使い、拡大するほど多く出る
LABEL_CHOME_MERGE_M = 1500.0  # 丁目違いをまとめる距離 (m)
LABEL_DEDUP_M = 3000.0        # この距離以内の同名の地名は 1 つにする (m)
# 地名の種別 -> (512px タイルでの文字サイズ px, 優先度, 周囲に空ける余白 px)。優先度は小さいほど先に置く。
# 余白を大きくすると、その種別のラベルが間引かれる (丁目などの細かい地名が埋め尽くさないようにする)
LABEL_CLASSES = {
    "city": (18, 0, 4), "town": (15, 1, 4), "village": (13, 2, 4), "suburb": (13, 3, 6),
    "quarter": (12, 4, 10), "neighbourhood": (10, 5, 26), "hamlet": (10, 6, 26),
}
# POI (OpenMapTiles の poi レイヤー) の種類。番号はラベル頂点の T3.B で、シェーダーの _LabelMask のビット番号
# (0 は地名)。size / pri / margin は LABEL_CLASSES と同じ意味で、pri は地名と同じ尺度 (小さいほど先に置く)。
# dedup = この距離 (m) 以内の同名の POI は 1 つにする (同じ駅の別の路線、同じ施設の点と面など)。
# 色はシェーダー (VmtCore.cginc の VmtLabelCategoryColor) にある
POI_CATEGORIES = {
    # 駅は z14 (足元の詳細) では地名より先に置く (pri14。「東京都」に押されて東京駅が出ない、などを防ぐ)。
    # z13 以下は数が多い (東京で 700) ので地名の後にする
    1: {"key": "station", "title": "駅", "size": 12, "pri": 2.5, "pri14": -0.5, "margin": 6, "dedup": 600.0},
    2: {"key": "sight", "title": "観光・名所", "size": 11, "pri": 3.5, "margin": 6, "dedup": 300.0},
    3: {"key": "worship", "title": "神社・寺", "size": 10, "pri": 4.3, "margin": 6, "dedup": 150.0},
    4: {"key": "park", "title": "公園", "size": 10, "pri": 4.6, "margin": 6, "dedup": 150.0},
    5: {"key": "public", "title": "公共施設", "size": 9, "pri": 4.8, "margin": 4, "dedup": 150.0},
    6: {"key": "lodging", "title": "宿泊", "size": 9, "pri": 5.2, "margin": 4, "dedup": 100.0},
    7: {"key": "food", "title": "飲食", "size": 9, "pri": 5.6, "margin": 3, "dedup": 50.0},
    8: {"key": "shop", "title": "買い物", "size": 9, "pri": 5.8, "margin": 3, "dedup": 50.0},
    # 道路番号 (Issue #83。transportation_name レイヤーの線の真ん中に番号だけを置く)。拡大すると高速 → 国道 → 都道府県道の順に出るよう、
    # 数字は漢字より背が低いので、字の大きさは地名・POI より大きくする。
    # 優先度に加えて kcap (この k より大きい倍率 = 縮小した状態では出さない) を持つ。minz = このズームより下のタイルには載せない
    # 同じ番号の候補は線の切れ目ごとに残し (dedup は上下線の重なりを消す程度)、置くときに repeat (512px のタイルでの px。倍率に比例)
    # 以内に同じ番号があれば置かない。1 つ目がほかのラベルとぶつかっても、近くの別の候補が置けるように
    9: {"key": "road_expressway", "title": "高速道路", "size": 14, "pri": 1.5, "margin": 10, "dedup": 300.0, "repeat": 220},
    10: {"key": "road_national", "title": "国道", "size": 14, "pri": 2.8, "margin": 10, "dedup": 300.0, "repeat": 220},
    11: {"key": "road_prefectural", "title": "都道府県道", "size": 13, "pri": 4.9, "margin": 10, "dedup": 300.0,
         "repeat": 220, "minz": 14, "kcap": 4},
    # 高速の IC・JCT・出入口 (OSM の highway=motorway_junction。OpenMapTiles では transportation_name の点) と SA・PA
    # (highway=services / rest_area。OpenMapTiles に無いので、配信側が planetiler の独自スキーマで作る sapa レイヤー)の名前。
    # 高速の看板と同じ緑の長方形の札に白い字で出す (首都高の「三軒茶屋」のように IC も出口も付かない名前が多く、
    # 地名と見分けるため)。上下線・入口と出口の点が同じ名前で並ぶので、近くの同名は 1 つにする
    12: {"key": "expressway_facility", "title": "IC・JCT・SA・PA", "size": 11, "pri": 3.6, "margin": 8, "dedup": 1500.0,
         "minz": 13},
    # 道路名 (Issue #86。transportation_name の線の名前。trunk〜secondary) と鉄道の路線名 (配信側の独自スキーマの
    # railname レイヤー = OSM の線路の way の name。貨物線も出す)。どちらも線の真ん中にまっすぐ置き、同じ名前は repeat 以内に置かない
    # IC・JCT・SA・PA・道路名・路線名は都市の床の全体の地図 (z13) にも載せる (ワールド側 Issue #137。足元の詳細 (z14) だけだと、
    # 足元の近くだけに出す「遠くのラベル」の設定が 1 倍ではほとんど効かず、広域の地図と出方がそろわなかった)
    13: {"key": "road_name", "title": "道路名", "size": 10, "pri": 4.4, "margin": 6, "dedup": 300.0, "repeat": 300,
         "minz": 13},
    14: {"key": "rail_name", "title": "路線名", "size": 10, "pri": 3.8, "margin": 6, "dedup": 300.0, "repeat": 300,
         "minz": 13},
    # 学校 (Issue #92。小中高・大学・専門学校と幼稚園・保育園)。思い出の場所を探せるように。公共施設より先に置く。
    # 幼稚園・保育園は数が多い (東京で学校より多い) ので、公共施設の後・宿泊と飲食の前に置く (pri_kindergarten。
    # 押し出すのが飲食店になるように)
    15: {"key": "school", "title": "学校", "size": 9, "pri": 4.7, "pri_kindergarten": 5.0, "margin": 4, "dedup": 150.0},
    # 山・川・湖 (2026-11-23。タブレットでは 1 つのチェックでまとめて出し入れする)。
    # 山頂 = mountain_peak レイヤーの peak / volcano で標高のあるもの。名前の後に標高を付ける (「枡形山 84m」)。高い山から置く
    16: {"key": "peak", "title": "山頂", "size": 10, "pri": 3.2, "margin": 6, "dedup": 1000.0},
    # 水の名前 = water_name レイヤーの点 (海・湾・海峡は pri、湖・池・濠・運河は pri_lake。公園の中の小さな池が多いので、幼稚園と同じ後ろの方)
    17: {"key": "water", "title": "海・湖", "size": 10, "pri": 2.0, "pri_lake": 5.0, "size_sea": 13, "margin": 6,
         "dedup": 1500.0},
    # 川の名前 = waterway レイヤーの線の名前。道路名・路線名と同じく線に沿わせる。z13 (全体の地図) は class river だけ
    18: {"key": "river", "title": "川", "size": 10, "pri": 4.1, "margin": 6, "dedup": 300.0, "repeat": 300},
}
NATURE_CATEGORIES = (16, 17, 18)
# 山頂の印。名前の頭に付けて候補を作り、字レコードでは印を山頂の点 (基準点) に、名前をその 1 行上に真ん中そろえで置く:
#   高取山 705m
#        ▲
# 名前の字には「1 行上」の印 (字の欄のビット 18..21 = 1。線の名前の向きと同じ欄で、山頂 (種類 16) では向きに使わない) を付け、
# 2D ではシェーダー (VmtResolveGlyphLabel) が名前を箱の一辺 x PEAK_NAME_DY だけ上にずらす。3D (文字を立てる) では印は寝かせたまま、
# 名前はずらさずに山頂の点に立てる (利用者の希望)
PEAK_MARK = "\u25b2"  # ▲ (シェーダーの VMT_PEAK_MARK)
PEAK_MARK_SCALE = 0.8  # 印の大きさ (名前の字に対する比)
PEAK_NAME_DY = 0.5625  # 名前の中心の、印の中心からの高さ (箱の一辺に対する比 = 0.9 em。シェーダーの VMT_PEAK_NAME_DY と同じ)
PEAK_NAME_UP = 1       # 名前の字の「1 行上」の印 (字の欄のビット 18..21 の値)
# 水の名前のうち載せないもの: 雨水の調整池・配水池などの設備、噴水、名前が数字だけのもの、
# 東京ディズニーシーの水面の名前 (架空の地名。OSM では natural=water)
_WATER_SKIP = re.compile(r"調整池|調節池|調節地|雨水|人工池|沈殿|浄水|配水池|滞水池|貯水|形成池|プール|遊水|噴水|井戸|ビオトープ|"
                         r"^[0-9０-９]+号|^池$|^いけ$|^ハス$|湯$|園$")
_WATER_SKIP_NAMES = {"ヴァルカンズ・コルドロン", "スマグラー入江", "メディテレーニアンハーバー", "ポートディスカバリー"}
_WATER_SEA_CLASSES = ("ocean", "sea", "bay", "strait")
_WATER_LAKE_CLASSES = ("lake", "lagoon", "reservoir")
_PEAK_CLASSES = ("peak", "volcano")
_RIVER_CLASSES = ("river", "stream", "canal")  # drain / ditch (排水路・用水路の細いもの) は載せない
_RIVER_SKIP = re.compile(r"暗渠|排水|雨水|幹線|下水")
ROAD_CATEGORIES = (9, 10, 11)
JUNCTION_MAX_EM = 9.0  # IC・JCT の名前の札の幅の上限 (字の幅の合計、em。札の 幅 / 高さ は 8 倍までしか焼けない)
JUNCTION_MAX_CHARS = 12  # 札のレコードを探す範囲 (シェーダーの VmtPlateBottom) に収まる字数
# 道路番号の看板 (Issue #83)。番号の前に看板のレコードを 1 つ置き、シェーダーが種類の色の図形を描いて、その上に番号を白で描く。
# 寸法は字の大きさ (em = size px) を単位にし、番号のインクの中心が原点、+y が下。形ごとに:
#   0 = 角の丸い長方形 (NEXCO などの高速の E 番号)、1 = おにぎり (国道。角の丸い逆三角で辺がふくらむ)、
#   2 = 横長の六角形 (都道府県道)、3 = 上が平らで下が丸い形 (首都高・阪神高速などの都市高速)
#   pad = 番号の幅に足す幅、minw = 最小の幅、h = 高さ、yoff = 看板の中心の縦のずれ (おにぎりは番号を気持ち上に置く。シェーダーの VMT_ONIGIRI_YOFF と同じ割合)
ROAD_PLATES = {
    0: {"pad": 0.6, "minw": 1.3, "h": 1.2, "yoff": 0.0},
    1: {"pad": 1.0, "minw": 2.0, "h": 1.95, "yoff": 0.14},
    2: {"pad": 1.0, "minw": 1.9, "h": 1.3, "yoff": 0.0},
    3: {"pad": 0.7, "minw": 1.5, "h": 1.5, "yoff": 0.14},
}
ROAD_DEFAULT_PLATE = {9: 0, 10: 1, 11: 2, 12: 0}  # 種類ごとの看板の形 (高速は路線網で 0 と 3 を分ける。road_category)
# 線の名前 (道路名・路線名) の向き。字レコードの T2 のビット 18..21 に 向きの番号 + 1 を入れる (0 = 回さない。ほかのラベル)。
# 向きは 0..180° を LINE_ROT_STEPS 段 (12° 刻み) にしたもの。文字コードは U+3FFFF まで (ビット 0..17) なので重ならない。
# シェーダー (VmtCore.cginc の VmtResolveGlyphLabel) が 2D のときだけ、見る人に逆さまにならない向きで回す
LINE_ROT_SHIFT = 18
LINE_ROT_STEPS = 15
PLATE_FLAG = 0x400000  # 字レコードの T2 のこのビットが立っていれば看板 (文字コードは 0x10FFFF まで、0x800000 は古いタイルのアトラスの番号)


def plate_dims(lab):
    """道路番号の看板の (幅, 高さ, 縦のずれ, 形) (512px のタイルでの px)。看板の無いラベルは None。"""
    if lab.get("cat") not in ROAD_DEFAULT_PLATE:
        return None
    shape = lab.get("plate", ROAD_DEFAULT_PLATE[lab["cat"]])
    pl = ROAD_PLATES[shape]
    em = float(lab["size"])
    tw = sum(lab["advs"]) / em
    return max(tw + pl["pad"], pl["minw"]) * em, pl["h"] * em, pl["yoff"] * em, shape
_ROAD_EXPRESSWAY_REF = re.compile(r"^[A-Z]{0,2}[0-9]{0,3}[A-Z]?$")
_ROAD_NUMBER_REF = re.compile(r"^[0-9]{1,3}$")
_URBAN_EXPRESSWAYS = ("首都高速", "阪神高速", "名古屋高速", "福岡高速", "北九州高速", "広島高速", "京都高速")
_ROAD_NAME_SUFFIX = ("道路", "自動車道", "線", "バイパス", "道")  # 路線の名前らしい終わり (出入口のランプの「錦糸町」「和光IC」などと分ける)
POI_MAX_CHARS = 16  # これより長い名前の POI は載せない
STATION_MAX_CHARS = 24  # 駅 (「駅」を足した後) の字数の上限。富山の「トヨタモビリティ富山 Gスクエア五福前駅」(21 字) など、長い駅名も載せる
_POI_SKIP_SUFFIX = ("交番", "駐在所")  # 数が多く、観光の役に立たない
_POI_SIGHT = {"attraction", "museum", "zoo", "aquarium", "theme_park", "castle", "monument", "viewpoint"}
_POI_PUBLIC = {"town_hall", "police", "fire_station",
               # 運動施設とホール (Issue #92)。sports_centre には民間の店 (ゴルフの練習場など) も混ざるが、区別しにくいので全部入れる
               "sports_centre", "stadium", "swimming_pool", "theatre"}
_POI_FOOD = {"restaurant", "cafe", "fast_food", "bar", "beer", "ice_cream", "bakery"}
_POI_SHOP = {"shop", "grocery", "clothing_store", "alcohol_shop", "pharmacy", "jewelry", "music", "mobile_phone",
             "department_store"}


def poi_category(props):
    """poi レイヤーの地物の種類 (POI_CATEGORIES の番号)。載せないものは None。"""
    cls, sub = props.get("class"), props.get("subclass")
    if cls == "railway":
        # tram_stop = 路面電車の停留場 (富山の市内電車、都電荒川線など。以前は拾っておらず、停留場の名前が出なかった)。名前には駅と同じく「駅」を付ける
        return 1 if sub in ("station", "subway", "halt", "tram_stop", None) else None
    if cls in _POI_SIGHT or (cls == "art_gallery" and sub == "museum"):
        return 2
    if cls == "place_of_worship":
        return 3
    if cls in ("park", "garden"):
        return 4
    if cls == "school" or cls == "college":  # school = 小中高・幼稚園・保育園、college = 大学・専門学校
        return 15
    if cls in _POI_PUBLIC or (cls == "library" and sub == "library") or (cls == "post" and sub == "post_office") \
            or (cls == "hospital" and sub == "hospital") or (cls == "office" and sub == "government"):
        return 5
    if cls == "lodging":
        return 6
    if cls in _POI_FOOD:
        return 7
    if cls in _POI_SHOP or (cls == "library" and sub == "books"):
        return 8
    return None


def _general_urban_expressway(props, net, cls):
    """都市高速の名前 (_URBAN_EXPRESSWAYS) で、一般道の扱いの道路か。阪神高速 32 号新神戸トンネルは OSM の本線が
    highway=primary、路線のリレーションの network が "network=JP:city:Kobe" (壊れた値。もとは神戸市の有料道路) で、
    実物の看板も一般道の青い都市高速の形。路線網が国道・都道府県道・NEXCO・「〜高速」のものと、路線網の無い motorway は除く
    (ふつうの都市高速。ランプの名前が「箕谷出口」でも路線の名前 (route_1_name) で見る)。"""
    names = (props.get("name") or "", props.get("route_1_name") or "")
    if not any(n.startswith(u) for n in names for u in _URBAN_EXPRESSWAYS):
        return False
    if net.startswith(("JP:national", "JP:prefectural", "JP:E")) or "高速" in net:
        return False
    return cls != "motorway" or bool(net)


def road_category(props):
    """transportation_name レイヤーの線の道路番号の (種類, 番号, 看板の形)。載せないものは None。
    路線網 (route_1_network) があればそれで決め、無ければ class で決める (日本の OSM では trunk = 国道、primary = 主要地方道、
    secondary = 一般の都道府県道)。番号が複数 ("4;5") なら最初のもの (高速は E で始まる番号を優先する。淡路 SA のランプの
    "28;E28" が「28」の都市高速の看板になっていた)。"""
    ref = props.get("route_1_ref") or props.get("ref")
    if not isinstance(ref, str):
        return None
    refs = [r.strip() for r in ref.split(";") if r.strip()]
    if not refs:
        return None
    ref = refs[0]
    net = props.get("route_1_network") or ""
    cls = props.get("class")
    if cls not in ("motorway", "trunk", "primary", "secondary"):
        return None  # 区道の番号 (tertiary の "L98" など) や、建設中の道路
    if _general_urban_expressway(props, net, cls):
        # 一般道の都市高速 (阪神高速 32 号新神戸トンネル)。実物は都市高速と同じ下が丸い形で、地が一般道の青。
        # 色は種類で決まるので、国道 (10、青) の種類に形 3 を付ける
        ref = next((r for r in refs if _ROAD_EXPRESSWAY_REF.match(r)), None)
        return (10, ref, 3) if ref else None
    if net == "JP:national":
        cat = 10
    elif net.startswith("JP:prefectural"):
        cat = 11
    elif net.startswith("JP:E") or "高速" in net or cls == "motorway":
        cat = 9
    elif cls == "trunk":
        cat = 10
    elif cls in ("primary", "secondary"):
        cat = 11
    else:
        return None
    if cat == 9:
        ref = next((r for r in refs if r.startswith("E")), ref)
    if not (_ROAD_EXPRESSWAY_REF if cat == 9 else _ROAD_NUMBER_REF).match(ref):
        return None
    shape = ROAD_DEFAULT_PLATE[cat]
    if cat == 9 and not ref.startswith("E"):
        # 都市高速 (首都高・阪神高速・名古屋高速など) は下が丸い看板、NEXCO などの E 番号は長方形
        name = props.get("name") or ""
        if net:
            if not net.startswith("JP:E") and "高速" in net:
                shape = 3
        elif any(name.startswith(n) for n in _URBAN_EXPRESSWAYS):
            shape = 3
        elif name and name.endswith(_ROAD_NAME_SUFFIX):
            # 路線網の無い、高速道路の扱いの道路。番号が数字だけなら国道のバイパスなど (浜手バイパス = 国道 2 号、中山道 = 17 号)
            # とみなしておにぎりにする (利用者の希望)。それ以外は長方形のまま
            if _ROAD_NUMBER_REF.match(ref):
                return 10, ref, ROAD_DEFAULT_PLATE[10]
        else:
            # 出入口のランプ (motorway_link。OpenMapTiles では class が motorway のまま) は出さない。「錦糸町」「和光IC」
            # 「霞が関出口」などの名前のものは番号が出口の番号 (首都高の 701 など) のことが多く、名前の無いもの (阪神高速 3 号・
            # 31 号、淡路 SA) は都市高速か NEXCO かを決められない (本線に同じ番号の看板がある)
            return None
    return cat, ref, shape


def junction_name(props, lang):
    """transportation_name の分岐点 (subclass = junction) の札に出す名前。載せないものは None。
    「横浜港北JCT/横浜港北出口」のように並べたものは最初の名前だけ。「ジャンクション」は「JCT」に縮める。
    IC や JCT の付かない名前 (首都高の「三軒茶屋」など) はそのまま (付け足すと首都高の呼び方と違う)。"""
    if lang == "en":
        name = props.get("name:en") or props.get("name:ja-Latn") or props.get("name")
    else:
        name = (props.get("name:" + lang) if lang else None) or props.get("name")
    if not isinstance(name, str):
        return None
    name = re.split(r"[/／;]", name)[0]
    # 全角の英数字 (「代々木ＰＡ」) は半角にする
    name = re.sub("[Ａ-Ｚａ-ｚ０-９]+", lambda m: unicodedata.normalize("NFKC", m.group()), name)
    name = name.replace("ジャンクション", "JCT").replace("Junction", "JCT")
    # 首都高などの「一ツ橋出口」「芝公園入口」は、同じ所の「一ツ橋」と重なるので「出口・入口・出入口」を落とす
    # (緑の札で高速の出入口だと分かる)。近くの同名は merge_labels が 1 つにする
    name = re.sub(r"(出入口|出口|入口)$", "", name.strip())
    name = re.sub(r"(?i)\s+(exit|entrance)$", "", name)
    name = clean_label(name)
    return name or None


_ROAD_NAME_CLASSES = ("trunk", "primary", "secondary")
NAME_MAX_CHARS = 12  # 道路名・路線名の字数の上限 (英語は倍)


def line_label_name(props, lang):
    """道路名・路線名の名前 (「;」で並べたものは最初、英字の括弧書きは落とす)。載せないものは None。"""
    if lang == "en":
        name = props.get("name:en") or props.get("name:ja-Latn") or props.get("name")
    else:
        name = (props.get("name:" + lang) if lang else None) or props.get("name")
    if not isinstance(name, str):
        return None
    name = name.split(";")[0]
    if lang != "en":
        name = re.sub(r"\s*[(（][\x20-\x7e]*[)）]\s*", "", name)  # 「京王電鉄京王線 (Keio Railway Keio Line)」
    name = re.sub(r"^[(（](.*)[)）]$", r"\1", name.strip())  # 「(高樹町)」
    name = clean_label(name)
    if not name or len(name) > (NAME_MAX_CHARS * 2 if lang == "en" else NAME_MAX_CHARS):
        return None
    if any(ord(ch) > 0x3FFFF for ch in name):  # 字レコードのビット 18.. は向きに使う
        return None
    return name


def _line_chord(parts, span, samples=9):
    """線 (部分ごとの点の列) のいちばん長い部分の上で、長さ span の弦がいちばん線に沿う (弦から線の点までの距離の最大が小さい)
    所を選び、(弦の真ん中の x, y, 向きの番号 0..LINE_ROT_STEPS-1) を返す。向きは弦の向き (0..180°。y は下向き)。
    部分が span より短ければ部分の両端を弦にする。同じくらい沿うなら部分の真ん中に近い所。"""
    best = None
    for pts in parts:
        segs = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
        total = sum(segs)
        if total > 0 and (best is None or total > best[2]):
            best = (pts, segs, total)
    if best is None:
        return None
    pts, segs, total = best
    cum = [0.0]
    for d in segs:
        cum.append(cum[-1] + d)

    def at(t):
        t = min(max(t, 0.0), total)
        for i, d in enumerate(segs):
            if t <= cum[i + 1] and d > 0:
                u = (t - cum[i]) / d
                return pts[i][0] + (pts[i + 1][0] - pts[i][0]) * u, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * u
        return pts[-1]

    half = min(span, total) / 2.0
    lo, hi = half, total - half
    centers = [total / 2.0] if hi <= lo else [lo + (hi - lo) * k / (samples - 1) for k in range(samples)]
    pick = None
    for c in centers:
        a, b = at(c - half), at(c + half)
        dx, dy = b[0] - a[0], b[1] - a[1]
        n = math.hypot(dx, dy)
        if n <= 0:
            continue
        dev = 0.0
        for i in range(len(pts)):
            if c - half < cum[i] < c + half:
                dev = max(dev, abs((pts[i][0] - a[0]) * dy - (pts[i][1] - a[1]) * dx) / n)
        key = (round(dev, 1), abs(c - total / 2.0))
        if pick is None or key < pick[0]:
            pick = (key, a, b)
    if pick is None:
        return None
    _, a, b = pick
    ang = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
    q = int(round(ang / (math.pi / LINE_ROT_STEPS))) % LINE_ROT_STEPS
    return (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0, q


def _line_midpoint(parts):
    """線 (部分ごとの点の列) の長さで真ん中の点。いちばん長い部分の上に取る。"""
    best, best_len = None, 0.0
    for pts in parts:
        segs = [math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) for i in range(len(pts) - 1)]
        total = sum(segs)
        if total > best_len:
            best, best_len = (pts, segs, total), total
    if best is None:
        return None
    pts, segs, total = best
    half = total / 2.0
    for i, d in enumerate(segs):
        if half <= d and d > 0:
            t = half / d
            return pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t
        half -= d
    return pts[-1]


def label_categories():
    """manifest に書くラベルの種類の一覧 (0 = 地名)。"""
    return [{"id": 0, "key": "place", "title": "地名"}] + \
        [{"id": k, "key": v["key"], "title": v["title"]} for k, v in sorted(POI_CATEGORIES.items())]


LABEL_CONFIG = {"font": None, "lang": None, "enabled": True, "spacing": 1.0, "poi": True,
                "verts": LABEL_VERTS_PER_POOL, "wide": None,
                # 形式 2: langs = 言語の塊の順
                "format": 1, "langs": None}

# 広域の地図 (--wide-labels) の地名。地名の点は wide_labels.py が国土数値情報から作ったもの (市区町村・駅・手で足す島) で、
# OpenStreetMap からは島・海・湖の名前だけを取る (日本語の名前があり、元の名前がハングルやキリル文字でないもの)。
# kind -> (種類 (0 地名 / 1 駅), 512px タイルでの文字サイズ px, 優先度 (小さいほど先), 余白 px)
WIDE_KINDS = {
    "pref": (0, 20, 0, 6),
    "designated": (0, 16, 1, 4),
    "capital": (0, 16, 1, 4),
    "city": (0, 14, 2, 4),
    "island": (0, 13, 2, 4),
    "station_major": (1, 12, 3, 4),
    "town": (0, 12, 4, 4),
    "ward": (0, 11, 5, 4),
    "station": (1, 11, 6, 3),
    "island_minor": (0, 12, 7, 4),
    "osm": (0, 12, 7, 4),
}
WIDE_OSM_PLACE = {"island"}                                  # place レイヤーの class
WIDE_OSM_WATER = {"ocean", "sea", "bay", "strait", "lake"}   # water_name レイヤーの class
# 広域の地図の山・海・湖・川 (都市の床と同じ種類 16〜18。タブレットの「自然」で出し入れする)。(優先度, 字の大きさ)。
# 優先度は WIDE_KINDS と同じ尺度。海は陸の地名とぶつかりにくいので先に、湾・湖・山は町の後、川は駅の後
# 広域の地図の道路番号 (9 高速 / 10 国道) と IC・JCT (12) の優先度 (Issue #102。WIDE_KINDS と同じ尺度)。
# OpenMapTiles の transportation_name は高速が z6、国道が z8、IC・JCT が z10 から入っている (都道府県道は z12 からなので出さない)。
# 高速は主な駅の後・町の前、国道は区の後・駅の前、IC・JCT は川の後
WIDE_ROAD = {9: 3.5, 10: 5.5, 12: 6.8}
# 広域の地図の路線名 (14) と道路名 (13) (ワールド側 Issue #104)。(優先度, 字の大きさ)。WIDE_KINDS と同じ尺度で、
# どちらも駅の後・川の前 (駅を押し出さないように)。SA・PA は IC・JCT と同じ種類 12 で WIDE_ROAD[12]。
# 路線名と SA・PA は配信側の独自スキーマ (extra_labels.yml) の railname / sapa を広域のズームでも作ったもの。
# 線の名前は WIDE_LINE_NAME_MINZ より下のズーム (日本全体の z7・z8) には載せない (候補が多く、地名の入れ物があふれて
# 駅・川が落ちるため)。同じ名前は WIDE_LINE_NAME_DEDUP_M 以内を 1 つにする (線路は上下線・区間ごとに way が分かれている)
WIDE_LINE_NAME = {13: (6.2, 11), 14: (6.3, 11)}
WIDE_LINE_NAME_MINZ = 9
WIDE_LINE_NAME_DEDUP_M = 3000.0
# 広域の地図の道路名に出す道路の class (都市の床の _ROAD_NAME_CLASSES より上の道路だけ。高速は番号の看板と別に名前も出す)
_WIDE_ROAD_NAME_CLASSES = ("motorway", "trunk", "primary")
WIDE_CATEGORIES = (0, 1) + tuple(WIDE_ROAD) + tuple(sorted(WIDE_LINE_NAME)) + NATURE_CATEGORIES  # 広域の地図に出る種類 (manifest の labelCategories)
WIDE_NATURE = {
    "sea": (2.5, 13),    # water_name の ocean / sea
    "bay": (4.5, 12),    # bay / strait
    "lake": (4.5, 12),
    "peak": (4.5, 11),   # mountain_peak (標高のあるもの)。高い山から
    "river": (6.5, 11),  # waterway の class river の線の名前。線に沿わせる
}


def _foreign_script(name):
    """ハングルかキリル文字を含むか (広域の地図で、日本の外の地名を載せないため)。"""
    return any("\uac00" <= ch <= "\ud7af" or "\u1100" <= ch <= "\u11ff" or "\u3130" <= ch <= "\u318f"
               or "\u0400" <= ch <= "\u04ff" for ch in name)


FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/System/Library/Fonts/ヒラギノ角ゴシック W4.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "C:/Windows/Fonts/YuGothM.ttc",
    "C:/Windows/Fonts/meiryo.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def ramp_value(i):
    return (i, 255 - i, (7 * i + 3) & 255)


# ---------------------------------------------------------------- MVT デコード (最小限)

def _varint(buf, pos):
    result = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7


def _fields(buf):
    """protobuf メッセージを (フィールド番号, ワイヤ型, 値) の列として読む。"""
    pos = 0
    end = len(buf)
    while pos < end:
        key, pos = _varint(buf, pos)
        num, wt = key >> 3, key & 7
        if wt == 0:
            val, pos = _varint(buf, pos)
        elif wt == 1:
            val = buf[pos:pos + 8]
            pos += 8
        elif wt == 2:
            ln, pos = _varint(buf, pos)
            val = buf[pos:pos + ln]
            pos += ln
        elif wt == 5:
            val = buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        yield num, wt, val


def _packed_uint32(buf):
    out = []
    pos = 0
    end = len(buf)
    while pos < end:
        v, pos = _varint(buf, pos)
        out.append(v)
    return out


def _zigzag(n):
    return (n >> 1) ^ -(n & 1)


def _value(buf):
    for num, wt, val in _fields(buf):
        if num == 1:
            return bytes(val).decode("utf-8", "replace")
        if num == 2:
            return struct.unpack("<f", val)[0]
        if num == 3:
            return struct.unpack("<d", val)[0]
        if num in (4, 5):
            return val
        if num == 6:
            return _zigzag(val)
        if num == 7:
            return bool(val)
    return None


def _geometry(cmds, gtype):
    """ジオメトリコマンドを [[(x, y), ...], ...] に展開する (点列のリスト)。"""
    parts = []
    cur = []
    x = y = 0
    i = 0
    n = len(cmds)
    while i < n:
        cmd = cmds[i]
        i += 1
        cid, cnt = cmd & 7, cmd >> 3
        if cid == 1:  # MoveTo
            for _ in range(cnt):
                x += _zigzag(cmds[i])
                y += _zigzag(cmds[i + 1])
                i += 2
                if cur:
                    parts.append(cur)
                cur = [(x, y)]
        elif cid == 2:  # LineTo
            for _ in range(cnt):
                x += _zigzag(cmds[i])
                y += _zigzag(cmds[i + 1])
                i += 2
                cur.append((x, y))
        elif cid == 7:  # ClosePath
            pass
    if cur:
        parts.append(cur)
    return parts


def _layer_name(buf):
    for num, wt, val in _fields(buf):
        if num == 1:
            return bytes(val).decode("utf-8")
    return ""


def decode_mvt(data, only=None):
    """MVT を {レイヤー名: {"extent": int, "features": [{"type", "props", "geom"}]}} にする。
    only にレイヤー名の組を渡すと、それ以外のレイヤーは読まない。"""
    layers = {}
    for num, wt, val in _fields(memoryview(data)):
        if num != 3:
            continue
        if only is not None and _layer_name(val) not in only:
            continue
        name = ""
        extent = 4096
        keys = []
        values = []
        raw_features = []
        for n2, w2, v2 in _fields(val):
            if n2 == 1:
                name = bytes(v2).decode("utf-8")
            elif n2 == 2:
                raw_features.append(v2)
            elif n2 == 3:
                keys.append(bytes(v2).decode("utf-8"))
            elif n2 == 4:
                values.append(_value(v2))
            elif n2 == 5:
                extent = v2
        feats = []
        for rf in raw_features:
            tags = []
            gtype = 0
            geom = []
            for n3, w3, v3 in _fields(rf):
                if n3 == 2:
                    tags = _packed_uint32(v3)
                elif n3 == 3:
                    gtype = v3
                elif n3 == 4:
                    geom = _packed_uint32(v3)
            props = {keys[tags[k]]: values[tags[k + 1]] for k in range(0, len(tags) - 1, 2)}
            feats.append({"type": gtype, "props": props, "geom": _geometry(geom, gtype)})
        layers[name] = {"extent": extent, "features": feats}
    return layers


# ---------------------------------------------------------------- スタイル

# 既定スタイル (OpenMapTiles スキーマ向け)。上から順に描く。
# width は 512px 表示のタイルでのピクセル幅。
DEFAULT_STYLE = [
    {"name": "background", "type": "background", "color": "#f2efe9"},
    {"name": "landcover-farmland", "layer": "landcover", "class": ["farmland"], "type": "fill", "color": "#eef0d5"},
    {"name": "landcover-grass", "layer": "landcover", "class": ["grass"], "type": "fill", "color": "#d8e8c8"},
    {"name": "landcover-wood", "layer": "landcover", "class": ["wood"], "type": "fill", "color": "#bfdcae"},
    {"name": "landcover-wetland", "layer": "landcover", "class": ["wetland"], "type": "fill", "color": "#d3e6db"},
    {"name": "landcover-sand", "layer": "landcover", "class": ["sand"], "type": "fill", "color": "#f5e9c6"},
    {"name": "landcover-ice", "layer": "landcover", "class": ["ice", "rock"], "type": "fill", "color": "#eef3f5"},
    {"name": "landuse-residential", "layer": "landuse", "class": ["residential", "suburb", "neighbourhood"], "type": "fill", "color": "#ebe7e0", "maxzoom": 12},
    {"name": "landuse-industrial", "layer": "landuse", "class": ["industrial", "commercial", "retail", "railway"], "type": "fill", "color": "#e6e1e6"},
    {"name": "landuse-civic", "layer": "landuse", "class": ["school", "university", "college", "hospital", "kindergarten"], "type": "fill", "color": "#f0e8d0"},
    {"name": "landuse-green", "layer": "landuse", "class": ["cemetery", "pitch", "playground", "stadium", "track"], "type": "fill", "color": "#cfe3bf"},
    {"name": "park", "layer": "park", "type": "fill", "color": "#c8e6b4"},
    {"name": "water", "layer": "water", "type": "fill", "color": "#a6cbe3"},
    {"name": "waterway", "layer": "waterway", "type": "line", "color": "#a6cbe3", "width": 1.5},
    {"name": "aeroway-area", "layer": "aeroway", "type": "fill", "color": "#dadae0"},
    {"name": "aeroway-line", "layer": "aeroway", "type": "line", "color": "#c8c8d2", "width": 3.0},
    {"name": "road-area", "layer": "transportation", "type": "fill", "color": "#f4f2ee", "minzoom": 13},
    {"name": "building", "layer": "building", "type": "fill", "color": "#d9d0c9", "minzoom": 13},
    {"name": "road-path", "layer": "transportation", "class": ["path", "track"], "type": "line", "color": "#cdbba3", "width": 1.0, "minzoom": 14},
    {"name": "road-service", "layer": "transportation", "class": ["service"], "type": "line", "color": "#ffffff", "width": 1.5, "minzoom": 14},
    {"name": "road-minor", "layer": "transportation", "class": ["minor"], "type": "line", "color": "#ffffff", "width": 3.0, "minzoom": 12},
    {"name": "rail", "layer": "transportation", "class": ["rail", "transit"], "type": "line", "color": "#9a9a9a", "width": 1.5},
    {"name": "road-tertiary", "layer": "transportation", "class": ["tertiary"], "type": "line", "color": "#ffffff", "width": 4.0},
    {"name": "road-secondary", "layer": "transportation", "class": ["secondary"], "type": "line", "color": "#fdf2b3", "width": 5.0},
    {"name": "road-primary", "layer": "transportation", "class": ["primary"], "type": "line", "color": "#fde293", "width": 6.0},
    {"name": "road-trunk", "layer": "transportation", "class": ["trunk"], "type": "line", "color": "#fbc77a", "width": 7.0},
    {"name": "road-motorway", "layer": "transportation", "class": ["motorway"], "type": "line", "color": "#f9a55a", "width": 8.0},
    # 市区町村 (admin_level 7) と政令市の区 (8) の境界 (ワールド側 Issue #100)。陸上の線だけ。都道府県境より細く、先に描く
    # (都道府県境と重なる所は都道府県境が上)。広域の地図 (--boundary-levels) では描かない (z10 以下に元データが無い)
    {"name": "boundary-municipal", "layer": "boundary", "type": "line", "color": "#9e7bb5", "width": 0.8,
     "admin_levels": [7, 8]},
    {"name": "boundary", "layer": "boundary", "type": "line", "color": "#9e7bb5", "width": 1.5, "max_admin_level": 4},
]


def _hex(c):
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def load_style(path):
    if not path:
        return DEFAULT_STYLE
    with open(path, "r", encoding="utf-8") as f:
        style = json.load(f)
    if not style or style[0].get("type") != "background":
        raise ValueError("style の先頭は type=background にしてください")
    if len(style) > 256:
        raise ValueError("スタイルは 256 個まで")
    return style


def _rule_matches(rule, props, gtype, zoom):
    if zoom < rule.get("minzoom", 0) or zoom > rule.get("maxzoom", 99):
        return False
    want = 3 if rule["type"] == "fill" else 2
    if gtype != want:
        return False
    if "class" in rule and props.get("class") not in rule["class"]:
        return False
    if "max_admin_level" in rule:
        lvl = props.get("admin_level")
        if lvl is None or lvl > rule["max_admin_level"]:
            return False
    if "admin_levels" in rule:  # --boundary-levels: この段の陸上の線だけ (海の上の線と係争中の線は描かない)
        if props.get("admin_level") not in rule["admin_levels"] or props.get("maritime") or props.get("disputed"):
            return False
    return True


# ---------------------------------------------------------------- ジオメトリ

def _clip_ring(ring, lo, hi):
    """Sutherland-Hodgman で軸平行の箱 [lo, hi]^2 にリングを切る。"""
    def clip(pts, axis, bound, keep_less):
        out = []
        n = len(pts)
        for i in range(n):
            a = pts[i]
            b = pts[(i + 1) % n]
            ina = a[axis] <= bound if keep_less else a[axis] >= bound
            inb = b[axis] <= bound if keep_less else b[axis] >= bound
            if ina:
                out.append(a)
            if ina != inb:
                t = (bound - a[axis]) / (b[axis] - a[axis])
                p = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]
                p[axis] = bound
                out.append((p[0], p[1]))
        return out
    pts = ring
    for axis in (0, 1):
        pts = clip(pts, axis, lo, False)
        if len(pts) < 3:
            return []
        pts = clip(pts, axis, hi, True)
        if len(pts) < 3:
            return []
    return pts


def _clip_line(line, lo, hi):
    """折れ線を箱 [lo, hi]^2 に切り、内側の区間のリストを返す (Liang-Barsky)。"""
    out = []
    cur = []
    for i in range(len(line) - 1):
        x0, y0 = line[i]
        x1, y1 = line[i + 1]
        dx, dy = x1 - x0, y1 - y0
        t0, t1 = 0.0, 1.0
        ok = True
        for p, q in ((-dx, x0 - lo), (dx, hi - x0), (-dy, y0 - lo), (dy, hi - y0)):
            if p == 0:
                if q < 0:
                    ok = False
                    break
            else:
                t = q / p
                if p < 0:
                    if t > t1:
                        ok = False
                        break
                    t0 = max(t0, t)
                else:
                    if t < t0:
                        ok = False
                        break
                    t1 = min(t1, t)
        if not ok:
            if len(cur) >= 2:
                out.append(cur)
            cur = []
            continue
        a = (x0 + dx * t0, y0 + dy * t0)
        b = (x0 + dx * t1, y0 + dy * t1)
        if not cur:
            cur = [a]
        cur.append(b)
        if t1 < 1.0:
            out.append(cur)
            cur = []
    if len(cur) >= 2:
        out.append(cur)
    return out


def _ring_area(ring):
    a = 0.0
    n = len(ring)
    for i in range(n):
        x0, y0 = ring[i]
        x1, y1 = ring[(i + 1) % n]
        a += x0 * y1 - x1 * y0
    return a * 0.5


def polygon_triangles(rings, scale, lo, hi):
    """MVT のポリゴン (リング列) を三角形の頂点配列 (n*3, 2) にする。"""
    import mapbox_earcut as earcut

    polys = []
    cur = None
    for ring in rings:
        pts = [(p[0] * scale, p[1] * scale) for p in ring]
        if len(pts) >= 2 and pts[0] == pts[-1]:
            pts = pts[:-1]
        if len(pts) < 3:
            continue
        area = _ring_area(pts)
        if area == 0:
            continue
        if any(not (lo <= p[0] <= hi and lo <= p[1] <= hi) for p in pts):
            pts = _clip_ring(pts, lo, hi)
            if len(pts) < 3:
                continue
        if area > 0 or cur is None:  # 正の面積 = 外周 (MVT 仕様)
            cur = [pts]
            polys.append(cur)
        else:
            cur.append(pts)
    out = []
    for poly in polys:
        verts = np.array([p for ring in poly for p in ring], dtype=np.float64)
        ends = np.cumsum([len(r) for r in poly]).astype(np.uint32)
        idx = earcut.triangulate_float64(verts, ends)
        if len(idx):
            out.append(verts[idx])
    if not out:
        return np.zeros((0, 2))
    return np.concatenate(out)


def line_paths(lines, scale, lo, hi):
    """折れ線を範囲で切り、続く同じ点を除いた点の列 (2 点以上) を返す。"""
    for raw in lines:
        pts0 = [(p[0] * scale, p[1] * scale) for p in raw]
        if any(not (lo <= p[0] <= hi and lo <= p[1] <= hi) for p in pts0):
            segs = _clip_line(pts0, lo, hi)
        else:
            segs = [pts0]
        for seg in segs:
            pts = [seg[0]]
            for p in seg[1:]:
                if p != pts[-1]:
                    pts.append(p)
            if len(pts) >= 2:
                yield np.array(pts, dtype=np.float64)


def line_records(lines, scale, lo, hi):
    """折れ線を四角形に展開する。戻り値は (n*3, 4) = x, y, nx, ny。

    法線は miter ベクトル (長さは MITER_LIMIT まで)。線幅はシェーダーが掛ける。
    """
    out = []
    for p in line_paths(lines, scale, lo, hi):
        d = p[1:] - p[:-1]
        ln = np.hypot(d[:, 0], d[:, 1])
        d = d / ln[:, None]
        sn = np.stack([-d[:, 1], d[:, 0]], axis=1)  # 区間の左法線
        n = len(p)
        vn = np.zeros((n, 2))
        vn[0] = sn[0]
        vn[-1] = sn[-1]
        if n > 2:
            m = sn[:-1] + sn[1:]
            ml = np.hypot(m[:, 0], m[:, 1])
            good = ml > 1e-6
            m[good] = m[good] / ml[good, None]
            m[~good] = sn[1:][~good]
            cosv = np.clip((m * sn[1:]).sum(axis=1), 1.0 / MITER_LIMIT, 1.0)
            vn[1:-1] = m / cosv[:, None]
        a, b = p[:-1], p[1:]
        na, nb = vn[:-1], vn[1:]
        quad = np.stack([
            np.concatenate([a, na], axis=1), np.concatenate([a, -na], axis=1), np.concatenate([b, nb], axis=1),
            np.concatenate([a, -na], axis=1), np.concatenate([b, -nb], axis=1), np.concatenate([b, nb], axis=1),
        ], axis=1)
        out.append(quad.reshape(-1, 4))
    if not out:
        return np.zeros((0, 4))
    return np.concatenate(out)


# ---------------------------------------------------------------- ラベル

_font_cache = {}


def _font_path():
    """ラベルのフォントのパス。--font が無ければ FONT_CANDIDATES から探して LABEL_CONFIG に入れる。"""
    path = LABEL_CONFIG["font"]
    if path is None:
        path = next((f for f in FONT_CANDIDATES if os.path.exists(f)), None)
        if path is None:
            raise RuntimeError("フォントが見つかりません。--font で指定してください")
        LABEL_CONFIG["font"] = path
    return path


def _font(size=None, basic=False):
    """ラベルのフォント。basic なら Pillow の BASIC レイアウト (raqm を使わない。1 文字ずつ描くので結果はほぼ同じ)。"""
    path = _font_path()
    size = size or LABEL_FONT_PX
    key = (path, size, basic)
    if key not in _font_cache:
        from PIL import ImageFont
        engine = ImageFont.Layout.BASIC if basic else None
        _font_cache[key] = ImageFont.truetype(path, size, layout_engine=engine)
    return _font_cache[key]


# 地名に入っていても字にならないもの (1 文字ずつ描くので、出すと崩れた字やトーフになる。raqm が 1 文字だけでは
# 組めずに落ちることもある): 制御文字・書式文字 (ゼロ幅結合子など)・サロゲート・私用・未割り当て・行区切り、
# 結合文字 (NFC で合成できなかったもの)、異体字セレクタ。
_LABEL_DROP_CATS = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Mn", "Me"}
_HALFWIDTH_MARKS = {"゙": "゛", "゚": "゜"}


def clean_label(name):
    """ラベルの名前を NFC にし、字にならない文字を除く。空白の並びは 1 つにする。"""
    name = unicodedata.normalize("NFC", name)
    if LABEL_CONFIG.get("format", 1) >= 2:
        # 半角カナは全角にする (1 字ずつマスに描くので、半角の濁点・半濁点を前の字に重ねられない。ｶﾞ は ガ になる)。
        # 前の字と合成できなかった濁点・半濁点は結合文字のままだと消えるので ゛゜ にする
        name = re.sub("[｡-ﾟ]+", lambda m: unicodedata.normalize("NFKC", m.group()), name)
        name = unicodedata.normalize("NFC", name)
        name = "".join(_HALFWIDTH_MARKS.get(ch, ch) for ch in name)
    name = "".join(ch for ch in name if unicodedata.category(ch) not in _LABEL_DROP_CATS)
    return " ".join(name.split())


_glyph_cache = {}
_cmap_cache = {}


def font_has(ch):
    """ベイカーのフォント (TTC なら 1 つ目の書体。Pillow と同じ) に ch の字があるか。"""
    path = _font_path()  # --font が無いときも、_font と同じフォントを見る (Codex のレビューで指摘)
    if path not in _cmap_cache:
        from fontTools.ttLib import TTCollection, TTFont
        with open(path, "rb") as f:
            ttc = f.read(4) == b"ttcf"
        font = TTCollection(path, lazy=True).fonts[0] if ttc else TTFont(path, lazy=True)
        _cmap_cache[path] = set(font.getBestCmap())
    return ord(ch) in _cmap_cache[path]


def glyph_advance(ch):
    """字の送り幅 (LABEL_FONT_PX の字で px)。形式 2 では、フォントに無い字は全角 (.notdef の幅によらない)。"""
    if LABEL_CONFIG.get("format", 1) >= 2 and not font_has(ch):
        return float(LABEL_FONT_PX)
    return glyph_sdf(ch)[1]


def glyph_sdf(ch, ink=False):
    """1 文字の距離画像 (LABEL_CELL 四方、uint8、128 が輪郭、内側ほど大きい) と送り幅 (px)。
    横は、ink なら字の形 (インクの箱) の真ん中を、そうでなければ送り幅の箱の真ん中をマスの真ん中に置く (形式 2 は ink)。"""
    key = (LABEL_CONFIG["font"], ch, ink)
    if key in _glyph_cache:
        return _glyph_cache[key]
    from PIL import Image, ImageDraw
    from scipy import ndimage
    ss = 4  # 4 倍で描いて距離を測り、縮小する
    size = LABEL_CELL * ss
    img = adv = None
    for basic in (False, True):
        font, big = _font(basic=basic), _font(LABEL_FONT_PX * ss, basic=basic)
        try:
            adv = font.getlength(ch)
            ascent, descent = big.getmetrics()
            img = Image.new("L", (size, size), 0)
            if ink:
                x0 = size / 2.0 - glyph_ink_center(ch) * ss
            else:
                x0 = (size - big.getlength(ch)) / 2.0
            y0 = (size - (ascent + descent)) / 2.0
            ImageDraw.Draw(img).text((x0, y0), ch, font=big, fill=255)
            break
        except (RuntimeError, OSError, ValueError, UnicodeError) as e:
            # raqm が 1 文字だけでは組めないことがある (2026-11-16 に横浜の z14 で raqm_layout() failed)
            print(f"warning: U+{ord(ch):04X} ({unicodedata.name(ch, '?')}) を"
                  f"{'BASIC' if basic else ' raqm '}で描けない: {e}", file=sys.stderr, flush=True)
            img = adv = None
    if img is None:  # どちらでも描けなければ空白にする
        img, adv = Image.new("L", (size, size), 0), LABEL_FONT_PX * 0.5
    inside = np.asarray(img) >= 128
    d_in = ndimage.distance_transform_edt(inside)
    d_out = ndimage.distance_transform_edt(~inside)
    sd = (d_in - d_out) / ss
    sd = sd.reshape(LABEL_CELL, ss, LABEL_CELL, ss).mean(axis=(1, 3))
    out = np.clip(np.rint(128.0 + sd * (127.0 / LABEL_SPREAD)), 0, 255).astype(np.uint8)
    _glyph_cache[key] = (out, adv)
    return _glyph_cache[key]


_ink_cache = {}


def glyph_ink_center(ch):
    """字の形 (インクの箱) の横の真ん中の、ペンの位置からの距離 (LABEL_FONT_PX の字で px)。形の無い字は送り幅の半分。"""
    key = (LABEL_CONFIG["font"], ch)
    if key not in _ink_cache and LABEL_CONFIG.get("format", 1) >= 2 and not font_has(ch):
        _ink_cache[key] = glyph_advance(ch) / 2.0  # フォントに無い字は送り幅の箱の真ん中 (ワールドのフォントの字をそこに描く)
    if key not in _ink_cache:
        from PIL import Image, ImageDraw
        c = None
        ss = 4  # 4 倍で描いて測る (getbbox は送り幅の箱を返すので、描いた画素の範囲を見る)
        size = LABEL_FONT_PX * ss
        for basic in (False, True):
            try:
                img = Image.new("L", (size * 3, size * 3), 0)
                ImageDraw.Draw(img).text((size, size), ch, font=_font(size, basic=basic), fill=255)
                box = img.getbbox()
                c = ((box[0] + box[2]) / 2.0 - size) / ss if box else glyph_sdf(ch)[1] / 2.0
                break
            except (RuntimeError, OSError, ValueError, UnicodeError):
                continue
        _ink_cache[key] = c if c is not None else glyph_sdf(ch)[1] / 2.0
    return _ink_cache[key]


_CHOME = re.compile(r"^(.+?)[一二三四五六七八九十〇0-9０-９]+丁目$")


def peak_marked(lab):
    """山頂の印の付いたラベル (印を基準点に、名前を 1 行上に置く) か。それ以外のラベルは文字列の真ん中が基準点。"""
    return lab.get("cat") == 16 and lab["name"].startswith(PEAK_MARK)


def peak_name(name, ele):
    """山頂のラベルの文字列 (「▲枡形山 84m」)。字レコードのビット 18.. を使うので、U+3FFFF を超える字のある名前は None。"""
    if any(ord(ch) > 0x3FFFF for ch in name):
        return None
    return "%s%s %dm" % (PEAK_MARK, name, int(round(ele)))


def _unit_m(z, lat):
    """ズーム z でのタイル単位 1 つの長さ (m)。"""
    return 40075016.686 * math.cos(math.radians(lat)) / (1 << z) / EXTENT


_TRAILING_NOTE = re.compile(r"\s*[（(][^（）()]*[）)]\s*$")


def poi_label_name(props, name, cat, lang):
    """POI のラベルの文字列 (駅は「駅」/ " Sta." を足したもの)。字数の上限を超えるなら、末尾の括弧書きを落とした名前、
    元の名前 (name)、その括弧書きを落とした名前の順に試し、どれも長ければ None。
    (OSM の市民広場駅は name:ja が「市民広場（コンベンションセンター）」で、「駅」を足すと 19 字になって載らなかった。
    上限に収まる名前 (「医療センター(市民病院前)駅」15 字) は括弧書きも残す)
    駅は、ほかの POI と同じ上限 (POI_MAX_CHARS) でどれも収まらないときだけ STATION_MAX_CHARS まで許す
    (「市民広場駅」は括弧書きを落として 16 字に収め、富山の「トヨタモビリティ富山 Gスクエア五福前駅」(21 字) は長いまま載せる)。"""
    tries = [name, _TRAILING_NOTE.sub("", name)]
    local = props.get("name")
    if isinstance(local, str) and lang != "en":
        local = clean_label(local)
        tries += [local, _TRAILING_NOTE.sub("", local)]
    names = []
    for n in tries:
        if not n:
            continue
        # 「大塚駅前」「王子駅前」(都電の停留場) は「駅」を足すと「大塚駅前駅」になるので足さない
        if cat == 1 and lang == "ja" and not n.endswith(("駅", "駅前")):
            n += "駅"
        if cat == 1 and lang == "en" and not n.endswith(("Station", "Sta.")):
            n += " Sta."
        names.append(n)
    for limit in ((POI_MAX_CHARS, STATION_MAX_CHARS) if cat == 1 else (POI_MAX_CHARS,)):
        # 英字は幅が全角の半分ほどなので、字数の上限を倍にする (載せる POI の数を日本語とそろえる)
        if lang == "en":
            limit *= 2
        for n in names:
            if len(n) <= limit:
                return n
    return None


def label_candidates(db, z, tiles):
    """ズーム z の全タイルから地名と POI の候補を集める。座標はズーム z 全体でのタイル単位 (タイル x * 4096 + タイル内 x)。"""
    lang = LABEL_CONFIG["lang"]
    layers = ("place", "poi") if LABEL_CONFIG.get("poi", True) else ("place",)
    roads = LABEL_CONFIG.get("poi", True)
    cands = []
    for tx, ty in tiles:
        data = read_tile(db, z, tx, ty)
        if not data:
            continue
        decoded = decode_mvt(data, only=layers + (("transportation_name", "sapa", "railname", "mountain_peak", "water_name",
                                                   "waterway") if roads else ()))
        if roads:
            road_candidates(decoded.get("transportation_name"), z, tx, ty, cands)
            extra_candidates(decoded, z, tx, ty, cands)
            nature_candidates(decoded, z, tx, ty, cands)
        for lname in layers:
            layer = decoded.get(lname)
            if not layer:
                continue
            scale = EXTENT / float(layer["extent"])
            for feat in layer["features"]:
                if feat["type"] != 1 or not feat["geom"]:
                    continue
                props = feat["props"]
                if lang == "en":
                    # 英語の名前が無ければ OSM のローマ字表記 (name:ja-Latn)、それも無ければ元の名前 (日本語)。
                    # OpenMapTiles の name:latin は使わない (漢字を中国語の読みでローマ字にする。「神保町」が "shén bǎo tǐng")
                    name = props.get("name:en") or props.get("name:ja-Latn") or props.get("name")
                else:
                    name = (props.get("name:" + lang) if lang else None) or props.get("name")
                name = clean_label(name) if isinstance(name, str) else None
                if not name:
                    continue
                if lname == "place":
                    cls = LABEL_CLASSES.get(props.get("class"))
                    if cls is None:
                        continue
                    cat, size, pri, margin = 0, cls[0], cls[1], cls[2]
                else:
                    cat = poi_category(props)
                    if cat is None:
                        continue
                    pc = POI_CATEGORIES[cat]
                    name = poi_label_name(props, name, cat, lang)
                    if name is None or name.endswith(_POI_SKIP_SUFFIX) \
                            or str(props.get("name", "")).endswith(_POI_SKIP_SUFFIX):
                        continue
                    size, pri, margin = pc["size"], pc.get("pri14", pc["pri"]) if z >= 14 else pc["pri"], pc["margin"]
                    if cat == 15 and props.get("subclass") == "kindergarten":
                        pri = pc["pri_kindergarten"]
                x, y = feat["geom"][0][0][0] * scale, feat["geom"][0][0][1] * scale
                if not (0 <= x < EXTENT and 0 <= y < EXTENT):  # 余白にある点は隣のタイルが持っている
                    continue
                rank = props.get("rank", 99)
                cands.append({"pri": pri, "rank": rank if isinstance(rank, (int, float)) else 99, "name": name,
                              "cat": cat, "x": tx * EXTENT + x, "y": ty * EXTENT + y,
                              "size": size, "margin": margin * LABEL_CONFIG["spacing"]})
    return cands


def road_candidates(layer, z, tx, ty, cands, wide=False):
    """道路番号の候補 (POI_CATEGORIES の 9..11) と IC・JCT の名前の候補 (12) を cands に足す。
    同じ番号・名前の近いものは merge_labels が 1 つにする。
    wide なら広域の地図: 高速・国道の番号と IC・JCT を、ズームによらず WIDE_ROAD の優先度で足す (都道府県道は足さない)。
    道路名は高速・国道 (_WIDE_ROAD_NAME_CLASSES) の日本語の名前を WIDE_LINE_NAME の優先度で足す。"""
    if not layer:
        return
    scale = EXTENT / float(layer["extent"])
    jc = POI_CATEGORIES[12]
    for feat in layer["features"]:
        if feat["type"] == 1 and feat["geom"] and feat["props"].get("subclass") == "junction" \
                and (wide or z >= jc["minz"]):
            name = junction_name(feat["props"], LABEL_CONFIG["lang"])
            if name is None or len([ch for ch in name if not ch.isspace()]) > JUNCTION_MAX_CHARS \
                    or sum(glyph_advance(ch) for ch in name) / float(LABEL_FONT_PX) > JUNCTION_MAX_EM:
                continue
            x, y = feat["geom"][0][0][0] * scale, feat["geom"][0][0][1] * scale
            if not (0 <= x < EXTENT and 0 <= y < EXTENT):
                continue
            cands.append({"pri": WIDE_ROAD[12] if wide else jc["pri"], "rank": 99, "name": name, "cat": 12,
                          "x": tx * EXTENT + x, "y": ty * EXTENT + y, "size": jc["size"],
                          "margin": jc["margin"] * LABEL_CONFIG["spacing"]})
            continue
        if feat["type"] != 2 or not feat["geom"]:
            continue
        if not wide and feat["props"].get("class") in _ROAD_NAME_CLASSES and feat["props"].get("subclass") != "junction":
            line_name_candidate(feat, 13, scale, z, tx, ty, cands)
        if wide and z >= WIDE_LINE_NAME_MINZ and feat["props"].get("class") in _WIDE_ROAD_NAME_CLASSES \
                and feat["props"].get("subclass") != "junction":
            local = feat["props"].get("name:ja") or feat["props"].get("name")
            if isinstance(local, str) and _has_japanese(local):
                pri, size = WIDE_LINE_NAME[13]
                line_name_candidate(feat, 13, scale, z, tx, ty, cands, pri=pri, size=size, margin=4,
                                    dedup=WIDE_LINE_NAME_DEDUP_M)
        rc = road_category(feat["props"])
        if rc is None:
            continue
        cat, ref, shape = rc
        pc = POI_CATEGORIES[cat]
        if wide and cat not in WIDE_ROAD:
            continue
        if not wide and z < pc.get("minz", 0):
            continue
        mid = _line_midpoint(feat["geom"])
        if mid is None:
            continue
        x, y = mid[0] * scale, mid[1] * scale
        if not (0 <= x < EXTENT and 0 <= y < EXTENT):  # 余白にある線は隣のタイルが持っている
            continue
        c = {"pri": WIDE_ROAD[cat] if wide else pc["pri"], "rank": 99, "name": ref, "cat": cat,
             "x": tx * EXTENT + x, "y": ty * EXTENT + y,
             "size": pc["size"], "margin": pc["margin"] * LABEL_CONFIG["spacing"]}
        if "kcap" in pc:
            c["kcap"] = pc["kcap"]
        c["repeat"] = pc["repeat"]
        if shape != ROAD_DEFAULT_PLATE[cat]:
            c["plate"] = shape
        cands.append(c)


def line_name_candidate(feat, cat, scale, z, tx, ty, cands, pri=None, size=None, margin=None, dedup=None):
    """線の名前 (道路名 13・路線名 14・川 18) の候補を線の真ん中に足す。pri / size / margin は種類の既定を替えるとき (広域の地図)。
    dedup (m) は merge_labels が近くの同名を 1 つにする距離を、種類の既定から替えるとき。"""
    pc = POI_CATEGORIES[cat]
    if pri is None and z < pc.get("minz", 0):
        return
    pri = pc["pri"] if pri is None else pri
    size = pc["size"] if size is None else size
    margin = pc["margin"] if margin is None else margin
    name = line_label_name(feat["props"], LABEL_CONFIG["lang"])
    if name is None:
        return
    # 名前の長さ (倍率 1 のとき、レイヤーの座標の単位)。この長さの弦がいちばん線に沿う所に、弦の向きで置く
    width = sum(glyph_advance(ch) for ch in name) * size / float(LABEL_FONT_PX) * (EXTENT / 512.0) / scale
    placed = _line_chord(feat["geom"], width)
    if placed is None:
        return
    x, y = placed[0] * scale, placed[1] * scale
    if not (0 <= x < EXTENT and 0 <= y < EXTENT):  # 余白にある線は隣のタイルが持っている
        return
    c = {"pri": pri, "rank": 99, "name": name, "cat": cat, "x": tx * EXTENT + x, "y": ty * EXTENT + y,
         "size": size, "margin": margin * LABEL_CONFIG["spacing"], "repeat": pc["repeat"], "rot": placed[2] + 1}
    if dedup is not None:
        c["dedup"] = dedup
    cands.append(c)


def extra_candidates(decoded, z, tx, ty, cands, wide=False):
    """配信側が planetiler の独自スキーマで足したレイヤー (sapa = SA・PA の点、railname = 線路の線) の候補。
    無いタイル (古い MBTiles、都市の床の z13 より下) では何もしない。
    wide なら広域の地図: ズームによらず WIDE_ROAD[12] と WIDE_LINE_NAME[14] の優先度で足す (路線名は日本語の名前だけ)。"""
    layer = decoded.get("sapa")
    if layer:
        scale = EXTENT / float(layer["extent"])
        jc = POI_CATEGORIES[12]
        for feat in layer["features"]:
            if feat["type"] != 1 or not feat["geom"] or (not wide and z < jc["minz"]):
                continue
            name = sapa_name(feat["props"], LABEL_CONFIG["lang"])
            if name is None:
                continue
            x, y = feat["geom"][0][0][0] * scale, feat["geom"][0][0][1] * scale
            if not (0 <= x < EXTENT and 0 <= y < EXTENT):
                continue
            cands.append({"pri": WIDE_ROAD[12] if wide else jc["pri"], "rank": 99, "name": name, "cat": 12,
                          "x": tx * EXTENT + x, "y": ty * EXTENT + y, "size": jc["size"],
                          "margin": jc["margin"] * LABEL_CONFIG["spacing"]})
    layer = decoded.get("railname")
    if layer:
        scale = EXTENT / float(layer["extent"])
        for feat in layer["features"]:
            if feat["type"] != 2 or not feat["geom"]:
                continue
            if feat["props"].get("usage") in ("military", "industrial"):
                continue  # 工場や基地の中の線路 (貨物線は出す。利用者の判断)
            if wide:
                if z < WIDE_LINE_NAME_MINZ:
                    continue
                local = feat["props"].get("name:ja") or feat["props"].get("name")
                if not isinstance(local, str) or not _has_japanese(local):
                    continue
                pri, size = WIDE_LINE_NAME[14]
                line_name_candidate(feat, 14, scale, z, tx, ty, cands, pri=pri, size=size, margin=4,
                                    dedup=WIDE_LINE_NAME_DEDUP_M)
            else:
                line_name_candidate(feat, 14, scale, z, tx, ty, cands)


def _nature_name(props, lang):
    """山頂・水の名前の名前。元の名前 (name) が英字だけのもの (「toilette」「Horizon Bay」など、日本の地物ではない名前) は載せない。"""
    local = props.get("name")
    if not isinstance(local, str) or all(ord(ch) < 0x80 for ch in local):
        return None
    if lang == "en":
        name = props.get("name:en") or props.get("name:ja-Latn") or local
    else:
        name = (props.get("name:" + lang) if lang else None) or local
    name = clean_label(name.split(";")[0])
    if not name or len(name) > (POI_MAX_CHARS * 2 if lang == "en" else POI_MAX_CHARS):
        return None
    return name


def nature_candidates(decoded, z, tx, ty, cands):
    """山頂 (16)・海と湖 (17)・川 (18) の名前の候補を cands に足す (OpenMapTiles の mountain_peak / water_name / waterway)。"""
    lang = LABEL_CONFIG["lang"]
    layer = decoded.get("mountain_peak")
    if layer:
        scale = EXTENT / float(layer["extent"])
        pc = POI_CATEGORIES[16]
        for feat in layer["features"]:
            props = feat["props"]
            ele = props.get("ele")
            if feat["type"] != 1 or not feat["geom"] or props.get("class") not in _PEAK_CLASSES \
                    or not isinstance(ele, (int, float)) or ele <= 0:
                continue  # 標高の無いものは「〜坂」の取り違えなどが多い
            name = _nature_name(props, lang)
            if name is None:
                continue
            x, y = feat["geom"][0][0][0] * scale, feat["geom"][0][0][1] * scale
            if not (0 <= x < EXTENT and 0 <= y < EXTENT):
                continue
            label = peak_name(name, ele)
            if label is None:
                continue
            cands.append({"pri": pc["pri"], "rank": -float(ele), "name": label, "cat": 16,
                          "x": tx * EXTENT + x, "y": ty * EXTENT + y, "size": pc["size"],
                          "margin": pc["margin"] * LABEL_CONFIG["spacing"]})
    layer = decoded.get("water_name")
    if layer:
        scale = EXTENT / float(layer["extent"])
        pc = POI_CATEGORIES[17]
        for feat in layer["features"]:
            props = feat["props"]
            cls = props.get("class")
            sea = cls in _WATER_SEA_CLASSES
            if feat["type"] not in (1, 2) or not feat["geom"] or not (sea or cls in _WATER_LAKE_CLASSES):
                continue
            name = _nature_name(props, lang)
            local = props.get("name")
            if name is None or _WATER_SKIP.search(local) or local in _WATER_SKIP_NAMES:
                continue
            if not sea and local.endswith(("川", "河")):
                continue  # 川の水面 (多摩川・荒川など)。川の名前 (18) が線に沿って出す
            pt = feat["geom"][0][0] if feat["type"] == 1 else _line_midpoint(feat["geom"])
            if pt is None:
                continue
            x, y = pt[0] * scale, pt[1] * scale
            if not (0 <= x < EXTENT and 0 <= y < EXTENT):
                continue
            rank = props.get("rank", 99)
            cands.append({"pri": pc["pri"] if sea else pc["pri_lake"],
                          "rank": rank if isinstance(rank, (int, float)) else 99, "name": name, "cat": 17,
                          "x": tx * EXTENT + x, "y": ty * EXTENT + y, "size": pc["size_sea"] if sea else pc["size"],
                          "margin": pc["margin"] * LABEL_CONFIG["spacing"]})
    layer = decoded.get("waterway")
    if layer:
        scale = EXTENT / float(layer["extent"])
        for feat in layer["features"]:
            props = feat["props"]
            if feat["type"] != 2 or not feat["geom"] or props.get("brunnel") == "tunnel":
                continue  # 暗渠
            cls = props.get("class")
            if cls not in _RIVER_CLASSES or (z < 14 and cls != "river"):
                continue
            local = props.get("name")
            if not isinstance(local, str) or _RIVER_SKIP.search(local):
                continue
            line_name_candidate(feat, 18, scale, z, tx, ty, cands)


_SAPA_SUFFIX = re.compile(r"(SA|PA)$")


def sapa_name(props, lang):
    """SA・PA の札に出す名前。名前が SA・PA で終わるもの (サービスエリア・パーキングエリアは縮める) だけ。
    「(上り)」「(内回り)」などの向きは落とす (上下線の点を merge_labels が 1 つにする)。道の駅や公園の休憩所は載せない。"""
    ja = props.get("name:ja") or props.get("name")
    if not isinstance(ja, str):
        return None
    ja = ja.split(";")[0]
    ja = re.sub("[Ａ-Ｚａ-ｚ０-９（）]+", lambda m: unicodedata.normalize("NFKC", m.group()), ja)
    ja = re.sub(r"\s*\([^)]*\)\s*$", "", ja).strip()
    ja = ja.replace("サービスエリア", "SA").replace("パーキングエリア", "PA")
    if not _SAPA_SUFFIX.search(ja):
        return None
    if lang == "en":
        name = props.get("name:en")
        if not isinstance(name, str):
            return junction_name({"name": ja}, None)
        name = re.sub(r"\s*\([^)]*\)\s*$", "", name.split(";")[0]).strip()
    else:
        name = ja
    name = clean_label(name)
    if not name or len([ch for ch in name if not ch.isspace()]) > JUNCTION_MAX_CHARS \
            or sum(glyph_advance(ch) for ch in name) / float(LABEL_FONT_PX) > JUNCTION_MAX_EM:
        return None
    return name


def _unit_y(z, y):
    """ズーム z 全体でのタイル単位の y の緯度での、タイル単位 1 つの長さ (m)。"""
    n = (1 << z) * EXTENT
    lat = math.degrees(math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n))))
    return _unit_m(z, lat)


def _tile_units(lon, lat, z):
    """経緯度をズーム z 全体でのタイル単位にする。"""
    n = (1 << z) * EXTENT
    r = math.radians(lat)
    return (lon + 180.0) / 360.0 * n, (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * n


def _has_japanese(name):
    """かな・漢字を含むか (広域の地図で、Natural Earth 由来のローマ字の川の名前などを載せないため)。"""
    return any("\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff"
               or 0x20000 <= ord(ch) <= 0x3FFFF for ch in name)


def wide_nature_candidates(decoded, z, tx, ty, cands):
    """広域の地図の山頂 (16) と川 (18) の候補を cands に足す (海・湖 (17) は wide_candidates が OSM の水の名前と一緒に作る)。"""
    layer = decoded.get("mountain_peak")
    if layer:
        scale = EXTENT / float(layer["extent"])
        pri, size = WIDE_NATURE["peak"]
        for feat in layer["features"]:
            props = feat["props"]
            ele = props.get("ele")
            if feat["type"] != 1 or not feat["geom"] or props.get("class") not in _PEAK_CLASSES \
                    or not isinstance(ele, (int, float)) or ele <= 0:
                continue
            name = _nature_name(props, "ja")
            if name is None or not _has_japanese(name) or _foreign_script(name):
                continue
            x, y = feat["geom"][0][0][0] * scale, feat["geom"][0][0][1] * scale
            if not (0 <= x < EXTENT and 0 <= y < EXTENT):
                continue
            label = peak_name(name, ele)
            if label is None:
                continue
            cands.append({"pri": pri, "rank": -float(ele), "name": label, "cat": 16,
                          "x": tx * EXTENT + x, "y": ty * EXTENT + y, "size": size,
                          "margin": 4 * LABEL_CONFIG["spacing"]})
    layer = decoded.get("waterway")
    if layer:
        scale = EXTENT / float(layer["extent"])
        pri, size = WIDE_NATURE["river"]
        for feat in layer["features"]:
            props = feat["props"]
            if feat["type"] != 2 or not feat["geom"] or props.get("class") != "river" or props.get("brunnel") == "tunnel":
                continue
            local = props.get("name:ja") or props.get("name")
            if not isinstance(local, str) or not _has_japanese(local) or _RIVER_SKIP.search(local):
                continue
            line_name_candidate(feat, 18, scale, z, tx, ty, cands, pri=pri, size=size, margin=4)


def wide_candidates(db, z, tiles):
    """広域の地図の地名の候補 (LABEL_CONFIG["wide"] の点と、OpenStreetMap の島・海・湖・山頂・川・道路番号・IC・JCT・SA・PA・
    道路名・路線名)。優先度順に並べて返す。"""
    inside = set(tiles)
    cands = []
    names = set()
    for e in LABEL_CONFIG["wide"]:
        x, y = _tile_units(e["lon"], e["lat"], z)
        if (int(x // EXTENT), int(y // EXTENT)) not in inside:
            continue
        cat, size, pri, margin = WIDE_KINDS[e["kind"]]
        name = clean_label(e["name"])
        names.add(name)
        cands.append({"pri": pri, "rank": e.get("order", 0), "name": name, "cat": cat, "x": x, "y": y,
                      "size": size, "margin": margin * LABEL_CONFIG["spacing"]})
    lang = LABEL_CONFIG["lang"] or "ja"
    cat, size, pri, margin = WIDE_KINDS["osm"]
    seen = set()
    roads = []
    for tx, ty in tiles:
        data = read_tile(db, z, tx, ty)
        if not data:
            continue
        decoded = decode_mvt(data, only=("place", "water_name", "mountain_peak", "waterway", "transportation_name",
                                         "sapa", "railname"))
        wide_nature_candidates(decoded, z, tx, ty, cands)
        road_candidates(decoded.get("transportation_name"), z, tx, ty, roads, wide=True)
        extra_candidates(decoded, z, tx, ty, roads, wide=True)
        for lname, classes in (("place", WIDE_OSM_PLACE), ("water_name", WIDE_OSM_WATER)):
            layer = decoded.get(lname)
            if not layer:
                continue
            scale = EXTENT / float(layer["extent"])
            for feat in layer["features"]:
                props = feat["props"]
                if feat["type"] not in (1, 2) or not feat["geom"] or props.get("class") not in classes:
                    continue
                local = props.get("name")
                name = props.get("name:" + lang)
                if not isinstance(name, str) or (isinstance(local, str) and _foreign_script(local)):
                    continue
                name = clean_label(name)
                if not name or name in names or name in seen:
                    continue
                c_cat, c_size, c_pri = cat, size, pri
                if lname == "water_name":  # 海・湖は「自然」の種類 (以前は地名と同じ種類 0 だった)
                    if isinstance(local, str) and (_WATER_SKIP.search(local) or local in _WATER_SKIP_NAMES):
                        continue
                    kind = {"ocean": "sea", "sea": "sea", "lake": "lake"}.get(props.get("class"), "bay")
                    c_cat = 17
                    c_pri, c_size = WIDE_NATURE[kind]
                # 点ならその点、線 (湖の中心線) なら最初の線の真ん中の点
                line = feat["geom"][0]
                x, y = line[len(line) // 2][0] * scale, line[len(line) // 2][1] * scale
                if not (0 <= x < EXTENT and 0 <= y < EXTENT):
                    continue
                seen.add(name)
                cands.append({"pri": c_pri, "rank": props.get("rank", 99) if isinstance(props.get("rank"), (int, float)) else 99,
                              "name": name, "cat": c_cat, "x": tx * EXTENT + x, "y": ty * EXTENT + y,
                              "size": c_size, "margin": margin * LABEL_CONFIG["spacing"], "osm": True})
    # 道路番号の上下線・IC の入口と出口の点など、近くの同名は 1 つにする (都市の床と同じ merge_labels。距離は候補ごとの緯度で測る)
    cands += merge_labels(roads, None, z)
    cands.sort(key=lambda c: (c["pri"], c["rank"], c["name"], c["x"], c["y"]))
    return cands


def _cluster(points, limit):
    """距離 limit 以内でつながる点をまとめる (単連結)。戻り値は添字のリストのリスト。"""
    n = len(points)
    parent = list(range(n))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            if math.hypot(points[i][0] - points[j][0], points[i][1] - points[j][1]) <= limit:
                parent[find(i)] = find(j)
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return list(groups.values())


MERGE_GRID_MIN = 64  # 同名の候補がこれより少なければ総当たりで調べる (merge_labels)


def merge_labels(cands, unit_m, z=None, fixed=()):
    """「永田町一丁目」「永田町二丁目」のような丁目違いを近いものどうし 1 つの町名にまとめ (位置は平均)、
    近くにある同名の地名は優先度の高い 1 つだけ残す。タイルをまたいでも行う。
    unit_m が None なら、距離は候補ごとにその緯度で測る (ズーム z。地域をまたいで同じ結果にするため。VMT-DT v4)。
    fixed は先に置いてある (動かせない) ラベル。それと同名で近いものは捨てる。"""
    if unit_m is None:
        def unit(c):
            return _unit_y(z, c["y"])
    else:
        def unit(c):
            return unit_m
    out = []
    chome = {}
    for c in cands:
        m = _CHOME.match(c["name"]) if c["cat"] == 0 else None
        if m:
            chome.setdefault(m.group(1), []).append(c)
        else:
            out.append(c)
    for base, members in chome.items():
        for idx in _cluster([(c["x"], c["y"]) for c in members], LABEL_CHOME_MERGE_M / unit(members[0])):
            group = [members[i] for i in idx]
            first = min(group, key=lambda c: (c["pri"], c["rank"]))
            merged = dict(first, name=base)
            merged["x"] = sum(c["x"] for c in group) / len(group)
            merged["y"] = sum(c["y"] for c in group) / len(group)
            out.append(merged)
    # 同じ種類の中では、近くに同名の点が多いもの (駅なら乗り入れる路線が多いもの) を先に置く
    # 同名の集まりが大きいとき (全国のコンビニは 1 つの名前で 2 万件ほど) は、総当たりの代わりに格子で近くだけを調べる。
    # 調べる式と順番は同じなので、結果は総当たりと同じ (格子の 1 マスは、その名前の limit の最大。隣のマスまで見れば足りる)
    def limit_of(c):
        return (LABEL_DEDUP_M if c["cat"] == 0 else c.get("dedup", POI_CATEGORIES[c["cat"]]["dedup"])) / unit(c)

    groups = {}
    for c in out:
        groups.setdefault((c["cat"], "".join(c["name"].split())), []).append(c)  # 空白の有無の違いは同名とみなす
    cells = {}  # (種類, 名前) -> 格子の 1 マス (その名前の候補の limit の最大)
    for key, members in groups.items():
        limits = [limit_of(c) for c in members]
        cell = cells[key] = max(limits)
        if len(members) < MERGE_GRID_MIN or cell <= 0:
            for c, limit in zip(members, limits):
                c["lines"] = sum(1 for d in members if math.hypot(d["x"] - c["x"], d["y"] - c["y"]) <= limit)
            continue
        grid = {}
        for d in members:
            grid.setdefault((int(d["x"] // cell), int(d["y"] // cell)), []).append(d)
        for c, limit in zip(members, limits):
            gx, gy = int(c["x"] // cell), int(c["y"] // cell)
            c["lines"] = sum(1 for ix in (gx - 1, gx, gx + 1) for iy in (gy - 1, gy, gy + 1) for d in grid.get((ix, iy), ())
                             if math.hypot(d["x"] - c["x"], d["y"] - c["y"]) <= limit)
    out.sort(key=lambda c: (c["pri"], -c["lines"] if c["cat"] else 0, c["rank"], c["name"], c["x"], c["y"]))
    kept = []
    # (種類, 名前) -> [残したものの位置, 同じ位置を入れた格子 (少ないうちは None)]。
    # 駅と地名が同名でも、種類が違えば両方残す (片方を消して出せるように)
    seen = {}

    def remember(key, x, y):
        e = seen.setdefault(key, [[], None])
        e[0].append((x, y))
        cell = cells.get(key, 0)
        if e[1] is not None:
            e[1].setdefault((int(x // cell), int(y // cell)), []).append((x, y))
        elif len(e[0]) >= MERGE_GRID_MIN and cell > 0:
            e[1] = {}
            for px, py in e[0]:
                e[1].setdefault((int(px // cell), int(py // cell)), []).append((px, py))

    for c in fixed:
        remember((c["cat"], "".join(c["name"].split())), c["x"], c["y"])
    for c in out:
        limit = limit_of(c)
        key = (c["cat"], "".join(c["name"].split()))
        e = seen.get(key)
        if e is not None:
            if e[1] is None:
                near = e[0]
            else:
                cell = cells[key]
                gx, gy = int(c["x"] // cell), int(c["y"] // cell)
                near = (p for ix in (gx - 1, gx, gx + 1) for iy in (gy - 1, gy, gy + 1) for p in e[1].get((ix, iy), ()))
            if any(math.hypot(x - c["x"], y - c["y"]) <= limit for x, y in near):
                continue
        remember(key, c["x"], c["y"])
        kept.append(c)
    return kept


def place_labels(cands, fixed=()):
    """優先度の高いものから置き、重なるものを捨てる。これを倍率 2^(k/8) (k = LABEL_SCALE_MIN..LABEL_SCALE_STEPS) ごとに行い、
    各ラベルが表示される倍率の範囲 (k の最小と最大が続いている区間) を "kmin" / "kmax" に入れる。
    一度も置けないものは捨てる。文字は 90° 単位で回るので、横向きと縦向きの両方で重ならないことを確かめる。
    種類 (地名 / POI) をまたいで判定する。種類を消しても、それに押されて置けなかったものは出ない (重ならないことを優先)。
    候補が多い (POI は 1 ズームで十数万) ので、置いたラベルを格子に入れて近くだけ調べる。
    fixed は先に置いてある (動かせない) ラベル (kmin / kmax 付き)。その倍率の範囲では、候補より先に格子に入れる (VMT-DT v4)。"""
    px = EXTENT / 512.0
    if not cands:
        return []
    fixed = list(fixed)
    nf = len(fixed)
    allc = fixed + list(cands)
    n = len(allc)
    cands = allc
    xs = [c["x"] for c in cands]
    ys = [c["y"] for c in cands]
    hw = [0.0] * n
    hh = [0.0] * n
    mg = [0.0] * n
    rp = [0.0] * n  # 同じ種類・同じ名前をこの距離 (倍率 1 のとき) 以内に置かない (道路番号)
    for i, c in enumerate(cands):
        k = c["size"] / float(LABEL_FONT_PX)
        c["advs"] = [glyph_advance(ch) * k for ch in c["name"]]
        hw[i] = sum(c["advs"]) / 2 * px
        hh[i] = c["size"] * 0.6 * px
        if peak_marked(c):
            # 基準点は印 (▲) の真ん中で、名前はその 1 行上。箱は基準点を中心に上下対称なので、縦は名前の上の端までを半分の高さにする
            # (下の半分は印の分より大きく、余分に空ける)。横は名前の幅 (印は名前より狭い)
            hw[i] = sum(c["advs"][1:]) / 2 * px
            hh[i] = (PEAK_NAME_DY * LABEL_CELL / LABEL_FONT_PX + 0.6) * c["size"] * px
        plate = plate_dims(c)
        if plate is not None:  # 道路番号は看板の大きさで重なりを調べる
            hw[i] = plate[0] / 2 * px
            hh[i] = (plate[1] / 2 + abs(plate[2])) * px
        if c.get("rot"):
            # 線の向きに回す名前 (2D) は回した箱を囲む四角、3D (「線の名前」= 3D) では回さない元の箱で描くので、両方を囲む大きさで調べる
            # (回した箱だけだと、斜めの線の名前の横幅を狭く見積もり、3D で重なる名前が同時に出た。Codex のレビュー (PR #87) で指摘)
            a = (c["rot"] - 1) * math.pi / LINE_ROT_STEPS
            ca, sa = abs(math.cos(a)), abs(math.sin(a))
            hw[i], hh[i] = max(hw[i], ca * hw[i] + sa * hh[i]), max(hh[i], sa * hw[i] + ca * hh[i])
        mg[i] = c["margin"] * px
        rp[i] = c.get("repeat", 0) * px
    # 箱の半径 (向きを問わない)。重なりうるのは中心どうしが (r_j + r_i + 余白_i) 未満のときだけ
    rad = [max(hw[i], hh[i]) for i in range(n)]
    rmax = max(rad)
    cell0 = 2.0 * sorted(rad)[int(n * 0.9)] + max(mg)
    ks = list(range(LABEL_SCALE_MIN, LABEL_SCALE_STEPS + 1))
    shown = np.zeros((n, len(ks)), dtype=bool)

    def k_index(v, last):
        return (0 if v == 0 else v - 128 - LABEL_SCALE_MIN) if not last else \
            (len(ks) - 1 if v == 255 else v - 128 - LABEL_SCALE_MIN)

    for si, k in enumerate(ks):
        s = 2.0 ** (k / 8.0)
        cell = cell0 * s
        grid = {}
        for i in range(nf):
            c = cands[i]
            if k_index(c["kmin"], False) <= si <= k_index(c["kmax"], True):
                grid.setdefault((int(xs[i] // cell), int(ys[i] // cell)), []).append(i)
        for i in range(nf, n):
            if k > cands[i].get("kcap", LABEL_SCALE_STEPS):  # 道路番号の都道府県道などは、拡大したときだけ
                continue
            gx, gy = int(xs[i] // cell), int(ys[i] // cell)
            r = int(math.ceil((rad[i] + rmax + max(mg[i], rp[i])) * s / cell))
            hit = False
            for cx in range(gx - r, gx + r + 1):
                for cy in range(gy - r, gy + r + 1):
                    for j in grid.get((cx, cy), ()):
                        dx = abs(xs[j] - xs[i])
                        dy = abs(ys[j] - ys[i])
                        if rp[i] and cands[j]["cat"] == cands[i]["cat"] and cands[j]["name"] == cands[i]["name"] \
                                and dx * dx + dy * dy < (rp[i] * s) ** 2:
                            hit = True
                            break
                        # 既に置いたラベルの箱 (余白なし) と、自分の箱を余白ぶん広げたもの
                        w = (hw[j] + hw[i] + mg[i]) * s
                        h = (hh[j] + hh[i] + mg[i]) * s
                        if (dx < w and dy < h) or (dx < h and dy < w):
                            hit = True
                            break
                    if hit:
                        break
                if hit:
                    break
            if hit:
                continue
            grid.setdefault((gx, gy), []).append(i)
            shown[i, si] = True
    steps = len(ks)
    out = []
    for i, c in enumerate(cands):
        if i < nf:
            continue
        row = shown[i]
        best, start = None, None
        for k in range(steps + 1):
            if k < steps and row[k]:
                if start is None:
                    start = k
            elif start is not None:
                if best is None or k - start > best[1] - best[0] + 1:
                    best = (start, k - 1)
                start = None
        if best is None:
            continue
        c["kmin"] = 0 if best[0] == 0 else 128 + ks[best[0]]
        c["kmax"] = 255 if best[1] == steps - 1 else 128 + ks[best[1]]
        out.append(c)
    return out


def plan_labels(db, levels, lat):
    """全ズームのラベル配置を決め、{(z, x, y): [ラベル, ...]} (優先度順) を返す。"""
    plan = {}
    if not LABEL_CONFIG["enabled"]:
        return plan
    for lv in levels:
        z = lv["z"]
        tiles = [(lv["minX"] + i, lv["minY"] + j) for j in range(lv["h"]) for i in range(lv["w"])]
        if LABEL_CONFIG["wide"] is not None:  # 点はもうまとめてある (wide_labels.py)
            cands = wide_candidates(db, z, tiles)
        else:
            cands = merge_labels(label_candidates(db, z, tiles), _unit_m(z, lat))
        placed = place_labels(cands)
        inside = set(tiles)
        count = 0
        for c in placed:
            key = (int(c["x"] // EXTENT), int(c["y"] // EXTENT))
            if key not in inside:  # 丁目をまとめて範囲の外に出たもの
                continue
            plan.setdefault((z,) + key, []).append(c)
            count += 1
        cats = {}
        for c in placed:
            cats[c["cat"]] = cats.get(c["cat"], 0) + 1
        print(f"z{z}: labels {count} (candidates {len(cands)}) by category {dict(sorted(cats.items()))}", flush=True)
    return plan


def label_advs(lab):
    """ラベルの字ごとの送り幅 (px)。place_labels が入れるものと同じ (外から渡した配置 (--plan) に足す)。"""
    k = lab["size"] / float(LABEL_FONT_PX)
    return [glyph_advance(ch) * k for ch in lab["name"]]


def build_labels(planned, z, tx, ty, max_atlas_rows=MAX_H):
    """plan_labels で決めたラベルの頂点を作る。戻り値は (ラベル頂点 (n, 10), アトラス画像 (rows, 2048) または None, ラベル数)。

    ラベル頂点 = 基準点 x, y / ずれ x, y (いずれもタイル単位) / アトラス u, v (px) / 縁取りフラグ /
    表示する倍率の範囲 (kmin, kmax) / 種類。プールメッシュに収まらない分と、文字アトラスが max_atlas_rows 行を
    超える分 (テクスチャの高さの上限) は優先度の低いものから捨てる。
    """
    empty = (np.zeros((0, 10)), None, 0)
    max_glyphs = (max_atlas_rows // LABEL_CELL) * LABEL_COLS
    if not planned:
        return empty
    px = EXTENT / 512.0
    glyphs = {}
    halo_quads, text_quads = [], []
    count = 0
    corners = [(0, 0), (1, 0), (0, 1), (1, 0), (1, 1), (0, 1)]
    for lab in planned:
        chars = [ch for ch in lab["name"] if not ch.isspace()]
        if len(halo_quads) + len(text_quads) + 12 * len(chars) > LABEL_CONFIG["verts"]:
            continue
        if len(glyphs) + len(set(ch for ch in chars if ch not in glyphs)) > max_glyphs:
            continue
        x, y = lab["x"] - tx * EXTENT, lab["y"] - ty * EXTENT
        k = lab["size"] / float(LABEL_FONT_PX)
        width = sum(lab["advs"])
        pen = -width / 2
        for ch, adv in zip(lab["name"], lab["advs"]):
            if not ch.isspace():
                g = glyphs.setdefault(ch, len(glyphs))
                u0, v0 = (g % LABEL_COLS) * LABEL_CELL, (g // LABEL_COLS) * LABEL_CELL
                left = (pen + adv / 2 - LABEL_CELL * k / 2) * px
                top = -LABEL_CELL * k / 2 * px
                w = LABEL_CELL * k * px
                c = LABEL_CELL
                for flag, dst in ((1, halo_quads), (0, text_quads)):
                    for cx, cy in corners:
                        dst.append((x, y, left + cx * w, top + cy * w, u0 + cx * c, v0 + cy * c, flag,
                                    lab["kmin"], lab["kmax"], lab.get("cat", 0)))
            pen += adv
        count += 1
    if not glyphs:
        return empty
    rows = -(-len(glyphs) // LABEL_COLS) * LABEL_CELL
    atlas = np.zeros((rows, TEX_W), dtype=np.uint8)
    for ch, g in glyphs.items():
        u0, v0 = (g % LABEL_COLS) * LABEL_CELL, (g // LABEL_COLS) * LABEL_CELL
        atlas[v0:v0 + LABEL_CELL, u0:u0 + LABEL_CELL] = glyph_sdf(ch)[0]
    return np.array(halo_quads + text_quads, dtype=np.float64), atlas, count


def build_glyph_labels(planned, z, tx, ty, used=None):
    """形式 2: plan_labels で決めた 1 言語のラベルの字レコードを作る。

    戻り値は (字レコード (n, 9) = 基準点 x, y / 箱の中心のずれ x, y (タイル単位) / 字 (Unicode の文字コード) / 箱の一辺 (タイル単位) /
    kmin / kmax / 種類, ラベル数)。使った字を used に足す。プールメッシュ (字数 x 12 頂点) に収まらない分は優先度の低いものから捨てる。
    """
    if not planned:
        return np.zeros((0, 9)), 0
    px = EXTENT / 512.0
    out = []
    count = 0
    for lab in planned:
        chars = [ch for ch in lab["name"] if not ch.isspace()]
        plate = plate_dims(lab)
        if 12 * (len(out) + len(chars) + (plate is not None)) > LABEL_CONFIG["verts"]:
            continue
        x, y = lab["x"] - tx * EXTENT, lab["y"] - ty * EXTENT
        k = lab["size"] / float(LABEL_FONT_PX)
        side = LABEL_CELL * k * px
        if plate is not None:
            # 看板のレコード: 箱の一辺 = 看板の高さ、字 = PLATE_FLAG | 形 << 20 | (縦のずれ / 高さ * 128 + 128) << 10 | 幅 / 高さ * 128
            pw, ph, py, shape = plate
            ratio = int(min(max(round(pw / ph * 128), 1), 1023))
            yq = int(min(max(round(py / ph * 128) + 128, 0), 255))
            g = PLATE_FLAG | (shape << 20) | (yq << 10) | ratio
            out.append((x, y, 0.0, 0.0, g, ph * px, lab["kmin"], lab["kmax"], lab.get("cat", 0)))
        name, advs, up = lab["name"], lab["advs"], 0
        if peak_marked(lab):
            # 山頂: 印 (▲) を基準点 (山頂の点) に小さめに置き、名前はその 1 行上に真ん中そろえ (シェーダーが上へずらす)
            if used is not None:
                used.add(PEAK_MARK)
            out.append((x, y, 0.0, 0.0, ord(PEAK_MARK), side * PEAK_MARK_SCALE, lab["kmin"], lab["kmax"], 16))
            name, advs, up = name[1:], advs[1:], PEAK_NAME_UP
        pen = -sum(advs) / 2
        for ch, adv in zip(name, advs):
            if not ch.isspace():
                g = ord(ch)  # 文字コード (ワールドの表でアトラスのマスを引く)
                if lab.get("rot"):
                    g |= int(lab["rot"]) << LINE_ROT_SHIFT  # 線の向き (向きの番号 + 1)
                elif up:
                    g |= up << LINE_ROT_SHIFT  # 山頂の名前の「1 行上」
                if used is not None:
                    used.add(ch)
                cx = (pen + glyph_ink_center(ch) * k) * px
                out.append((x, y, cx, 0.0, g, side, lab["kmin"], lab["kmax"], lab.get("cat", 0)))
            pen += adv
        count += 1
    return np.array(out, dtype=np.float64).reshape(-1, 9), count


def encode_glyph_records(recs):
    """形式 2 の字レコード (n, 9) を (n * LABEL_STRIDE, 3) のテクセルにする。"""
    n = len(recs)
    flat = np.zeros((LABEL_STRIDE * n, 3), dtype=np.uint8)
    if n == 0:
        return flat
    off = np.clip(np.rint(recs[:, 2]) + 2048, 0, 4095).astype(np.int64)
    g = recs[:, 4].astype(np.int64)
    side = np.clip(np.rint(recs[:, 5]), 1, 1023).astype(np.int64)
    st = LABEL_STRIDE
    flat[0::st] = pack12(quantize_pos(recs[:, 0]), quantize_pos(recs[:, 1]))
    flat[1::st] = pack12(off, side)
    flat[2::st, 0] = (g >> 16) & 255
    flat[2::st, 1] = (g >> 8) & 255
    flat[2::st, 2] = g & 255
    flat[3::st, 0] = recs[:, 6].astype(np.uint8)
    flat[3::st, 1] = recs[:, 7].astype(np.uint8)
    flat[3::st, 2] = recs[:, 8].astype(np.uint8)
    return flat


def pack12(qx, qy):
    """12bit の値 2 つを RGB 3 バイトに詰める。"""
    out = np.zeros((len(qx), 3), dtype=np.uint8)
    out[:, 0] = qx >> 4
    out[:, 1] = ((qx & 15) << 4) | (qy >> 8)
    out[:, 2] = qy & 255
    return out


# ---------------------------------------------------------------- 量子化とテクスチャ

def quantize_pos(v):
    q = np.rint((np.asarray(v, dtype=np.float64) - QMIN) * (4095.0 / QRANGE))
    return np.clip(q, 0, 4095).astype(np.int64)


def quantize_normal(n):
    q = np.rint(np.asarray(n, dtype=np.float64) * NORMAL_SCALE) + 128
    return np.clip(q, 2, 254).astype(np.int64)


def build_records(layers, style, zoom):
    """スタイル順に頂点レコード (n, 5) = qx, qy, style, qnx, qny を作る。"""
    lo, hi = QMIN, QMIN + QRANGE - 2.0
    chunks = []
    stats = {}
    for sid, rule in enumerate(style):
        if rule["type"] == "background":
            quad = np.array([[0, 0], [EXTENT, 0], [0, EXTENT], [EXTENT, 0], [EXTENT, EXTENT], [0, EXTENT]], dtype=np.float64)
            rec = np.column_stack([quantize_pos(quad[:, 0]), quantize_pos(quad[:, 1]),
                                   np.full(6, sid), np.full(6, 128), np.full(6, 128)])
            chunks.append(rec)
            stats[rule["name"]] = 2
            continue
        layer = layers.get(rule["layer"])
        if not layer:
            continue
        scale = EXTENT / float(layer["extent"])
        parts = []
        for feat in layer["features"]:
            if not _rule_matches(rule, feat["props"], feat["type"], zoom):
                continue
            if rule["type"] == "fill":
                tri = polygon_triangles(feat["geom"], scale, lo, hi)
                if len(tri):
                    parts.append(np.column_stack([tri, np.zeros((len(tri), 2))]))
            else:
                rec = line_records(feat["geom"], scale, lo, hi)
                if len(rec):
                    parts.append(rec)
        if not parts:
            continue
        arr = np.concatenate(parts)
        rec = np.column_stack([quantize_pos(arr[:, 0]), quantize_pos(arr[:, 1]), np.full(len(arr), sid),
                               quantize_normal(arr[:, 2]), quantize_normal(arr[:, 3])])
        chunks.append(rec)
        stats[rule["name"]] = len(arr) // 3
    return np.concatenate(chunks).astype(np.int64), stats


def build_texture(records, style, z, x, y, labels=None, atlas=None, blocks=None):
    """頂点レコードとスタイルから (H, 2048, 3) の uint8 配列 (論理行 0 が先頭) を作る。
    形式 2 は labels の代わりに blocks (言語ごとの字レコード (n, 9) のリスト) を渡す。atlas はタイルのアトラス (無ければ None)。"""
    n = len(records)
    data_rows = (2 * n + TEX_W - 1) // TEX_W
    label_row = DATA_ROW + data_rows
    if blocks is not None:
        block_rows = []
        row = label_row
        for b in blocks:
            r = (LABEL_STRIDE * len(b) + TEX_W - 1) // TEX_W
            block_rows.append((row, r))
            row += r
        atlas_row = row
        atlas_rows = atlas.shape[0] if atlas is not None else 0
        nl = 0
        label_rows = 0
    else:
        nl = 0 if labels is None or atlas is None else len(labels)
        label_rows = (LABEL_STRIDE * nl + TEX_W - 1) // TEX_W
        atlas_row = label_row + label_rows
        atlas_rows = atlas.shape[0] if nl else 0
    h = atlas_row + atlas_rows + 1
    if h > MAX_H:
        raise ValueError(f"三角形が多すぎます ({n // 3})。高さ {h} > {MAX_H}")
    tex = np.zeros((h, TEX_W, 3), dtype=np.uint8)
    # ヘッダ
    tex[0, 0] = MARK_TOP
    tex[0, 1] = (2 if blocks is not None else FORMAT_VERSION, 0, 0)
    tex[0, 2] = PROBE
    tex[0, 3] = ((n >> 16) & 255, (n >> 8) & 255, n & 255)
    tex[0, 4] = (z, 0, 0)
    tex[0, 5] = ((x >> 16) & 255, (x >> 8) & 255, x & 255)
    tex[0, 6] = ((y >> 16) & 255, (y >> 8) & 255, y & 255)
    tex[0, 7] = ((h >> 16) & 255, (h >> 8) & 255, h & 255)
    tex[0, 8] = ((TEX_W >> 16) & 255, (TEX_W >> 8) & 255, TEX_W & 255)
    for i in range(256):
        tex[0, RAMP_COL + i] = ramp_value(i)
    tex[1, TEX_W - 1] = (0xA5, 1, 0x5A)
    tex[2, TEX_W - 1] = (0xA5, 2, 0x5A)
    # パレット
    for sid, rule in enumerate(style):
        tex[1, sid] = _hex(rule["color"])
        if rule["type"] == "line":
            w8 = int(round(rule.get("width", 1.0) * 8))
            tex[2, sid] = (max(1, min(255, w8)), 1, 0)
    # レコード
    if n:
        flat = np.zeros((data_rows * TEX_W, 3), dtype=np.uint8)
        qx, qy = records[:, 0], records[:, 1]
        flat[0:2 * n:2, 0] = qx >> 4
        flat[0:2 * n:2, 1] = ((qx & 15) << 4) | (qy >> 8)
        flat[0:2 * n:2, 2] = qy & 255
        flat[1:2 * n:2, 0] = records[:, 2]
        flat[1:2 * n:2, 1] = records[:, 3]
        flat[1:2 * n:2, 2] = records[:, 4]
        tex[DATA_ROW:DATA_ROW + data_rows] = flat.reshape(data_rows, TEX_W, 3)
    if nl:
        tex[0, 9] = ((nl >> 16) & 255, (nl >> 8) & 255, nl & 255)
        tex[0, 10] = ((label_row >> 16) & 255, (label_row >> 8) & 255, label_row & 255)
        tex[0, 11] = ((atlas_row >> 16) & 255, (atlas_row >> 8) & 255, atlas_row & 255)
        tex[0, 12] = (LABEL_STRIDE, 0, 0)
        flat = np.zeros((label_rows * TEX_W, 3), dtype=np.uint8)
        off = np.clip(np.rint(labels[:, 2:4]) + 2048, 0, 4095).astype(np.int64)
        u = labels[:, 4].astype(np.int64) + labels[:, 6].astype(np.int64) * 2048
        v = labels[:, 5].astype(np.int64)
        st, end = LABEL_STRIDE, LABEL_STRIDE * nl
        flat[0:end:st] = pack12(quantize_pos(labels[:, 0]), quantize_pos(labels[:, 1]))
        flat[1:end:st] = pack12(off[:, 0], off[:, 1])
        flat[2:end:st] = pack12(u, v)
        flat[3:end:st, 0] = labels[:, 7].astype(np.uint8)
        flat[3:end:st, 1] = labels[:, 8].astype(np.uint8)
        flat[3:end:st, 2] = labels[:, 9].astype(np.uint8)
        tex[label_row:label_row + label_rows] = flat.reshape(label_rows, TEX_W, 3)
        tex[atlas_row:atlas_row + atlas_rows, :, 0] = atlas
    if blocks is not None:
        def put24(col, v):
            tex[0, col] = ((v >> 16) & 255, (v >> 8) & 255, v & 255)
        for li, (b, (row, r)) in enumerate(zip(blocks, block_rows)):
            put24(9 if li == 0 else 13, len(b))
            put24(10 if li == 0 else 14, row)
            if r:
                flat = np.zeros((r * TEX_W, 3), dtype=np.uint8)
                flat[:LABEL_STRIDE * len(b)] = encode_glyph_records(b)
                tex[row:row + r] = flat.reshape(r, TEX_W, 3)
        tex[0, 12] = (LABEL_STRIDE, 0, 0)
        if atlas_rows:
            put24(11, atlas_row)
            tex[atlas_row:atlas_row + atlas_rows, :, 0] = atlas
    tex[h - 1, 0] = MARK_BOTTOM
    return tex


# ---------------------------------------------------------------- 形式 5 (面も線も帯で持つ)

def pack_points(q):
    """量子化した点 (n, 2) を 24 bit にする。上位 8 bit ずつと下位 4 bit ずつに分ける (PNG が縮みやすい)。"""
    x, y = q[:, 0], q[:, 1]
    return ((x >> 4) << 16) | ((y >> 4) << 8) | ((x & 15) << 4) | (y & 15)


def triangle_strips(tri):
    """同じ種類の三角形 (n, 3, 2) (量子化した点) を、辺を共有するものどうし帯につなぐ。戻り値は点 (x << 12 | y) の列のリスト。
    三角形 i = 点 i, i+1, i+2。どの列も点の数は偶数 (三角形が奇数個なら最後の点を繰り返す)。面積 0 の三角形は捨てる。
    同じ種類は同じ色で不透明なので、種類の中の順番は絵に影響しない。隣の少ない三角形から、伸ばせる向きのうち一番長いものを採る。"""
    a, b, c = tri[:, 0], tri[:, 1], tri[:, 2]
    area = (b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0])
    tri = tri[area != 0]
    n = len(tri)
    if n == 0:
        return []
    keys = (tri[:, :, 0] << 12) | tri[:, :, 1]
    v = keys.reshape(-1)
    nxt = np.roll(keys, -1, axis=1).reshape(-1)
    edge = (np.minimum(v, nxt) << 24) | np.maximum(v, nxt)
    order = np.argsort(edge, kind="stable")
    k = edge[order]
    # 同じ辺が続く所を 2 つずつ組にする (mate[辺] = 向かいの三角形の辺)
    at = np.arange(len(k))
    first = np.concatenate([[True], k[1:] != k[:-1]])
    idx = at - np.maximum.accumulate(np.where(first, at, 0))
    m = np.flatnonzero((idx[1:] % 2 == 1) & (k[1:] == k[:-1]))
    mate = np.full(3 * n, -1, dtype=np.int64)
    mate[order[m]] = order[m + 1]
    mate[order[m + 1]] = order[m]
    deg = (mate.reshape(-1, 3) >= 0).sum(axis=1)
    todo = np.argsort(deg, kind="stable").tolist()
    V, M = v.tolist(), mate.tolist()
    used = bytearray(n)
    out = []
    for t in todo:
        if used[t]:
            continue
        best, best_score = None, -9.0
        for e in (0, 1, 2):  # 最初に出る辺 (p, q)。o は向かいの点
            p, q, o = V[3 * t + e], V[3 * t + (e + 1) % 3], V[3 * t + (e + 2) % 3]
            for pts in ([o, p, q], [o, q, p]):
                path, seen, h, last = [t], {t}, 3 * t + e, pts[2]
                while True:
                    g = M[h]
                    if g < 0 or used[g // 3] or g // 3 in seen:
                        break
                    u, j = g // 3, g % 3
                    d = V[3 * u + (j + 2) % 3]
                    pts.append(d)
                    path.append(u)
                    seen.add(u)
                    h = 3 * u + (j + 1) % 3  # 次は、点 last と d の辺から出る
                    if V[h] != last:
                        h = 3 * u + (j + 2) % 3
                    last = d
                # 三角形 2 つで四角形 1 つになるので、奇数の帯は 1.5 個短いものとして比べる (描く四角形が 1 割ほど減る)
                score = len(path) - 1.5 * (len(path) & 1)
                if score > best_score:
                    best, best_score = (pts, path), score
            if M[3 * t] < 0 and M[3 * t + 1] < 0 and M[3 * t + 2] < 0:
                break
        pts, path = best
        for u in path:
            used[u] = 1
        if len(pts) % 2:
            pts.append(pts[-1])
        out.append(pts)
    return out


def build_strips(layers, style, zoom):
    """スタイルの順に、[(種類の番号, 1 = 線 / 0 = 面, 点 (x << 12 | y) の列のリスト)] を作る。"""
    lo, hi = QMIN, QMIN + QRANGE - 2.0
    key = lambda p: (quantize_pos(p[:, 0]) << 12) | quantize_pos(p[:, 1])
    out, stats = [], {}
    for sid, rule in enumerate(style):
        sid = rule.get("id", sid)
        if rule["type"] == "background":
            # ほかの面と同じく、縁の外の余白まで広げる (ワールド側 Issue #55)。縁ちょうどで終わると、MSAA で境目の画素に下敷きが透ける
            out.append((sid, 0, [key(np.array([[lo, lo], [hi, lo], [lo, hi], [hi, hi]], dtype=np.float64)).tolist()]))
            continue
        layer = layers.get(rule["layer"])
        if not layer:
            continue
        scale = EXTENT / float(layer["extent"])
        feats = [f for f in layer["features"] if _rule_matches(rule, f["props"], f["type"], zoom)]
        if rule["type"] == "fill":
            parts = [t for t in (polygon_triangles(f["geom"], scale, lo, hi) for f in feats) if len(t)]
            runs = triangle_strips(quantize_pos(np.concatenate(parts)).reshape(-1, 3, 2)) if parts else []
        else:
            runs = []
            for f in feats:
                for p in line_paths(f["geom"], scale, lo, hi):
                    q = key(p)
                    q = q[np.concatenate([[True], q[1:] != q[:-1]])]  # 量子化して同じ点になった所を除く
                    if len(q) >= 2:
                        runs.append(q.tolist())
        if runs:
            out.append((sid, int(rule["type"] == "line"), runs))
            stats[rule["name"]] = len(runs)
    return out, stats


def strip_texels(groups, z, x, y, blocks):
    """build_strips の結果と言語ごとの字レコード (n, 9) のリストから、形式 5 のタイルの列 (24 bit の整数) と四角形の数を作る。"""
    table, points, npt = [], [], 0
    for sid, line, runs in groups:
        step, tail = (1, 1) if line else (2, 2)  # 四角形 1 つで進む点の数と、帯の最後に余分に要る点の数
        starts = np.concatenate([np.array([1] + [0] * ((len(r) - tail) // step - 1), dtype=np.int64) for r in runs])
        pts = np.concatenate([np.asarray(r, dtype=np.int64) for r in runs])
        pad = -len(starts) % STRIP_QUADS
        if pad:  # 余った四角形は、最後の点だけの帯 (面積 0)
            starts = np.concatenate([starts, [1], np.zeros(pad - 1, dtype=np.int64)])
            pts = np.concatenate([pts, np.full(pad * step + tail, pts[-1])])
        before = np.cumsum(starts) - starts[0]
        first = npt + step * np.arange(len(starts)) + tail * before
        s = starts.reshape(-1, STRIP_QUADS)
        follow = np.concatenate([s[1:, 0], [1]])
        flags = (s << np.arange(STRIP_QUADS)).sum(axis=1) | (follow << STRIP_QUADS)
        table.append(np.stack([(sid << STRIP_STYLE_SHIFT) | flags, first[::STRIP_QUADS]], axis=1))
        points.append(pts)
        npt += len(pts)
    table = np.concatenate(table)
    pts = np.concatenate(points)
    labels = []
    for b in blocks:
        t = encode_glyph_records(b).astype(np.int64)
        labels.append(((t[:, 0] << 16) | (t[:, 1] << 8) | t[:, 2]).reshape(-1, LABEL_STRIDE).T.reshape(-1))
    start = STRIP_HEAD + table.size + sum(len(v) for v in labels)
    table[:, 1] += start
    quads = len(table) * STRIP_QUADS
    head = np.zeros(STRIP_HEAD, dtype=np.int64)
    head[:7] = ((STRIP_FORMAT << 16) | (z << 8), quads, x, y, start + npt, len(blocks[0]), len(blocks[1]) if len(blocks) > 1 else NO_BLOCK)
    return np.concatenate([head, table.reshape(-1)] + labels + [pack_points(np.stack([pts >> 12, pts & 4095], axis=1))]), quads


def texels_to_rows(v):
    """24 bit の列を、幅 TEX_W に折り返した画素 (H, TEX_W, 3) にする。最後の行の余りは 0。"""
    v = np.concatenate([v, np.zeros(-len(v) % TEX_W, dtype=np.int64)])
    return np.stack([v >> 16, (v >> 8) & 255, v & 255], axis=1).astype(np.uint8).reshape(-1, TEX_W, 3)


def rows_to_texels(a):
    a = np.asarray(a, dtype=np.int64).reshape(-1, 3)
    return (a[:, 0] << 16) | (a[:, 1] << 8) | a[:, 2]


def palette(style):
    """種類の番号ごとの色と線幅 (manifest の palette。描く側が配列にしてシェーダーに渡す)。"""
    out = []
    for i, rule in enumerate(style):
        line = rule["type"] == "line"
        out.append({"id": i, "name": rule["name"], "color": rule["color"], "line": line,
                    "width": max(1, min(255, int(round(rule.get("width", 1.0) * 8)))) if line else 0})  # 線幅は 1/8 px @512px タイル
    return out


def write_png(path, tex):
    from PIL import Image
    Image.fromarray(tex, "RGB").save(path, optimize=True)


def write_raw(path, tex):
    """RGBA32 の生データ。先頭行が論理行 0 (LoadRawTextureData では y = 0 になる)。"""
    h, w, _ = tex.shape
    rgba = np.full((h, w, 4), 255, dtype=np.uint8)
    rgba[:, :, :3] = tex
    with open(path, "wb") as f:
        f.write(rgba.tobytes())


# ---------------------------------------------------------------- タイル入出力

def lonlat_to_tile(lon, lat, z):
    n = 1 << z
    x = (lon + 180.0) / 360.0 * n
    r = math.radians(lat)
    y = (1.0 - math.log(math.tan(r) + 1.0 / math.cos(r)) / math.pi) / 2.0 * n
    return int(x), int(y)


def read_tile(db, z, x, y):
    tms_y = (1 << z) - 1 - y
    row = db.execute("select tile_data from tiles where zoom_level=? and tile_column=? and tile_row=?",
                     (z, x, tms_y)).fetchone()
    if row is None:
        return None
    data = bytes(row[0])
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def bake_tile(db, style, z, x, y, planned=None):
    data = read_tile(db, z, x, y)
    layers = decode_mvt(data) if data else {}
    if LABEL_CONFIG["format"] == STRIP_FORMAT:
        groups, stats = build_strips(layers, style, z)
        used, blocks, counts = set(), [], []
        for li in range(len(LABEL_CONFIG["langs"])):
            recs, count = build_glyph_labels((planned or {}).get(li), z, x, y, used)
            blocks.append(recs)
            counts.append(count)
        texels, quads = strip_texels(groups, z, x, y, blocks)
        stats.update(_labels=counts[0], _labelsByLang=counts, _glyphsByLang=[len(b) for b in blocks],
                     _sharedGlyphs="".join(sorted(used)), _quads=quads, _texels=len(texels))
        return texels_to_rows(texels), None, stats
    records, stats = build_records(layers, style, z)
    # 文字アトラスに使える行 = 高さの上限 - ヘッダ類 - 頂点レコード - ラベル頂点 (プールいっぱいのとき) - 末尾の行
    data_rows = (2 * len(records) + TEX_W - 1) // TEX_W
    label_rows = (LABEL_STRIDE * LABEL_CONFIG["verts"] + TEX_W - 1) // TEX_W
    if LABEL_CONFIG["format"] >= 2:
        # planned は言語ごとのラベルのリスト。字はどれも文字コードで持つ (タイルのアトラスは作らない)
        langs = LABEL_CONFIG["langs"]
        used = set()
        blocks, counts = [], []
        for li in range(len(langs)):
            recs, count = build_glyph_labels((planned or {}).get(li), z, x, y, used)
            blocks.append(recs)
            counts.append(count)
        stats["_labels"] = counts[0]
        stats["_labelsByLang"] = counts
        stats["_labelVertices"] = 12 * max(len(b) for b in blocks)
        stats["_labelVerticesByLang"] = [12 * len(b) for b in blocks]
        stats["_sharedGlyphs"] = "".join(sorted(used))
        tex = build_texture(records, style, z, x, y, blocks=blocks)
        return tex, records, stats
    labels, atlas, count = build_labels(planned, z, x, y, MAX_H - DATA_ROW - data_rows - label_rows - 1)
    stats["_labels"] = count
    stats["_labelVertices"] = len(labels)
    tex = build_texture(records, style, z, x, y, labels, atlas)
    return tex, records, stats


def strip_info(z, x, y, stats, tex):
    """形式 5 のタイルの manifest の 1 件。vertices と labelVertices は、索引ありのメッシュ (四角形 1 つ = 頂点 4 つ) で数える
    (字 1 つは縁取りと本体の四角形 2 つ)。texels = タイルの列の長さ。"""
    quads, glyphs = stats["_quads"], stats["_glyphsByLang"]
    return {
        "z": z, "x": x, "y": y, "png": f"tiles/{z}/{x}/{y}.png",
        "quads": quads, "vertices": quads * 4, "triangles": quads * 2, "texels": stats["_texels"], "height": int(tex.shape[0]),
        "chunks": max(1, -(-quads * 4 // STRIP_VERTS_PER_CHUNK)),
        "labels": stats["_labels"], "labelsByLang": stats["_labelsByLang"],
        "glyphsByLang": glyphs, "labelVertices": 8 * max(glyphs),
        "binBytes": tex.size, "_sharedGlyphs": stats["_sharedGlyphs"],
    }


_worker = {}


def _worker_init(ctx):
    mbtiles, out, style, label_config, no_bin, dry_run, plan = ctx
    LABEL_CONFIG.update(label_config)
    _worker.update(db=sqlite3.connect(f"file:{mbtiles}?mode=ro", uri=True), out=out, style=style,
                   no_bin=no_bin, dry_run=dry_run, plan=plan)


def _worker_bake(job):
    """1 タイルを焼いてファイルに書き、manifest 用の情報を返す。"""
    z, tx, ty = job
    tex, records, stats = bake_tile(_worker["db"], _worker["style"], z, tx, ty, _worker["plan"].get(job))
    strip = "_quads" in stats
    n = stats["_quads"] * 6 if strip else len(records)
    info = strip_info(z, tx, ty, stats, tex) if strip else {
        "z": z, "x": tx, "y": ty,
        "png": f"tiles/{z}/{tx}/{ty}.png", "bin": f"tiles/{z}/{tx}/{ty}.bin",
        "vertices": n, "triangles": n // 3, "height": int(tex.shape[0]),
        "chunks": max(1, -(-n // VERTS_PER_CHUNK)),
        "labels": stats["_labels"], "labelVertices": stats["_labelVertices"],
        "binBytes": tex.shape[0] * TEX_W * 4,
    }
    if "_labelsByLang" in stats and not strip:
        info["labelsByLang"] = stats["_labelsByLang"]
        info["labelVerticesByLang"] = stats["_labelVerticesByLang"]
        info["_sharedGlyphs"] = stats["_sharedGlyphs"]  # manifest の sharedGlyphs にまとめる
    if _worker["dry_run"]:
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.fromarray(tex, "RGB").save(buf, format="PNG", optimize=True)
        info["pngBytes"] = buf.tell()
        return info
    d = os.path.join(_worker["out"], "tiles", str(z), str(tx))
    os.makedirs(d, exist_ok=True)
    png = os.path.join(d, f"{ty}.png")
    write_png(png, tex)
    if not _worker["no_bin"] and not strip:
        write_raw(os.path.join(d, f"{ty}.bin"), tex)
    info["pngBytes"] = os.path.getsize(png)
    print(f"z{z} {tx}/{ty}: {n // 3:7d} tris, {stats['_labels']:3d} labels, {tex.shape[0]:4d} rows, "
          f"png {info['pngBytes'] / 1024:7.0f} KB", flush=True)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="MVT を VRChat 用データテクスチャに焼く")
    ap.add_argument("mbtiles")
    ap.add_argument("out")
    ap.add_argument("--center", default=None, help="中心の経度,緯度 (例: 8.5417,47.3769)。--radius と組で使う")
    ap.add_argument("--bbox", default=None, help="焼く範囲 西,南,東,北 (経度緯度)。--center / --radius の代わり")
    ap.add_argument("--part", default=None, help="k/n: タイルを n 組に分けた k 番目 (0 始まり) だけ焼く。"
                    "全組がそろった時点で manifest を書く。時間制限のある環境で分けて実行するため")
    ap.add_argument("--jobs", type=int, default=1, help="並列に焼くプロセス数")
    ap.add_argument("--no-bin", action="store_true", help=".bin (String Loading 用) を書かない")
    ap.add_argument("--dry-run", action="store_true", help="ファイルを書かず、規模だけ集計する")
    ap.add_argument("--zooms", default="14", help="焼くズーム (例: 12-14 または 14)")
    ap.add_argument("--radius", type=int, default=1, help="最大ズームで中心タイルから何枚先まで焼くか")
    ap.add_argument("--style", default=None, help="スタイル JSON (省略時は内蔵の既定スタイル)")
    ap.add_argument("--font", default=None, help="ラベルのフォント (.ttf / .ttc)。省略時は既知の場所から探す")
    ap.add_argument("--lang", default=None, help="ラベルの言語 (例: ja)。その言語の名前が無い地名は現地語になる")
    ap.add_argument("--label-spacing", type=float, default=1.0,
                    help="ラベルの周囲に空ける余白の倍率。大きくすると疎に、小さくすると密になる (既定 1.0)")
    ap.add_argument("--no-labels", action="store_true", help="ラベルを焼かない")
    ap.add_argument("--no-poi", action="store_true", help="POI (駅・観光地・店など) をラベルに入れない (地名だけ)")
    ap.add_argument("--wide-labels", default=None, metavar="JSON",
                    help="広域の地図: 地名を wide_labels.py の点 (市区町村・駅・島) と OpenStreetMap の島・海・湖の名前にする")
    ap.add_argument("--boundary-levels", default=None, metavar="N[,N]",
                    help="境界線はこの admin_level の陸上の線だけ描く (海の上の線と係争中の線は描かない)。例: 4")
    ap.add_argument("--label-verts", type=int, default=LABEL_VERTS_PER_POOL,
                    help=f"1 タイルのラベル頂点の上限 (既定 {LABEL_VERTS_PER_POOL}。90 の倍数)。Unity の地名の入れ物の最大と合わせる")
    ap.add_argument("--tile-format", type=int, default=1, choices=(1, 2, STRIP_FORMAT),
                    help="タイルの形式。5 = 2 のラベルのまま、面も線も帯で持つ (v5。PNG だけ)。2 = ラベルの字を Unicode の文字コードで持ち (ワールドの共有の字のアトラスから読む)、言語ごとの塊 (--langs) にする (v4)")
    ap.add_argument("--langs", default=None, metavar="L[,L]",
                    help="形式 2 のラベルの言語の塊 (例: ja,en。最大 2)。省略時は --lang だけ。広域の地図 (--wide-labels) は最初の言語だけ")
    ap.add_argument("--tiles", default=None, metavar="JSON",
                    help="範囲のうち、このタイル ([[z, x, y], ...]) だけを焼く (VMT-DT v4 の持ち主の分。manifest の tiles もこれだけ)")
    ap.add_argument("--plan", default=None, metavar="JSON",
                    help="ラベルの配置を自分で決めず、これを使う ({\"z/x/y\": [[言語 0 のラベル...], ...]}。vmt_v4.py が地域をまたいで決める)")
    args = ap.parse_args(argv)
    if args.label_verts <= 0 or args.label_verts % 90:
        ap.error("--label-verts は 90 の倍数 (Unity の地名の入れ物は 15 段階で、1 段は 6 の倍数)")

    if args.bbox:
        w, s_, e, n_ = [float(v) for v in args.bbox.split(",")]
        lon, lat = (w + e) / 2, (s_ + n_) / 2
    elif args.center:
        lon, lat = [float(v) for v in args.center.split(",")]
    else:
        ap.error("--center か --bbox のどちらかを指定してください")
    if "-" in args.zooms:
        z0, z1 = [int(v) for v in args.zooms.split("-")]
    else:
        z0 = z1 = int(args.zooms)
    # 種類の番号は、広域の地図で一部の種類を除いても変えない (形式 5 の色の表を全タイルで共通にするため)
    style = [dict(rule, id=i) for i, rule in enumerate(load_style(args.style))]
    style_palette = palette(style)
    if args.tile_format == STRIP_FORMAT and len(style) > STRIP_MAX_STYLES:
        ap.error(f"形式 {STRIP_FORMAT} のスタイルは {STRIP_MAX_STYLES} 個まで")
    if args.boundary_levels:
        levels_wanted = [int(v) for v in args.boundary_levels.split(",")]
        style = [dict(rule) for rule in style if rule.get("name") != "boundary-municipal"]
        for rule in style:
            if rule.get("name") == "boundary":
                rule.pop("max_admin_level", None)
                rule["admin_levels"] = levels_wanted
    wide = None
    wide_attribution = []
    if args.wide_labels:
        with open(args.wide_labels, encoding="utf-8") as f:
            w_json = json.load(f)
        if w_json.get("format") != "wide-labels":
            ap.error(f"{args.wide_labels} は wide_labels.py の出力ではない")
        wide = w_json["labels"]
        wide_attribution = w_json.get("attribution", [])
        unknown = {e["kind"] for e in wide} - set(WIDE_KINDS)
        if unknown:
            ap.error(f"{args.wide_labels} に知らない kind: {', '.join(sorted(unknown))}")
    LABEL_CONFIG.update(font=args.font, lang=args.lang, enabled=not args.no_labels, spacing=args.label_spacing,
                        poi=not args.no_poi and wide is None, verts=args.label_verts, wide=wide)
    if args.tile_format >= 2:
        langs = [v for v in (args.langs or args.lang or "ja").split(",") if v]
        if len(langs) > MAX_LANGS:
            ap.error(f"--langs は {MAX_LANGS} つまで")
        if wide is not None and len(langs) > 1:
            print(f"広域の地図の地名は {langs[0]} だけなので、{', '.join(langs[1:])} の塊は作らない", flush=True)
            langs = langs[:1]
        LABEL_CONFIG.update(format=args.tile_format, langs=langs, lang=langs[0])
    db = sqlite3.connect(f"file:{args.mbtiles}?mode=ro", uri=True)
    if not args.dry_run:
        os.makedirs(args.out, exist_ok=True)

    # 最大ズームの範囲を決め、下位ズームはそれを覆う矩形にする
    if args.bbox:
        x0, y0 = lonlat_to_tile(w, n_, z1)
        x1, y1 = lonlat_to_tile(e, s_, z1)
    else:
        cx, cy = lonlat_to_tile(lon, lat, z1)
        x0, x1, y0, y1 = cx - args.radius, cx + args.radius, cy - args.radius, cy + args.radius
    levels = []
    jobs = []
    for z in range(z0, z1 + 1):
        s = z1 - z
        lx0, lx1, ly0, ly1 = x0 >> s, x1 >> s, y0 >> s, y1 >> s
        levels.append({"z": z, "minX": lx0, "minY": ly0, "w": lx1 - lx0 + 1, "h": ly1 - ly0 + 1, "offset": len(jobs)})
        for ty in range(ly0, ly1 + 1):
            for tx in range(lx0, lx1 + 1):
                jobs.append((z, tx, ty))

    if args.tiles:
        with open(args.tiles, encoding="utf-8") as f:
            wanted = {tuple(t) for t in json.load(f)}
        unknown = wanted - set(jobs)
        if unknown:
            ap.error(f"--tiles に範囲の外のタイルがある: {sorted(unknown)[:3]}")
        jobs = [j for j in jobs if j in wanted]
        for lv in levels:  # offset は、そのズームの最初のタイルの番号 (無ければ次のズームの先頭)
            lv["offset"] = next((i for i, j in enumerate(jobs) if j[0] >= lv["z"]), len(jobs))

    # ラベルはズームごとに全タイルまとめて配置する (タイルをまたぐ重なりと重複を除くため)
    if args.plan:
        LABEL_CONFIG["font"] = LABEL_CONFIG["font"] or next((f for f in FONT_CANDIDATES if os.path.exists(f)), None)
        with open(args.plan, encoding="utf-8") as f:
            given = json.load(f)
        plan = {}
        job_set = set(jobs)
        for key, per_lang in given.items():
            z, x, y = (int(v) for v in key.split("/"))
            if (z, x, y) not in job_set:
                continue
            for labs in per_lang:
                for lab in labs:
                    lab["advs"] = label_advs(lab)
            if LABEL_CONFIG["format"] >= 2:
                plan[(z, x, y)] = {li: labs for li, labs in enumerate(per_lang)}
            else:
                plan[(z, x, y)] = per_lang[0]
    elif LABEL_CONFIG["format"] >= 2:
        # 言語ごとに配置する (字の幅が違うので、重なりの判定も別)。plan[(z, x, y)] = {言語の番号: ラベルのリスト}
        plan = {}
        for li, lang in enumerate(LABEL_CONFIG["langs"]):
            LABEL_CONFIG["lang"] = lang
            print(f"labels: {lang}", flush=True)
            for key, labs in plan_labels(db, levels, lat).items():
                plan.setdefault(key, {})[li] = labs
        LABEL_CONFIG["lang"] = LABEL_CONFIG["langs"][0]
    else:
        plan = plan_labels(db, levels, lat)
    LABEL_CONFIG["font"] = LABEL_CONFIG["font"] or next((f for f in FONT_CANDIDATES if os.path.exists(f)), None)
    ctx = (args.mbtiles, args.out, style, dict(LABEL_CONFIG, wide=None), args.no_bin, args.dry_run, plan)
    todo = jobs
    part_dir = os.path.join(args.out, "_parts")
    if args.part:
        pk, pn = [int(v) for v in args.part.split("/")]
        todo = jobs[pk::pn]
    if args.jobs > 1:
        import multiprocessing
        with multiprocessing.Pool(args.jobs, initializer=_worker_init, initargs=(ctx,)) as pool:
            tiles = pool.map(_worker_bake, todo, chunksize=4)
    else:
        _worker_init(ctx)
        tiles = [_worker_bake(j) for j in todo]
    if args.part:
        os.makedirs(part_dir, exist_ok=True)
        with open(os.path.join(part_dir, f"{pk}_{pn}.json"), "w", encoding="utf-8") as f:
            json.dump(tiles, f)
        parts = [os.path.join(part_dir, f"{k}_{pn}.json") for k in range(pn)]
        missing = [k for k, q in enumerate(parts) if not os.path.exists(q)]
        if missing:
            print(f"part {pk}/{pn} done ({len(tiles)} tiles). 残り: {missing}")
            return
        merged = {}
        for q in parts:
            for t in json.load(open(q, encoding="utf-8")):
                merged[(t["z"], t["x"], t["y"])] = t
        tiles = [merged[j] for j in jobs]
    LABEL_CONFIG["font"] = LABEL_CONFIG["font"] or next((f for f in FONT_CANDIDATES if os.path.exists(f)), None)
    shared_glyphs = set()
    for t in tiles:
        shared_glyphs.update(t.pop("_sharedGlyphs", ""))

    if args.dry_run:
        for lv in levels:
            ts = [t for t in tiles if t["z"] == lv["z"]]
            tri = [t["triangles"] for t in ts]
            print(f"z{lv['z']}: {len(ts):4d} tiles ({lv['w']}x{lv['h']}), tris max {max(tri):7d} / median {sorted(tri)[len(tri) // 2]:7d}, "
                  f"chunks max {max(t['chunks'] for t in ts)}, rows max {max(t['height'] for t in ts)}, "
                  f"png total {sum(t['pngBytes'] for t in ts) / 1e6:7.1f} MB (max {max(t['pngBytes'] for t in ts) / 1e6:.2f}), "
                  f"bin total {sum(t['binBytes'] for t in ts) / 1e6:7.1f} MB, labels {sum(t['labels'] for t in ts)}")
        return

    # 自己診断用 (ジオメトリは背景の 2 三角形だけ)
    rec, _ = build_records({}, style, 0)
    st = build_texture(rec, style, 0, 0, 0)
    write_png(os.path.join(args.out, "selftest.png"), st)
    if not args.no_bin:
        write_raw(os.path.join(args.out, "selftest.bin"), st)

    # 元データの帰属表示 (mbtiles の metadata)。ワールド内に表示する文言の元にする
    row = db.execute("select value from metadata where name='attribution'").fetchone()
    source_attribution = re.sub(r"<[^>]+>", "", row[0]).replace("&copy;", "©").strip() if row else ""
    manifest = {
        "format": "VMT-DT", "version": FORMAT_VERSION, "width": TEX_W,
        "vertsPerChunk": VERTS_PER_CHUNK, "center": [lon, lat],
        "labelConfig": {"font": LABEL_CONFIG["font"], "lang": LABEL_CONFIG["lang"], "enabled": LABEL_CONFIG["enabled"],
                        "spacing": LABEL_CONFIG["spacing"], "poi": LABEL_CONFIG["poi"],
                        "wide": os.path.basename(args.wide_labels) if args.wide_labels else None,
                        "boundaryLevels": args.boundary_levels},
        # 広域の地図は地名 (0)・駅 (1)・道路番号と IC・JCT (9, 10, 12)・自然 (16..18)。種類の番号は POI と同じ
        # (タブレットのチェックで出し入れできる)
        "labelCategories": [c for c in label_categories() if c["id"] in WIDE_CATEGORIES] if wide is not None
        else label_categories() if LABEL_CONFIG["poi"] else label_categories()[:1],
        # 1 タイルのラベル頂点の上限。Unity は地名の入れ物をこの大きさまで用意する (タイルの labelVertices で選ぶ)
        "labelVertsPerPool": LABEL_CONFIG["verts"],
        "levels": levels, "tiles": tiles,
        "styles": [r["name"] for r in style],
        "attribution": source_attribution or "© OpenStreetMap contributors",
    }
    if wide_attribution:
        manifest["labelAttribution"] = wide_attribution
    if LABEL_CONFIG["format"] >= 2:
        # version は manifest の形 (1 = タイル 1 枚ずつ。vmt_pack.py のシートは 2) のままにし、タイルの形式は tileFormat に書く
        manifest["tileFormat"] = LABEL_CONFIG["format"]
        manifest["labelLanguages"] = LABEL_CONFIG["langs"]
        # タイルが文字コードで指す字 (共有の字のアトラスから読む字)。ワールドは床の字としてこれだけを作る
        manifest["sharedGlyphs"] = "".join(sorted(shared_glyphs))
    if LABEL_CONFIG["format"] == STRIP_FORMAT:
        manifest["vertsPerChunk"] = STRIP_VERTS_PER_CHUNK
        manifest["palette"] = style_palette
    with open(os.path.join(args.out, "manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)
    print(f"{len(tiles)} tiles -> {args.out}")


if __name__ == "__main__":
    main()
