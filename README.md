# archive — 个人资料档案系统

把个人数据（微信聊天、Claude Code 会话、Cherry Studio 对话、手工 Markdown 资料…）统一归档成三层数据，并提供只读接口：MCP（stdio / Streamable HTTP）和本地网页（搜索页 + 管理页）。

## 分层

数据根默认 `~/dav/archive`（`ARCHIVE_ROOT` 可覆盖）：

    raw/          原始层：唯一真源，只增不改，按 <channel>/<date>_<method>/ 组织快照
    mid/          中间层：raw → 纯脚本确定性生成，可整体删除重建
    model/        模型层：mid + 模型产出（风格要点 / 知识断言 / 语义向量），按管线独立
    config.json   控制面配置：渠道源路径、Ollama 地址与嵌入模型

各层的固定结构、每个渠道的 raw 获取方法与结构见 [`docs/data-root.md`](docs/data-root.md)；
从零开始的完整构建流程见 [`docs/build.md`](docs/build.md)；
微信（重渠道）的完整操作手册（重签、抓密钥、解密、导出、媒体）见 [`docs/wechat.md`](docs/wechat.md)。

代码仓（本仓，git 管理）与数据根完全分离：

    scripts/        管线：采集 / 同步 / 导出 / 建 mid 与 model
    archive_mcp/    MCP 接口层（只读 mid/ 与 model/，不 import 管线脚本）
    docs/           文档
    vendor/         第三方纯 Python 库（Cherry Studio IndexedDB 读取）

## 环境（每台机器一次）

```bash
./scripts/bootstrap.sh        # 建仓库内 .venv 并安装 requirements.txt（需要 Python 3.9+）
```

`.venv/` 是机器本地产物（类似 Pods 目录：不进 git、不参与任何同步），本机与远端各自建、各自用；
服务定义和文档里的 `.venv/bin/python` 都指向仓库内这份。`requirements.txt` 只约束主版本范围
（`numpy>=2,<3`），其余只用 Python 标准库。

## 快速使用

```bash
.venv/bin/python scripts/admin/server.py      # → http://127.0.0.1:8790/ 搜索页 · /admin 管理页
ARCHIVE_ADMIN_HOST / ARCHIVE_ADMIN_PORT 可改监听地址与端口
```

- `/` 搜索页：全文 / 语义检索，渠道与时间筛选，相关度 / 最新排序，关键词高亮、展开全文、复制、看上下文、只看该会话；搜索状态同步在 URL
- `/admin` 管理页：渠道（源路径校验、大小与预估、上次更新时间、**更新（增量）**/**重建（全量）**、实时日志）+ 设置（数据根、Ollama 地址/模型）
- **P5（语义向量 `embed.py`）是单选构建项，默认不做**：勾选（或 `refresh.py --semantic`）才在本次更新/重建里跑；需要 Ollama + `bge-m3`

管理页的数据根默认 `~/dav/archive`；`.admin.json`（repo 根，gitignore）只存 `archive_root` 指针；
渠道源路径与 Ollama 配置写在 `<数据根>/config.json`（admin 写，`channels.py` / `embed.py` / `semantic.py` 读）。

## MCP

接口层只读 `mid/` 与 `model/`。注册 stdio MCP（`~/.claude.json` → `mcpServers.archive`）：

```json
{"type": "stdio",
 "command": "/绝对路径/archive/.venv/bin/python",
 "args": ["/绝对路径/archive/archive_mcp/server.py"],
 "env": {"ARCHIVE_ROOT": "/绝对路径/dav/archive"}}
```

工具：`archive_search`（全文）、`archive_semantic`（语义）、`archive_turns`（相似回合对）、`archive_context`（会话上下文）、`archive_recall`（知识断言）、`archive_style`（风格要点）。

### HTTP 模式（给组网内其他机器用）

```bash
ARCHIVE_HTTP_HOST=10.114.114.4 ARCHIVE_HTTP_PORT=8721 \
  .venv/bin/python -m archive_mcp.http_server
```

- 端点：`POST /mcp`（Streamable HTTP JSON-RPC）、`GET /healthz`（健康检查；该端口**不是网页**，`GET /` 返回 405 是正常的）
- 客户端：`claude mcp add --transport http archive http://10.114.114.4:8721/mcp`
- 可选 `ARCHIVE_HTTP_TOKEN`：设了之后客户端要带 `Authorization: Bearer <token>`
- 语义检索需要服务端能访问 Ollama（`OLLAMA_URL` 可覆盖，默认 `http://127.0.0.1:11434`）
- 只绑 `10.114.114.x` / 回环这类私有地址，不要绑 `0.0.0.0`

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `ARCHIVE_ROOT` | `~/dav/archive` | 数据根（优先级高于 `.admin.json` / `config.json`） |
| `WECHAT_DB_DIR` | macOS 微信容器默认路径 | 微信 `xwechat_files` 目录，或直接指向 `db_storage` |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | 语义检索 / embed 用的 Ollama 地址 |
| `ARCHIVE_EMBED_MODEL` | `bge-m3` | 嵌入模型名（须与 `model/vec` 的模型一致） |
| `ARCHIVE_ADMIN_HOST` / `ARCHIVE_ADMIN_PORT` | `127.0.0.1` / `8790` | admin 网页监听地址 / 端口 |
| `ARCHIVE_HTTP_HOST` / `ARCHIVE_HTTP_PORT` / `ARCHIVE_HTTP_TOKEN` | `0.0.0.0` / `8721` / 空 | HTTP MCP 传输 |

数据根不留任何本机路径：`config.json` 的 `sources` 用 `~/…`（脚本读时 expanduser），空则回退到各渠道默认路径。

## 注意

- `raw/` 只增不改；不要把个人原始数据/密钥/`.env` 提交进 git（`.gitignore` 已忽略 `.env`、`.admin.json`、`.venv`）
- `mid/` 纯脚本可删可重建；`model/` 是昂贵产物：`style_profile*.md` 源在 `scripts/views/profiles/`，`knowledge/out+processed`（`claude -p` 产物）与 `vec/`（bge-m3 向量）重建耗时/费钱
- 系统不删用户数据；重复导入同一渠道按 manifest 增量同步（全量镜像类渠道原地更新，一次性导出类每次一份新快照）
- 未经用户明确要求，不主动摄入新快照 / 新渠道
