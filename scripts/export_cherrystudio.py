#!/usr/bin/env python3
"""把一个 Cherry Studio topic 导出成 Markdown（格式仿 Cherry Studio 自带导出）。

用法:
  export_cherrystudio.py <zip|解压目录> --topic <id 前缀> --out OUT.md [--thinking] [--list]
"""
import argparse
import sys
import tempfile
import types
import zipfile
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "vendor"))
for _m in ("brotli", "zstd"):
    sys.modules.setdefault(_m, types.ModuleType(_m))

from ccl_chromium_reader import ccl_chromium_indexeddb as idx  # noqa: E402

ROLE_LABEL = {"user": "🧑‍💻 User", "assistant": "🤖 Assistant"}


def _find_idb(base: Path):
    idb = base / "IndexedDB" / "file__0.indexeddb.leveldb"
    if not idb.exists():
        cands = list((base / "IndexedDB").glob("*indexeddb.leveldb"))
        if not cands:
            raise SystemExit(f"no IndexedDB leveldb under {base}")
        idb = cands[0]
    blob = base / "IndexedDB" / idb.name.replace(".leveldb", ".blob")
    return idb, (blob if blob.exists() else None)


def load(zip_or_dir: Path):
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
            target = next(db[did] for did in db.database_ids if db[did].name == "CherryStudio")
            skipped = [0]
            def bad(k, r):
                skipped[0] += 1

            topics = {}
            for r in target.get_object_store_by_name("topics").iterate_records(
                    live_only=True, bad_deserializer_data_handler=bad):
                v = r.value
                if not isinstance(v, dict):
                    continue
                tid = v.get("id")
                if tid not in topics or len(v.get("messages") or []) > len(topics[tid].get("messages") or []):
                    topics[tid] = v

            blocks = {}
            for r in target.get_object_store_by_name("message_blocks").iterate_records(
                    live_only=True, bad_deserializer_data_handler=bad):
                v = r.value
                if isinstance(v, dict) and v.get("id"):
                    blocks[v["id"]] = v

            return topics, blocks, skipped[0]
        finally:
            db.close()
    finally:
        if tmp is not None:
            tmp.cleanup()


def msg_text(m, blocks, include_thinking=False):
    parts = []
    acc = []
    for bid in (m.get("blocks") or []):
        b = blocks.get(bid)
        if not b:
            continue
        t = b.get("type")
        c = b.get("content")
        if t == "main_text":
            parts.append(c if isinstance(c, str) else str(c))
        elif t == "thinking" and include_thinking:
            s = c if isinstance(c, str) else str(c)
            acc.append(s)
    txt = "\n\n".join(x for x in parts if x)
    if acc:
        th = "\n\n".join(acc)
        txt = f"<details><summary>💭 thinking</summary>\n\n{th}\n\n</details>\n\n" + txt
    return txt.strip()


def title_of(t, blocks):
    for m in t.get("messages") or []:
        if m.get("role") == "user":
            s = msg_text(m, blocks)
            line = next((ln.strip() for ln in s.splitlines() if ln.strip()), "")
            line = line.lstrip("#* ").strip()
            if line:
                return line[:40]
    return t.get("id", "untitled")


def _slug(title, n=20):
    s = "".join(ch for ch in title if ch.isalnum() or "\u4e00" <= ch <= "\u9fff")
    return s[:n]


def render(topic, blocks, include_thinking=False):
    msgs = topic.get("messages") or []
    out = [f"# {title_of(topic, blocks)}", ""]
    out.append(f"<!-- topic_id: {topic.get('id')} · messages: {len(msgs)} -->")
    out.append("")
    n = 0
    for m in msgs:
        txt = msg_text(m, blocks, include_thinking)
        if not txt:
            continue
        n += 1
        role = m.get("role", "?")
        out.append(f"## {ROLE_LABEL.get(role, role)}")
        out.append("")
        out.append(txt)
        out.append("")
        out.append("---")
        out.append("")
    return "\n".join(out).rstrip() + "\n", n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path")
    ap.add_argument("--topic", default=None, help="topic id 前缀")
    ap.add_argument("--out", default=None)
    ap.add_argument("--thinking", action="store_true")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--out-dir", default=None,
                    help="批量导出全部 topic 到此目录（含 index.md；会先清掉旧 *.md）")
    args = ap.parse_args()

    topics, blocks, skipped = load(Path(args.path).expanduser().resolve())

    if args.out_dir:
        outdir = Path(args.out_dir).expanduser().resolve()
        outdir.mkdir(parents=True, exist_ok=True)
        for f in outdir.glob("*.md"):
            f.unlink()
        rows = []
        for tid, t in topics.items():
            md, n = render(t, blocks, args.thinking)
            title = title_of(t, blocks)
            slug = _slug(title)
            name = f"{tid[:8]}_{slug}.md" if slug else f"{tid[:8]}.md"
            (outdir / name).write_text(md, encoding="utf-8")
            rows.append((n, name, title))
        rows.sort(key=lambda x: -x[0])
        lines = ["# Cherry Studio 对话导出索引", "", f"共 {len(rows)} 个 topic。", "",
                 "| 文件 | 消息数 | 标题 |", "| :--- | ---: | :--- |"]
        for n, name, title in rows:
            lines.append(f"| [{name}]({name}) | {n} | {title[:50]} |")
        (outdir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"exported {len(rows)} topics -> {outdir}")
        return 0

    if args.list or not args.topic:
        for tid, t in sorted(topics.items(), key=lambda kv: -len(kv[1].get("messages") or [])):
            print(f"{len(t.get('messages') or []):4}  {tid}  {title_of(t, blocks)[:50]}")
        if skipped:
            print(f"(skipped {skipped} unreadable records)", file=sys.stderr)
        return 0

    hits = [tid for tid in topics if tid.startswith(args.topic)]
    if not hits:
        print("topic not found", file=sys.stderr)
        return 1
    tid = hits[0]
    md, n = render(topics[tid], blocks, args.thinking)
    if args.out:
        Path(args.out).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).expanduser().resolve().write_text(md, encoding="utf-8")
        print(f"written: {args.out}  ({n} messages, {len(md)} chars)")
    else:
        sys.stdout.write(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
