#!/usr/bin/env python3
"""archive MCP server (stdio, 手写 JSON-RPC，无依赖)。

接口层：只读数据根（$ARCHIVE_ROOT 或 ~/dav/archive）下的 mid/ 与 model/，
不依赖管线脚本，也不关心里面 raw/ 的目录结构。

工具：
  archive_search   全文检索 records.sqlite（可按 渠道/会话/会话类型/消息类型/我发的/时间 筛）
  archive_turns    找相似的「对方说 X → 我回 Y」历史回合对（模仿用户口吻回复时用）
  archive_recall   查用户定过的 rule / preference / decision / fact（P4，可能还没跑出来）
  archive_style    用户的风格要点（P3）
"""
import json
import sqlite3
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from archive_mcp import root, textseg  # noqa: E402
from archive_mcp.query import run_search, list_convs  # noqa: E402

PROTOCOL = "2024-11-05"

_turns = None
_assertions = None


def _log(s):
    sys.stderr.write("[archive-mcp] %s\n" % s)
    sys.stderr.flush()


def _load_turns():
    global _turns
    if _turns is None:
        _f = root.turns_file()
        _turns = [json.loads(l) for l in _f.open(encoding="utf-8")] if _f.exists() else []
    return _turns


def _load_assertions():
    global _assertions
    if _assertions is None:
        _f = root.assertions_file()
        _assertions = [json.loads(l) for l in _f.open(encoding="utf-8")] if _f.exists() else []
    return _assertions


def _tokens(q):
    return textseg.terms(q) or [q]


def _hit(q, hay):
    return sum(1 for t in _tokens(q) if t and t.lower() in hay.lower())


# ---------------- tools ----------------

def tool_search(a):
    q = (a.get("query") or "").strip()
    if not q:
        return "query 不能为空", True
    conn = sqlite3.connect(f"file:{root.records_db()}?mode=ro", uri=True)
    try:
        res = run_search(conn, q, limit=min(int(a.get("limit") or 10), 30),
                         channel=a.get("channel") or None, me=bool(a.get("me")),
                         conv=a.get("conv") or None,
                         conv_exact=a.get("conv_id") or None,
                         conv_name=a.get("conv_name") or None,
                         since=a.get("since") or None,
                         until=a.get("until") or None,
                         conv_kind=a.get("conv_kind") or None, kind=a.get("kind") or None)
    finally:
        conn.close()
    if not res:
        return f"没有与「{q}」相关的记录。", False
    lines = []
    for i, r in enumerate(res, 1):
        head = " · ".join(x for x in [r.get("channel"), r.get("time_iso"), r.get("conv_name"),
                                       ("我" if r.get("is_me") else (r.get("sender_name") or "")),
                                       r.get("kind")] if x)
        lines.append(f"{i}. {head}\n   {r.get('snippet','')[:200]}")
    return "\n".join(lines), False


def tool_turns(a):
    q = (a.get("query") or "").strip()
    conv = (a.get("conv") or "").strip()
    limit = min(int(a.get("limit") or 5), 20)
    rows = _load_turns()
    if conv:
        rows = [t for t in rows if conv in (t.get("conv_name") or "") or conv == t.get("conv")]
    if q:
        scored = []
        for t in rows:
            s = _hit(q, (t.get("prompt") or "") + " " + (t.get("reply") or ""))
            if s:
                scored.append((s, t["ts"], t))
        scored.sort(key=lambda x: (-x[0], -x[1]))
        rows = [t for _, _, t in scored[:limit]]
    else:
        rows = sorted(rows, key=lambda t: t.get("ts") or 0, reverse=True)[:limit]
    if not rows:
        return "没有找到匹配的回合对。", False
    out = []
    for i, t in enumerate(rows, 1):
        out.append(f"{i}. [{t.get('time_iso','')} · {t.get('conv_name','')} · {t.get('conv_kind','')}]")
        out.append(f"   对方：{t.get('prompt','')}")
        out.append(f"   我：{t.get('reply','')}")
    return "\n".join(out), False


def tool_recall(a):
    q = (a.get("query") or "").strip()
    kind = (a.get("kind") or "").strip()
    limit = min(int(a.get("limit") or 5), 20)
    rows = _load_assertions()
    if not rows:
        return "断言库为空（P4 抽取可能还没跑完）。", False
    if kind:
        rows = [r for r in rows if r.get("kind") == kind]
    if q:
        scored = []
        for r in rows:
            s = _hit(q, (r.get("text") or "") + " " + (r.get("quote") or ""))
            if s:
                scored.append((s, r.get("time_iso") or "", r))
        scored.sort(key=lambda x: (-x[0], x[1] or ""))
        rows = [r for _, _, r in scored[:limit]]
    else:
        rows = rows[:limit]
    if not rows:
        return f"没有与「{q}」相关的断言。", False
    out = []
    for i, r in enumerate(rows, 1):
        out.append(f"{i}. [{r.get('kind')}] {r.get('text')}")
        out.append(f"   原句：{r.get('quote')}  （{r.get('channel')} · {r.get('conv_name')} · {r.get('time_iso') or ''} · {r.get('uid')}）")
    return "\n".join(out), False


def tool_semantic(a):
    q = (a.get("query") or "").strip()
    if not q:
        return "query 不能为空", True
    try:
        from archive_mcp.semantic import search as vs
    except Exception as e:  # noqa: BLE001
        return "语义检索不可用：%s" % e, True
    res = vs(q, limit=min(int(a.get("limit") or 8), 20), channel=a.get("channel") or None,
             me=bool(a.get("me")), conv=a.get("conv") or None,
             conv_exact=a.get("conv_id") or None, conv_name=a.get("conv_name") or None,
             conv_kind=a.get("conv_kind") or None, kind=a.get("kind") or None,
             since=a.get("since") or None, until=a.get("until") or None)
    if not res:
        return "没有语义相近的记录。", False
    out = []
    for i, r in enumerate(res, 1):
        head = " · ".join(x for x in [r.get("channel"), r.get("time_iso"), r.get("conv_name"),
                                       ("我" if r.get("is_me") else r.get("sender_name") or ""),
                                       r.get("kind")] if x)
        out.append(f"{i}. [{r.get('score', 0):.3f}] {head}\n   {str(r.get('text','')).replace(chr(10),' ')[:180]}")
    return "\n".join(out), False


_CH_NAMES = {"wechat": "微信", "claude-code": "Claude Code",
             "cherry-studio": "Cherry Studio", "dish-rd": "菜品研发"}


def tool_convs(a):
    conn = sqlite3.connect(f"file:{root.records_db()}?mode=ro", uri=True)
    try:
        rows = list_convs(conn, channel=a.get("channel") or None,
                          conv_kind=a.get("conv_kind") or None,
                          q=(a.get("q") or "").strip() or None,
                          limit=min(int(a.get("limit") or 200), 500))
    finally:
        conn.close()
    if not rows:
        return "没有匹配的会话。", False
    out = []
    for i, r in enumerate(rows, 1):
        head = " · ".join(x for x in [
            _CH_NAMES.get(r["channel"], r["channel"]), r["conv_kind"],
            r["conv_name"] or r["conv"], "wxid/微信号: %s" % r["conv"],
            "%d 条" % r["count"], r.get("last_iso") or ""] if x)
        out.append(f"{i}. {head}")
    return "\n".join(out), False


def tool_context(a):
    conv = (a.get("conv") or "").strip()
    if not conv:
        return "conv 不能为空（会话名或 wxid）", True
    limit = min(int(a.get("limit") or 20), 100)
    conn = sqlite3.connect(f"file:{root.records_db()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT time_iso, sender_name, is_me, kind, text FROM records "
            "WHERE channel='wechat' AND (conv=? OR conv_name=?) ORDER BY ts DESC, id DESC LIMIT ?",
            (conv, conv, limit)).fetchall()
    finally:
        conn.close()
    if not rows:
        return f"找不到会话「{conv}」。可用 archive_search 找 conv_name。", False
    rows = list(reversed(rows))
    out = []
    for t, sn, me, kind, text in rows:
        who = "我" if me else (sn or "")
        out.append(f"[{t or ''}] {who}: {str(text).replace(chr(10),' ')[:200]}")
    return "\n".join(out), False


def tool_style(a):
    scene = (a.get("scene") or "chat").strip()
    if scene in ("all", "both"):
        chosen = [root.style_file("chat"), root.style_file("tech")]
    else:
        chosen = [root.style_file(scene)]
    parts = []
    for f in chosen:
        if f.exists():
            parts.append(f.read_text(encoding="utf-8"))
    if not parts:
        return "还没有风格要点文件。", False
    return "\n\n---\n\n".join(parts), False


TOOLS = [
    {"name": "archive_search", "title": "搜索 archive 全文",
     "description": "在用户个人档案（微信聊天 / Claude Code / Cherry Studio / 菜品研发台账，共 24 万条）里做全文检索。可按 channel/conv/conv_id/conv_name/conv_kind/kind/me/since/until 筛（按会话精确筛选用 conv_id=wxid 或 conv_name=当前显示名，选项可先用 archive_convs 列出）。需要找用户以前说过的话、聊过的东西时用。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "关键词（中文任意词、英文、人名）"},
         "channel": {"type": "string", "description": "wechat | claude-code | cherry-studio | dish-rd"},
         "conv": {"type": "string", "description": "会话名或 id（模糊）"},
         "conv_id": {"type": "string", "description": "会话 id 精确匹配（wxid / 微信号 / 群 id 等，单选首选）"},
         "conv_name": {"type": "string", "description": "会话显示名精确匹配（备注或昵称，当前显示的那个；可先用 archive_convs 拿到）"},
         "conv_kind": {"type": "string", "description": "私聊 | 群聊 | 文件传输助手 | session | topic | doc"},
         "kind": {"type": "string", "description": "text | sticker | image | quote | link | voice | video | file..."},
         "me": {"type": "boolean", "description": "只看用户本人发的"},
         "since": {"type": "string", "description": "YYYY-MM-DD 起（仅微信有 ts）"},
         "until": {"type": "string"},
         "limit": {"type": "integer", "default": 10, "maximum": 30}},
         "required": ["query"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "archive_turns", "title": "找历史回合对（对方→我）",
     "description": "从微信历史里找「对方说 X → 我回 Y」的回合对。要模仿用户口吻回复一条消息时，先用这个按对方那句话（或主题）找 3-5 条最像的旧回合当 few-shot，再结合 archive_style 写回复。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "对方说的话 / 主题关键词"},
         "conv": {"type": "string", "description": "可选：限定某个会话名或 id"},
         "limit": {"type": "integer", "default": 5, "maximum": 20}},
         "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "archive_recall", "title": "查用户定过的规则/偏好/决定/事实",
     "description": "查用户自己说过的 rule / preference / decision / fact 断言（从微信、Claude Code、Cherry Studio 等抽取）。当需要依据用户的规范、偏好、项目约定、历史决定做判断时用。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "主题或关键词"},
         "kind": {"type": "string", "description": "rule | preference | decision | fact"},
         "limit": {"type": "integer", "default": 5, "maximum": 20}},
         "required": ["query"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "archive_semantic", "title": "语义检索 archive（向量）",
     "description": "用向量语义找相近的记录——换了说法也能找到（比如搜「加班好累」能找到「今天又得留下来」）。关键词搜不到或想找相似情境时用。",
     "inputSchema": {"type": "object", "properties": {
         "query": {"type": "string", "description": "自然语言描述（一句话也行）"},
         "channel": {"type": "string", "description": "wechat | claude-code | cherry-studio | dish-rd"},
         "conv": {"type": "string", "description": "会话名或 id（模糊）"},
         "conv_id": {"type": "string", "description": "会话 id 精确匹配（wxid / 微信号 / 群 id 等，单选首选）"},
         "conv_name": {"type": "string", "description": "会话显示名精确匹配（备注或昵称，当前显示的那个）"},
         "conv_kind": {"type": "string", "description": "私聊 | 群聊 | 文件传输助手 | session | topic | doc"},
         "kind": {"type": "string", "description": "text | sticker | image | quote | link | voice | video | file..."},
         "since": {"type": "string", "description": "YYYY-MM-DD 起（仅微信有 ts）"},
         "until": {"type": "string"},
         "me": {"type": "boolean", "description": "只看用户本人发的"},
         "limit": {"type": "integer", "default": 8, "maximum": 20}},
         "required": ["query"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "archive_convs", "title": "列出有数据的会话（wxid / 显示名）",
     "description": "列出有消息数据的会话（可按渠道/会话类型/名称关键词过滤），用于「按会话单选筛选」前先拿 wxid（conv_id）和显示名（conv_name）。只返回有数据的会话。",
     "inputSchema": {"type": "object", "properties": {
         "channel": {"type": "string", "description": "wechat | claude-code | cherry-studio | dish-rd"},
         "conv_kind": {"type": "string", "description": "私聊 | 群聊 | 文件传输助手 | session | topic | doc"},
         "q": {"type": "string", "description": "按 wxid/微信号 或显示名模糊过滤"},
         "limit": {"type": "integer", "default": 200, "maximum": 500}},
         "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "archive_context", "title": "看某个微信会话最近的上下文",
     "description": "返回某个微信会话（按会话名或 wxid）最近 N 条消息。要回消息之前先看上下文，知道这句在聊什么。",
     "inputSchema": {"type": "object", "properties": {
         "conv": {"type": "string", "description": "会话名（如 '张三'）或 wxid"},
         "limit": {"type": "integer", "default": 20, "maximum": 100}},
         "required": ["conv"], "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
    {"name": "archive_style", "title": "用户的说话风格要点",
     "description": "返回用户说话的风格要点。先判断输入的语义场景再选：日常聊天/微信回复用 scene=chat（口语、极短句、表情多）；技术讨论/写代码/向 agent 下指令用 scene=tech（中短句、先结论、否定直接、1> 枚举、无表情）。",
     "inputSchema": {"type": "object", "properties": {
         "scene": {"type": "string", "enum": ["chat", "tech", "all"], "default": "chat",
                   "description": "chat=聊天（微信风格） | tech=技术会话 | all=两份都给"}},
         "additionalProperties": False},
     "annotations": {"readOnlyHint": True, "openWorldHint": False}},
]

_HANDLERS = {"archive_search": tool_search, "archive_turns": tool_turns,
             "archive_recall": tool_recall, "archive_style": tool_style,
             "archive_semantic": tool_semantic, "archive_convs": tool_convs,
             "archive_context": tool_context}


def _handle(msg):
    method, mid = msg.get("method"), msg.get("id")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
            "serverInfo": {"name": "archive", "version": "0.1.0"},
            "instructions": ("用户的个人档案 archive：24 万条记录（微信 / Claude Code / Cherry Studio / 菜品研发台账）。"
                             "找用户说过的话用 archive_search；要模仿用户口吻回消息用 archive_turns + archive_style；"
                             "要查用户定过的规则/偏好/决定用 archive_recall。archive_style 先分清场景：聊天 scene=chat，技术 scene=tech。只读。"),
        }}
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name")
        fn = _HANDLERS.get(name)
        if not fn:
            return {"jsonrpc": "2.0", "id": mid, "result": {
                "content": [{"type": "text", "text": "未知工具：%s" % name}], "isError": True}}
        try:
            text, is_err = fn(p.get("arguments") or {})
        except Exception as e:  # noqa: BLE001
            _log("tool %s failed: %r" % (name, e))
            text, is_err = "查询失败：%s" % e, True
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": text}], "isError": is_err}}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "Method not found: %s" % method}}


def serve():
    _log("started")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        try:
            resp = _handle(msg)
        except Exception as e:  # noqa: BLE001
            resp = {"jsonrpc": "2.0", "id": msg.get("id"), "error": {"code": -32603, "message": str(e)}}
        if resp is None:
            continue
        sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    serve()
