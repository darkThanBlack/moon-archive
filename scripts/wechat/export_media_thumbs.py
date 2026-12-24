#!/usr/bin/env python3
"""WeChat 4.x: map image messages -> resource md5 -> local attach thumbnail, copy thumbs, build media_index.

Inputs (all local):
  raw snapshot:  ~/dav/archive/raw/wechat/<latest>_snapshot   (msg/attach + ...)
  decrypted:     ~/dav/archive/mid/wechat/decrypted            (message_resource.db ...)
  export:        ~/dav/archive/mid/wechat/export/messages.jsonl

Output:
  ~/dav/archive/mid/wechat/media/images_thumb/<md5>.<ext>
  ~/dav/archive/mid/wechat/media/media_index.jsonl
  (and backfills meta.resource_md5 / meta.thumb_path in messages.jsonl)
"""
import argparse
import json
import os
import re
import sys
import shutil
import sqlite3
import struct
from collections import defaultdict

ARCHIVE = os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive")

MAGIC = {
    b"\xff\xd8\xff": "jpg",
    b"\x89PNG": "png",
    b"\x47\x49\x46\x38": "gif",
    b"RIFF": "webp",
    b"BM": "bmp",
}


def sniff(path):
    with open(path, "rb") as f:
        b = f.read(12)
    for m, ext in MAGIC.items():
        if b.startswith(m):
            return ext
    return "bin"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", default="")
    ap.add_argument("--decrypted", default=ARCHIVE + "/mid/wechat/decrypted")
    ap.add_argument("--bytes-jsonl", default=ARCHIVE + "/mid/wechat/export/messages.jsonl")
    ap.add_argument("--out", default=ARCHIVE + "/mid/wechat/media")
    ap.add_argument("--exclude-groups", action="store_true")
    ap.add_argument("--only-chats", default="", help="逗号分隔，匹配 username 或显示名子串")
    args = ap.parse_args()
    if not args.snapshot:
        import glob
        snaps = sorted(glob.glob(os.path.join(ARCHIVE, "raw/wechat/*_snapshot")), key=os.path.getmtime)
        if not snaps:
            print("no raw/wechat/*_snapshot, skip", file=sys.stderr)
            return 0
        args.snapshot = snaps[-1]
    rdb = os.path.join(args.decrypted, "message", "message_resource.db")
    c = sqlite3.connect("file:%s?mode=ro&immutable=1" % rdb, uri=True)
    id2name = {rowid: u for rowid, u in c.execute("SELECT rowid, user_name FROM ChatName2Id")}
    import wechat_lib as wl
    wdata = wl.WeChatData(args.decrypted)
    chats = None
    if args.exclude_groups or args.only_chats:
        pats = [x.strip().lower() for x in args.only_chats.split(",") if x.strip()]
        def _keep(u):
            if args.exclude_groups and wdata.kind_of(u) == "群聊":
                return False
            if pats and not any(p in u.lower() or p in wdata.display_name(u).lower() for p in pats):
                return False
            return True
        chats = {u for u in set(id2name.values()) if _keep(u)}

    chat_ids = {cid for cid, u in id2name.items() if (chats is None or u in chats)}
    print("chats in ChatName2Id:", len(chat_ids), "/", len(chats) if chats is not None else "(all)")

    # attach index: prefix(32hex) -> {suffix: path}
    idx = defaultdict(dict)
    for root, _dirs, files in os.walk(os.path.join(args.snapshot, "msg", "attach")):
        for f in files:
            base = f[:32]
            if len(f) > 32 and re.fullmatch(r"[0-9a-f]{32}", base):
                idx[base][f[32:]] = os.path.join(root, f)

    out_img = os.path.join(args.out, "images_thumb")
    os.makedirs(out_img, exist_ok=True)
    index_path = os.path.join(args.out, "media_index.jsonl")

    rows = c.execute(
        "SELECT chat_id, message_local_id, packed_info FROM MessageResourceInfo "
        "WHERE message_local_type=3").fetchall()

    n_rs = 0
    n_thumb = 0
    n_nofile = 0
    bytes_copied = 0
    main_map = {}  # (chat, local_id) -> dict
    with open(index_path, "w", encoding="utf-8") as fout:
        for cid, mlid, pi in rows:
            if cid not in chat_ids:
                continue
            n_rs += 1
            m = re.search(rb"[0-9a-f]{32}", pi or b"")
            md5 = m.group().decode() if m else ""
            files = idx.get(md5, {})
            thumb_suffix = None
            fallback = False
            for suf in files:
                if "_t" in suf:
                    thumb_suffix = suf
                    break
            if thumb_suffix is None and "_M.dat" in files:
                thumb_suffix = "_M.dat"   # plain jpeg fallback (no _t present)
                fallback = True
            rec = {"chat": id2name[cid], "local_id": mlid, "resource_md5": md5,
                   "thumb": None, "thumb_bytes": None, "src": None}
            if not files:
                n_nofile += 1
            elif thumb_suffix:
                src = files[thumb_suffix]
                ext = sniff(src)
                dst = os.path.join(out_img, "%s.%s" % (md5, ext))
                if not os.path.exists(dst):
                    shutil.copy2(src, dst)
                rec["thumb"] = "images_thumb/%s.%s" % (md5, ext)
                rec["thumb_bytes"] = os.path.getsize(dst)
                rec["src"] = "attach" + thumb_suffix + ("(fallback)" if fallback else "")
                bytes_copied += rec["thumb_bytes"]
                n_thumb += 1
            else:
                rec["src"] = "no-thumb-suffix:" + ",".join(files.keys())
            fout.write(json.dumps(rec, ensure_ascii=False) + "\n")
            key = (id2name[cid], mlid)
            prev = main_map.get(key)
            def readable(r):
                return (r.get("thumb") or "").endswith((".jpg", ".png"))
            if prev is None or (readable(rec) and not readable(prev)):
                main_map[key] = rec

    print("image resources in 46 chats:", n_rs)
    print("thumb copied:", n_thumb, "| no local file:", n_nofile, "| no thumb suffix:", n_rs - n_thumb - n_nofile)
    print("thumb bytes: %.1f MB" % (bytes_copied / 1e6))

    # backfill messages.jsonl (atomic rewrite): add meta.resource_md5 / meta.thumb
    tmp = args.bytes_jsonl + ".tmp"
    n_bf = 0
    with open(args.bytes_jsonl, encoding="utf-8") as fin, open(tmp, "w", encoding="utf-8") as fout:
        for line in fin:
            r = json.loads(line)
            if r.get("kind") == "image":
                rec = main_map.get((r["chat"], r["local_id"]))
                if rec is not None:
                    meta = r.setdefault("meta", {})
                    meta["resource_md5"] = rec["resource_md5"]
                    if rec["thumb"]:
                        meta["thumb"] = rec["thumb"]
                    n_bf += 1
            fout.write(json.dumps(r, ensure_ascii=False) + "\n")
    os.replace(tmp, args.bytes_jsonl)
    print("messages.jsonl image records backfilled:", n_bf)


if __name__ == "__main__":
    main()
