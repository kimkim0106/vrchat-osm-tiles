#!/usr/bin/env python3
"""r2_prune.py - R2 の v4 のシートとまとめた .bin のうち、今の床の manifest が指さない古いものを消す。

v4 のシートとまとめた .bin は中身のハッシュの名前で置き (v4/sheets/<z>/<ハッシュ>.png|.bin、v4/bingroups/<z>/<ハッシュ>.bin)、
r2_upload.py は消さないので、焼き直すたびに前のファイルが R2 に残る。これを消す。

残すもの: 次のどれかが指すファイル。
  - R2 の v4/floors/<地域>/manifest.json (配っている今の床)
  - ワールド側のリポジトリ (kimkim0106/vrchat-osm) の Assets/VMT/Sample/manifest_v4_*.json (ワールドに焼き込んだ床の manifest)。
    既定は、版のタグ (v1.2 のような名前) のうち新しいもの --world-tags 個 (既定 1 = 今の版だけ) の時点のもの。
    --world-ref で ref を直接選ぶ (カンマ区切りで複数)。手元の写しを --world-dir で渡してもよい。
    必ず読み、取れないとき・版のタグが無いとき・どれかの ref で 58 個より少ないときは消さずに止める。ワールド側は非公開なので、GitHub から取るには読めるトークンを
    環境変数 WORLD_REPO_TOKEN (無ければ GITHUB_TOKEN) に入れる (手元なら WORLD_REPO_TOKEN=$(gh auth token))
  - --keep に渡したファイル
消すもの: v4/sheets/・v4/bingroups/ の下のそれ以外のファイルと、--old-dists に書いた版のディレクトリ (例 v2/。どのワールドも読まない)。
古いワールド (前の manifest を焼き込んだもの) のインスタンスは、消したファイルを読めなくなる (Pages も最新だけ)。

焼き直したがワールドをまだ上げていない (R2 の床の manifest の方が新しい) ときに、R2 の床の manifest だけで残すものを決めると、
公開中のワールドが読むファイルが消える。そこでワールド側の manifest_v4_*.json も必ず読んで残す。ワールド側は上げる前でも
main にマージするので、main ではなく版のタグを見る。**ワールドを上げたら、そのビルドのコミットに版のタグを付ける**
(付け忘れると、公開中のワールドが読むファイルが消えうる)。上げてタグを付けた直後は、前の版のインスタンスが
まだ残っているので、消すのは少し時間をおいてから (急ぐなら --world-tags 2)。残す版のタグより古いワールドのインスタンスが読むものは残らない。
--keep に、ほかの manifest (または URL / キーを 1 行ずつ書いたファイル) を渡すと、それが指すものも残す。

既定は消さずに数えるだけ。--delete で消す。pages.yml と同時に動かさない (上げたばかりのシートを、床の manifest を
上げる前に消さないため。r2-prune.yml は pages.yml と同じ concurrency の group にしてある)。

aws CLI (S3 互換 API) を使う。環境変数は r2_upload.py と同じ: R2_ACCOUNT_ID, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, R2_BUCKET

  python r2_prune.py                         # 消すものを数えるだけ
  python r2_prune.py --old-dists v2          # v2/ も数える
  python r2_prune.py --old-dists v2 --delete # 消す
  python r2_prune.py --world-tags 3           # ワールド側の版のタグの新しい 3 つの manifest を残す (既定 1)
  python r2_prune.py --world-ref v1.2,main    # ワールド側の v1.2 と main の manifest を残す (タグの代わりに)
  python r2_prune.py --world-dir ../vrchat-osm/Assets/VMT/Sample  # 手元のワールドの manifest を残す
"""
import argparse
import gzip
import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

DIST = "v4"
STORE = ("sheets", "bingroups")
FLOORS = "floors"
MIN_FLOORS = 58      # 床の manifest がこれより少なければ止める (一覧の取り違えで残すものを減らさないため)
WORLD_REPO = "kimkim0106/vrchat-osm"
WORLD_SAMPLE = "Assets/VMT/Sample"
WORLD_MANIFEST = re.compile(r"manifest_v4_.+\.json")
VERSION_TAG = re.compile(r"v(\d+(?:\.\d+)*)")  # ワールドを上げたときに付ける版のタグ
MIN_WORLD_FLOORS = 58  # ワールドに焼き込んだ床の manifest がこれより少なければ止める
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


def github_get(path, raw=False):
    """GitHub の API (https://api.github.com/<path>) の中身 (バイト列)。raw ならファイルの中身そのものを返させる。
    ワールド側のリポジトリは非公開なので、WORLD_REPO_TOKEN (無ければ GITHUB_TOKEN) を付ける。"""
    req = urllib.request.Request(f"https://api.github.com/{path}", headers={
        "User-Agent": "vrchat-osm-tiles-r2-prune",
        "Accept": "application/vnd.github.raw" if raw else "application/vnd.github+json"})
    token = os.environ.get("WORLD_REPO_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    for attempt in range(4):  # 途中で切れることがあるので取り直す (404 などはすぐ止める)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read()
        except urllib.error.HTTPError:
            raise
        except (OSError, http.client.HTTPException) as e:
            if attempt == 3:
                raise
            print(f"取り直す ({e})", flush=True)
            time.sleep(2 * (attempt + 1))


def world_manifests_remote(repo, ref):
    """GitHub のワールド側のリポジトリの ref にある manifest_v4_*.json を {名前: 中身} で返す。
    一覧は git の木 (contents の一覧より小さい) で取り、中身は git の blob の SHA-1 で欠けていないことを確かめる。"""
    q = urllib.parse.quote
    print(f"ワールドの manifest を取る: {repo} の {ref} の {WORLD_SAMPLE}", flush=True)
    tree = json.loads(github_get(f"repos/{repo}/git/trees/{q(ref + ':' + WORLD_SAMPLE, safe='')}"))
    if tree.get("truncated"):
        raise RuntimeError("木の一覧が途中で切れている")
    out = {}
    for e in tree["tree"]:
        if e.get("type") != "blob" or not WORLD_MANIFEST.fullmatch(e["path"]):
            continue
        for attempt in range(4):
            data = github_get(f"repos/{repo}/git/blobs/{e['sha']}", raw=True)
            if hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == e["sha"]:
                break
            print(f"{e['path']} の中身が合わないので取り直す ({len(data)} / {e.get('size')} バイト)", flush=True)
        else:
            raise RuntimeError(f"{e['path']} を欠けずに取れなかった")
        out[e["path"]] = data.decode("utf-8")
    return out


def world_manifests_local(path):
    """手元のディレクトリ (ワールドの Assets/VMT/Sample の写し) の manifest_v4_*.json を {名前: 中身} で返す。"""
    out = {}
    for name in sorted(os.listdir(path)):
        if WORLD_MANIFEST.fullmatch(name):
            with open(os.path.join(path, name), encoding="utf-8") as f:
                out[name] = f.read()
    return out


def world_version_tags(repo, count):
    """ワールド側のリポジトリの版のタグ (v1.2 など) のうち、版の番号の新しい順に count 個。"""
    tags = []
    for page in range(1, 11):
        rows = json.loads(github_get(f"repos/{repo}/tags?per_page=100&page={page}"))
        tags += [r["name"] for r in rows]
        if len(rows) < 100:
            break
    versions = [(tuple(int(x) for x in m.group(1).split(".")), t)
                for t in tags if (m := VERSION_TAG.fullmatch(t))]
    return [t for _, t in sorted(versions, reverse=True)[:count]]


def world_keep_one(args, ref):
    """1 つの ref (か --world-dir) の床の manifest が指すファイル。取れない・足りないときは止める。"""
    where = args.world_dir or f"{args.world_repo}@{ref}"
    try:
        manifests = world_manifests_local(args.world_dir) if args.world_dir else \
            world_manifests_remote(args.world_repo, ref)
    except Exception as e:  # 取れなければ、残すものが分からないので消さない
        hint = "" if args.world_dir else " (非公開のリポジトリなので、404 ならトークン WORLD_REPO_TOKEN が無いか読めない)"
        sys.exit(f"ワールドの manifest ({where}) を取れなかった: {e}{hint}。消さずに止める")
    if len(manifests) < MIN_WORLD_FLOORS:
        sys.exit(f"ワールドの manifest ({where}) が {len(manifests)} 個しか無い ({MIN_WORLD_FLOORS} 個以上のはず)。消さずに止める")
    keep = set()
    for name, text in sorted(manifests.items()):
        refs = keys_in(text)
        if not refs:
            sys.exit(f"ワールドの {name} ({where}) がシートを 1 つも指していない。消さずに止める")
        keep |= refs
    print(f"ワールドの manifest {len(manifests)} 個 ({where}) が指すファイル: {len(keep)} 個", flush=True)
    return keep, where


def world_keep(args):
    """ワールドに焼き込んだ床の manifest (版のタグ、--world-ref、--world-dir) が指すファイル。"""
    named = args.world_ref.replace(",", " ").split()  # 空白やカンマだけなら空 = 版のタグを使う
    if args.world_dir:
        refs = [""]
    elif named:
        refs = named
    else:
        try:
            refs = world_version_tags(args.world_repo, args.world_tags)
        except Exception as e:
            sys.exit(f"ワールド ({args.world_repo}) のタグを取れなかった: {e}。消さずに止める")
        if not refs:
            sys.exit(f"ワールド ({args.world_repo}) に版のタグ (v1.2 など) が無い。上げたビルドのコミットに付けてから動かす。消さずに止める")
        print(f"残すワールドの版のタグ: {', '.join(refs)}", flush=True)
    if not refs:  # ここに来ることは無いはずだが、何も読まずに進まない
        sys.exit("残すワールドの ref が 1 つも無い。消さずに止める")
    keep, wheres, newest = set(), [], set()
    for i, ref in enumerate(refs):
        k, where = world_keep_one(args, ref)
        if i == 0 or named or args.world_dir:
            newest |= k   # いちばん新しいタグ (--world-ref で選んだものは全部) が指すもの。R2 に無ければ止める
        keep |= k
        wheres.append(where)
    print(f"ワールドの manifest ({len(refs)} つの版) が指すファイル: {len(keep)} 個", flush=True)
    # 前の版のタグだけが指すもの。もう R2 に無くても止めない (前に消し終わっている)
    return keep, ", ".join(wheres), keep - newest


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
    ap.add_argument("--world-repo", default=WORLD_REPO, help=f"ワールド側のリポジトリ (既定 {WORLD_REPO})")
    ap.add_argument("--world-tags", type=int, default=1, help="残すワールドの版のタグの数 (新しい順。既定 1)")
    ap.add_argument("--world-ref", default="", help="版のタグの代わりに、このブランチ・タグ・コミット (カンマ区切りで複数) の manifest を残す")
    ap.add_argument("--world-dir", default="", help=f"GitHub から取らずに、手元のこのディレクトリ ({WORLD_SAMPLE} の写し) の manifest_v4_*.json を読む")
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

    # 残すもの (1): 公開中のワールドに焼き込んだ床の manifest が指すファイル。R2 に触る前に取る
    if args.world_tags < 1:
        sys.exit("--world-tags は 1 以上")
    world, world_where, world_older_only = world_keep(args)

    with tempfile.TemporaryDirectory() as tmp:
        # 残すもの (2): 今の床の manifest が指すファイル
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
        required = set(keep)   # R2 に無ければ止めるもの: 今の床、いちばん新しいワールドの版、--keep
        world_only = world - keep
        print(f"ワールドの manifest が指すもののうち、床の manifest に無いもの: {len(world_only)} 個"
              f"{' (ワールドは今の床と同じ)' if not world_only else ' (焼き直す前の床を読むワールドの分。消さずに残す)'}", flush=True)
        keep |= world
        for path in args.keep:
            with open(path, encoding="utf-8") as f:
                refs = keys_in(f.read())
            print(f"{path} が指すファイル: {len(refs)} 個 (床の manifest に無いもの {len(refs - keep)} 個)", flush=True)
            keep |= refs
            required |= refs
        exempt = world_older_only - required   # 前の版のタグだけが指すもの。もう R2 に無くても止めない

        have = {}
        for kind in STORE:
            have.update(list_objects(bucket, f"{DIST}/{kind}/"))
        gone_older = sorted((keep - set(have)) & exempt)
        if gone_older:
            print(f"前の版のタグだけが指すもののうち {len(gone_older)} 個は R2 にもう無い (前に消した。止めない)", flush=True)
        missing = sorted(keep - set(have) - exempt)
        if missing:
            # 残すはずのものが無いのは、一覧の取り違えか上げ損ね。どちらにしても消す前に人が見る
            for k in missing[:20]:
                print(f"::error::R2 に無い: {k}", flush=True)
            sys.exit(f"残すファイルのうち {len(missing)} 個が R2 に無い。消さずに止める")

        doomed = {k: s for k, s in have.items() if k not in keep}
        kept = sum(s for k, s in have.items() if k in keep)
        print(f"\n{DIST}: R2 に {len(have)} 個 ({gb(sum(have.values()))})、残す {len(keep & set(have))} 個 ({gb(kept)})、"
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
                        f"| 残す (床の manifest {len(floors)} 個と、ワールド {world_where} の manifest が指す) "
                        f"| {len(keep & set(have))} | {gb(kept)} |\n"
                        f"| うちワールドだけが指す | {len(world_only)} | |\n"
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
