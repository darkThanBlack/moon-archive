# archive_mcp — archive 的 MCP 接口层（只读）

和 `scripts/`（管线：ingest / export / decrypt / views 构建）分开。本包**不 import 管线脚本**，
唯一依赖是数据根下的 `mid/` 与 `model/`。

## 数据源契约

数据根 = `$ARCHIVE_ROOT`，默认 `~/dav/archive`（见 `root.py`）。数据目录整体由用户手工维护/拷贝，
内部结构按代码仓 `docs/data-root.md` 走；接口层只读下列文件，只读 `mid/` 与 `model/`，不碰 `raw/`：

    mid/records.sqlite                      全文索引（records + records_fts）
    mid/style/turns.jsonl                   「对方→我」回合对
    model/style/style_profile.md            chat 风格要点
    model/style/style_tech_profile.md       tech 风格要点
    model/knowledge/assertions.jsonl        rule / preference / decision / fact
    model/vec/items.jsonl + vec.f16         语义向量（bge-m3，Ollama）

## 运行

    .venv/bin/python archive_mcp/server.py        # stdio JSON-RPC（~/.claude.json 里注册的就是这个）
    .venv/bin/python -m archive_mcp               # 等价
    .venv/bin/python -m archive_mcp.http_server   # Streamable HTTP（组网用；ARCHIVE_HTTP_HOST/PORT）
    .venv/bin/python -m archive_mcp.semantic "查询" --limit 10   # 语义检索 CLI

注册方式（`~/.claude.json` → `mcpServers.archive`）：

    {"type": "stdio",
     "command": ".../.venv/bin/python",
     "args": [".../archive_mcp/server.py"],
     "env": {}}

## 文件

    root.py       数据根解析（唯一知道 ~/dav/archive 的地方）
    textseg.py    检索切词：中文 bigram + 类型化数字实体（手机号/身份证/银行卡/日期/验证码）
    query.py      全文检索（FTS5 + 上述切词）
    semantic.py   向量检索（numpy + Ollama embed）
    server.py     MCP stdio server：archive_search / archive_convs / archive_turns /
                  archive_recall / archive_semantic / archive_context / archive_style
    http_server.py  Streamable HTTP 传输（POST /mcp；GET /healthz）
