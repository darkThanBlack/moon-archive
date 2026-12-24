#!/usr/bin/env python3
"""浏览 Claude Code 会话转录（raw/claude-code/.../projects/<project>/<session>.jsonl）。

用法:
  view_claude_code.py list <projects_dir>
  view_claude_code.py show <session.jsonl> [--all] [--max N]
"""
import argparse
import json
import sys
from pathlib import Path

META_PREFIXES = ("<local-command", "<command-name>", "<command-message>", "<command-args>", "<bash-", "Caveat:")


def load(path: Path):
    out = []
    for line in path.open(errors="ignore"):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            pass
    return out


def _text_blocks(rec):
    """yield (kind, text) for a user/assistant line"""
    m = rec.get("message")
    if not isinstance(m, dict):
        return
    c = m.get("content")
    if isinstance(c, str):
        yield "text", c
    elif isinstance(c, list):
        for b in c:
            if not isinstance(b, dict):
                continue
            t = b.get("type")
            if t == "text":
                yield "text", b.get("text", "")
            elif t == "thinking":
                yield "thinking", b.get("thinking", "") or b.get("text", "")
            elif t == "tool_use":
                name = b.get("name", "?")
                yield "tool_use", f"[tool: {name}]"
            elif t == "tool_result":
                yield "tool_result", ""


def first_user_text(recs):
    for r in recs:
        if r.get("type") != "user":
            continue
        for k, t in _text_blocks(r):
            if k != "text" or not t:
                continue
            s = t.strip()
            if not s or s.startswith(META_PREFIXES) or r.get("isMeta"):
                continue
            return " ".join(s.split())[:80]
    return ""


def cmd_list(args):
    root = Path(args.path).expanduser().resolve()
    rows = []
    for f in sorted(root.rglob("*.jsonl")):
        recs = load(f)
        times = [r.get("timestamp") for r in recs if r.get("timestamp")]
        rows.append((times[-1] if times else "", times[0] if times else "", f, first_user_text(recs), len(recs)))
    rows.sort(key=lambda x: x[1], reverse=True)
    for last, first, f, title, n in rows:
        print(f"{first[:16]:16}  {n:5}  {f.relative_to(root)}  | {title}")


def cmd_show(args):
    recs = load(Path(args.path).expanduser().resolve())
    shown = 0
    for r in recs:
        t = r.get("type")
        if t not in ("user", "assistant"):
            continue
        if r.get("isMeta") and not args.all:
            continue
        role = t
        ts = (r.get("timestamp") or "")[11:19]
        chunks = []
        for k, s in _text_blocks(r):
            if k == "text" and s.strip():
                chunks.append(s.strip())
            elif k == "thinking" and args.all:
                chunks.append(f"<thinking>\n{s.strip()}\n</thinking>")
            elif k == "tool_use" and args.all:
                chunks.append(s)
        if not chunks:
            continue
        body = "\n\n".join(chunks)
        if args.max and len(body) > args.max:
            body = body[:args.max] + " …"
        print(f"── [{ts}] {role} ──")
        print(body)
        print()
        shown += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("list")
    p1.add_argument("path", help="projects 目录")
    p2 = sub.add_parser("show")
    p2.add_argument("path", help="某个 session .jsonl")
    p2.add_argument("--all", action="store_true", help="包含 thinking / tool / meta")
    p2.add_argument("--max", type=int, default=0, help="每条消息最多打印多少字符 (0=不限)")
    args = ap.parse_args()
    if args.cmd == "list":
        cmd_list(args)
    else:
        cmd_show(args)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
