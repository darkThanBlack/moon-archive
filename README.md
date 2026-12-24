# archive — 个人资料档案系统的代码

代码都在这里，用 git 管理。分两层：
- `scripts/`  管线（producer）：ingest / 同步 / 清洗 / 导出 / 建索引
- `archive_mcp/`  MCP 接口层（consumer，只读）：只读数据根（`$ARCHIVE_ROOT`，默认 `~/dav/archive`）下的 `mid/` 和 `model/`，
  不 import 管线脚本，不碰 `raw/`

数据不在本仓里，默认路径 `~/dav/archive`，三层 + 一个配置文件：

    raw/        原始层：唯一真源，只增不改（按 <channel>/<date>_<method>/ 组织快照）
    mid/        中间层：从 raw 用纯脚本确定性生成，可整体删除重建
    model/      模型层：mid + 模型产出（风格要点 / 知识断言 / 语义向量）
    config.json 控制面配置：各渠道源路径、ollama_url、embed_model（admin 页面写）

分层规则见 `docs/data-root.md`：

- raw 不可变；mid 是 raw 的纯脚本函数，可删可重建；model 是模型层产物，按管线独立
- 重复导入同一渠道 = 增量同步：以上一份快照为基准，只处理新增/变化，无变化不建快照
- 未经用户明确要求不主动 ingest
- 全部派生都在 mid / model，不污染 raw
- 系统不删用户数据；剔除只做标记

## 环境（每台机器一次）

```bash
./scripts/bootstrap.sh        # 建仓库内 .venv 并装 requirements.txt（幂等；需要 Python 3.9+）
```

`.venv/` 是机器本地产物（类似 Pods 目录：不进 git、不参与 Syncthing 同步），本机与远端各自建、各自用；
服务定义和文档里的 `.venv/bin/python` 都指向仓库内这份。

## 目录

    scripts/       管线：归档、同步、清洗、建索引、导出
    archive_mcp/   MCP 接口层（只读 mid + model）
    docs/          设计笔记（data-root.md / wechat.md 等）

## HTTP 模式（组网内其他机器用）

默认的 MCP 是 stdio（本机进程）。要给 EasyTier 组网里别的机器用，加一个 HTTP 传输：

```bash
ARCHIVE_HTTP_HOST=10.114.114.4 ARCHIVE_HTTP_PORT=8721 \
  .venv/bin/python -m archive_mcp.http_server
```

客户端（组网内任意机器）：

```bash
claude mcp add --transport http archive http://10.114.114.4:8721/mcp
```

可选 `ARCHIVE_HTTP_TOKEN`：设了之后客户端要带 `Authorization: Bearer <token>`。
`GET /healthz` 是健康检查。语义检索同样需要本机有 Ollama + bge-m3（`OLLAMA_URL` 可覆盖）。

## 环境变量

- `ARCHIVE_ROOT` — 数据根，默认 `~/dav/archive`（`archive_mcp` 和 `scripts/` 管线都认）
- `WECHAT_DB_DIR` — 微信 `xwechat_files` 目录（默认 `~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files`）
  其余来源路径（wechat / claude-code / cherry-studio）在数据根的 `config.json` 的 `sources` 里配置，admin 页面可改
- `OLLAMA_URL` — 语义检索用的 Ollama 地址（默认 `http://127.0.0.1:11434`；`config.json` 的 `ollama_url` 可覆盖默认值，环境变量优先）
- `ARCHIVE_EMBED_MODEL` — 嵌入模型名（默认 `bge-m3`；`config.json` 的 `embed_model` 可覆盖默认值，环境变量优先）
  微信联系人头像缩略图缓存在 `<数据根>/mid/wechat/avatars/`（`scripts/wechat/fetch_avatars.py`，先用 head_image.db 的 BLOB，缺的按 contact.db 的 small_head_url 下载；本地已有跳过，网络不可用跳过）

## 管理 GUI（admin）

    .venv/bin/python scripts/admin/server.py      # → 搜索页 http://127.0.0.1:8790/  ·  管理页 /admin
    # 环境变量 ARCHIVE_ADMIN_HOST / ARCHIVE_ADMIN_PORT

两个页面（同一个服务）：
- `/` 搜索页（给用户）：全文 / 语义两种检索；筛选（渠道、会话类型、消息类型、时间范围、只看我发的）；
  相关度 / 最新排序；关键词高亮、展开全文、复制、看上下文（同会话前后 3 条）、只看该会话；
  结果多时「加载更多」；搜索状态同步在 URL 上（刷新 / 收藏可复原）
- `/admin` 管理页（给开发者）：渠道 + 设置 两个 tab —— 数据根 / Ollama 地址模型 / 各渠道源路径（「选择…」调用 macOS 原生目录选择器）/
  环境与版本 / 路径校验 / 源大小与预估 / 上次更新时间 / **更新（增量）** 与 **重建（全量）** + 实时日志

设置写入 `<数据根>/config.json`（`sources` / `ollama_url` / `embed_model`）；repo 根的 `.admin.json` 只存 `archive_root` 指针。

**P5（语义向量 embed.py）是一个单独的构建选项，默认不做**：页面「构建时包含 P5 语义向量」勾选后
（或 `refresh.py --semantic`），本次 update/rebuild 才会跑 `embed.py`；没勾就不跑。
勾选前会检查 Ollama + bge-m3（`ollama pull bge-m3`），不满足不让跑。

环境变量 `OLLAMA_URL` / `ARCHIVE_EMBED_MODEL` 优先于 `config.json`。
