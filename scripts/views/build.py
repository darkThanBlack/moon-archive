#!/usr/bin/env python3
"""build mid/records.sqlite from archive/mid (+ raw where already readable).

用法:
  python3 scripts/views/build.py [--force]

- 输入（显式列出，避免把 preview / index 当数据）：
    mid/wechat/export/messages.jsonl
    mid/claude-code/*.md            (不含 index.md)
    mid/cherry-studio/*.md          (不含 index.md)
    raw/dish-rd/*/*.md              (raw 里本身就是可读 md)
- 指纹（输入文件的 sha256）没变就直接退出；变了就全量重建（临时文件 → 原子替换）。
- 产物: mid/records.sqlite, mid/build_meta.json
"""
import argparse
import hashlib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_REPO = HERE.parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from archive_mcp import textseg  # noqa: E402

ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
MID = ARCHIVE / "mid"
RAW = ARCHIVE / "raw"
DB = MID / "records.sqlite"
META = MID / "build_meta.json"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def channel_inputs():
    cc = sorted(p for p in (MID / "claude-code").glob("*.md") if p.name != "index.md")
    cs = sorted(p for p in (MID / "cherry-studio").glob("*.md") if p.name != "index.md")
    return {
        "wechat": [MID / "wechat/export/messages.jsonl"],
        "claude-code": cc,
        "cherry-studio": cs,
        "dish-rd": sorted(RAW.glob("dish-rd/*/*.md")),
    }


# ---------------- readers: 产出 dict 记录 ----------------

_HTML_COMMENT = re.compile(r"\s*<!--.*?-->\s*", re.S)


def _wechat_extra(kind, m):
    """把消息的 meta 里可搜索的文字附加进去（表情说明、链接标题、引用内容…）。"""
    if not isinstance(m, dict):
        return ""
    parts = []
    if kind == "sticker":
        if m.get("caption"):
            parts.append(str(m["caption"]))
        if m.get("package"):
            parts.append(str(m["package"]))
        ocr = m.get("ocr") or []
        if ocr:
            parts.append(" ".join(str(x) for x in ocr if x)[:100])
    elif kind == "quote":
        q = m.get("quote") or {}
        if isinstance(q, dict) and q.get("content"):
            parts.append(str(q["content"]))
        if m.get("title"):
            parts.append(str(m["title"]))
    elif kind in ("link", "miniprogram", "file", "chatrecord"):
        for k in ("title", "des"):
            if m.get(k):
                parts.append(str(m[k]))
    elif kind == "location":
        for k in ("label", "poiname"):
            if m.get(k):
                parts.append(str(m[k]))
    elif kind == "card":
        if m.get("nickname"):
            parts.append(str(m["nickname"]))
    return " ".join(p for p in parts if p)


def read_wechat(paths):
    for p in paths:
        src = str(p.relative_to(ARCHIVE))
        with p.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                d = json.loads(line)
                kind = d.get("kind") or "unknown"
                text = _HTML_COMMENT.sub(" ", d.get("text") or "").strip()
                extra = _wechat_extra(kind, d.get("meta"))
                if extra:
                    text = (text + " " + extra).strip() if text else extra
                uid = d.get("server_id") or f"{d.get('chat')}:{d.get('local_id')}:{d.get('time')}"
                yield {
                    "uid": f"wechat:{uid}",
                    "channel": "wechat", "src": src,
                    "ts": d.get("time"), "time_iso": d.get("time_iso"),
                    "conv": d.get("chat"), "conv_name": d.get("chat_name"),
                    "conv_kind": d.get("chat_kind"),
                    "sender": d.get("sender"), "sender_name": d.get("sender_name"),
                    "is_me": 1 if d.get("from_me") else 0,
                    "kind": kind,
                    "text": text,
                    "meta": json.dumps({"chat_kind": d.get("chat_kind"),
                                        "local_type": d.get("local_type"),
                                        "local_id": d.get("local_id")}, ensure_ascii=False),
                }


_HEAD = re.compile(r"^##\s+(🧑‍💻\s*User|🤖\s*Assistant)\s*$", re.M)
_COMMENT = re.compile(r"<!--(.+?)-->", re.S)


def _meta_field(comment: str, name: str):
    m = re.search(rf"{name}:\s*([^·]+)", comment or "")
    return m.group(1).strip() if m else None


def read_transcript_md(channel, paths):
    for p in paths:
        raw = p.read_text(encoding="utf-8", errors="replace")
        lines = raw.splitlines()
        title = lines[0].lstrip("# ").strip() if lines else p.stem
        cm = _COMMENT.search(raw)
        comment = cm.group(1) if cm else ""
        conv = _meta_field(comment, "session_id") or _meta_field(comment, "topic_id") or p.stem
        project = _meta_field(comment, "project")
        src = str(p.relative_to(ARCHIVE))

        ms = list(_HEAD.finditer(raw))
        for i, m in enumerate(ms):
            start = m.end()
            end = ms[i + 1].start() if i + 1 < len(ms) else len(raw)
            body = raw[start:end].strip()
            if body.endswith("---"):
                body = body[:-3].rstrip()
            if not body:
                continue
            is_user = "User" in m.group(1)
            yield {
                "uid": f"{channel}:{p.name}:{i}",
                "channel": channel, "src": src,
                "ts": None, "time_iso": None,
                "conv": conv, "conv_name": title,
                "conv_kind": "session" if channel == "claude-code" else "topic",
                "sender": "me" if is_user else "assistant",
                "sender_name": "我" if is_user else "assistant",
                "is_me": 1 if is_user else 0,
                "kind": "text",
                "text": body,
                "meta": json.dumps({"project": project}, ensure_ascii=False) if project else None,
            }


def read_doc_md(paths):
    for p in paths:
        raw = p.read_text(encoding="utf-8", errors="replace")
        lines = raw.splitlines()
        title = lines[0].lstrip("# ").strip() if lines else p.stem
        src = str(p.relative_to(ARCHIVE))
        rel = str(p.relative_to(RAW / "dish-rd"))
        parts = re.split(r"(?=^## )", raw, flags=re.M)
        for i, part in enumerate(parts):
            part = part.strip()
            if not part:
                continue
            yield {
                "uid": f"dish-rd:{rel}:{i}",
                "channel": "dish-rd", "src": src,
                "ts": None, "time_iso": None,
                "conv": "dish-rd", "conv_name": title,
                "conv_kind": "doc",
                "sender": "me", "sender_name": "我",
                "is_me": 1, "kind": "doc",
                "text": part,
                "meta": None,
            }


READERS = {
    "wechat": read_wechat,
    "claude-code": lambda ps: read_transcript_md("claude-code", ps),
    "cherry-studio": lambda ps: read_transcript_md("cherry-studio", ps),
    "dish-rd": read_doc_md,
}


# ---------------- build ----------------

SCHEMA = """
CREATE TABLE records (
  id INTEGER PRIMARY KEY,
  uid TEXT,
  channel TEXT NOT NULL,
  src TEXT NOT NULL,
  ts INTEGER,
  time_iso TEXT,
  conv TEXT,
  conv_name TEXT,
  conv_kind TEXT,
  sender TEXT,
  sender_name TEXT,
  is_me INTEGER NOT NULL DEFAULT 0,
  kind TEXT,
  text TEXT NOT NULL,
  text_seg TEXT NOT NULL,
  meta TEXT
);
CREATE INDEX idx_records_uid ON records(uid);
CREATE INDEX idx_records_channel ON records(channel);
CREATE INDEX idx_records_conv ON records(conv);
CREATE INDEX idx_records_convidx ON records(conv_kind);
CREATE INDEX idx_records_ts ON records(ts);
CREATE INDEX idx_records_text ON records(text);
CREATE VIRTUAL TABLE records_fts USING fts5(
  text_seg, content='records', content_rowid='id', tokenize='unicode61'
);
"""


def fingerprint(inputs):
    out = {}
    for ch, paths in inputs.items():
        for p in paths:
            if not p.exists():
                continue
            out[str(p.relative_to(ARCHIVE))] = {
                "channel": ch, "size": p.stat().st_size, "sha256": sha256(p)}
    return out


def build(inputs, fp, force=False):
    MID.mkdir(parents=True, exist_ok=True)
    if not force and META.exists():
        old = json.loads(META.read_text(encoding="utf-8"))
        old_in = {k: v.get("sha256") for k, v in old.get("inputs", {}).items()}
        cur_in = {k: v["sha256"] for k, v in fp.items()}
        if old_in == cur_in and DB.exists():
            print("up to date: inputs unchanged, sqlite kept")
            return False

    tmp = MID / "records.sqlite.tmp"
    if tmp.exists():
        tmp.unlink()
    conn = sqlite3.connect(tmp)
    conn.executescript("PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;" + SCHEMA)

    counts = {}
    t0 = time.time()
    rid = 0
    for ch, paths in inputs.items():
        reader = READERS[ch]
        n = 0
        batch, fbatch = [], []

        def flush():
            nonlocal batch, fbatch
            if batch:
                conn.executemany(
                    "INSERT INTO records(id,uid,channel,src,ts,time_iso,conv,conv_name,conv_kind,sender,sender_name,is_me,kind,text,text_seg,meta) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", batch)
                conn.executemany("INSERT INTO records_fts(rowid, text_seg) VALUES(?,?)", fbatch)
                batch, fbatch = [], []

        for rec in reader(paths):
            rid += 1
            seg = textseg.segment(rec["text"])
            batch.append((rid, rec.get("uid"), rec["channel"], rec["src"], rec["ts"], rec["time_iso"], rec["conv"],
                          rec["conv_name"], rec.get("conv_kind"), rec["sender"], rec["sender_name"],
                          rec["is_me"], rec["kind"], rec["text"], seg, rec["meta"]))
            fbatch.append((rid, seg))
            n += 1
            if len(batch) >= 2000:
                flush()
        flush()
        counts[ch] = n
        print(f"  {ch:<14} {n:>7} records")

    conn.commit()
    conn.close()
    os.replace(tmp, DB)

    meta = {
        "built_at": datetime.now().isoformat(timespec="seconds"),
        "took_sec": round(time.time() - t0, 1),
        "total": sum(counts.values()),
        "counts": counts,
        "inputs": fp,
    }
    mt = META.with_suffix(".json.tmp")
    mt.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(mt, META)
    print(f"built: {DB.relative_to(ARCHIVE)}  total {meta['total']} records  ({meta['took_sec']}s)")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    inputs = channel_inputs()
    fp = fingerprint(inputs)
    for ch, paths in inputs.items():
        missing = [str(p) for p in paths if not p.exists()]
        if missing:
            print(f"missing input(s) for {ch}: {missing[:3]}", file=sys.stderr)
    build(inputs, fp, force=args.force)


if __name__ == "__main__":
    main()
