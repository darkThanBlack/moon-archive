# 从零构建 archive

面向第一次部署的用户 / agent：从空数据根（默认 `~/dav/archive`）开始，依次构出 **raw → mid → model** 并启动只读接口。
各层的固定结构见 [`data-root.md`](data-root.md)；微信重渠道的详细操作见 [`wechat.md`](wechat.md)。

## 0. 前置条件

| 项 | 用途 |
|---|---|
| Python 3.9+ | 全部脚本（`./scripts/bootstrap.sh` 建 `.venv`，安装 `numpy>=2,<3`） |
| macOS | 只有 **wechat** 渠道采集需要（微信 4.x 客户端、`lldb`、`swift`、`codesign`、`ditto`）；其余渠道 Linux/Windows 也行 |
| Ollama + 嵌入模型（如 `bge-m3`） | `model/vec` 语义检索；不做语义检索可跳过 |
| `claude` CLI（已登录） | `model/knowledge` 的知识抽取（`knowledge.py extract`）；不需要可跳过 |
| 磁盘 | raw 最大（微信附件/媒体），mid 约 raw 的 1/2~1，model 向量约数百 MB |

```bash
./scripts/bootstrap.sh          # 建 .venv，检查 Python 3.9+/sqlite FTS5/numpy
```

设置数据根（默认 `~/dav/archive`，下文的 `$ROOT` 指它）：

```bash
export ARCHIVE_ROOT=~/dav/archive     # 或写 repo 根的 .admin.json {"archive_root": "..."}（admin 页会写）
mkdir -p "$ROOT"
```

## 1. 构建 raw（逐渠道，先做 raw）

> 开始采集前先问用户：「能不能只保留某些范围（比如排除大部分群聊、只留私聊/几个联系人）？可以大幅省空间。」
> 用户能指定就用下面各渠道的 `--only-chats` / `--exclude-groups` 等选项；用户说不用就默认全量。
> 其余渠道的数据源路径用户自己知道；非默认位置填到 `config.json` 的 `sources` 或 admin「设置」。

### 1.1 wechat（重渠道，macOS）

完整命令、重签方案与故障排查见 [`wechat.md`](wechat.md)。概览：

1. 重签一份 WeChat 副本并登录：`scripts/wechat/resign_wechat.sh`，启动副本扫码登录
2. lldb 抓数据库密钥：`scripts/wechat/run_key_capture.py --seconds 90`（期间在微信里滚动聊天/打开会话/看朋友圈），
   得到 `raw/wechat/keys.json`（必需）
3. 做 raw 快照：`scripts/wechat/make_raw_snapshot.py --account <xwechat_files 下的账号目录>`
   （默认自动探测唯一账号；附件太占空间时加 `--no-attach` 或 `--only-chats u1,u2`）
4. raw 固定结构：

        raw/wechat/<YYYY-MM-DD>_snapshot/
          db_storage/  keys.json  manifest.json
          msg/attach/<md5(username)>/...   （可选）
          business/emoticon/...            （可选）

### 1.2 claude-code

源：用户本机的 Claude Code 会话目录（默认 `~/.claude/projects`，同级的 `history.jsonl` 可选）。

```bash
.venv/bin/python scripts/sync.py claude-code --method local-transcript \
    --from ~/.claude/projects --from ~/.claude/history.jsonl
```

（路径不存在/没有 history 就只传 `--from ~/.claude/projects`。）
生成 `raw/claude-code/<YYYY-MM-DD>_local-transcript/`（`projects/...jsonl` + `manifest.json`）。
全量镜像类：重复执行只保留一份当前快照、原地增量更新。

### 1.3 cherry-studio

源：Cherry Studio 应用导出的备份 zip（`cherry-studio.<时间戳>.<主机名>.mac.zip`，在应用里设置导出/自动备份目录）。

```bash
.venv/bin/python scripts/ingest.py cherry-studio --method export --fidelity full --from <备份.zip>
```

生成 `raw/cherry-studio/<YYYY-MM-DD>_export/<zip> + manifest.json`（一次性导出类：每份不同 zip 各一个快照）。

### 1.4 dish-rd / 手工 Markdown

任意手工资料（默认渠道名 `dish-rd`）：直接放 `raw/dish-rd/<YYYY-MM-DD>_manual/<file>.md`，或

```bash
.venv/bin/python scripts/ingest.py dish-rd --method manual --from ~/path/to/file.md
```

`build.py` 直接读 `raw/dish-rd/*/*.md`（每个 `## ` 标题切一条 `doc` 记录）。

## 2. 构建 mid（纯脚本，可重复执行）

最省事的方式是用 admin 管理页（见第 5 节）：每个渠道卡片点「更新（增量）」或「重建（全量）」——它会自动串联
该渠道的 raw→mid 步骤 + `refresh.py` + `knowledge.py candidates/extract/stats`。

纯命令行等价流程：

```bash
# 2.1 渠道的 raw→mid 派生步骤（对应 admin 里各渠道的 _*_steps！）
# wechat：见 docs/wechat.md 的「从 raw 重建 mid」一节（decrypt → export → media → stickers → OCR → avatars）
# claude-code：
.venv/bin/python scripts/export_claude_code.py <最新 raw/claude-code 快照> --out "$ROOT/mid/claude-code"
# cherry-studio：
.venv/bin/python scripts/export_cherrystudio.py <最新快照里的 zip> --out-dir "$ROOT/mid/cherry-studio"
# dish-rd：无派生步骤，build 直接读 raw/dish-rd

# 2.2 构建统一索引 + 自动风格统计 + 校验
.venv/bin/python scripts/views/refresh.py              # 更新：build（输入指纹变才重建）→stats→style→verify
# .venv/bin/python scripts/views/refresh.py --force    # 全量重建 records.sqlite
# .venv/bin/python scripts/views/refresh.py --semantic # 顺便跑 P5 embed.py（可选）

# 2.3 知识抽取的候选（纯代码）
.venv/bin/python scripts/views/knowledge.py candidates
```

mid 产物清单见 `docs/data-root.md`。`verify.py` 会打印条数对账（各渠道 src vs db）与关键词对账（FTS vs LIKE），
必须看到 `ALL OK`。

## 3. 构建 model（模型产出，贵，可按需）

```bash
# 风格要点：源文件在 scripts/views/profiles/style_profile.md / style_tech_profile.md
#   style.py 每次 refresh 时自动复制到 model/style/；要调整人物卡就改仓内这两个源文件
# 语义向量（需要 Ollama + 模型，先在 config.json 或环境变量配好 ollama_url / embed_model）：
.venv/bin/python scripts/views/embed.py             # 增量：给 records 里新增的去重文本补向量
.venv/bin/python scripts/views/embed.py --restart   # 清空重嵌（换嵌入模型时必须）
# 知识断言（需要本机 claude CLI 已登录；会为每个新 chunk 跑一次 `claude -p`）：
.venv/bin/python scripts/views/knowledge.py extract  # 增量（processed.json 账本）
.venv/bin/python scripts/views/knowledge.py stats    # 从 out/*.json 归并 assertions.jsonl
```

跳过 model 也可以：`archive_semantic` 会报不可用，`archive_recall` 返回空，其余工具正常；
`archive_style` 需要 `model/style/*.md`（没有时返回提示文案）。

## 4. 验证

```bash
.venv/bin/python scripts/views/verify.py            # 期望 ALL OK

# 直接测 MCP 工具处理函数（不走网络）
ARCHIVE_ROOT="$ROOT" .venv/bin/python - <<'PY'
import sys; sys.path.insert(0, ".")
import archive_mcp.server as s
for name, args in [("archive_search", {"query": "关键词"}),
                   ("archive_context", {"conv": "某个会话名", "limit": 5}),
                   ("archive_turns", {"query": "你好", "limit": 3}),
                   ("archive_style", {"scene": "chat"}),
                   ("archive_recall", {"query": "喜欢"})]:
    print(name, str(s._HANDLERS[name](args))[:120])
PY
```

## 5. 启动接口

```bash
# 网页：搜索页 / + 管理页 /admin（同一服务）
ARCHIVE_ADMIN_HOST=10.114.114.4 ARCHIVE_ADMIN_PORT=8790 \
  .venv/bin/python scripts/admin/server.py

# MCP：stdio（给本机 Claude Code）
claude mcp add archive --scope user -e ARCHIVE_ROOT="$ROOT" -- "$PWD/.venv/bin/python" "$PWD/archive_mcp/server.py"
# MCP：Streamable HTTP（组网内其他机器）
ARCHIVE_HTTP_HOST=10.114.114.4 ARCHIVE_HTTP_PORT=8721 \
  ARCHIVE_ROOT="$ROOT" .venv/bin/python -m archive_mcp.http_server
# 客户端：claude mcp add --transport http archive http://10.114.114.4:8721/mcp
```

- 网页 8790：`/` 搜索页、`/admin` 管理页
- MCP HTTP 8721：`POST /mcp`、`GET /healthz`（**不是网页**，`GET /` 是 405）
- 只绑 `127.0.0.1` 或私有组网地址（如 `10.114.114.x`），不要绑 `0.0.0.0`
- `config.json` / 环境变量（`ARCHIVE_ROOT`、`OLLAMA_URL`、`ARCHIVE_EMBED_MODEL` 等）见 README

## 6. 日常维护

- **重建 mid**：删除 `$ROOT/mid` 下内容后重新走第 2 节（最快是 admin 里各渠道「更新/重建」）
- **重建 model**：按第 3 节，`embed.py` / `knowledge.py` 增量或 `--restart` / 清 `out+processed` 全量重抽
- **raw 更新**：按第 1 节重新采集（新快照/原地镜像），再跑第 2 节
- 改代码后：`st` 同步到另一台机器并重启服务；只改 `mid/records.sqlite`/`model/style` 时 `archive_search`/`archive_style` 现读文件即可，
  `turns.jsonl` / `assertions.jsonl` / `vec` 有进程内缓存，需要重启 MCP 服务
