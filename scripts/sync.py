#!/usr/bin/env python3
"""对一个渠道做增量同步：只把 新增/变化 的文件放进新快照，未变的用 APFS clone 复用。

用法:
  sync.py <channel> --from PATH [--from PATH ...] [--method local-transcript]
          [--fidelity full] [--date YYYY-MM-DD] [--dry-run]

逻辑：
  - 以该渠道最新一份快照的 manifest 作为「上次状态」，逐文件比 sha256
  - 分类: new / appended / modified / unchanged / removed
  - 全部 unchanged => 不建快照，直接退出
  - 新快照里 unchanged 的文件 clonefile 到旧快照（CoW，不占盘）
  - 落盘后对拷贝出来的文件重新算 sha（防活文件在复制期间又被追加）
  - 快照先写临时目录、完成后原子改名；最新快照指针存 mid/sync_state/
  - 打印短报告；不涉及 LLM
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
RAW = ROOT / "raw"
STATE_DIR = ROOT / "mid" / "sync_state"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_prefix(p: Path, n: int) -> str:
    h = hashlib.sha256()
    left = n
    with p.open("rb") as f:
        while left > 0:
            b = f.read(min(1 << 20, left))
            if not b:
                break
            h.update(b)
            left -= len(b)
    return h.hexdigest()


def fingerprint(files) -> str:
    lines = "\n".join(f"{x['sha256']}  {x['path']}" for x in sorted(files, key=lambda x: x["path"]))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()[:16]


def clone_or_copy(src: Path, dst: Path) -> str:
    """APFS CoW 克隆；失败退回普通拷贝。返回实际方式。"""
    r = subprocess.run(["cp", "-c", str(src), str(dst)], capture_output=True)
    if r.returncode == 0:
        return "clone"
    shutil.copy2(src, dst)
    return "copy"


def collect_sources(srcs):
    """rel path -> source path（同 rel 冲突直接报错）"""
    out = {}
    for s in srcs:
        s = Path(s).expanduser().resolve()
        if not s.exists():
            print(f"not found: {s}", file=sys.stderr)
            sys.exit(1)
        if s.is_dir():
            for f in sorted(s.rglob("*")):
                if f.is_file() and not f.is_symlink() and f.name != ".DS_Store":
                    rel = f"{s.name}/{f.relative_to(s)}"
                    if rel in out:
                        print(f"duplicate rel path from two --from sources: {rel}", file=sys.stderr)
                        sys.exit(1)
                    out[rel] = f
        else:
            if s.name in out:
                print(f"duplicate rel path from two --from sources: {s.name}", file=sys.stderr)
                sys.exit(1)
            out[s.name] = s
    return out


def load_manifest(snap_dir: Path):
    m = json.loads((snap_dir / "manifest.json").read_text(encoding="utf-8"))
    return {f["path"]: f for f in m.get("files", [])}


def latest_snapshot(channel: str, channel_dir: Path):
    if not channel_dir.exists():
        return None, None, {}
    # 1) 优先用指针
    ptr = STATE_DIR / f"{channel}.txt"
    if ptr.exists():
        name = ptr.read_text(encoding="utf-8").strip()
        d = channel_dir / name
        if (d / "manifest.json").exists():
            return d, name, load_manifest(d)
    # 2) 退回到按 manifest mtime 最新的
    cands = sorted(channel_dir.glob("*/manifest.json"), key=lambda p: p.stat().st_mtime)
    if not cands:
        return None, None, {}
    d = cands[-1].parent
    return d, d.name, load_manifest(d)


def write_ptr(channel: str, snap_name: str):
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    p = STATE_DIR / f"{channel}.txt"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(snap_name + "\n", encoding="utf-8")
    os.replace(tmp, p)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("channel")
    ap.add_argument("--from", dest="srcs", action="append", required=True)
    ap.add_argument("--method", default="local-transcript")
    ap.add_argument("--fidelity", default="full", choices=["full", "partial"])
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--keep-history", action="store_true",
                    help="每次建新快照保留历史（默认：全量镜像来源只留一份当前快照，原地替换）")
    args = ap.parse_args()

    channel_dir = RAW / args.channel
    src_files = collect_sources(args.srcs)
    if not src_files:
        print("no source files")
        return 0

    prev_dir, prev_name, prev = latest_snapshot(args.channel, channel_dir)

    meta = {}
    for rel, p in src_files.items():
        st = p.stat()
        meta[rel] = {"path": p, "size": st.st_size, "sha256": sha256(p)}

    cls = {"new": [], "appended": [], "modified": [], "unchanged": [], "removed": []}
    for rel, m in meta.items():
        old = prev.get(rel)
        if old is None:
            cls["new"].append(rel)
        elif old["sha256"] == m["sha256"]:
            cls["unchanged"].append(rel)
        else:
            if m["size"] > old["size"] and sha256_prefix(m["path"], old["size"]) == old["sha256"]:
                cls["appended"].append(rel)
            else:
                cls["modified"].append(rel)
    for rel in prev:
        if rel not in meta:
            cls["removed"].append(rel)

    changed = len(cls["new"]) + len(cls["appended"]) + len(cls["modified"])
    print(f"channel   : {args.channel}")
    print(f"prev      : {prev_name or '(none)'}")
    print(f"source    : {len(src_files)} files, {sum(m['size'] for m in meta.values())} bytes")
    print(f"diff      : new {len(cls['new'])} · appended {len(cls['appended'])} · modified {len(cls['modified'])} · unchanged {len(cls['unchanged'])} · removed {len(cls['removed'])}")
    for k in ("new", "appended", "modified"):
        for rel in cls[k][:10]:
            print(f"  {k:<8} {rel}")
        if len(cls[k]) > 10:
            print(f"  {k:<8} ... (+{len(cls[k]) - 10})")

    if changed == 0 and not cls["removed"]:
        print("nothing changed — no snapshot created")
        return 0

    if not args.keep_history and prev_dir is not None:
        snap = prev_dir                      # 原地更新同一份快照
    else:
        base = f"{args.date}_{args.method}"
        snap = channel_dir / base
        n = 1
        while snap.exists():
            n += 1
            snap = channel_dir / f"{base}_{n}"

    if args.dry_run:
        print(f"would {'update' if snap.exists() else 'create'}: {snap.relative_to(ROOT)}")
        return 0

    # 先在临时目录里搭好，完成后原子改名
    tmp = channel_dir / f".tmp-{snap.name}-{os.getpid()}"
    tmp.mkdir(parents=True)
    raced = []
    try:
        for rel, m in meta.items():
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            if rel in cls["unchanged"] and prev_dir and (prev_dir / rel).exists():
                clone_or_copy(prev_dir / rel, dst)
            else:
                shutil.copy2(m["path"], dst)
                actual = sha256(dst)
                if actual != m["sha256"]:
                    raced.append(rel)
                    m["sha256"] = actual
                    m["size"] = dst.stat().st_size

        files = [{"path": rel, "sha256": m["sha256"], "size": m["size"]} for rel, m in sorted(meta.items())]
        manifest = {
            "snapshot_id": f"{args.channel}/{snap.name}",
            "channel": args.channel,
            "export_method": args.method,
            "fidelity": args.fidelity,
            "acquired_at": args.date,
            "fingerprint": fingerprint(files),
            "base_snapshot": prev_name if (prev_name and snap.name != prev_name) else None,
            "sync": {k: len(v) for k, v in cls.items()},
            "files": files,
        }
        (tmp / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        if snap.exists():                     # 原地替换：旧 -> old，新 tmp -> 原名，再删旧
            old = channel_dir / f".old-{snap.name}-{os.getpid()}"
            os.rename(snap, old)
            os.rename(tmp, snap)
            shutil.rmtree(old, ignore_errors=True)
        else:
            os.rename(tmp, snap)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise

    write_ptr(args.channel, snap.name)
    print(f"snapshot  : {snap.relative_to(ROOT)}")
    print(f"fp        : {manifest['fingerprint']}")
    if raced:
        print(f"raced     : {len(raced)} file(s) changed while copying (hash taken from snapshot copy)")
        for rel in raced[:10]:
            print(f"  raced    {rel}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
