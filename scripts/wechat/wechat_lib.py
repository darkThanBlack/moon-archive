"""wechat_lib.py - WeChat 4.x 解密库读取公共库（zstd 解码、消息解析、WeChatData）。

被 export_wechat.py 使用。原 export_wechat_preview.py 的人工预览 CLI 已删除。
"""

import argparse
import csv
import ctypes
import ctypes.util
import hashlib
import html
import os
import re
import sqlite3
import sys
import time
import urllib.parse

# ---------------------------------------------------------------------------
# zstd (WCDB_CT_message_content = 4)
# ---------------------------------------------------------------------------

_zstd = None


def _init_zstd():
    global _zstd
    if _zstd is not None:
        return _zstd
    for cand in ("/opt/homebrew/lib/libzstd.dylib", "/usr/local/lib/libzstd.dylib",
                 ctypes.util.find_library("zstd")):
        if not cand:
            continue
        try:
            lib = ctypes.CDLL(cand)
            lib.ZSTD_getFrameContentSize.restype = ctypes.c_ulonglong
            lib.ZSTD_decompress.restype = ctypes.c_size_t
            lib.ZSTD_isError.restype = ctypes.c_uint
            lib.ZSTD_decompress.argtypes = [ctypes.c_char_p, ctypes.c_size_t,
                                             ctypes.c_char_p, ctypes.c_size_t]
            lib.ZSTD_getFrameContentSize.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
            _zstd = lib
            return lib
        except OSError:
            continue
    _zstd = False
    return False


def zstd_decompress(data):
    lib = _init_zstd()
    if not lib:
        return None
    n = lib.ZSTD_getFrameContentSize(data, len(data))
    if n >= 2 ** 63:          # unknown / error sentinel
        return None
    out = ctypes.create_string_buffer(max(n, 1))
    r = lib.ZSTD_decompress(out, n, data, len(data))
    if lib.ZSTD_isError(r):
        return None
    return out.raw[:r]


def decode_message_content(mc, ct):
    """message_content -> str.  CT=4 (or zstd magic) => zstd 解压. 否则按 UTF-8 文本."""
    if mc is None:
        return ""
    if isinstance(mc, str):
        return mc
    b = bytes(mc)
    if ct == 4 or b[:4] == b"\x28\xb5\x2f\xfd":
        d = zstd_decompress(b)
        return (d if d is not None else b).decode("utf-8", "replace")
    return b.decode("utf-8", "replace")


# ---------------------------------------------------------------------------
# SQLite helpers
# ---------------------------------------------------------------------------

def connect(path):
    uri = "file:%s?mode=ro&immutable=1" % urllib.parse.quote(os.path.abspath(path))
    return sqlite3.connect(uri, uri=True)


def fmt_time(ts):
    if not ts:
        return ""
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(int(ts)))
    except (ValueError, OSError):
        return str(ts)


# ---------------------------------------------------------------------------
# Message decoding
# ---------------------------------------------------------------------------

TEXT = 1
IMAGE = 3
VOICE = 34
CARD = 42
VIDEO = 43
STICKER = 47
LOCATION = 48
APPMSG = 49
SYSTEM = 10000

BASE_LABEL = {
    TEXT: "文本", IMAGE: "图片", VOICE: "语音", CARD: "名片", VIDEO: "视频",
    STICKER: "表情", LOCATION: "位置", APPMSG: "应用消息", SYSTEM: "系统消息",
}

# appmsg (base 49) subtype -> label
APPMSG_LABEL = {
    4: "链接(视频号)",
    5: "链接",
    6: "文件",
    19: "聊天记录",
    24: "聊天记录(合并)",
    33: "小程序",
    36: "小程序",
    53: "应用消息(53)",
    51: "不支持(51)",
    57: "引用",
    63: "视频号",
    1: "应用消息(1)",
    87: "群公告",
    2000: "应用消息(2000)",
    2001: "应用消息(2001)",
}


def _strip_sender_prefix(s):
    """部分行 message_content 会带 'wxid_xxx: <?xml ...' 前缀, 把前缀去掉。"""
    i = s.find("<")
    if 0 < i <= 80:
        pre = s[:i].strip()
        if pre.endswith(":") and " " not in pre:
            return s[i:]
    return s


def _xml_tag(s, tag, maxlen=120):
    m = re.search(r"<%s(?:\s[^>]*)?>(.*?)</%s>" % (tag, tag), s, re.S)
    if not m:
        return ""
    v = html.unescape(m.group(1)).strip()
    return re.sub(r"\s+", " ", v)[:maxlen]


def _xml_attr(s, name):
    m = re.search(r'\b%s\s*=\s*"([^"]*)"' % name, s)
    return html.unescape(m.group(1)) if m else ""


def render_message(local_type, content):
    """(local_type, decoded content str) -> (kind, display text)。

    kind 是粗粒度分类: text / image / sticker / file / link / video / voice /
    location / card / chatrecord / miniprogram / quote / system / app_other / unknown
    """
    base = local_type & 0xFFFFFFFF
    sub = local_type >> 32
    s = content or ""
    if base == TEXT:
        return "text", s.strip()
    s = _strip_sender_prefix(s)

    if base == IMAGE:
        return "image", "[图片]"
    if base == STICKER:
        ty = _xml_attr(s, "type")
        md5 = _xml_attr(s, "md5")
        label = "[表情]"
        if md5:
            return "sticker", "%s <!-- md5=%s type=%s -->" % (label, md5, ty)
        return "sticker", label
    if base == VOICE:
        ms = _xml_attr(s, "voicelength")
        try:
            secs = int(int(ms) / 1000 + 0.5)
            return "voice", "[语音 %d″]" % secs
        except (TypeError, ValueError):
            return "voice", "[语音]"
    if base == VIDEO:
        pl = _xml_attr(s, "playlength")
        try:
            return "video", "[视频 %d″]" % int(pl)
        except (TypeError, ValueError):
            return "video", "[视频]"
    if base == LOCATION:
        label = _xml_attr(s, "label") or _xml_attr(s, "poiname")
        return "location", ("[位置: %s]" % label) if label else "[位置]"
    if base == CARD:
        return "card", "[名片]"
    if base == SYSTEM:
        return "system", s.strip()
    if base == APPMSG:
        title = _xml_tag(s, "title")
        inner = _xml_tag(s, "type", 8) or str(sub)
        try:
            it = int(inner)
        except ValueError:
            it = sub
        if it == 5:
            return "link", "[链接: %s]" % (title or "(无标题)")
        if it == 6:
            return "file", "[文件: %s]" % (title or "(无文件名)")
        if it in (19, 24):
            return "chatrecord", "[聊天记录: %s]" % (title or "")
        if it in (33, 36):
            return "miniprogram", "[小程序: %s]" % (title or "")
        if it == 4:
            return "link", "[链接(视频号): %s]" % (title or "(无标题)")
        if it == 57:
            ref = _xml_tag(s, "content")
            quoted = ("《%s》" % ref) if ref else ""
            return "quote", "[引用: %s %s]" % (title or "", quoted)
        if it == 51:
            return "app_other", "[不支持的消息]"
        return "app_other", "[应用消息(%s): %s]" % (it, title or "")
    return "unknown", "[未解码消息 local_type=%d]" % local_type


# ---------------------------------------------------------------------------
# Data loading
# ---------------------------------------------------------------------------

def filter_chat_items(data, items, exclude_groups=False, only_chats=""):
    """按用户指定的范围过滤会话 (username / 显示名 子串匹配，逗号分隔)。"""
    pats = [x.strip().lower() for x in (only_chats or "").split(",") if x.strip()]
    out = []
    for it in items:
        u = it["username"]
        name = it.get("name") or data.display_name(u)
        if exclude_groups and data.kind_of(u) == "群聊":
            continue
        if pats and not any(p in u.lower() or p in name.lower() for p in pats):
            continue
        out.append(it)
    return out


class WeChatData:
    def __init__(self, src, me=None):
        self.src = src
        self.me = me or self._detect_me()
        self.session_db = os.path.join(src, "session", "session.db")
        self.contact_db = os.path.join(src, "contact", "contact.db")
        self.msg_dbs = []
        mdir = os.path.join(src, "message")
        if os.path.isdir(mdir):
            for f in sorted(os.listdir(mdir)):
                if re.match(r"message_\d+\.db$", f):
                    self.msg_dbs.append(os.path.join(mdir, f))
        self.contacts = {}   # username -> (remark, nick_name)
        self._load_contacts()

    def _detect_me(self):
        # account dir name looks like "<wxid>_<4 digits>"
        acct = os.path.basename(os.path.dirname(os.path.normpath(self.src)))
        m = re.match(r"^(wxid_[a-z0-9]+)_\d+$", acct)
        if m:
            return m.group(1)
        return None

    def _load_contacts(self):
        if not os.path.isfile(self.contact_db):
            return
        try:
            c = connect(self.contact_db)
            for u, remark, nick in c.execute(
                    "SELECT username, remark, nick_name FROM contact"):
                self.contacts[u] = (remark or "", nick or "")
            c.close()
        except sqlite3.Error as e:
            print("WARN contact.db: %s" % e, file=sys.stderr)

    def display_name(self, username):
        if username == "filehelper":
            return "文件传输助手"
        remark, nick = self.contacts.get(username, ("", ""))
        return remark or nick or username

    @staticmethod
    def kind_of(username):
        if username == "filehelper":
            return "文件传输助手"
        if username.endswith("@chatroom"):
            return "群聊"
        if username.startswith("gh_"):
            return "公众号"
        if username.endswith("@openim"):
            return "openim"
        if username.startswith("wxid_") or username.isalnum():
            return "私聊"
        return "其他"

    def sessions(self):
        """返回 session 列表 dict 列表 (带消息数, 来自已解密的 message_* 分表)。"""
        out = []
        if not os.path.isfile(self.session_db):
            return out
        c = connect(self.session_db)
        table_counts = self._msg_table_counts()
        for u, typ, summ, sts, lts, lmt, lmst in c.execute(
                "SELECT username, type, summary, sort_timestamp, last_timestamp, "
                "last_msg_type, last_msg_sub_type FROM SessionTable"):
            tbl = "Msg_" + hashlib.md5(u.encode("utf-8")).hexdigest()
            cnt = table_counts.get(tbl, 0)
            base = lmt & 0xFFFFFFFF if lmt else 0
            # SessionTable: last_msg_type 是 base type, 子类型在 last_msg_sub_type
            sub = lmst if base == APPMSG else 0
            lt_label = (APPMSG_LABEL.get(sub, "应用消息(%d)" % sub)
                        if base == APPMSG else BASE_LABEL.get(base, str(base)))
            out.append({
                "username": u,
                "name": self.display_name(u),
                "kind": self.kind_of(u),
                "count": cnt,
                "last_time": sts or lts or 0,
                "last_label": lt_label,
                "summary": (summ or "").replace("\n", " ")[:30],
            })
        c.close()
        out.sort(key=lambda r: (-r["count"], -r["last_time"]))
        return out

    def _msg_table_counts(self):
        counts = {}
        for dbp in self.msg_dbs:
            try:
                c = connect(dbp)
                tabs = [r[0] for r in c.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Msg\\_%' ESCAPE '\\'")]
                for t in tabs:
                    counts[t] = counts.get(t, 0) + c.execute(
                        'SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
                c.close()
            except sqlite3.Error as e:
                print("WARN %s: %s" % (dbp, e), file=sys.stderr)
        return counts

    def load_messages(self, username):
        """读取某会话在已解密分表中的全部消息, 按时间排序。

        返回 dict 列表: time, sender(username), from_me, local_type, kind, text
        """
        tbl = "Msg_" + hashlib.md5(username.encode("utf-8")).hexdigest()
        rows = []
        for dbp in self.msg_dbs:
            c = connect(dbp)
            if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                             (tbl,)).fetchone():
                c.close()
                continue
            n2i = {rowid: name for rowid, name in
                   c.execute("SELECT rowid, user_name FROM Name2Id")}
            for local_id, ltype, sender_id, ctime, mc, ct in c.execute(
                    'SELECT local_id, local_type, real_sender_id, create_time, '
                    'message_content, WCDB_CT_message_content FROM "%s"' % tbl):
                content = decode_message_content(mc, ct)
                kind, text = render_message(ltype, content)
                sender = n2i.get(sender_id, "")
                rows.append({
                    "time": ctime or 0,
                    "ts": ctime or 0,
                    "local_id": local_id,
                    "sender": sender,
                    "from_me": (sender == self.me),
                    "local_type": ltype,
                    "kind": kind,
                    "text": text,
                })
            c.close()
        rows.sort(key=lambda r: (r["time"] or 0, r["local_id"] or 0))
        return rows

    def sender_label(self, sender, chat_username):
        if sender == self.me:
            return "我"
        if sender == chat_username:
            return self.display_name(sender)
        name = self.display_name(sender)
        return name if name != sender else (sender or "?")
