#!/usr/bin/env python3
"""P4 知识/观点抽取：候选 → 分块 → claude -p 抽取 → assertions.jsonl

中间层（mid/knowledge/）：candidates.jsonl + chunks/（纯代码）
模型层（model/knowledge/）：out/*.json + processed.json + assertions.jsonl（Claude 抽取产物）

用法:
  knowledge.py candidates   # 生成 mid/knowledge/candidates.jsonl + chunks/
  knowledge.py extract [--limit N] [--workers 3]
  knowledge.py stats
"""
import os
import argparse
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
DB = ARCHIVE / "mid/records.sqlite"
MK = ARCHIVE / "mid/knowledge"          # 中间层：candidates + chunks（纯代码可重建）
KDIR = ARCHIVE / "model/knowledge"       # 模型层：out + processed + assertions（昂贵产物）
PROMPT = (HERE / "prompts/p4_extract.md").read_text(encoding="utf-8")
CHUNK = 250
PROC_FILE = KDIR / "processed.json"   # 已抽过的 uid 账本（增量）


def _load_processed():
    if PROC_FILE.exists():
        try:
            return set(json.loads(PROC_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    s = set()  # 首次：从既有 chunks(mid)+out(model) 推出已处理过的 uid
    for cf in sorted((MK / "chunks").glob("chunk_*.jsonl")):
        if (KDIR / "out" / (cf.stem + ".json")).exists():
            for line in cf.open(encoding="utf-8"):
                s.add(json.loads(line)["uid"])
    return s


def _save_processed(s):
    KDIR.mkdir(parents=True, exist_ok=True)
    PROC_FILE.write_text(json.dumps(sorted(s), ensure_ascii=False), encoding="utf-8")


def cmd_candidates():
    MK.mkdir(parents=True, exist_ok=True)
    cdir = MK / "chunks"
    cdir.mkdir(exist_ok=True)
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    rows = c.execute("""
        SELECT uid, channel, conv_name, time_iso, text FROM records
        WHERE is_me=1 AND (kind='doc' OR (kind='text' AND (length(text)>=15 OR channel IN ('claude-code','cherry-studio'))))
        ORDER BY channel, uid
    """).fetchall()
    with (MK / "candidates.jsonl").open("w", encoding="utf-8") as f:
        for uid, ch, conv, t, text in rows:
            f.write(json.dumps({"uid": uid, "channel": ch, "conv_name": conv,
                                "time_iso": t, "text": text}, ensure_ascii=False) + "\n")
    for old in cdir.glob("chunk_*.jsonl"):
        old.unlink()
    for i in range(0, len(rows), CHUNK):
        with (cdir / f"chunk_{i // CHUNK:04d}.jsonl").open("w", encoding="utf-8") as f:
            for uid, ch, conv, t, text in rows[i:i + CHUNK]:
                f.write(json.dumps({"uid": uid, "channel": ch, "conv_name": conv,
                                    "time_iso": t, "text": text}, ensure_ascii=False) + "\n")
    print(f"candidates: {len(rows)} -> {len(list(cdir.glob('chunk_*.jsonl')))} chunks")


def _extract_one(chunk_path: Path, out_path: Path) -> tuple[str, int]:
    text = chunk_path.read_text(encoding="utf-8")
    try:
        r = subprocess.run(["claude", "-p", PROMPT], input=text, capture_output=True,
                           text=True, timeout=900)
        out = r.stdout.strip()
    except Exception as e:  # noqa: BLE001
        return str(e), 0
    out = re.sub(r"^```(?:json)?\s*|\s*```$", "", out.strip())
    try:
        arr = json.loads(out)
    except Exception:
        m = re.search(r"\[.*\]", out, re.S)
        if not m:
            return "no json", 0
        try:
            arr = json.loads(m.group(0))
        except Exception:
            return "bad json", 0
    if not isinstance(arr, list):
        return "not list", 0
    out_path.write_text(json.dumps(arr, ensure_ascii=False), encoding="utf-8")
    return "ok", len(arr)


def cmd_extract(limit=None, workers=3):
    """增量：只抽「candidates 里还没处理过的 uid」（账本 processed.json）。"""
    KDIR.mkdir(parents=True, exist_ok=True)
    odir = KDIR / "out"
    odir.mkdir(exist_ok=True)
    processed = _load_processed()
    cand = [json.loads(l) for l in (MK / "candidates.jsonl").open(encoding="utf-8")]
    todo = [c for c in cand if c["uid"] not in processed]
    if limit:
        todo = todo[:limit]
    if not todo:
        print("extract: no new candidates")
        _save_processed(processed)
        return

    tdir = KDIR / "todo"
    if tdir.exists():
        shutil.rmtree(tdir)
    tdir.mkdir(parents=True)
    stamp = time.strftime("%Y%m%d%H%M%S")
    cp = []
    for i in range(0, len(todo), CHUNK):
        p = tdir / f"todo_{stamp}_{i // CHUNK:04d}.jsonl"
        with p.open("w", encoding="utf-8") as f:
            for c in todo[i:i + CHUNK]:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        cp.append(p)
    print(f"extract: {len(todo)} new candidates -> {len(cp)} chunks (workers={workers})")
    done = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_extract_one, p, odir / (p.stem + ".json")): p for p in cp}
        for fut in futs:
            st, n = fut.result()
            done += 1
            if st == "ok":
                for line in futs[fut].open(encoding="utf-8"):
                    processed.add(json.loads(line)["uid"])
            if st != "ok" or done % 10 == 0 or done == len(cp):
                print(f"  [{done}/{len(cp)}] {futs[fut].name}: {st} n={n}", flush=True)
    _save_processed(processed)


def cmd_stats():
    KDIR.mkdir(parents=True, exist_ok=True)
    odir = KDIR / "out"
    cand = {}
    cp = MK / "candidates.jsonl"
    if cp.exists():
        for line in cp.open(encoding="utf-8"):
            d = json.loads(line)
            cand[d["uid"]] = d
    for p in sorted((MK / "chunks").glob("chunk_*.jsonl")):
        for line in p.open(encoding="utf-8"):
            d = json.loads(line)
            cand.setdefault(d["uid"], d)
    seen = set()
    assertions = []
    for p in sorted(odir.glob("*.json")):
        try:
            arr = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        for a in arr:
            uid = a.get("uid")
            if uid not in cand:
                continue
            q = (a.get("quote") or "").strip()
            if q and q not in cand[uid]["text"]:
                continue   # quote 必须原样存在于原文
            key = (uid, a.get("kind"), (a.get("text") or "").strip(), q)
            if key in seen:
                continue   # 增量重抽去重
            seen.add(key)
            rec = dict(a)
            rec["channel"] = cand[uid]["channel"]
            rec["conv_name"] = cand[uid]["conv_name"]
            rec["time_iso"] = cand[uid]["time_iso"]
            assertions.append(rec)
    from collections import Counter
    print("assertions:", len(assertions), "uuids with assertion:", len({a.get("uid") for a in assertions}))
    print("kinds:", Counter(a.get("kind") for a in assertions).most_common())
    print("channels:", Counter(a.get("channel") for a in assertions).most_common())
    with (KDIR / "assertions.jsonl").open("w", encoding="utf-8") as f:
        for a in assertions:
            f.write(json.dumps(a, ensure_ascii=False) + "\n")
    print("written:", KDIR / "assertions.jsonl")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["candidates", "extract", "stats"])
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=3)
    a = ap.parse_args()
    if a.cmd == "candidates":
        cmd_candidates()
    elif a.cmd == "extract":
        cmd_extract(a.limit, a.workers)
    else:
        cmd_stats()


if __name__ == "__main__":
    main()
