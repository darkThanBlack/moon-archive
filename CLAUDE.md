# archive 系统

本仓是 archive 的代码；数据根默认 `~/dav/archive`（可用 `ARCHIVE_ROOT` 覆盖），分三层 + 控制面配置：
`raw/`（原始层，只增不改，唯一真源）、`mid/`（中间层，纯脚本确定性生成，可重建）、`model/`（模型层产物），
`config.json`（渠道源路径 / Ollama 地址 / 嵌入模型）。

- 文档：`README.md`（总览/运行）、`docs/build.md`（从零构建全流程 + 每个渠道的 raw 获取方法）、
  `docs/data-root.md`（各层固定结构与规则）、`docs/wechat.md`（微信重渠道完整步骤）。
- 环境：每台机器跑一次 `./scripts/bootstrap.sh`（建 `.venv`，装 `numpy>=2,<3`）；`.venv` 不进 git / 不同步。
- 采集顺序：先按 `docs/build.md` 建 `raw/`（用户说能只留部分会话就用 `--only-chats` / `--exclude-groups` 省空间），
  再跑 `scripts/views/refresh.py`（或 admin 页的更新/重建）建 `mid/`，需要时再跑 `embed.py` / `knowledge.py` 建 `model/`。
- 不要把个人原始数据、密钥、`.env`、`.admin.json`、venv 提交进 git；未经用户明确要求不要 ingest 新渠道/新快照。

有一个 user 级 MCP 服务 `archive`（`archive_mcp/server.py`，只读数据根的 `mid/` 与 `model/`，不碰 `raw/`），工具：

- `archive_search` — 全文搜（微信 / Claude Code / Cherry Studio / 手工文档）；按会话精确筛用 `conv_id`（wxid）或 `conv_name`（显示名）
- `archive_convs` — 列出有数据的会话（wxid / 显示名 / 类型 / 条数），单选筛选用
- `archive_semantic` — 语义（向量）搜，换了说法也能找（需要 Ollama + 嵌入模型）
- `archive_turns` — 找相似「对方说 X → 我回 Y」历史回合对
- `archive_context` — 某会话最近 N 条消息
- `archive_recall` — 用户定过的 rule / preference / decision / fact
- `archive_style` — 用户的风格要点（chat / tech 两份）

## 用户说「用我的口吻回复：<消息>」时

1. `archive_context(conv=<对方名或 wxid>, limit=20)` 看上下文（不知道 conv 就用 archive_search 查）
2. `archive_turns(query=<对方那句>, conv=<同上>, limit=3~5)` 找最像的旧回合对当 few-shot
3. `archive_style()` 读风格要点
4. 给 2–3 条候选回复（短、口语、可带表情；符合 style 的句长/标点习惯）
5. 只输出候选，**不要**替用户发送；说明哪条最像、为什么（一句话）

## 用户问「我以前怎么定的 / 我说过什么」时

先 `archive_recall`，再 `archive_search` / `archive_semantic` 补原文。
