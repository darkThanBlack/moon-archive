#!/usr/bin/env python3
"""Query mid/records.sqlite (FTS5 + 中文 bigram + 类型化数字实体).

用法:
  python3 scripts/views/search.py "查询词" [--channel wechat] [--me]
         [--conv 名称] [--conv-id wxid] [--conv-name 显示名]
         [--since 2024-01-01] [--until 2025-01-01]
         [--limit 20] [--json]
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from archive_mcp import root, textseg  # noqa: E402,F401
from archive_mcp.query import run_search, make_snippet  # noqa: E402,F401

DB = root.records_db()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("--channel")
    ap.add_argument("--me", action="store_true")
    ap.add_argument("--conv")
    ap.add_argument("--conv-id", dest="conv_id", help="会话 id 精确匹配（wxid / 微信号 / 群 id）")
    ap.add_argument("--conv-name", dest="conv_name", help="会话显示名精确匹配")
    ap.add_argument("--conv-kind", dest="conv_kind")
    ap.add_argument("--kind")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--limit", type=int, default=20)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    res = run_search(conn, a.query, limit=a.limit, channel=a.channel, me=a.me,
                     conv=a.conv, conv_exact=a.conv_id, conv_name=a.conv_name,
                     since=a.since, until=a.until,
                     conv_kind=a.conv_kind, kind=a.kind)
    conn.close()
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0
    if not res:
        print("(no results)")
        return 0
    for i, d in enumerate(res, 1):
        who = d.get("conv_name") or d.get("conv") or ""
        when = d.get("time_iso") or ""
        tag = f"[{d['channel']}]"
        print(f"{i:>2}. {tag} {when} · {who} · {'我' if d['is_me'] else d.get('sender_name') or ''} · {d.get('kind','')}")
        print(f"    {d['snippet'][:200]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
