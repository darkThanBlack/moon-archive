#!/usr/bin/env python3
"""wechat raw snapshot: copy db_storage + keys.json + 46 chats' attach + business/emoticon into raw/wechat/<date>_snapshot."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

XWECHAT = Path(os.environ.get("WECHAT_DB_DIR") or (Path.home() / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files"))
ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def clone(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["cp", "-c", "-R", str(src), str(dst)], capture_output=True)
    if r.returncode != 0:
        shutil.copytree(src, dst, dirs_exist_ok=False)


def _default_account() -> str:
    """xwechat_files 下唯一的账号目录（形如 wxid_xxx_1234）。"""
    try:
        cands = sorted(p.name for p in XWECHAT.iterdir()
                       if p.is_dir() and (p / "db_storage").is_dir())
    except OSError:
        cands = []
    return cands[0] if len(cands) == 1 else ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--account", default="", help="xwechat_files 下的账号目录名（默认自动检测唯一账号）")
    ap.add_argument("--list", default="", help="backup_list.json（默认取 raw/wechat 下已有的）")
    ap.add_argument("--keys", default="", help="keys.json（默认取 raw/wechat 下已有的）")
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    args = ap.parse_args()

    account = args.account or _default_account()
    if not account:
        sys.exit("需要 --account（xwechat_files 下没有或有多个账号目录）")
    src = XWECHAT / account
    snaps = sorted((ARCHIVE / "raw/wechat").glob("*_snapshot"), key=lambda p: p.stat().st_mtime)
    if not args.keys:
        cands = [ARCHIVE / "raw/wechat/keys.json"] + ([snaps[-1] / "keys.json"] if snaps else [])
        args.keys = next((str(c) for c in cands if c.exists()), "")
    if not args.list:
        cands = [ARCHIVE / "raw/wechat/backup_list.json"] + ([snaps[-1] / "backup_list.json"] if snaps else [])
        args.list = next((str(c) for c in cands if c.exists()), "")
    for nm, vv in (("keys", args.keys), ("list", args.list)):
        if not vv or not Path(vv).exists():
            sys.exit("缺少 %s.json（raw/wechat 下没有，请显式传 --%s）" % (nm, nm))
    snap = ARCHIVE / "raw/wechat" / f"{args.date}_snapshot"
    if snap.exists():
        sys.exit(f"exists: {snap}")

    snap.mkdir(parents=True)
    bl = json.load(open(args.list, encoding="utf-8"))
    chats = [it["username"] for it in bl["items"] if it.get("status") == "covered" and it.get("username")]

    # 1) core
    clone(src / "db_storage", snap / "db_storage")
    shutil.copy2(args.keys, snap / "keys.json")
    shutil.copy2(args.list, snap / "backup_list.json")

    # 2) attach dirs for the covered chats only
    (snap / "msg/attach").mkdir(parents=True)
    n_attach = 0
    for u in chats:
        h = hashlib.md5(u.encode()).hexdigest()
        d = src / "msg/attach" / h
        if d.is_dir():
            clone(d, snap / "msg/attach" / h)
            n_attach += 1

    # 3) emoticon cache
    if (src / "business/emoticon").is_dir():
        clone(src / "business/emoticon", snap / "business/emoticon")

    # 4) manifest
    files = []
    for p in sorted(snap.rglob("*")):
        if p.is_file() and p.name != "manifest.json":
            files.append({"path": str(p.relative_to(snap)), "size": p.stat().st_size, "sha256": sha256(p)})

    # key status per db (from keys.json salt match)
    keys = json.load(open(snap / "keys.json", encoding="utf-8"))
    db_status = {}
    for p in sorted((snap / "db_storage").rglob("*.db")):
        rel = str(p.relative_to(snap / "db_storage"))
        salt = p.read_bytes()[:16].hex()
        k = keys.get(rel)
        db_status[rel] = "ok" if (k and k.get("salt") == salt) else ("bad" if k else "no-key")

    manifest = {
        "snapshot_id": f"wechat/{snap.name}",
        "channel": "wechat",
        "method": "local-container-copy (APFS clone)",
        "acquired_at": args.date,
        "source": str(src),
        "scope": ["db_storage", "keys.json", "backup_list.json",
                  f"msg/attach ({n_attach}/{len(chats)} chats)", "business/emoticon"],
        "excluded": ["msg/video", "msg/file"],
        "counts": {"files": len(files), "bytes": sum(f["size"] for f in files),
                   "db_status": {s: sum(1 for v in db_status.values() if v == s) for s in ("ok", "bad", "no-key")}},
        "db_status": db_status,
        "files": files,
    }
    (snap / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    print(f"snapshot: {snap}")
    print(f"files: {len(files)}  bytes: {manifest['counts']['bytes']/1e6:.0f} MB  attach dirs: {n_attach}")
    print("db_status:", manifest["counts"]["db_status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
