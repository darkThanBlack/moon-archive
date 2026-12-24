#!/usr/bin/env python3
"""
find_keys_lldb.py - macOS 微信 4.1+/4.2.x 数据库密钥提取器 (lldb CCCrypt 断点方案)

背景
----
微信 4.x 的本地数据库是 SQLCipher 4 加密 (page 4096, reserve 80,
AES-256-CBC, HMAC-SHA512, raw-key)。每个 .db 有独立 32 字节密钥。

4.0 时代密钥以 `x'<64hex key><32hex salt>'` 字符串缓存在进程内存里,
可用内存扫描直接找 (见 wechat_key_scan.c)。4.1 起该字符串不再存在,
内存扫描在 4.2.1 上实测 0 命中 (11.9 GB 全内存扫完, 0 命中)。

本工具改用调试器方案: 微信解密每个数据库页面时, 最终会调用 macOS
CommonCrypto 的 CCCrypt / CCCryptorCreate / CCCryptorCreateWithMode
(AES-256-CBC), 密钥作为函数参数传入 (arm64 寄存器):

    CCCrypt(op, alg, options, key, keyLength, iv, ...)
        -> key = x3 (指针), keyLength = x4
    CCCryptorCreate(op, alg, options, key, keyLength, iv, ...)
        -> key = x3, keyLength = x4
    CCCryptorCreateWithMode(op, mode, alg, padding, iv, key, keyLength, ...)
        -> key = x5, keyLength = x6

断点回调读取 32 字节密钥, 用 SQLCipher 4 page-1 HMAC 校验它是哪个库的密钥,
实时写入 keys.json。

每个库独立密钥, 需要在微信里操作 (滚动聊天 / 打开会话 / 搜索 / 看朋友圈)
触发各库读写, 才能把密钥都抓出来。

前置条件
--------
- 微信已 ad-hoc 重签 (去掉 Hardened Runtime; 见 docs/wechat.md)
- 以同一用户身份运行 lldb (需要 target 有 get-task-allow, 或者以 root 运行)
- 微信正在运行且已登录

用法
----
1. 确保微信已登录并在运行:

       lldb -p $(pgrep -x WeChat) \\
           -o "command script import $PWD/scripts/wechat/find_keys_lldb.py" \\
           -o "process continue"

   (若 lldb 需要 root: 用 osascript ... with administrator privileges 包一层)

2. 在微信里操作 2-5 分钟: 滚动聊天记录、打开多个会话、搜索、看朋友圈。
3. 每抓到一个库的密钥会打印:
       [find_keys_lldb] KEY FOUND (n/26): message/message_0.db = <64hex>
4. 收集够了之后在 lldb 里 detach + quit。keys.json 已实时落盘。

环境变量 / 路径
---------------
- WECHAT_DB_DIR   db_storage 路径 (默认自动探测 xwechat_files/*/db_storage)
- WECHAT_KEYS_FILE 密钥输出文件 (默认 ~/dav/archive/raw/wechat/keys.json)

独立运行 (校验已有密钥文件):

    python3 find_keys_lldb.py --verify ~/dav/archive/raw/wechat/keys.json
"""

import argparse
import hashlib
import hmac as hmac_mod
import json
import os
import struct
import time

try:
    import lldb  # type: ignore
    _IN_LLDB = True
except ImportError:
    lldb = None  # type: ignore
    _IN_LLDB = False

PAGE_SZ = 4096
RESERVE_SZ = 80   # IV(16) + HMAC(64)
KEY_SZ = 32
SALT_SZ = 16
HMAC_SZ = 64

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT_KEYS_FILE = os.path.join(os.path.expanduser(os.environ.get("ARCHIVE_ROOT") or "~/dav/archive"), 'raw/wechat/keys.json')
_DEFAULT_XWECHAT_DIR = os.path.expanduser(os.environ.get("WECHAT_DB_DIR") or "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files")


def _db_dir():
    env = os.environ.get("WECHAT_DB_DIR", "").strip()
    if env:
        return env
    if os.path.isdir(_DEFAULT_XWECHAT_DIR):
        for acct in sorted(os.listdir(_DEFAULT_XWECHAT_DIR)):
            p = os.path.join(_DEFAULT_XWECHAT_DIR, acct, "db_storage")
            if os.path.isdir(p):
                return p
    return ""


def _keys_file():
    env = os.environ.get("WECHAT_KEYS_FILE", "").strip()
    return env or _DEFAULT_KEYS_FILE


def _collect_dbs(db_dir):
    """收集 db_dir 下所有加密数据库, 返回 {rel_path: page1_bytes}。"""
    dbs = {}
    for root, _dirs, files in os.walk(db_dir):
        for fn in sorted(files):
            if not fn.endswith(".db"):
                continue
            path = os.path.join(root, fn)
            try:
                with open(path, "rb") as fh:
                    page1 = fh.read(PAGE_SZ)
            except OSError:
                continue
            if len(page1) == PAGE_SZ and page1[:15] != b"SQLite format 3":
                rel = os.path.relpath(path, db_dir)
                dbs[rel] = page1
    return dbs


def derive_mac_key(enc_key, salt):
    mac_salt = bytes(b ^ 0x3A for b in salt)
    return hashlib.pbkdf2_hmac("sha512", enc_key, mac_salt, 2, dklen=KEY_SZ)


def verify_key(page1, enc_key):
    """SQLCipher 4 page-1 HMAC 校验: 返回 key 是否属于该库。"""
    salt = page1[:SALT_SZ]
    mac_key = derive_mac_key(enc_key, salt)
    p1_hmac_data = page1[SALT_SZ:PAGE_SZ - RESERVE_SZ + SALT_SZ]
    p1_stored = page1[PAGE_SZ - HMAC_SZ:PAGE_SZ]
    hm = hmac_mod.new(mac_key, p1_hmac_data, hashlib.sha512)
    hm.update(struct.pack("<I", 1))
    return hmac_mod.compare_digest(hm.digest(), p1_stored)


# =====================================================================
# lldb 运行时逻辑 (仅在 lldb 内执行)
# =====================================================================

_state = {}


def _save():
    st = _state
    out = st["out_path"]
    data = {}
    data["_meta"] = {
        "source": "find_keys_lldb",
        "db_dir": st["db_dir"],
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "found": len(st["key_map"]),
        "total_dbs": len(st["dbs"]),
    }
    for rel in sorted(st["key_map"]):
        key_hex = st["key_map"][rel]
        data[rel] = {"enc_key": key_hex,
                     "salt": st["dbs"][rel][:SALT_SZ].hex()}
    try:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        tmp = out + ".tmp"
        with open(tmp, "w") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(tmp, out)
        print("[find_keys_lldb] saved %d keys -> %s" % (len(st["key_map"]), out),
              flush=True)
    except OSError as e:
        print("[find_keys_lldb] save failed: %s" % e, flush=True)


def _grab(frame, key_reg, len_reg):
    """断点回调: 读取 key 指针/长度, HMAC 校验并记录。"""
    st = _state
    thread = frame.GetThread()
    process = thread.GetProcess()
    kreg = frame.FindRegister(key_reg)
    lreg = frame.FindRegister(len_reg)
    if not (kreg.IsValid() and lreg.IsValid()):
        return False
    key_ptr = kreg.GetValueAsUnsigned()
    key_len = lreg.GetValueAsUnsigned()
    if key_len != KEY_SZ or key_ptr == 0:
        return False
    err = lldb.SBError()
    data = process.ReadMemory(key_ptr, KEY_SZ, err)
    if not err.Success():
        return False
    key_hex = bytes(data).hex()
    if key_hex in st["seen"]:
        return False
    st["seen"].add(key_hex)
    st["attempts"] += 1

    new_found = 0
    for rel, page1 in st["dbs"].items():
        if rel in st["key_map"]:
            continue
        if verify_key(page1, data):
            st["key_map"][rel] = key_hex
            new_found += 1
            _save()
            print("[find_keys_lldb] KEY FOUND (%d/%d): %s = %s" % (
                len(st["key_map"]), len(st["dbs"]), rel, key_hex), flush=True)
    if not new_found and st["attempts"] % 500 == 0:
        print("[find_keys_lldb] ... tried %d keys, matched %d/%d dbs" % (
            st["attempts"], len(st["key_map"]), len(st["dbs"])), flush=True)

    if len(st["key_map"]) >= len(st["dbs"]):
        print("[find_keys_lldb] ALL KEYS FOUND! run 'detach' then 'quit' in lldb.",
              flush=True)
        for bp in st["bps"]:
            bp.SetEnabled(False)
    return False


def _cccrypt_cb(frame, bp_loc, dict_):
    return _grab(frame, "x3", "x4")


def _cccryptor_create_cb(frame, bp_loc, dict_):
    return _grab(frame, "x3", "x4")


def _cccryptor_create_with_mode_cb(frame, bp_loc, dict_):
    return _grab(frame, "x5", "x6")


def __lldb_init_module(debugger, internal_dict):
    global _state
    db_dir = _db_dir()
    if not db_dir or not os.path.isdir(db_dir):
        print("[find_keys_lldb] ERROR: cannot locate db_storage; "
              "set WECHAT_DB_DIR", flush=True)
        return
    dbs = _collect_dbs(db_dir)
    if not dbs:
        print("[find_keys_lldb] ERROR: no encrypted dbs under %s" % db_dir,
              flush=True)
        return
    out_path = _keys_file()

    key_map = {}
    if os.path.exists(out_path):
        try:
            with open(out_path) as f:
                old = json.load(f)
            for rel, info in old.items():
                if rel.startswith("_") or not isinstance(info, dict):
                    continue
                khex = info.get("enc_key", "")
                if rel in dbs and len(khex) == 64:
                    try:
                        if verify_key(dbs[rel], bytes.fromhex(khex)):
                            key_map[rel] = khex
                    except ValueError:
                        pass
        except (OSError, ValueError):
            pass

    _state = {
        "db_dir": db_dir,
        "dbs": dbs,
        "key_map": key_map,
        "seen": set(key_map.values()),
        "attempts": 0,
        "bps": [],
        "out_path": out_path,
    }

    target = debugger.GetSelectedTarget()
    for name, cb in (
        ("CCCrypt", "find_keys_lldb._cccrypt_cb"),
        ("CCCryptorCreate", "find_keys_lldb._cccryptor_create_cb"),
        ("CCCryptorCreateWithMode", "find_keys_lldb._cccryptor_create_with_mode_cb"),
    ):
        bp = target.BreakpointCreateByName(name)
        if bp.IsValid():
            bp.SetScriptCallbackFunction(cb)
            _state["bps"].append(bp)
            print("[find_keys_lldb] breakpoint on %s (%d locations)" % (
                name, bp.GetNumLocations()), flush=True)
        else:
            print("[find_keys_lldb] WARN: no breakpoint for %s" % name, flush=True)

    if key_map:
        _save()
    print("[find_keys_lldb] %d encrypted dbs, %d keys already known, output: %s" % (
        len(dbs), len(key_map), out_path), flush=True)
    print("[find_keys_lldb] TIP: use WeChat (scroll chats / open conversations / "
          "search) to trigger decryption of each db", flush=True)


# =====================================================================
# 独立运行: 用法 / 校验已有密钥
# =====================================================================

def _cli():
    ap = argparse.ArgumentParser(
        description="macOS WeChat 4.1+/4.2.x DB key extractor via lldb "
                    "CommonCrypto CCCrypt breakpoints (run inside lldb).")
    ap.add_argument("--verify", metavar="KEYS_JSON",
                    help="verify an existing keys json against dbs, then exit")
    ap.add_argument("--list-dbs", action="store_true",
                    help="list encrypted dbs under the detected db_storage")
    args = ap.parse_args()

    if args.verify:
        db_dir = _db_dir()
        dbs = _collect_dbs(db_dir)
        with open(args.verify) as f:
            keys = json.load(f)
        ok = fail = missing = 0
        for rel, page1 in sorted(dbs.items()):
            info = keys.get(rel)
            if not info:
                missing += 1
                continue
            khex = info["enc_key"] if isinstance(info, dict) else info
            if verify_key(page1, bytes.fromhex(khex)):
                ok += 1
            else:
                fail += 1
                print("BAD  %s" % rel)
        print("verify: %d ok, %d bad, %d no-key, %d total dbs" % (
            ok, fail, missing, len(dbs)))
        return

    if args.list_dbs:
        db_dir = _db_dir()
        dbs = _collect_dbs(db_dir)
        print("db_dir: %s (%d dbs)" % (db_dir, len(dbs)))
        for rel in sorted(dbs):
            print("  %-40s salt=%s" % (rel, dbs[rel][:SALT_SZ].hex()))
        return

    print(__doc__)


if __name__ == "__main__":
    _cli()
