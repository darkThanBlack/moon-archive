"""语义检索（P5）：query → bge-m3 向量（Ollama）→ 与 model/vec 的向量点积。

需要 numpy（用本仓 .venv/bin/python 跑）。
用法: python -m archive_mcp.semantic "查询" [--limit 10] [--channel wechat] [--me] [--json]
"""
import argparse
import json
import os
import sqlite3
import urllib.request

import numpy as np

from . import root

MODEL = "bge-m3"
DIM = 1024


def _conf():
    """(base_url, model)：环境变量 > <数据根>/config.json > 默认。"""
    cfg = {}
    try:
        cfg = json.loads((root.archive_root() / "config.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    url = (os.environ.get("OLLAMA_URL") or cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
    model = os.environ.get("ARCHIVE_EMBED_MODEL") or cfg.get("embed_model") or "bge-m3"
    return url, model

_cache = {}


def _load():
    key = str(root.vec_dir())
    if key not in _cache:
        vdir = root.vec_dir()
        items = [json.loads(l)["text"] for l in (vdir / "items.jsonl").open(encoding="utf-8")]
        vec = np.fromfile(vdir / "vec.f16", dtype=np.float16).reshape(-1, DIM)
        _cache[key] = (items, vec)
    return _cache[key]


def embed_query(q: str) -> np.ndarray:
    base, model = _conf()
    body = json.dumps({"model": model, "input": q}).encode()
    req = urllib.request.Request(base + "/api/embed", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        v = json.loads(r.read())["embeddings"][0]
    a = np.asarray(v, dtype=np.float32)
    a /= (np.linalg.norm(a) or 1.0)
    return a


def search(q, limit=10, channel=None, me=False, conv_kind=None, kind=None, since=None,
           until=None, conv=None, conv_exact=None, conv_name=None, sort=None):
    from .query import _filters

    items, mat = _load()
    if mat.shape[0] != len(items):
        n = min(mat.shape[0], len(items))
        items, mat = items[:n], mat[:n]
    v = embed_query(q)
    n = mat.shape[0]
    scores = np.empty(n, dtype=np.float32)
    for i in range(0, n, 20000):
        blk = mat[i:i + 20000].astype(np.float32)
        scores[i:i + len(blk)] = blk @ v
    flt = {"channel": channel, "me": me, "conv": conv, "conv_exact": conv_exact,
           "conv_name": conv_name, "since": since, "until": until,
           "conv_kind": conv_kind, "kind": kind}
    where, params0 = _filters(flt)
    k = min(n, max(limit * 10, 200))
    if where:
        k = min(n, max(limit * 30, 4000))
    top = np.argpartition(-scores, k - 1)[:k]
    top = top[np.argsort(-scores[top])]

    conn = sqlite3.connect(f"file:{root.records_db()}?mode=ro", uri=True)
    out = []
    want = min(k, max(limit * 5, 200)) if sort == "time" else limit
    for idx in top:
        text = items[int(idx)]
        sql = ("SELECT r.id, r.channel, r.time_iso, r.conv, r.conv_name, r.conv_kind, "
               "r.sender, r.sender_name, r.is_me, r.kind, r.text FROM records r WHERE r.text = ?")
        row = conn.execute(sql + where + " LIMIT 1", (text, *params0)).fetchone()
        if not row:
            continue
        out.append({"score": float(scores[int(idx)]), "id": row[0], "channel": row[1],
                    "time_iso": row[2], "conv": row[3], "conv_name": row[4],
                    "conv_kind": row[5], "sender": row[6], "sender_name": row[7],
                    "is_me": row[8], "kind": row[9], "text": row[10]})
        if len(out) >= want:
            break
    conn.close()
    if sort == "time":
        out.sort(key=lambda r: r.get("time_iso") or "", reverse=True)
        out = out[:limit]
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--channel")
    ap.add_argument("--me", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    res = search(a.query, limit=a.limit, channel=a.channel, me=a.me)
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    for i, r in enumerate(res, 1):
        who = r.get("conv_name") or ""
        print(f"{i:>2}. [{r['score']:.3f}] {r['channel']} {r.get('time_iso') or ''} · {who} · "
              f"{'我' if r['is_me'] else r.get('sender_name') or ''}")
        print(f"    {str(r['text']).replace(chr(10), ' ')[:160]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
