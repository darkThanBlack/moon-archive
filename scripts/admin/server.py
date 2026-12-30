#!/usr/bin/env python3
"""archive admin — 本地网页管理 GUI（渠道 / 路径 / 更新 / 重建）

    python3 scripts/admin/server.py        →  http://127.0.0.1:8790/
环境变量: ARCHIVE_ADMIN_HOST (默认 127.0.0.1) · ARCHIVE_ADMIN_PORT (默认 8790)
"""
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
REPO = HERE.parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
import channels  # noqa: E402

HOST = os.environ.get("ARCHIVE_ADMIN_HOST", "127.0.0.1")
PORT = int(os.environ.get("ARCHIVE_ADMIN_PORT", "8790"))

JOBS = {}
LOCK = threading.Lock()
ACTIVE = {"id": None}


def _start_job(ch, mode, semantic=False):
    if semantic and not channels._ollama_ready():
        return None, "Ollama 未运行或没有 bge-m3，无法执行 P5（语义向量）"
    with LOCK:
        if ACTIVE["id"]:
            return None, "已有任务在跑：" + ACTIVE["id"]
        jid = "%s-%s-%d" % (ch, mode, int(time.time()))
        JOBS[jid] = {"id": jid, "channel": ch, "mode": mode, "semantic": bool(semantic),
                     "status": "running", "log": [], "started": time.strftime("%H:%M:%S")}
        ACTIVE["id"] = jid

    def log(line):
        with LOCK:
            j = JOBS[jid]
            j["log"].append(str(line))
            if len(j["log"]) > 3000:
                j["log"] = j["log"][-3000:]

    def work():
        try:
            channels.run_channel(ch, mode, log, semantic=semantic)
            with LOCK:
                JOBS[jid]["status"] = "done"
        except Exception as e:  # noqa: BLE001
            log("ERROR: %s" % e)
            with LOCK:
                JOBS[jid]["status"] = "error"
        finally:
            with LOCK:
                ACTIVE["id"] = None
                JOBS[jid]["ended"] = time.strftime("%H:%M:%S")

    threading.Thread(target=work, daemon=True).start()
    return jid, None


PICK_SCRIPT = """on run argv
  set p to ""
  if (count of argv) > 0 then set p to item 1 of argv
  set hasDefault to false
  if p is not "" then
    try
      set d to (POSIX file p) as alias
      set hasDefault to true
    end try
  end if
  try
    if hasDefault then
      set f to choose folder with prompt "选择目录" default location d
    else
      set f to choose folder with prompt "选择目录"
    end if
  on error number -128
    return ""
  end try
  return POSIX path of f
end run"""


_AV_CACHE = {"mtime": None, "map": {}}
_AV_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
             ".gif": "image/gif", ".webp": "image/webp"}


def _avatar_file(username):
    """mid/wechat/avatars/index.json 里 username → 文件。"""
    adir = channels.ARCHIVE / "mid/wechat/avatars"
    idx = adir / "index.json"
    try:
        m = idx.stat().st_mtime
    except OSError:
        return None
    if _AV_CACHE["mtime"] != m:
        try:
            _AV_CACHE["map"] = json.loads(idx.read_text(encoding="utf-8")).get("avatars", {})
            _AV_CACHE["mtime"] = m
        except Exception:  # noqa: BLE001
            return None
    ent = _AV_CACHE["map"].get(username)
    if not ent:
        return None
    fn = ent.get("file") or ""
    if not fn or "/" in fn or fn.startswith("."):
        return None
    f = adir / fn
    return f if f.is_file() else None


def _pick_dir(default=""):
    """弹 macOS 原生目录选择器，返回选中路径（取消返回空串）。"""
    cmd = ["osascript", "-e", PICK_SCRIPT]
    if default:
        d = Path(default).expanduser()
        if d.is_file():
            d = d.parent
        cmd.append(str(d))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "osascript failed")
    out = r.stdout.strip()
    return "/" if out == "/" else out.rstrip("/")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj: bytes, ctype="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(obj)))
        self.end_headers()
        self.wfile.write(obj)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def do_GET(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html", "/search"):
            return self._send(200, (HERE / "ui_search.html").read_bytes(), "text/html; charset=utf-8")
        if u.path in ("/admin", "/admin/"):
            return self._send(200, (HERE / "ui.html").read_bytes(), "text/html; charset=utf-8")
        if u.path == "/api/state":
            try:
                return self._json(200, channels.state())
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"error": str(e)})
        if u.path == "/api/avatar":
            name = (parse_qs(u.query).get("u") or [""])[0]
            f = _avatar_file(name)
            if not f:
                return self._json(404, {"error": "no avatar"})
            data = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", _AV_TYPES.get(f.suffix.lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
            return
        if u.path == "/api/pick_dir":
            cur = (parse_qs(u.query).get("default") or [""])[0]
            try:
                path = _pick_dir(cur)
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"error": "打开系统目录选择器失败：%s" % e})
            return self._json(200, {"path": path} if path else {"cancelled": True})
        if u.path in ("/api/search", "/api/vsearch"):
            qs = parse_qs(u.query)
            get = lambda k, d="": (qs.get(k) or [d])[0]
            q = get("q").strip()
            if not q:
                return self._json(200, {"q": "", "results": [], "total": 0})
            try:
                limit = max(1, min(int(get("limit", "20") or 20), 200))
            except ValueError:
                limit = 20
            flt = dict(channel=get("channel") or None, me=get("me") == "1",
                       conv_kind=get("conv_kind") or None, kind=get("kind") or None,
                       since=get("since") or None, until=get("until") or None,
                       conv=get("conv") or None, conv_exact=get("conv_id") or None,
                       conv_name=get("conv_name") or None)
            if u.path == "/api/search":
                dbp = channels.ARCHIVE / "mid/records.sqlite"
                if not dbp.exists():
                    return self._json(500, {"error": "mid/records.sqlite 不存在（还没 build）"})
                import sqlite3
                from archive_mcp.query import run_search, count_matches
                conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
                try:
                    total = count_matches(conn, q, **flt)
                    res = run_search(conn, q, limit=limit, sort=get("sort") or None, **flt)
                finally:
                    conn.close()
                for d in res:
                    if len(d.get("text") or "") > 1500:
                        d["text"] = d["text"][:1500] + "…"
                total = max(total, len(res))
                return self._json(200, {"q": q, "results": res, "total": total,
                                        "has_more": len(res) == limit and
                                                    (total > len(res) or len(res) == limit)})
            try:
                import archive_mcp.semantic as sem
                res = sem.search(q, limit=limit, sort=get("sort") or None, **flt)
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"error": "语义检索不可用：%s" % e})
            from archive_mcp.query import make_snippet
            for d in res:
                d["snippet"] = make_snippet(d.get("text") or "", q)
                if len(d.get("text") or "") > 1500:
                    d["text"] = d["text"][:1500] + "…"
            return self._json(200, {"q": q, "results": res, "total": len(res),
                                    "has_more": len(res) == limit})
        if u.path == "/api/convs":
            qs = parse_qs(u.query)
            get = lambda k, d="": (qs.get(k) or [d])[0]
            dbp = channels.ARCHIVE / "mid/records.sqlite"
            if not dbp.exists():
                return self._json(500, {"error": "mid/records.sqlite 不存在（还没 build）"})
            try:
                limit = max(1, min(int(get("limit", "500") or 500), 1000))
            except ValueError:
                limit = 500
            import sqlite3
            from archive_mcp.query import list_convs
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
            try:
                rows = list_convs(conn, channel=get("channel") or None,
                                  conv_kind=get("conv_kind") or None,
                                  q=get("q").strip() or None, limit=limit)
            finally:
                conn.close()
            return self._json(200, {"convs": rows})
        if u.path == "/api/context":
            qs = parse_qs(u.query)
            get = lambda k, d="": (qs.get(k) or [d])[0]
            try:
                rid = int(get("id"))
                before = max(0, min(int(get("before", "3") or 3), 20))
                after = max(0, min(int(get("after", "3") or 3), 20))
            except ValueError:
                return self._json(400, {"error": "bad id"})
            dbp = channels.ARCHIVE / "mid/records.sqlite"
            if not dbp.exists():
                return self._json(500, {"error": "mid/records.sqlite 不存在（还没 build）"})
            import sqlite3
            keys = ["id", "channel", "ts", "time_iso", "conv", "conv_name", "conv_kind",
                    "sender", "sender_name", "is_me", "kind", "text"]
            cols = ", ".join(keys)
            conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
            try:
                cur = conn.execute(f"SELECT {cols} FROM records WHERE id=?", (rid,)).fetchone()
                if not cur:
                    return self._json(404, {"error": "no such record"})
                ch, conv, ts, rid0 = cur[1], cur[4], cur[2], cur[0]
                if ts is None:  # 无时间戳的渠道（claude-code / cherry-studio / dish-rd）按 id 排
                    prev = conn.execute(
                        f"SELECT {cols} FROM records WHERE channel=? AND conv=? AND id < ? "
                        f"ORDER BY id DESC LIMIT ?", (ch, conv, rid0, before)).fetchall()
                    nxt = conn.execute(
                        f"SELECT {cols} FROM records WHERE channel=? AND conv=? AND id > ? "
                        f"ORDER BY id ASC LIMIT ?", (ch, conv, rid0, after)).fetchall()
                else:
                    prev = conn.execute(
                        f"SELECT {cols} FROM records WHERE channel=? AND conv=? AND ts < ? "
                        f"ORDER BY ts DESC, id DESC LIMIT ?", (ch, conv, ts, before)).fetchall()
                    nxt = conn.execute(
                        f"SELECT {cols} FROM records WHERE channel=? AND conv=? AND ts > ? "
                        f"ORDER BY ts ASC, id ASC LIMIT ?", (ch, conv, ts, after)).fetchall()
            finally:
                conn.close()
            rows = [dict(zip(keys, r)) for r in list(reversed(prev)) + [cur] + list(nxt)]
            for r in rows:
                r["current"] = r["id"] == rid
                if len(r.get("text") or "") > 1000:
                    r["text"] = r["text"][:1000] + "…"
            return self._json(200, {"records": rows})
        if u.path == "/api/job":
            jid = (parse_qs(u.query).get("id") or [""])[0]
            with LOCK:
                j = JOBS.get(jid)
                if not j:
                    return self._json(404, {"error": "no such job"})
                out = dict(j)
                out["log"] = j["log"][-400:]
            return self._json(200, out)
        self._json(404, {"error": "not found"})

    def do_POST(self):
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return self._json(400, {"error": "bad json"})
        if u.path == "/api/ollama":
            channels.set_ollama((body.get("url") or "").strip(), (body.get("model") or "").strip())
            return self._json(200, {"ok": True})
        if u.path == "/api/set_root":
            path = (body.get("path") or "").strip()
            if not path:
                return self._json(400, {"error": "path 为空"})
            pp = Path(path).expanduser()
            if not pp.exists():
                return self._json(400, {"error": "路径不存在：%s" % pp})
            channels.set_archive_root(str(pp))
            return self._json(200, {"ok": True})
        if u.path == "/api/set_source":
            ch, path = (body.get("channel") or "").strip(), (body.get("path") or "").strip()
            if ch not in channels.ORDER:
                return self._json(400, {"error": "unknown channel"})
            channels.set_source(ch, path)
            return self._json(200, {"ok": True})
        if u.path == "/api/run":
            ch, mode = (body.get("channel") or "").strip(), (body.get("mode") or "update").strip()
            if ch not in channels.ORDER:
                return self._json(400, {"error": "unknown channel"})
            if mode not in ("update", "rebuild"):
                return self._json(400, {"error": "bad mode"})
            jid, err = _start_job(ch, mode, bool(body.get("semantic")))
            if err:
                return self._json(409, {"error": err})
            return self._json(200, {"job": jid})
        self._json(404, {"error": "not found"})


def main():
    os.environ["ARCHIVE_ROOT"] = str(channels.ARCHIVE)
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"archive admin: http://{HOST}:{PORT}/", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
