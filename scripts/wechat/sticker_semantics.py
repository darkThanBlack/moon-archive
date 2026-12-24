#!/usr/bin/env python3
"""表情包可选增强（macOS Vision）：OCR + 图像分类，并把结果并回 messages.jsonl。

- 环境支持（macOS 且 swift 可用）→ 对 media/stickers/ 里新增的图片跑 sticker_vision.swift
  （它自己按 md5 增量跳过）。任何失败只记 WARN、跳过，不阻塞主流水线。
- 环境不支持 → 没有 OCR/视觉标签，仅合并已下载 sticker 的路径/caption/package。

Input:  mid/wechat/media/stickers/, media/sticker_semantics.jsonl, media/stickers_index.jsonl,
        mid/wechat/export/messages.jsonl
Output: mid/wechat/media/sticker_semantics.jsonl（可选）、messages.jsonl（原地原子重写）
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
HERE = Path(__file__).resolve().parent
SWIFT = HERE / "sticker_vision.swift"


def _load_jsonl(p: Path):
    out = []
    if p.exists():
        for line in p.open(encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:  # noqa: BLE001
                pass
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--media", default=str(ARCHIVE / "mid/wechat/media"))
    ap.add_argument("--messages", default=str(ARCHIVE / "mid/wechat/export/messages.jsonl"))
    ap.add_argument("--no-vision", action="store_true")
    a = ap.parse_args()
    media = Path(a.media)
    messages = Path(a.messages)
    stickers_dir = media / "stickers"
    sem_path = media / "sticker_semantics.jsonl"

    # 1) 可选：macOS Vision
    if not a.no_vision and stickers_dir.is_dir():
        imgs = [f for f in os.listdir(stickers_dir)
                if f.lower().endswith((".gif", ".jpg", ".jpeg", ".png"))]
        if imgs and sys.platform == "darwin" and shutil.which("swift") and SWIFT.exists():
            try:
                r = subprocess.run(["swift", str(SWIFT), str(stickers_dir), str(sem_path)],
                                   capture_output=True, text=True, timeout=7200)
                tail = (r.stdout or r.stderr or "").strip().splitlines()
                if tail:
                    print("sticker_vision:", tail[-1], flush=True)
                if r.returncode != 0:
                    print("WARN sticker_vision rc=%d（跳过 OCR）" % r.returncode, flush=True)
            except Exception as e:  # noqa: BLE001
                print("WARN sticker_vision 失败（跳过 OCR）：%s" % e, flush=True)
        else:
            print("sticker_vision: 环境不支持或无图片，跳过 OCR", flush=True)

    # 2) 合并进 messages.jsonl（纯本地、幂等）
    if not messages.exists():
        print("WARN messages.jsonl 不存在，跳过 merge", flush=True)
        return 0
    sem = {}
    for d in _load_jsonl(sem_path):
        md5 = d.get("md5")
        if md5:
            sem[md5] = d
    idx = {}
    for d in _load_jsonl(media / "stickers_index.jsonl"):
        md5 = d.get("md5")
        if md5:
            idx[md5] = d
    files = {}
    if stickers_dir.is_dir():
        for fn in os.listdir(stickers_dir):
            base, ext = os.path.splitext(fn)
            if ext.lower() in (".gif", ".jpg", ".jpeg", ".png"):
                files[base] = fn

    tmp = Path(str(messages) + ".tmp")
    n_st = n_sem = n_changed = 0
    with messages.open(encoding="utf-8") as fin, tmp.open("w", encoding="utf-8") as fout:
        for line in fin:
            line = line.rstrip("\n")
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:  # noqa: BLE001
                fout.write(line + "\n")
                continue
            if r.get("kind") == "sticker":
                meta = r.setdefault("meta", {})
                md5 = meta.get("md5")
                if md5:
                    n_st += 1
                    old = json.dumps(meta, ensure_ascii=False, sort_keys=True)
                    fn = files.get(md5)
                    if fn:
                        meta["sticker"] = "stickers/" + fn
                    inf = idx.get(md5) or {}
                    if inf.get("caption") and not meta.get("caption"):
                        meta["caption"] = inf["caption"]
                    if inf.get("package") and not meta.get("package"):
                        meta["package"] = inf["package"]
                    sd = sem.get(md5)
                    if sd:
                        n_sem += 1
                        meta["ocr"] = [x for x in (sd.get("ocr") or []) if x]
                        labels = sd.get("labels") or []
                        meta["vision_labels"] = [x.get("id") for x in labels if isinstance(x, dict) and x.get("id")]
                    if json.dumps(meta, ensure_ascii=False, sort_keys=True) != old:
                        n_changed += 1
            fout.write(json.dumps(r, ensure_ascii=False) + "\n")
    if n_changed:
        os.replace(tmp, messages)
    else:
        try:
            tmp.unlink()
        except OSError:
            pass
    print("sticker merge: stickers=%d with_semantics=%d changed=%d" % (n_st, n_sem, n_changed), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
