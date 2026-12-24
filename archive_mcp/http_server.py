#!/usr/bin/env python3
"""archive MCP over Streamable HTTP（MCP spec 2025-03-26），给组网里的其他机器用。

用法:
  .venv/bin/python -m archive_mcp.http_server
  环境变量: ARCHIVE_HTTP_HOST (默认 0.0.0.0) · ARCHIVE_HTTP_PORT (默认 8721)
            ARCHIVE_HTTP_TOKEN (可选；设了则要求 Authorization: Bearer <token>)

端点:  POST /mcp   JSON-RPC（也兼容单条 / 批）
       GET  /healthz 简单健康检查
客户端:  claude mcp add --transport http archive http://<host>:8721/mcp
"""
import json
import os
import secrets
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from archive_mcp.server import _handle

HOST = os.environ.get("ARCHIVE_HTTP_HOST", "0.0.0.0")
PORT = int(os.environ.get("ARCHIVE_HTTP_PORT", "8721"))
TOKEN = os.environ.get("ARCHIVE_HTTP_TOKEN", "")

_sessions = set()


def _log(s):
    sys.stderr.write("[archive-mcp-http] %s\n" % s)
    sys.stderr.flush()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _auth_ok(self):
        if not TOKEN:
            return True
        return self.headers.get("Authorization", "") == "Bearer " + TOKEN

    def _send(self, code, body: bytes = b"", ctype="application/json", extra=None):
        self.send_response(code)
        if body:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        return json.loads(raw.decode("utf-8")) if raw else None

    def do_GET(self):
        if self.path.rstrip("/") == "/healthz":
            return self._send(200, json.dumps({"ok": True, "server": "archive-mcp"}).encode())
        # Streamable HTTP: 不提供 server-initiated SSE 流 → 405
        return self._send(405, b"", extra={"Allow": "POST"})

    def do_DELETE(self):
        sid = self.headers.get("Mcp-Session-Id")
        if sid:
            _sessions.discard(sid)
        return self._send(204)

    def do_POST(self):
        if not self._auth_ok():
            return self._send(401, json.dumps({"error": "unauthorized"}).encode())
        if self.path.rstrip("/") != "/mcp":
            return self._send(404)
        try:
            msg = self._read_json()
        except Exception:
            return self._send(400, json.dumps({"error": "bad json"}).encode())
        if msg is None:
            return self._send(400, json.dumps({"error": "empty"}).encode())

        batch = isinstance(msg, list)
        msgs = msg if batch else [msg]
        responses, new_session = [], None
        for m in msgs:
            if not isinstance(m, dict):
                continue
            try:
                r = _handle(m)
            except Exception as e:  # noqa: BLE001
                r = {"jsonrpc": "2.0", "id": m.get("id"), "error": {"code": -32603, "message": str(e)}}
            if m.get("method") == "initialize" and r and "result" in r:
                reqv = (m.get("params") or {}).get("protocolVersion")
                if reqv:
                    r["result"]["protocolVersion"] = reqv
                new_session = secrets.token_hex(16)
                _sessions.add(new_session)
            if r is not None:
                responses.append(r)

        extra = {}
        if new_session:
            extra["Mcp-Session-Id"] = new_session

        if not responses:
            return self._send(202, b"", extra=extra)
        body = json.dumps(responses if batch else responses[0], ensure_ascii=False).encode("utf-8")
        # 简化：直接 application/json 返回（不升级 SSE）
        return self._send(200, body, ctype="application/json", extra=extra)


def main():
    srv = ThreadingHTTPServer((HOST, PORT), Handler)
    _log("listening on http://%s:%d/mcp" % (HOST, PORT))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
