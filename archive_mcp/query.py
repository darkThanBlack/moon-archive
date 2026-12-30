"""全文检索（FTS5 + bigram）：查询 archive mid/records.sqlite。"""
import re
from datetime import datetime

from . import textseg


def _quote(t: str) -> str:
    return '"' + t.replace('"', '""') + '"'



_NUM_PART = re.compile(r"^[+\d][\d\s\-.]*[Xx]?$")


def _numeric_only(q):
    s = (q or "").strip()
    return bool(_NUM_PART.match(s)) and any(c.isdigit() for c in s)


def _to_ts(s):
    if not s:
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        s = s + " 00:00:00"
    from datetime import datetime
    return int(datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp())


def _filters(q_args):
    where, params = [], []
    if q_args.get("channel"):
        where.append("r.channel = ?")
        params.append(q_args["channel"])
    if q_args.get("me"):
        where.append("r.is_me = 1")
    if q_args.get("conv_kind"):
        where.append("r.conv_kind = ?")
        params.append(q_args["conv_kind"])
    if q_args.get("kind"):
        where.append("r.kind = ?")
        params.append(q_args["kind"])
    if q_args.get("conv"):
        where.append("(r.conv LIKE ? OR r.conv_name LIKE ?)")
        params += [f"%{q_args['conv']}%", f"%{q_args['conv']}%"]
    if q_args.get("conv_exact"):
        where.append("r.conv = ?")
        params.append(q_args["conv_exact"])
    if q_args.get("conv_name"):
        where.append("r.conv_name = ?")
        params.append(q_args["conv_name"])
    since = _to_ts(q_args.get("since"))
    until = _to_ts(q_args.get("until"))
    if since is not None:
        where.append("r.ts >= ?")
        params.append(since)
    if until is not None:
        where.append("r.ts <= ?")
        params.append(until)
    return (" AND " + " AND ".join(where)) if where else "", params


_COLS = ("r.id, r.channel, r.ts, r.time_iso, r.conv, r.conv_name, r.conv_kind, r.sender, "
         "r.sender_name, r.is_me, r.kind, r.text, r.text_seg")


def _row(r):
    d = dict(zip(["id", "channel", "ts", "time_iso", "conv", "conv_name", "conv_kind", "sender",
                  "sender_name", "is_me", "kind", "text", "text_seg"], r))
    d["snippet"] = ""
    return d


def run_search(conn, q, limit=20, channel=None, me=False, conv=None, since=None, until=None,
               conv_kind=None, kind=None, conv_exact=None, conv_name=None, sort=None):
    expr0 = textseg.query_expr(q)
    if not expr0:
        return []
    flt = {"channel": channel, "me": me, "conv": conv, "conv_exact": conv_exact,
           "conv_name": conv_name, "since": since, "until": until,
           "conv_kind": conv_kind, "kind": kind}
    where, params = _filters(flt)
    order = "r.ts DESC, r.id DESC" if sort == "time" else "score"

    def run(expr, n):
        sql = (f"SELECT {_COLS}, bm25(records_fts) AS score FROM records_fts "
               f"JOIN records r ON r.id = records_fts.rowid "
               f"WHERE records_fts MATCH ?{where} ORDER BY {order} LIMIT ?")
        return conn.execute(sql, (expr, *params, n)).fetchall()

    rows = run(expr0, limit)
    out = [_row(r) for r in rows]

    if len(out) < limit and not _numeric_only(q):
        terms = textseg.terms(q) or [q]
        segs = textseg.segments(q)
        seen = {r["id"] for r in out}
        scored = []
        for r in run(" OR ".join(_quote(t) for t in dict.fromkeys(terms)), max(limit * 8, 50)):
            d = _row(r)
            if d["id"] in seen:
                continue
            segset = set((d.get("text_seg") or "").split())
            hits = 0
            for part, sp in segs:
                if _NUM_PART.match(part) and any(c.isdigit() for c in part):
                    digits = re.sub(r"\D", "", part)
                    if digits and digits in (d.get("text") or ""):
                        hits += 1
                    continue
                covered = set()
                for unit, a, b in sp:
                    if unit in segset:
                        covered.update(range(a, b))
                need = len(part) if len(part) <= 3 else 0.5 * len(part)
                if len(covered) >= need:
                    hits += 1
            if hits:
                scored.append((hits, d))
        scored.sort(key=lambda x: -x[0])
        for _, d in scored:
            out.append(d)
            if len(out) >= limit:
                break
    for d in out:
        d.pop("text_seg", None)
        d["snippet"] = make_snippet(d["text"], q)
    return out


def count_matches(conn, q, channel=None, me=False, conv=None, since=None, until=None,
                  conv_kind=None, kind=None, conv_exact=None, conv_name=None):
    """AND 语义下的匹配总数（用于 UI 的"共 N 条"）。"""
    expr = textseg.query_expr(q)
    if not expr:
        return 0
    where, params = _filters({"channel": channel, "me": me, "conv": conv,
                              "conv_exact": conv_exact, "conv_name": conv_name,
                              "since": since, "until": until,
                              "conv_kind": conv_kind, "kind": kind})
    try:
        return conn.execute(
            f"SELECT count(*) FROM records_fts JOIN records r ON r.id = records_fts.rowid "
            f"WHERE records_fts MATCH ?{where}", (expr, *params)).fetchone()[0]
    except Exception:  # noqa: BLE001
        return 0


def list_convs(conn, channel=None, conv_kind=None, q=None, limit=500):
    """列出有数据的会话（单选筛选用）。每条：channel/conv/conv_name/conv_kind/count/last_iso。"""
    where, params = [], []
    if channel:
        where.append("channel = ?")
        params.append(channel)
    if conv_kind:
        where.append("conv_kind = ?")
        params.append(conv_kind)
    if q:
        where.append("(conv LIKE ? OR conv_name LIKE ?)")
        params += [f"%{q}%", f"%{q}%"]
    sql = ("SELECT channel, conv, conv_name, conv_kind, count(*) AS n, "
           "max(ts) AS last_ts, max(time_iso) AS last_iso FROM records")
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += (" GROUP BY channel, conv, conv_name, conv_kind"
            " ORDER BY (last_ts IS NULL), last_ts DESC, n DESC LIMIT ?")
    rows = conn.execute(sql, (*params, limit)).fetchall()
    return [{"channel": ch, "conv": conv, "conv_name": name, "conv_kind": kind,
             "count": n, "last_iso": last_iso}
            for ch, conv, name, kind, n, _ts, last_iso in rows]


def make_snippet(text, q, width=60):
    t = (text or "").replace("\n", " ")
    if len(t) <= width * 2:
        return t
    cands = list(textseg.terms(q))
    for m in re.finditer(r"[+\d][\d\s\-.]*\d", q or ""):
        d = re.sub(r"\D", "", m.group(0))
        if len(d) >= 3:
            cands.append(d)
        cands.append(m.group(0))
    pos = -1
    for term in cands:
        if not term:
            continue
        m = re.search(re.escape(term), t, re.I)
        if m and (pos < 0 or m.start() < pos):
            pos = m.start()
    if pos < 0:
        return t[: width * 2] + "…"
    a = max(0, pos - width)
    b = min(len(t), pos + width)
    return ("…" if a else "") + t[a:b] + ("…" if b < len(t) else "")
