#!/usr/bin/env python3
"""r2_prune.py - R2 の v4 のシートとまとめた .bin のうち、今の床の manifest が指さない古いものを消す。

v4 のシートとまとめた .bin は中身のハッシュの名前で置き (v4/sheets/<z>/<ハッシュ>.png|.bin、v4/bingroups/<z>/<ハッシュ>.bin)、
r2_upload.py は消さないので、焼き直すたびに前のファイルが R2 に残る。これを消す。

残すもの: R2 の v4/floors/<地域>/manifest.json (配っている今の床) がどれか 1 つでも指すファイル。
消すもの: v4/sheets/・v4/bingroups/ の下のそれ以外のファイルと、--old-dists に書いた版のディレクトリ (例 v2/。どのワールドも読まない)。
古いワールド (前の manifest を焼き込んだもの) のインスタンスは、消したファイルを読めなくなる (Pages も最新だけ)。

**ワールドに焼き込んだ manifest と R2 の床の manifest が同じことを確かめてから消す**。焼き直したがワールドをまだ上げていない
(R2 の床の manifest の方が新しい) ときに消すと、公開中のワールドが読むファイルが消える。--keep に、ワールドの manifest
(または URL / キーを 1 行ずつ書いたファイル) を渡すと、それが指すものも残す。

既定は消さずに数えるだけ。--delete で消す。pages.yml と同時に動かさない (上げたばかりのシートを、床の manifest を
上げる前に消さないため。r2-prune.yml は pages.yml と同じ concurrency の group にしてある)。

aws CLI (S3 互換 API) を使う。環境変数は r2_upload.py と同じ: R2_ACCOUNT_ID, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, R2_BUCKET

  python r2_prune.py                         # 消すものを数えるだけ
  python r2_prune.py --old-dists v2          # v2/ も数える
  python r2_prune.py --old-dists v2 --delete # 消す
"""
import argparse
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile

DIST = "v4"
STORE = ("sheets", "bingroups")
FLOORS = "floors"
MIN_FLOORS = 58      # 床の manifest がこれより少なければ止める (一覧の取り違えで残すものを減らさないため)
DELETE_BATCH = 1000  # DeleteObjects の 1 回の上限
# manifest の中の URL をバケットのキーに直す (R2 と、同じファイルを置く Pages の予備)
URL_KEY = re.compile(r'https?://(?:tiles\.kimkim0106\.net|kimkim0106\.github\.io/vrchat-osm-tiles)/([^"\s]+)')


def endpoint():
    return f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"


def aws_out(*args):
    """aws を動かして標準出力の JSON を返す (結果が無ければ None)。"""
    cmd = ["aws", "--endpoint-url", endpoint(), *args, "--output", "json"]
    print("+ aws " + " ".join(a if len(a) < 80 else a[:77] + "..." for a in args), flush=True)
    r = subprocess.run(cmd, check=True, stdout=subprocess.PIPE, text=True)
    return json.loads(r.stdout) if r.stdout.strip() else None


def list_objects(bucket, prefix):
    """prefix の下の {キー: 大きさ} (aws がページを続けて取る)。"""
    rows = aws_out("s3api", "list-objects-v2", "--bucket", bucket, "--prefix", prefix,
                   "--query", "Contents[].[Key, Size]") or []
    return {k: s for k, s in rows}


def read_object(bucket, key, tmp):
    """キーの中身を文字列で返す (gzip で置いてあれば展開する)。"""
    path = os.path.join(tmp, "obj")
    subprocess.run(["aws", "--endpoint-url", endpoint(), "s3api", "get-object", "--bucket", bucket, "--key", key, path],
                   check=True, stdout=subprocess.DEVNULL)
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8")


def keys_in(text):
    """manifest (や URL の一覧) が指す、v4 のシートとまとめた .bin のキー。"""
    out = set()
    for u in URL_KEY.findall(text):
        p = u.split("/")
        if len(p) >= 2 and p[0] == DIST and p[1] in STORE:
            out.add(u)
    for line in text.splitlines():   # URL ではなくキーを 1 行ずつ書いたファイル
        line = line.strip()
        if line.startswith(f"{DIST}/") and line.split("/")[1] in STORE:
            out.add(line)
    return out


def gb(n):
    return f"{n / 1e9:.2f} GB"


def delete(bucket, keys, tmp):
    keys = sorted(keys)
    for i in range(0, len(keys), DELETE_BATCH):
        part = keys[i:i + DELETE_BATCH]
        path = os.path.join(tmp, "delete.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"Objects": [{"Key": k} for k in part], "Quiet": True}, f)
        r = aws_out("s3api", "delete-objects", "--bucket", bucket, "--delete", f"file://{path}")
        errors = (r or {}).get("Errors") or []
        for e in errors:
            print(f"::error::{e.get('Key')}: {e.get('Code')} {e.get('Message')}", flush=True)
        if errors:
            sys.exit(f"{len(errors)} 個を消せなかった")
        print(f"消した: {i + len(part)} / {len(keys)}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="R2 の v4 の古いシートとまとめた .bin を消す")
    ap.add_argument("--delete", action="store_true", help="本当に消す (無ければ数えるだけ)")
    ap.add_argument("--old-dists", default="", help="丸ごと消す版 (空白かカンマ区切り。例 v2)")
    ap.add_argument("--keep", nargs="*", default=[], help="これが指すものも残す (manifest か、URL / キーを 1 行ずつ書いたファイル)")
    args = ap.parse_args()
    for k in ("R2_ACCOUNT_ID", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "R2_BUCKET"):
        if not os.environ.get(k):
            sys.exit(f"環境変数 {k} が無い")
    bucket = os.environ["R2_BUCKET"]
    old_dists = args.old_dists.replace(",", " ").split()
    for d in old_dists:
        if d in (DIST, "terrain") or "/" in d or not re.fullmatch(r"v\d+", d):
            sys.exit(f"--old-dists に {d} は指定できない (v2 のような、今は配っていない版だけ)")

    with tempfile.TemporaryDirectory() as tmp:
        # 残すもの: 今の床の manifest が指すファイル
        floors = sorted(k for k in list_objects(bucket, f"{DIST}/{FLOORS}/") if k.endswith("/manifest.json"))
        if len(floors) < MIN_FLOORS:
            sys.exit(f"床の manifest が {len(floors)} 個しか無い ({MIN_FLOORS} 個以上のはず)。消さずに止める")
        keep = set()
        for key in floors:
            refs = keys_in(read_object(bucket, key, tmp))
            if not refs:
                sys.exit(f"{key} がシートを 1 つも指していない。消さずに止める")
            keep |= refs
        print(f"床の manifest {len(floors)} 個が指すファイル: {len(keep)} 個", flush=True)
        for path in args.keep:
            with open(path, encoding="utf-8") as f:
                refs = keys_in(f.read())
            print(f"{path} が指すファイル: {len(refs)} 個 (床の manifest に無いもの {len(refs - keep)} 個)", flush=True)
            keep |= refs

        have = {}
        for kind in STORE:
            have.update(list_objects(bucket, f"{DIST}/{kind}/"))
        missing = sorted(keep - set(have))
        if missing:
            # 残すはずのものが無いのは、一覧の取り違えか上げ損ね。どちらにしても消す前に人が見る
            for k in missing[:20]:
                print(f"::error::R2 に無い: {k}", flush=True)
            sys.exit(f"残すファイルのうち {len(missing)} 個が R2 に無い。消さずに止める")

        doomed = {k: s for k, s in have.items() if k not in keep}
        kept = sum(s for k, s in have.items() if k in keep)
        print(f"\n{DIST}: R2 に {len(have)} 個 ({gb(sum(have.values()))})、残す {len(keep)} 個 ({gb(kept)})、"
              f"消す {len(doomed)} 個 ({gb(sum(doomed.values()))})", flush=True)
        for kind in STORE:
            for z in sorted({k.split("/")[2] for k in doomed if k.split("/")[1] == kind}, key=int):
                part = [s for k, s in doomed.items() if k.startswith(f"{DIST}/{kind}/{z}/")]
                print(f"  {kind}/{z}: {len(part)} 個 {gb(sum(part))}", flush=True)
        for d in old_dists:
            objs = list_objects(bucket, f"{d}/")
            print(f"{d}/: {len(objs)} 個 ({gb(sum(objs.values()))}) を丸ごと消す", flush=True)
            doomed.update(objs)

        summary = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary:
            with open(summary, "a", encoding="utf-8") as f:
                f.write(f"| | 個数 | 大きさ |\n|---|---|---|\n"
                        f"| R2 の {DIST} | {len(have)} | {gb(sum(have.values()))} |\n"
                        f"| 残す (床の manifest {len(floors)} 個が指す) | {len(keep)} | {gb(kept)} |\n"
                        f"| 消す{' (' + ', '.join(d + '/' for d in old_dists) + ' を含む)' if old_dists else ''} "
                        f"| {len(doomed)} | {gb(sum(doomed.values()))} |\n\n"
                        f"{'消した' if args.delete else '数えただけ (消していない)'}\n")

        if not args.delete:
            print("\n数えただけ (消していない)。消すときは --delete を付ける", flush=True)
            return
        delete(bucket, doomed, tmp)
        print(f"消し終わった: {len(doomed)} 個 ({gb(sum(doomed.values()))})", flush=True)


if __name__ == "__main__":
    main()
