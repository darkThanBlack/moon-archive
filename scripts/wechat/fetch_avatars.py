#!/usr/bin/env python3
"""fetch_avatars.py — 下载/缓存微信联系人头像缩略图（一次即可，按 URL 变化更新）。

来源（按优先级）：
  1. mid/wechat/decrypted/head_image/head_image.db 里已有的图片 BLOB（免费，免联网）
  2. contact.db 的 small_head_url（140px 缩略图）→ 下载

输出：$ARCHIVE_ROOT/mid/wechat/avatars/
  <username>.<ext>   缩略图文件
  index.json         {username: {file, url_hash, src, fetched}}
"""
import argparse
import concurrent.futures as cf
import hashlib
import json
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("ARCHIVE_ROOT") or Path.home() / "dav/archive").expanduser()
WECHAT = ROOT / "mid/wechat"
DEC = WECHAT / "decrypted"
CONTACT_DB = DEC / "contact/contact.db"
HEAD_DB = DEC / "head_image/head_image.db"
OUT = WECHAT / "avatars"
INDEX = OUT / "index.json"


def _ext(data: bytes, ctype: str = "") -> str:
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if "png" in ctype:
        return ".png"
    return ""


def _safe(name: str) -> str:
    return "".join(c if (c.isalnum() or c in "_.@-") else "_" for c in name)[:120] or "unknown"


def _load_index() -> dict:
    try:
        return json.loads(INDEX.read_text(encoding="utf-8")).get("avatars", {})
    except Exception:
        return {}


def _save_index(av: dict) -> None:
    tmp = INDEX.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": 1, "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "avatars": av}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(INDEX)


def _blobs() -> dict:
    out = {}
    if not HEAD_DB.exists():
        return out
    try:
        conn = sqlite3.connect(f"file:{HEAD_DB}?mode=ro&immutable=1", uri=True)
        for u, b in conn.execute("SELECT username, image_buffer FROM head_image "
                                 "WHERE image_buffer IS NOT NULL"):
            if b:
                out[u] = b
        conn.close()
    except Exception as e:  # noqa: BLE001
        print("WARN head_image.db:", e, file=sys.stderr)
    return out


def _contacts() -> list:
    conn = sqlite3.connect(f"file:{CONTACT_DB}?mode=ro&immutable=1", uri=True)
    rows = conn.execute("SELECT username, small_head_url, big_head_url FROM contact").fetchall()
    conn.close()
    out = []
    for u, small, big in rows:
        if not u:
            continue
        url = (small or big or "").strip()
        if url:
            out.append((u, url))
    return out


def _download(url: str):
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=15) as r:
                data = r.read(2 * 1024 * 1024)
                return data, r.headers.get("Content-Type", "")
        except Exception as e:  # noqa: BLE001
            if attempt == 2:
                return None, str(e)
            time.sleep(0.6 * (attempt + 1))
    return None, "failed"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个（调试）")
    ap.add_argument("--force", action="store_true", help="忽略缓存全部重下")
    a = ap.parse_args()

    if not CONTACT_DB.exists():
        print(f"ERROR: 找不到 {CONTACT_DB}", file=sys.stderr)
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    idx = _load_index()
    blobs = _blobs()
    contacts = _contacts()
    if a.limit:
        contacts = contacts[:a.limit]

    todo, skip, seeded = [], 0, 0
    for u, url in contacts:
        uh = hashlib.sha1(url.encode()).hexdigest()
        old = idx.get(u)
        if not a.force and old and old.get("url_hash") == uh:
            f = OUT / old.get("file", "")
            if f.name and f.exists():
                skip += 1
                continue
        if u in blobs:
            data, ctype, src = blobs[u], "", "blob"
        else:
            data, ctype, src = None, "", "url"
        if data:
            ext = _ext(data, ctype)
            if ext:
                fn = _safe(u) + ext
                (OUT / fn).write_bytes(data)
                idx[u] = {"file": fn, "url_hash": uh, "src": "blob",
                          "fetched": time.strftime("%Y-%m-%d %H:%M:%S")}
                seeded += 1
                continue
        todo.append((u, url, uh))

    print(f"contacts={len(contacts)} skip={skip} blob={seeded} todo={len(todo)}", flush=True)

    if todo:
        probe, why = _download(todo[0][1])
        if not probe:
            print(f"WARN 网络不可用（{why}），跳过下载", flush=True)
            _save_index(idx)
            return 0

    def work(item):
        u, url, uh = item
        data, ctype = _download(url)
        if not data:
            return u, None, ctype
        ext = _ext(data, ctype)
        if not ext or len(data) < 64:
            return u, None, "not an image"
        fn = _safe(u) + ext
        tmp = OUT / (fn + ".part")
        tmp.write_bytes(data)
        tmp.replace(OUT / fn)
        return u, (fn, uh, ext), None

    ok = err = 0
    if todo:
        with cf.ThreadPoolExecutor(max_workers=max(1, a.workers)) as ex:
            for u, done, why in ex.map(work, todo):
                if done:
                    fn, uh, ext = done
                    old = idx.get(u)
                    if old and old.get("file") and old["file"] != fn:
                        try:
                            (OUT / old["file"]).unlink()
                        except Exception:
                            pass
                    idx[u] = {"file": fn, "url_hash": uh, "src": "url",
                              "fetched": time.strftime("%Y-%m-%d %H:%M:%S")}
                    ok += 1
                else:
                    err += 1
                    if err <= 10:
                        print(f"WARN {u}: {why}", flush=True)

    _save_index(idx)
    print(f"downloaded={ok} errors={err} index={len(idx)} -> {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
