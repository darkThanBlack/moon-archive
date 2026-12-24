#!/usr/bin/env python3
"""校验 mid/records.sqlite 是否与输入一致（条数对账 + 关键词对账）。"""
import os
import json
import re
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
_REPO = HERE.parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))
from archive_mcp import textseg  # noqa: E402
import build as buildmod  # noqa: E402

ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
DB = ARCHIVE / "mid/records.sqlite"

HEAD = re.compile(r"^##\s+(🧑‍💻\s*User|🤖\s*Assistant)\s*$", re.M)


def main() -> int:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    got = dict(conn.execute("SELECT channel, COUNT(*) FROM records GROUP BY channel").fetchall())
    print("== 条数对账 ==")
    ok = True
    # wechat: jsonl lines
    p = ARCHIVE / "mid/wechat/export/messages.jsonl"
    n = sum(1 for l in p.open(encoding="utf-8") if l.strip())
    print(f"wechat        src {n:>7}  db {got.get('wechat',0):>7}  {'ok' if n==got.get('wechat') else 'MISMATCH'}")
    ok &= n == got.get("wechat")
    # transcript md: headings
    for ch, d in (("claude-code", "mid/claude-code"), ("cherry-studio", "mid/cherry-studio")):
        n = 0
        for f in (ARCHIVE / d).glob("*.md"):
            if f.name == "index.md":
                continue
            n += len(HEAD.findall(f.read_text(encoding="utf-8", errors="replace")))
        print(f"{ch:<14} src {n:>7}  db {got.get(ch,0):>7}  {'ok' if n==got.get(ch) else 'MISMATCH'}")
        ok &= n == got.get(ch)
    # dish-rd sections
    n = 0
    for f in (ARCHIVE / "raw").glob("dish-rd/*/*.md"):
        n += len([x for x in re.split(r"(?=^## )", f.read_text(encoding="utf-8"), flags=re.M) if x.strip()])
    print(f"dish-rd       src {n:>7}  db {got.get('dish-rd',0):>7}  {'ok' if n==got.get('dish-rd') else 'MISMATCH'}")
    ok &= n == got.get("dish-rd")

    print("== 关键词对账（FTS count vs LIKE 真值） ==")
    for kw in ["加班", "flclash", "验证码", "菜品", "版本号", "微信"]:
        fts = conn.execute(
            "SELECT COUNT(*) FROM records_fts JOIN records r ON r.id=records_fts.rowid "
            "WHERE records_fts MATCH ?", ('"'.join([''])+'"'+kw.replace('"','""')+'"',)).fetchone()[0] \
            if False else None
        terms = textseg.terms(kw)
        expr = " AND ".join('"' + t.replace('"', '""') + '"' for t in terms)
        fts = conn.execute("SELECT COUNT(*) FROM records_fts WHERE records_fts MATCH ?", (expr,)).fetchone()[0]
        like = conn.execute("SELECT COUNT(*) FROM records WHERE text LIKE ?", (f"%{kw}%",)).fetchone()[0]
        status = "ok" if fts >= like else f"LOW(fts {fts} < like {like})"
        print(f"  {kw:<10} fts {fts:>6}  like {like:>6}  {status}")
    print("ALL OK" if ok else "SOME MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
