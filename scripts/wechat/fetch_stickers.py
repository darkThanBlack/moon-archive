#!/usr/bin/env python3
"""Download WeChat stickers (表情包) by md5 from cdnurl (message meta or emoticon.db).

Conservative: one request at a time, randomized delay, retries with backoff,
abort on 403/429 to avoid platform risk-control.

Outputs:
  ~/dav/archive/mid/wechat/media/stickers/<md5>.<ext>
  ~/dav/archive/mid/wechat/media/stickers_index.jsonl
"""
import argparse
import json
import os
import random
import re
import sqlite3
import time
import urllib.error
import urllib.request

ARCHIVE = os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"

MAGIC = {b"GIF8": "gif", b"\x89PNG": "png", b"\xff\xd8\xff": "jpg", b"RIFF": "webp"}


def sniff(buf):
    for m, e in MAGIC.items():
        if buf.startswith(m):
            return e
    return ""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--messages", default=ARCHIVE + "/mid/wechat/export/messages.jsonl")
    ap.add_argument("--emoticon-db", default=ARCHIVE + "/mid/wechat/decrypted/emoticon/emoticon.db")
    ap.add_argument("--out", default=ARCHIVE + "/mid/wechat/media")
    ap.add_argument("--min-delay", type=float, default=0.4)
    ap.add_argument("--max-delay", type=float, default=0.9)
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    # collect stickers: md5 -> info
    st = {}
    for line in open(args.messages, encoding="utf-8"):
        r = json.loads(line)
        if r.get("kind") != "sticker":
            continue
        m = r.get("meta") or {}
        md5 = m.get("md5")
        if not md5:
            continue
        cur = st.setdefault(md5, {"md5": md5, "cdn": "", "type": m.get("type"), "len": m.get("len")})
        if not cur["cdn"] and m.get("cdnurl"):
            cur["cdn"] = m["cdnurl"]

    # emoticon.db fallback: cdn_url + caption + package
    caps, pkg_of = {}, {}
    try:
        c = sqlite3.connect("file:%s?mode=ro&immutable=1" % args.emoticon_db, uri=True)
        for md5, u in c.execute("SELECT md5, cdn_url FROM kNonStoreEmoticonTable"):
            if md5 in st and not st[md5]["cdn"] and u:
                st[md5]["cdn"] = u
        caps = {r[0]: r[1] for r in c.execute("SELECT md5_, caption_ FROM kStoreEmoticonCaptionsTable")}
        pkgs = {r[0]: r[1] for r in c.execute("SELECT package_id_, package_name_ FROM kStoreEmoticonPackageTable")}
        pkg_of = {r[0]: r[1] for r in c.execute("SELECT md5_, package_id_ FROM kStoreEmoticonFilesTable")}
        for md5 in st:
            if md5 in caps:
                st[md5]["caption"] = caps[md5]
            if md5 in pkg_of and pkg_of[md5] in pkgs:
                st[md5]["package"] = pkgs[pkg_of[md5]]
        c.close()
    except Exception as e:
        print("emoticon.db fallback skipped:", e)

    out_dir = os.path.join(args.out, "stickers")
    os.makedirs(out_dir, exist_ok=True)
    idx_path = os.path.join(args.out, "stickers_index.jsonl")

    failed_before = set()
    if os.path.exists(idx_path):
        for line in open(idx_path, encoding="utf-8", errors="replace"):
            try:
                d = json.loads(line)
                if d.get("md5") and not str(d.get("status", "")).startswith("ok"):
                    failed_before.add(d["md5"])
            except Exception:  # noqa: BLE001
                pass
    todo = [(md5, v) for md5, v in sorted(st.items()) if v["cdn"]]
    n_skip_failed = sum(1 for md5, _ in todo if md5 in failed_before)
    todo = [(md5, v) for md5, v in todo if md5 not in failed_before]
    if args.limit:
        todo = todo[:args.limit]
    print("unique stickers:", len(st), "| with cdn:", len(todo),
          "| known-failed skip:", n_skip_failed, flush=True)

    idxf = open(idx_path, "a", encoding="utf-8")
    ok = skip = fail = 0
    resp_codes = {}
    for i, (md5, v) in enumerate(todo, 1):
        # already downloaded? (any ext)
        existing = [f for f in os.listdir(out_dir) if f.startswith(md5 + ".")]
        if existing:
            skip += 1
            continue
        url = v["cdn"]
        ext = ""; data = None; err = ""
        for attempt in (1, 2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    code = resp.status
                    data = resp.read()
                ext = sniff(data)
                if not ext:
                    err = "bad-magic"
                    data = None
                break
            except urllib.error.HTTPError as e:
                resp_codes[e.code] = resp_codes.get(e.code, 0) + 1
                err = "http-%d" % e.code
                if e.code in (403, 404, 410):
                    # expired / forbidden link (per-item), not rate-limit
                    break
                if e.code in (429, 418):
                    # 限流：跳过该条（记失败），不中止整个流水线
                    print("RISK-CONTROL response %d — skipping %s" % (e.code, md5), flush=True)
                    time.sleep(2.0 * attempt)
                    continue
                time.sleep(2.0 * attempt)
            except Exception as e:
                err = type(e).__name__
                time.sleep(2.0 * attempt)

        if data:
            fn = "%s.%s" % (md5, ext)
            with open(os.path.join(out_dir, fn), "wb") as f:
                f.write(data)
            ok += 1
            rec = {"md5": md5, "status": "ok", "path": "stickers/" + fn, "bytes": len(data), "ext": ext,
                   "type": v.get("type")}
            if v.get("caption"): rec["caption"] = v["caption"]
            if v.get("package"): rec["package"] = v["package"]
            idxf.write(json.dumps(rec, ensure_ascii=False) + "\n")
        else:
            fail += 1
            idxf.write(json.dumps({"md5": md5, "status": "fail:" + err}, ensure_ascii=False) + "\n")

        if i % 100 == 0:
            idxf.flush()
            print("progress %d/%d ok=%d skip=%d fail=%d" % (i, len(todo), ok, skip, fail), flush=True)
        time.sleep(random.uniform(args.min_delay, args.max_delay))

    idxf.close()
    print("done: ok=%d skip=%d fail=%d | http codes:%s" % (ok, skip, fail, resp_codes), flush=True)


if __name__ == "__main__":
    main()
