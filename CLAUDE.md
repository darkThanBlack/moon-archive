# archive 系统

代码仓；数据在 `~/dav/archive/`，分三层：`raw/`（原始层，只增不改）/ `mid/`（中间层，纯脚本生成、可重建）/ `model/`（模型层产物），加一个控制面配置 `config.json`。本仓 README / `docs/data-root.md` 有分层规则。
有一个 user 级 MCP 服务 `archive`（`archive_mcp/server.py`，用本仓 `.venv/bin/python` 跑；只读数据根 `$ARCHIVE_ROOT` 默认 `~/dav/archive` 的 `mid/` 与 `model/`，不碰 `raw/`），提供只读工具：

- `archive_search` — 全文搜（24 万条：微信 / Claude Code / Cherry Studio / 菜品台账）
- `archive_semantic` — 语义（向量）搜，换了说法也能找
- `archive_turns` — 找相似「对方说 X → 我回 Y」历史回合对
- `archive_context` — 某微信会话最近 N 条消息
- `archive_recall` — 用户定过的 rule / preference / decision / fact
- `archive_style` — 用户的风格要点

## 用户说「用我的口吻回复：<消息>」时

1. `archive_context(conv=<对方名或 wxid>, limit=20)` 看上下文（不知道 conv 就用 archive_search 查）
2. `archive_turns(query=<对方那句>, conv=<同上>, limit=3~5)` 找最像的旧回合对当 few-shot
3. `archive_style()` 读风格要点
4. 给 2–3 条候选回复（短、口语、可带表情；符合 style 的句长/标点习惯）
5. 只输出候选，**不要**替用户发送；说明哪条最像、为什么（一句话）

## 用户问「我以前怎么定的 / 我说过什么」时

先 `archive_recall`，再 `archive_search` / `archive_semantic` 补原文。
