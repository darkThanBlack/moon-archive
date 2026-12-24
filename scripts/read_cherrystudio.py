#!/usr/bin/env python3
"""读取 Cherry Studio 备份（zip 或已解压目录），打印统计；可 --json 导出完整对话。

用法:
  read_cherrystudio.py <zip 或解压目录> [--json OUT]

依赖 vendor/ 里的 ccl_chromium_reader + ccl_simplesnappy（读 Chromium IndexedDB）。
"""
import argparse
import json
import sys
import tempfile
import types
import zipfile
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "vendor"))
for _m in ("brotli", "zstd"):  # ccl 包的 __init__ 会 import 它们，但本路径用不到
    sys.modules.setdefault(_m, types.ModuleType(_m))

from ccl_chromium_reader import ccl_chromium_indexeddb as idx  # noqa: E402


def _find_idb(base: Path):
    idb = base / "IndexedDB" / "file__0.indexeddb.leveldb"
    if not idb.exists():
        cands = list((base / "IndexedDB").glob("*indexeddb.leveldb"))
        if not cands:
            raise SystemExit(f"no IndexedDB leveldb under {base}")
        idb = cands[0]
    blob = base / "IndexedDB" / idb.name.replace(".leveldb", ".blob")
    return idb, (blob if blob.exists() else None)


def read(zip_or_dir: Path):
    tmp = None
    try:
        if zip_or_dir.is_dir():
            base = zip_or_dir
        else:
            tmp = tempfile.TemporaryDirectory()
            with zipfile.ZipFile(zip_or_dir) as z:
                z.extractall(tmp.name)
            base = Path(tmp.name)

        idb_dir, blob_dir = _find_idb(base)
        db = idx.WrappedIndexDB(idb_dir, blob_dir)
        try:
            target = None
            for did in db.database_ids:
                cand = db[did]
                if cand.name == "CherryStudio":
                    target = cand
                    break
            if target is None:
                raise SystemExit("database 'CherryStudio' not found")

            stats = {"skipped": 0}
            def bad(k, r):
                stats["skipped"] += 1

            topics = [r.value for r in target.get_object_store_by_name("topics").iterate_records(
                bad_deserializer_data_handler=bad) if isinstance(r.value, dict)]
            blocks = [r.value for r in target.get_object_store_by_name("message_blocks").iterate_records(
                bad_deserializer_data_handler=bad) if isinstance(r.value, dict)]

            msg_count = sum(len(t.get("messages") or []) for t in topics)
            roles = Counter(m.get("role") for t in topics for m in (t.get("messages") or []))
            btypes = Counter(b.get("type") for b in blocks)

            print(f"topics       : {len(topics)}")
            print(f"messages     : {msg_count}  {dict(roles)}")
            print(f"message_blocks: {len(blocks)}  {dict(btypes)}")
            if stats["skipped"]:
                print(f"skipped recs : {stats['skipped']} (deserialize errors)")

            return {"topics": topics, "message_blocks": blocks}
        finally:
            db.close()
    finally:
        if tmp is not None:
            tmp.cleanup()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", help="Cherry Studio backup .zip 或已解压目录")
    ap.add_argument("--json", dest="out", default=None, help="导出完整 JSON 到此路径")
    args = ap.parse_args()

    data = read(Path(args.path).expanduser().resolve())
    if args.out:
        Path(args.out).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        print(f"written: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
