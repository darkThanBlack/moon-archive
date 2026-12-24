#!/usr/bin/env python3
"""把投递物归档进 raw/<channel>/<date>_<method>/ 并写 manifest。

用法:
  ingest.py <channel> [--method manual] [--date YYYY-MM-DD] [--fidelity partial]
            [--from PATH] [--tag TAG]

--from 指定路径（文件或目录）复制进 raw/<channel>/<date>_<method>/，不动源文件。
"""
import os
import argparse
import hashlib
import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
RAW = ROOT / "raw"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_fp(files) -> str:
    lines = "\n".join(f"{x['sha256']}  {x['path']}" for x in sorted(files, key=lambda x: x["path"]))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()[:16]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("channel", help="渠道名，如 wechat / imessage / mail / dish-rd")
    ap.add_argument("--method", default="manual", help="导出方式: manual / export / api / db ...")
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--fidelity", default="partial", choices=["full", "partial"])
    ap.add_argument("--from", dest="src", required=True, help="file or dir; copied into raw snapshot")
    ap.add_argument("--tag", default="", help="optional suffix for snapshot dir")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    src = Path(args.src).expanduser().resolve()
    if not src.exists():
        print(f"not found: {src}", file=sys.stderr)
        return 1
    items = [src]

    channel_dir = RAW / args.channel
    base = f"{args.date}_{args.method}" + (f"_{args.tag}" if args.tag else "")
    snap = channel_dir / base
    n = 1
    while snap.exists():
        n += 1
        snap = channel_dir / f"{base}_{n}"

    if args.dry_run:
        for it in items:
            print(f"would ingest: {it} -> {snap / it.name}")
        return 0

    channel_dir.mkdir(parents=True, exist_ok=True)
    snap.mkdir(parents=True)

    for it in items:
        dst = snap / it.name
        if it.is_dir():
            shutil.copytree(it, dst)
        else:
            shutil.copy2(it, dst)

    files = []
    for f in sorted(snap.rglob("*")):
        if f.is_file() and f.name != ".DS_Store":
            files.append({"path": str(f.relative_to(snap)), "sha256": sha256(f), "size": f.stat().st_size})

    fp = snapshot_fp(files)
    dup_of = None
    for m in sorted(channel_dir.glob("*/manifest.json")):
        if m.parent == snap:
            continue
        try:
            d = json.loads(m.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("fingerprint") == fp:
            dup_of = m.parent.name
            break

    manifest = {
        "snapshot_id": f"{args.channel}/{snap.name}",
        "channel": args.channel,
        "export_method": args.method,
        "fidelity": args.fidelity,
        "acquired_at": args.date,
        "fingerprint": fp,
        "files": files,
    }
    (snap / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    total = sum(x["size"] for x in files)
    print(f"snapshot : {snap.relative_to(ROOT)}")
    print(f"files    : {len(files)} ({total} bytes)")
    print(f"fp       : {fp}")
    print(f"new      : {0 if dup_of else len(files)}")
    print(f"duplicate: {dup_of or 0}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
