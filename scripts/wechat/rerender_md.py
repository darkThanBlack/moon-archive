#!/usr/bin/env python3
"""Re-render export/chats/*.md from export/messages.jsonl, embedding media links when meta has thumb/sticker."""
import hashlib
import json
import os
import re
from collections import OrderedDict

ARC = os.path.join(os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive"), 'mid/wechat')


def safe_filename(s):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")[:40] or "chat"


def body(r):
    meta = r.get("meta") or {}
    k = r.get("kind")
    if k == "image":
        t = meta.get("thumb") or ""
        if t.endswith((".jpg", ".png")):
            return "![图片](../../media/%s)" % t
    if k == "sticker":
        st = meta.get("sticker") or ""
        if st:
            cap = meta.get("caption") or ""
            return "![表情%s](../../media/%s)" % ((" " + cap) if cap else "", st)
    return r.get("text") or "（空）"


def main():
    recs = OrderedDict()
    for line in open(ARC + "/export/messages.jsonl", encoding="utf-8"):
        r = json.loads(line)
        recs.setdefault(r["chat"], []).append(r)

    out_dir = ARC + "/export/chats"
    n_img = n_st = 0
    seen = set()
    for chat, rows in recs.items():
        name = rows[0]["chat_name"]
        fn = "%s__%s.md" % (safe_filename(name), hashlib.md5(chat.encode()).hexdigest()[:8])
        seen.add(fn)
        md = ["# %s" % name, "",
              "<!-- username: %s · 类型: %s · 消息: %d · 时间: %s ~ %s -->" % (
                  chat, rows[0].get("chat_kind", ""), len(rows),
                  rows[0].get("time_iso", "")[:16], rows[-1].get("time_iso", "")[:16]), ""]
        for r in rows:
            md.append("## %s · %s" % (r.get("time_iso", "")[:16], r.get("sender_name", "")))
            md.append("")
            b = body(r)
            if b.startswith("![图片"): n_img += 1
            elif b.startswith("![表情"): n_st += 1
            md.append(b)
            md.append("")
            md.append("---")
            md.append("")
        open(os.path.join(out_dir, fn), "w", encoding="utf-8").write("\n".join(md).rstrip() + "\n")
    print("chats:", len(recs), "| embedded image links:", n_img, "| embedded sticker links:", n_st)


if __name__ == "__main__":
    main()
