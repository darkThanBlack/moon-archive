#!/usr/bin/env python3
"""
decrypt_wechat_db.py - decrypt WeChat 4.x (macOS) SQLCipher databases

Cipher parameters (SQLCipher 4, raw-key mode):
  page size 4096, reserve 80 (IV 16 + HMAC-SHA512 64)
  AES-256-CBC; key 32 bytes used directly as the AES key
  mac_key = PBKDF2-HMAC-SHA512(enc_key, salt XOR 0x3a, 2, dklen=32)
  page 1 : [16B salt][AES-CBC ciphertext 4000B][IV 16B][HMAC 64B]
  page N : [AES-CBC ciphertext 4016B][IV 16B][HMAC 64B]
  HMAC-SHA512(mac_key, page[SALT:4032] || LE32(pgno))

Keys come from find_keys_lldb.py (or wechat_key_scan.c) -> keys.json:
  {"message/message_0.db": {"enc_key": "<64 hex>", "salt": "<32 hex>"}, ...}
  (entries whose key starts with "_" are metadata and ignored)

AES is done through macOS CommonCrypto (ctypes, no extra dependency);
if pycryptodome is importable it is used instead.

WAL (-wal) files are NOT applied: the decrypted db reflects the last
checkpoint of the main file.  Good enough for schema/browsing; stop
WeChat (or reopen) to force a checkpoint if you need the latest rows.

Usage:
  python3 decrypt_wechat_db.py --list-keys
  python3 decrypt_wechat_db.py --only message/message_0.db
  python3 decrypt_wechat_db.py                    # all dbs with a key
  python3 decrypt_wechat_db.py --out-dir /tmp/wechat_decrypted
"""

import argparse
import ctypes
import ctypes.util
import hashlib
import hmac as hmac_mod
import json
import os
import sqlite3
import struct
import sys
import urllib.parse

PAGE_SZ = 4096
RESERVE_SZ = 80
KEY_SZ = 32
SALT_SZ = 16
HMAC_SZ = 64
SQLITE_HDR = b"SQLite format 3\x00"

_ARCHIVE = os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive")
_DEFAULT_KEYS = os.path.join(_ARCHIVE, 'raw/wechat/keys.json')
_DEFAULT_XWECHAT = os.path.expanduser(os.environ.get("WECHAT_DB_DIR") or "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files")

# ---- AES-256-CBC (no padding) backend --------------------------------------

_cc = None


def _aes_cbc_decrypt_commoncrypto(key, iv, data):
    """AES-256-CBC decrypt len%16==0 data with no padding via CommonCrypto."""
    global _cc
    if _cc is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.CCCrypt.restype = ctypes.c_int32
        lib.CCCrypt.argtypes = [
            ctypes.c_uint32,  # op
            ctypes.c_uint32,  # alg
            ctypes.c_uint32,  # options
            ctypes.c_char_p, ctypes.c_size_t,   # key, keyLength
            ctypes.c_char_p,                    # iv
            ctypes.c_char_p, ctypes.c_size_t,   # dataIn, dataInLength
            ctypes.c_char_p, ctypes.c_size_t,   # dataOut, dataOutAvailable
            ctypes.POINTER(ctypes.c_size_t),    # dataOutMoved
        ]
        _cc = lib
    n = len(data)
    out = ctypes.create_string_buffer(n)
    moved = ctypes.c_size_t(0)
    rc = _cc.CCCrypt(
        1,                       # kCCDecrypt
        0,                       # kCCAlgorithmAES
        0,                       # CBC, no padding
        key, len(key),
        iv,
        data, n,
        out, n,
        ctypes.byref(moved),
    )
    if rc != 0 or moved.value != n:
        raise RuntimeError("CCCrypt failed rc=%d moved=%d/%d" % (rc, moved.value, n))
    return out.raw


def _aes_cbc_decrypt(key, iv, data):
    return _aes_cbc_decrypt_commoncrypto(key, iv, data)


# ---- SQLCipher 4 ------------------------------------------------------------

def derive_mac_key(enc_key, salt):
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)


def verify_page1(page1, enc_key):
    salt = page1[:SALT_SZ]
    mac_key = derive_mac_key(enc_key, salt)
    data = page1[SALT_SZ:PAGE_SZ - RESERVE_SZ + SALT_SZ]  # 16 .. 4032
    stored = page1[PAGE_SZ - HMAC_SZ:PAGE_SZ]
    hm = hmac_mod.new(mac_key, data, hashlib.sha512)
    hm.update(struct.pack("<I", 1))
    return hmac_mod.compare_digest(hm.digest(), stored)


def decrypt_page(enc_key, page, pgno):
    if pgno == 1:
        iv = page[PAGE_SZ - RESERVE_SZ:PAGE_SZ - RESERVE_SZ + 16]  # 4016..4032
        ct = page[SALT_SZ:PAGE_SZ - RESERVE_SZ]                   # 16..4016 (4000)
        pt = _aes_cbc_decrypt(enc_key, iv, ct)
        return SQLITE_HDR + pt + b"\x00" * RESERVE_SZ
    iv = page[PAGE_SZ - RESERVE_SZ:PAGE_SZ - RESERVE_SZ + 16]
    ct = page[:PAGE_SZ - RESERVE_SZ]                              # 0..4016
    pt = _aes_cbc_decrypt(enc_key, iv, ct)
    return pt + b"\x00" * RESERVE_SZ


def decrypt_database(db_path, out_path, enc_key):
    with open(db_path, "rb") as f:
        page1 = f.read(PAGE_SZ)
    if len(page1) != PAGE_SZ:
        raise RuntimeError("file too small: %s" % db_path)
    if not verify_page1(page1, enc_key):
        raise RuntimeError("page-1 HMAC check failed (wrong key?)")
    size = os.path.getsize(db_path)
    n_pages = (size + PAGE_SZ - 1) // PAGE_SZ
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(db_path, "rb") as fin, open(out_path, "wb") as fout:
        for pgno in range(1, n_pages + 1):
            page = fin.read(PAGE_SZ)
            if len(page) < PAGE_SZ:
                page = page + b"\x00" * (PAGE_SZ - len(page))
            out = decrypt_page(enc_key, page, pgno)
            if pgno == 1 and out[:16] != SQLITE_HDR:
                raise RuntimeError("bad page 1 header after decrypt")
            fout.write(out)
    return n_pages


# ---- helpers ----------------------------------------------------------------

def detect_db_dir():
    env = os.environ.get("WECHAT_DB_DIR", "").strip()
    if env:
        return env
    if os.path.isdir(_DEFAULT_XWECHAT):
        for acct in sorted(os.listdir(_DEFAULT_XWECHAT)):
            p = os.path.join(_DEFAULT_XWECHAT, acct, "db_storage")
            if os.path.isdir(p):
                return p
    return ""


def load_keys(path):
    with open(path) as f:
        keys = json.load(f)
    out = {}
    for rel, info in keys.items():
        if rel.startswith("_"):
            continue
        if isinstance(info, dict):
            khex = info.get("enc_key", "")
        else:
            khex = info
        try:
            out[rel.lstrip("/")] = bytes.fromhex(khex)
        except ValueError:
            pass
    return out


def open_and_inspect(path, limit=3):
    """Open decrypted db with sqlite3, return (tables, sample-structure)."""
    # Decrypted dbs keep the source's WAL journal mode flag in their header,
    # so a plain read-only open needs a -shm file; immutable=1 skips WAL/shm.
    uri = "file:%s?mode=ro&immutable=1" % urllib.parse.quote(os.path.abspath(path))
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        counts = {}
        for t in tables[:15]:
            try:
                counts[t] = conn.execute(
                    'SELECT COUNT(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0]
            except sqlite3.Error:
                counts[t] = None
        return tables, counts
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--keys", default=_DEFAULT_KEYS,
                    help="keys.json (default: %(default)s)")
    ap.add_argument("--db-dir", default="",
                    help="db_storage dir (default: auto-detect)")
    ap.add_argument("--out-dir", default=os.path.join(
        os.path.dirname(_DEFAULT_KEYS), "decrypted"),
        help="output dir (default: %(default)s)")
    ap.add_argument("--only", default="",
                    help="comma-separated rel paths (e.g. message/message_0.db)")
    ap.add_argument("--list-keys", action="store_true")
    args = ap.parse_args()

    keys = load_keys(args.keys)
    if args.list_keys:
        for rel in sorted(keys):
            print("%-40s key=%s..." % (rel, keys[rel].hex()[:8]))
        print("%d keys" % len(keys))
        return

    db_dir = args.db_dir or detect_db_dir()
    if not db_dir or not os.path.isdir(db_dir):
        sys.exit("cannot locate db_storage; pass --db-dir")

    only = [s.strip().lstrip("/") for s in args.only.split(",") if s.strip()]
    todo = []
    for rel in sorted(keys):
        if only and rel not in only:
            continue
        src = os.path.join(db_dir, rel)
        if os.path.isfile(src) and (not only or rel in only):
            todo.append(rel)
    if only:
        for rel in only:
            if rel not in keys:
                print("SKIP %s (no key in %s)" % (rel, args.keys))

    ok = bad = 0
    for rel in todo:
        src = os.path.join(db_dir, rel)
        dst = os.path.join(args.out_dir, rel)
        try:
            n = decrypt_database(src, dst, keys[rel])
        except Exception as e:  # noqa: BLE001
            bad += 1
            print("FAIL %s: %s" % (rel, e))
            continue
        ok += 1
        try:
            tables, counts = open_and_inspect(dst)
            print("OK   %-34s %5d pages  %3d tables  %s" % (
                rel, n, len(tables), ", ".join(tables[:8])))
        except sqlite3.Error as e:
            print("OK   %-34s %5d pages  (sqlite open failed: %s)" % (rel, n, e))
    print("decrypted %d, failed %d -> %s" % (ok, bad, args.out_dir))


if __name__ == "__main__":
    main()
