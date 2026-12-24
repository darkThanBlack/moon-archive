#!/usr/bin/env python3
"""export_wechat.py — 导出已解密微信库里所有有消息的会话（可按 --only-chats / --exclude-groups 限范围）。

输出（默认 ~/dav/archive/mid/wechat/export/）:
  messages.jsonl       每条消息一行（全字段）
  chats/<name>__<hash8>.md   每个会话一篇可读 markdown
  index.md             索引
"""
import argparse
import hashlib
import html
import json
import os
import re
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import wechat_lib as ew  # noqa: E402


def xml_attrs(s, tag):
    m = re.search(r"<%s\b([^>]*)>" % tag, s, re.S)
    if not m:
        return {}
    return {k: html.unescape(v) for k, v in re.findall(r'([\w:]+)="([^"]*)"', m.group(1))}


def fields_for(local_type, content):
    """结构化附加字段（尽力解析，拿不到的就不放）。"""
    base = local_type & 0xFFFFFFFF
    s = ew._strip_sender_prefix(content or "")
    d = {}
    if base == ew.IMAGE:
        a = xml_attrs(s, "img")
        for out, inn in (("md5", "md5"), ("size", "length"), ("width", "cdnthumbwidth"),
                         ("height", "cdnthumbheight"), ("aeskey", "aeskey")):
            if a.get(inn):
                d[out] = a[inn]
    elif base == ew.STICKER:
        a = xml_attrs(s, "emoji")
        for k in ("md5", "len", "type", "productid", "cdnurl", "thumburl", "aeskey"):
            if a.get(k):
                d[k] = a[k]
        cap = ew._xml_tag(s, "desc", 200) or ew._xml_tag(s, "text", 200)
        if cap:
            d["caption"] = cap
    elif base == ew.VOICE:
        v = ew._xml_attr(s, "voicelength")
        if v:
            d["voicelength_ms"] = v
    elif base == ew.VIDEO:
        v = ew._xml_attr(s, "playlength")
        if v:
            d["playlength"] = v
    elif base == ew.LOCATION:
        for k in ("label", "poiname", "x", "y"):
            v = ew._xml_attr(s, k)
            if v:
                d[k] = v
    elif base == ew.CARD:
        for k in ("nickname", "alias", "province", "city"):
            v = ew._xml_attr(s, k)
            if v:
                d[k] = v
    elif base == ew.APPMSG:
        typ = ew._xml_tag(s, "type", 8) or str(local_type >> 32)
        d["app_type"] = typ
        title = ew._xml_tag(s, "title", 400)
        if title:
            d["title"] = title
        des = ew._xml_tag(s, "des", 400)
        if des:
            d["des"] = des
        url = ew._xml_tag(s, "url", 500)
        if url:
            d["url"] = url
        appid = xml_attrs(s, "appmsg").get("appid")
        if appid:
            d["appid"] = appid
        for k in ("fileext", "totallen", "md5"):
            v = ew._xml_tag(s, k, 120)
            if v:
                d[k] = v
        m = re.search(r"<refermsg>(.*?)</refermsg>", s, re.S)
        if m:
            ref = m.group(1)
            d["quote"] = {
                "displayname": ew._xml_tag(ref, "displayname", 100),
                "content": ew._xml_tag(ref, "content", 500),
                "fromusr": ew._xml_tag(ref, "fromusr", 100),
                "type": ew._xml_tag(ref, "type", 8),
            }
        if typ in ("51", "1", "8", "53", "2000"):
            d["raw_xml"] = s[:2000]
    elif base == ew.SYSTEM:
        pass
    return d


def load_chat(data, username):
    """返回 (rows, kind_counter)。rows 已按时间排序。"""
    tbl = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
    rows = []
    kinds = Counter()
    for dbp in data.msg_dbs:
        c = ew.connect(dbp)
        try:
            hit = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)).fetchone()
            if not hit:
                continue
            n2i = {rowid: name for rowid, name in c.execute("SELECT rowid, user_name FROM Name2Id")}
            for local_id, server_id, ltype, sender_id, ctime, mc, ct in c.execute(
                    'SELECT local_id, server_id, local_type, real_sender_id, create_time, '
                    'message_content, WCDB_CT_message_content FROM "%s"' % tbl):
                content = ew.decode_message_content(mc, ct)
                kind, text = ew.render_message(ltype, content)
                sender = n2i.get(sender_id, "")
                kinds[kind] += 1
                rows.append({
                    "chat": username,
                    "local_id": local_id,
                    "server_id": server_id,
                    "time": ctime or 0,
                    "sender": sender,
                    "from_me": sender == data.me,
                    "local_type": ltype,
                    "kind": kind,
                    "text": text,
                    "meta": fields_for(ltype, content),
                })
        finally:
            c.close()
    rows.sort(key=lambda r: (r["time"] or 0, r["local_id"] or 0))
    return rows, kinds


def safe_filename(s):
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s).strip("_")[:40] or "chat"


def full_chat_items(data):
    """全量导出：所有在已解密 message_* 分表里有消息的会话。"""
    tbls = set()
    for dbp in data.msg_dbs:
        try:
            c = ew.connect(dbp)
            tbls.update(r[0] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg\\_%' ESCAPE '\\'"))
            c.close()
        except Exception:  # noqa: BLE001
            continue
    usernames = list(data.contacts.keys())
    for u in data.sessions():
        usernames.append(u["username"])
    seen = set()
    items = []
    for u in usernames:
        if u in seen:
            continue
        seen.add(u)
        if ("Msg_" + hashlib.md5(u.encode("utf-8")).hexdigest()) in tbls:
            items.append({"username": u, "name": data.display_name(u), "status": "covered"})
    items.sort(key=lambda x: x["username"])
    return items


def main() -> int:
    ap = argparse.ArgumentParser()
    base = os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive")
    ap.add_argument("--decrypted", default=os.path.join(base, 'mid/wechat/decrypted'))
    ap.add_argument("--out", default=os.path.join(base, 'mid/wechat/export'))
    ap.add_argument("--me", default="", help="我的 wxid（默认自动探测）")
    ap.add_argument("--exclude-groups", action="store_true", help="不导出群聊（省空间）")
    ap.add_argument("--only-chats", default="",
                    help="只导出这些会话：逗号分隔，匹配 username 或显示名子串")
    args = ap.parse_args()

    data = ew.WeChatData(args.decrypted, me=args.me or None)
    if not data.me:
        import glob
        for cand in glob.glob(os.path.expanduser(os.environ.get("WECHAT_DB_DIR") or "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/wxid_*_*")):
            m = re.match(r"^(wxid_[a-z0-9]+)_\d+$", os.path.basename(cand))
            if m:
                data.me = m.group(1)
                break
    items = full_chat_items(data)
    if args.exclude_groups or args.only_chats:
        before = len(items)
        items = ew.filter_chat_items(data, items, exclude_groups=args.exclude_groups,
                                     only_chats=args.only_chats)
        print("范围筛选: %d → %d 个会话" % (before, len(items)))
    else:
        print("导出全部会话:", len(items))
    chats_dir = os.path.join(args.out, "chats")
    os.makedirs(chats_dir, exist_ok=True)
    for old in os.listdir(chats_dir):
        if old.endswith(".md"):
            os.unlink(os.path.join(chats_dir, old))

    total = 0
    kind_total = Counter()
    index_rows = []
    with open(os.path.join(args.out, "messages.jsonl"), "w", encoding="utf-8") as jf:
        for it in items:
            u = it["username"]
            rows, kinds = load_chat(data, u)
            if not rows:
                continue
            name = it.get("name") or (data.display_name(u) if u != "filehelper" else "文件传输助手")
            kind_label = data.kind_of(u)
            fn = "%s__%s.md" % (safe_filename(name), hashlib.md5(u.encode()).hexdigest()[:8])
            md = ["# %s" % name, "",
                  "<!-- username: %s · 类型: %s · 消息: %d · 时间: %s ~ %s -->" % (
                      u, kind_label, len(rows), ew.fmt_time(rows[0]["time"]), ew.fmt_time(rows[-1]["time"])),
                  ""]
            for r in rows:
                sender = data.sender_label(r["sender"], u)
                iso = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["time"])) if r["time"] else ""
                rec = {
                    "chat": u, "chat_name": name, "chat_kind": kind_label,
                    "local_id": r["local_id"], "server_id": r["server_id"],
                    "time": r["time"], "time_iso": iso,
                    "sender": r["sender"], "sender_name": sender, "from_me": r["from_me"],
                    "local_type": r["local_type"], "kind": r["kind"], "text": r["text"],
                }
                if r["meta"]:
                    rec["meta"] = r["meta"]
                jf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                md.append("## %s · %s" % (ew.fmt_time(r["time"]), sender))
                md.append("")
                md.append(r["text"] if r["text"] else "（空）")
                md.append("")
                md.append("---")
                md.append("")
            open(os.path.join(args.out, "chats", fn), "w", encoding="utf-8").write("\n".join(md).rstrip() + "\n")
            total += len(rows)
            kind_total.update(kinds)
            index_rows.append((name, u, kind_label, len(rows), fn, rows[0]["time"], rows[-1]["time"]))

    index_rows.sort(key=lambda x: -x[3])
    lines = ["# 微信导出索引（已覆盖 %d 个会话）" % len(index_rows), "",
             "共 %d 个会话 · %d 条消息 · 导出时间 %s" % (len(index_rows), total, time.strftime("%Y-%m-%d %H:%M")), "",
             "| 会话 | username | 类型 | 消息数 | 时间范围 |", "|---|---|---|---:|---|"]
    for name, u, kl, n, fn, t0, t1 in index_rows:
        lines.append("| [%s](chats/%s) | `%s` | %s | %d | %s ~ %s |" % (
            name.replace("|", "\\|"), fn, u, kl, n, ew.fmt_time(t0), ew.fmt_time(t1)))
    lines += ["", "消息类型分布：", ""]
    for k, v in kind_total.most_common():
        lines.append("- %s: %d" % (k, v))
    open(os.path.join(args.out, "index.md"), "w", encoding="utf-8").write("\n".join(lines) + "\n")

    sz = os.path.getsize(os.path.join(args.out, "messages.jsonl"))
    print("chats: %d | messages: %d | jsonl: %.1f MB" % (len(index_rows), total, sz / 1e6))
    print("kinds:", dict(kind_total.most_common()))
    print("out:", args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
