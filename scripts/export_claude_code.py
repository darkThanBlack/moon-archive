#!/usr/bin/env python3
"""把 Claude Code 会话转录 (projects/**/*.jsonl) 导出成可读 Markdown 视图。

用法:
  export_claude_code.py <projects 目录或 raw snapshot 目录> --out <输出目录> [--all]

默认只导出 user/assistant 的 text 块（跳过 thinking / tool / meta / 本地命令噪声）。
--all 时也包含 thinking 和 tool_use 标记。
产物是派生视图：原件仍是 raw 里的 jsonl。
"""
import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path

META_PREFIXES = ("<local-command", "<command-name>", "<command-message>", "<command-args>", "<bash-", "Caveat:")
ROLE_LABEL = {"user": "🧑‍💻 User", "assistant": "🤖 Assistant"}


def load(path: Path):
    recs = []
    for line in path.open(errors="ignore"):
        line = line.strip()
        if not line:
            continue
        try:
            recs.append(json.loads(line))
        except Exception:
            pass
    return recs


def blocks_of(rec):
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
                yield "tool_use", f"[tool: {b.get('name', '?')}]"


def clean_user_text(s: str) -> str:
    s = s.strip()
    if not s:
        return ""
    if s.startswith(META_PREFIXES):
        return ""
    return s


def first_user_text(recs):
    for r in recs:
        if r.get("type") != "user" or r.get("isMeta"):
            continue
        for k, t in blocks_of(r):
            if k == "text":
                s = clean_user_text(t)
                if s:
                    return " ".join(s.split())[:60]
    return ""


def slugify(title: str) -> str:
    s = "".join(ch for ch in title if ch.isalnum() or "一" <= ch <= "鿿" or ch in "-_")
    s = re.sub(r"[-_]+", "-", s).strip("-")
    return s[:20]


def render(recs, include_all=False):
    """returns (parts, message_count)"""
    out = []
    n = 0
    for r in recs:
        t = r.get("type")
        if t not in ("user", "assistant"):
            continue
        if r.get("isMeta") and not include_all:
            continue
        chunks = []
        for k, s in blocks_of(r):
            if k == "text":
                s = s.strip()
                if t == "user":
                    s = clean_user_text(s)
                if s:
                    chunks.append(s)
            elif include_all and k == "thinking" and s.strip():
                chunks.append(f"<details><summary>💭 thinking</summary>\n\n{s.strip()}\n\n</details>")
            elif include_all and k == "tool_use":
                chunks.append(s)
        if not chunks:
            continue
        n += 1
        out.append(f"## {ROLE_LABEL.get(t, t)}")
        out.append("")
        out.append("\n\n".join(chunks))
        out.append("")
        out.append("---")
        out.append("")
    return out, n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", help="projects 目录（含项目子目录），或 raw snapshot 目录")
    ap.add_argument("--out", required=True)
    ap.add_argument("--all", action="store_true")
    args = ap.parse_args()

    src = Path(args.path).expanduser().resolve()
    projects = src / "projects" if (src / "projects").is_dir() else src
    outdir = Path(args.out).expanduser().resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    rows = []
    used = set()
    for f in sorted(projects.rglob("*.jsonl")):
        recs = load(f)
        if not recs:
            continue
        times = [r.get("timestamp") for r in recs if r.get("timestamp")]
        date = (times[0][:10] if times else "")
        title = first_user_text(recs) or f.stem[:8]
        is_sub = "subagents" in f.parts
        sid = f.stem if is_sub else f.stem[:8]
        slug = slugify(title)
        name = f"{sid}" + (f"_{slug}" if slug else "") + ".md"
        base, i = name[:-3], 2
        while name in used:
            name = f"{base}_{i}.md"
            i += 1
        used.add(name)

        body, n = render(recs, args.all)
        if n == 0:
            print(f"skip (no text): {f.relative_to(projects)}")
            continue
        proj = f.relative_to(projects).parts[0]
        md = [f"# {title}", "", f"<!-- session_id: {f.stem} · project: {proj} · messages: {n} -->", ""]
        md.extend(body)
        (outdir / name).write_text("\n".join(md).rstrip() + "\n", encoding="utf-8")
        rows.append((times[-1] if times else "", date, proj, n, name, title))

    rows.sort(key=lambda x: x[1])
    idx = ["# Claude Code 对话导出索引", "", f"共 {len(rows)} 个会话。", "",
           "| 日期 | 消息数 | 项目 | 文件 | 标题 |", "| :--- | ---: | :--- | :--- | :--- |"]
    for last, date, proj, n, name, title in rows:
        idx.append(f"| {date} | {n} | {proj} | [{name}]({name}) | {title.replace('|', '|')} |")
    (outdir / "index.md").write_text("\n".join(idx) + "\n", encoding="utf-8")
    print(f"exported {len(rows)} sessions -> {outdir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
