#!/usr/bin/env python3
"""P5 embedding: 给 records.sqlite 里 kind='text' 的去重文本建向量索引（bge-m3 via Ollama）。

用法:
  embed.py [--min-len 8] [--batch 64] [--limit N] [--restart]

输出 model/vec/:
  items.jsonl  {"i": idx, "text": ...} （去重文本，顺序固定）
  vec.f16      float16 raw, shape (N, 1024)，已 L2 归一化；可断点续跑（按已写数量）
  meta.json    {"model","dim","count","min_len","built_at"}
"""
import os
import argparse
import json
import sqlite3
import struct
import sys
import time
import urllib.request
from pathlib import Path

ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
DB = ARCHIVE / "mid/records.sqlite"
VDIR = ARCHIVE / "model/vec"
DIM = 1024


def _cfg():
    try:
        return json.loads((ARCHIVE / "config.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


_c = _cfg()
MODEL = os.environ.get("ARCHIVE_EMBED_MODEL") or _c.get("embed_model") or "bge-m3"
OLLAMA = (os.environ.get("OLLAMA_URL") or _c.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/") + "/api/embed"


def embed_batch(texts):
    body = json.dumps({"model": MODEL, "input": texts}).encode()
    req = urllib.request.Request(OLLAMA, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read())
    return d["embeddings"]


def norm(v):
    s = sum(x * x for x in v) ** 0.5 or 1.0
    return [x / s for x in v]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-len", type=int, default=8)
    ap.add_argument("--batch", type=int, default=64)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--restart", action="store_true")
    ap.add_argument("--max-chars", type=int, default=400,
                    help="embed 时每条文本最多取前 N 字（长文截断；items 里仍存全文）")
    a = ap.parse_args()
    VDIR.mkdir(parents=True, exist_ok=True)
    items_p = VDIR / "items.jsonl"
    vec_p = VDIR / "vec.f16"
    meta_p = VDIR / "meta.json"

    if a.restart:
        for p in (items_p, vec_p, meta_p):
            if p.exists():
                p.unlink()

    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    db_texts = [r[0] for r in c.execute(
        "SELECT DISTINCT text FROM records WHERE kind='text' AND length(text)>=? ORDER BY text",
        (a.min_len,))]
    c.close()
    if not items_p.exists():
        texts = db_texts[:a.limit] if a.limit else db_texts
        with items_p.open("w", encoding="utf-8") as f:
            for i, t in enumerate(texts):
                f.write(json.dumps({"i": i, "text": t}, ensure_ascii=False) + "\n")
        print(f"items: {len(texts)}")
    else:
        # 增量：已有 items 顺序不动，新出现的 text 追加到末尾（向量也随之追加，索引不乱）
        items = [json.loads(l) for l in items_p.open(encoding="utf-8")]
        seen = {it["text"] for it in items}
        new = [t for t in db_texts if t not in seen]
        if a.limit:
            new = new[:a.limit]
        if new:
            with items_p.open("a", encoding="utf-8") as f:
                for j, t in enumerate(new):
                    f.write(json.dumps({"i": len(items) + j, "text": t}, ensure_ascii=False) + "\n")
            print(f"items: +{len(new)} new (total {len(items) + len(new)})")
        else:
            print(f"items: no new texts (total {len(items)})")

    texts = [json.loads(l)["text"] for l in items_p.open(encoding="utf-8")]
    n_total = len(texts)
    rec_size = DIM * 2  # float16
    done = (vec_p.stat().st_size // rec_size) if vec_p.exists() else 0
    print(f"total {n_total}, already {done}", flush=True)

    t0 = time.time()
    with vec_p.open("ab") as out:
        for i in range(done, n_total, a.batch):
            batch = [t[:a.max_chars] for t in texts[i:i + a.batch]]
            embs = embed_batch(batch)
            for e in embs:
                assert len(e) == DIM
                out.write(struct.pack("<%de" % DIM, *norm(e)))
            if (i // a.batch) % 20 == 0:
                sp = (i - done + len(batch)) / max(1e-6, time.time() - t0)
                print(f"  {i + len(batch)}/{n_total}  {sp:.0f}/s  eta {(n_total - i - len(batch)) / max(sp, 1e-6):.0f}s", flush=True)
    meta_p.write_text(json.dumps({"model": MODEL, "dim": DIM, "count": n_total,
                                  "min_len": a.min_len, "built_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                 ensure_ascii=False), encoding="utf-8")
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
