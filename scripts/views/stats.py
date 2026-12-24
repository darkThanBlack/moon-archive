#!/usr/bin/env python3
"""mid/records.sqlite 的简单统计/画像。"""
import os
import argparse
import json
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
DB = ARCHIVE / "mid/records.sqlite"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    out = {}
    out["channels"] = dict(c.execute("SELECT channel, COUNT(*) FROM records GROUP BY 1 ORDER BY 2 DESC"))
    out["wechat_conv_kind"] = dict(c.execute(
        "SELECT conv_kind, COUNT(*) FROM records WHERE channel='wechat' GROUP BY 1 ORDER BY 2 DESC"))
    out["wechat_kind"] = dict(c.execute(
        "SELECT kind, COUNT(*) FROM records WHERE channel='wechat' GROUP BY 1 ORDER BY 2 DESC"))
    out["wechat_is_me"] = dict(c.execute(
        "SELECT is_me, COUNT(*) FROM records WHERE channel='wechat' GROUP BY 1"))
    out["wechat_by_year"] = dict(c.execute(
        "SELECT strftime('%Y', ts, 'unixepoch', 'localtime') y, COUNT(*) FROM records "
        "WHERE channel='wechat' GROUP BY y ORDER BY y"))
    out["top_convs"] = [{"name": r[0], "conv_kind": r[1], "n": r[2]} for r in c.execute(
        "SELECT conv_name, conv_kind, COUNT(*) n FROM records WHERE channel='wechat' "
        "GROUP BY conv ORDER BY n DESC LIMIT 15")]
    out["wechat_hours"] = dict(c.execute(
        "SELECT strftime('%H', ts, 'unixepoch', 'localtime') h, COUNT(*) FROM records "
        "WHERE channel='wechat' GROUP BY h ORDER BY h"))
    # 高频 bigram（粗糙词频：取 text_seg 的 token）
    cnt = Counter()
    for (seg,) in c.execute("SELECT text_seg FROM records WHERE channel='wechat' AND is_me=1"):
        for tok in seg.split():
            if len(tok) >= 2:
                cnt[tok] += 1
    out["top_bigrams_me"] = cnt.most_common(30)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    print("== 渠道 ==");  [print(f"  {k:<14} {v:>7}") for k, v in out["channels"].items()]
    print("== 微信 会话类型 =="); [print(f"  {k:<10} {v:>7}") for k, v in out["wechat_conv_kind"].items()]
    print("== 微信 消息类型 =="); [print(f"  {k:<10} {v:>7}") for k, v in out["wechat_kind"].items()]
    print("== 微信 我/对方 =="); print(out["wechat_is_me"])
    print("== 微信 年份 =="); [print(f"  {k} {v:>7}") for k, v in out["wechat_by_year"].items()]
    print("== 微信 Top 会话 =="); [print(f"  {x['n']:>6}  {x['name']}  [{x['conv_kind']}]") for x in out["top_convs"]]
    print("== 微信 我的高频 bigram ==")
    print("  " + " ".join(f"{w}:{n}" for w, n in out["top_bigrams_me"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
