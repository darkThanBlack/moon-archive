# 数据根（raw / mid / model）

数据根默认 `~/dav/archive`（`ARCHIVE_ROOT` 可覆盖），与代码仓完全分离。只有三层 + 一个控制面配置文件：

    raw/          原始层：唯一真源，只增不改；按 <channel>/<date>_<method>/ 组织快照
    mid/          中间层：raw → 纯脚本确定性生成，可整体删除重建
    model/        模型层：mid + 模型产出（风格要点 / 知识断言 / 语义向量），按管线独立
    config.json   控制面配置：sources / ollama_url / embed_model

从零构建的流程见 [`build.md`](build.md)；微信的完整采集步骤见 [`wechat.md`](wechat.md)。

---

## raw/ 原始层

每个渠道一个目录。快照目录下的 `manifest.json` 由 `scripts/ingest.py` / `sync.py` / `make_raw_snapshot.py` 生成，
至少包含 `channel / method / acquired_at / fingerprint / files[]`（`files[]` 每项 `path`、`size`、`sha256`）。

### 微信 `raw/wechat/<YYYY-MM-DD>_snapshot/`

    db_storage/                  微信「xwechat_files/<账号>/db_storage」的副本（加密 SQLCipher 库，mtime 保持）
    keys.json                    必需。{db 相对路径: {"enc_key": "<64hex>", "salt": "<32hex>"}}（+ _meta）
    manifest.json                文件清单 + sha256 + db_status（ok / bad / no-key）+ scope
    msg/attach/<md5(username)>/  可选。会话附件（缩略图/中图/高清）；--no-attach / --only-chats 控制
    business/emoticon/           可选。微信表情缓存

- `keys.json` 是解密必需项（`find_keys_lldb.py` / `run_key_capture.py` 抓取后写到 `raw/wechat/keys.json`）；
  没有 key 的库（常见如 `biz_message_*`、`media_0`、`bizchat` 等）标记 `no-key`，不参与解密/导出
- 视频/文件（`msg/video`、`msg/file`）默认不进快照
- 采集命令见 `docs/wechat.md`；`make_raw_snapshot.py` 支持 `--only-chats`（按 username 只复制部分会话的 attach）或 `--no-attach`

### Claude Code `raw/claude-code/<YYYY-MM-DD>_local-transcript/`

    manifest.json                文件清单
    projects/<project>/<id>.jsonl   ~/.claude/projects 的会话转录（原样）
    history.jsonl                 可选（~/.claude/history.jsonl）

来源就是用户本机的 Claude Code 数据目录（默认 `~/.claude/projects`，可在 admin 改）。
全量镜像类来源：只有一份当前快照，增量时原地更新（新增/追加/修改/缺失分类）。

### Cherry Studio `raw/cherry-studio/<YYYY-MM-DD>_export/`

    <导出文件名>.zip              Cherry Studio「备份」导出的 zip（含 Data/…）
    manifest.json

来源是 Cherry Studio 自己导出的备份 zip（在应用的备份设置里配置导出目录/自动备份；常见文件名形如
`cherry-studio.<时间戳>.<主机名>.mac.zip`）。一次性导出类：每份不同 zip 各存一个快照，导出时取 manifest 最新的一份。

### 手工资料 `raw/dish-rd/<YYYY-MM-DD>_manual/<file>.md`

任意手工维护的 Markdown（默认渠道名 `dish-rd`）：`build.py` 直接读 `raw/dish-rd/*/*.md`，
每个 `## ` 标题切一条 `doc` 记录；不会经过 mid 的中间 md。可放 `manifest.json`，也可直接放文件。
`scripts/ingest.py`（`--from` 必填）也可用来复制并生成 manifest：

    python3 scripts/ingest.py dish-rd --method manual --from ~/path/to/file.md

### 采集范围：先问用户

raw 的体量主要来自附件/图片/群里的大量消息。**开始采集前先问用户**：
「能不能只保留一部分会话（比如排除大部分群聊和陌生联系人，只留私聊/几个指定的人）？能大幅省空间。」
- 用户说能 → 微信导出/缩略图用 `export_wechat.py --exclude-groups` 或 `--only-chats "张三,wxid_xxx"`；
  raw 快照的附件用 `make_raw_snapshot.py --no-attach` 或 `--only-chats <username,...>`（不指定就全量）
- 用户说不用/不知道 → 默认全量
- 其余渠道本身很小：给用户来源路径即可（Claude Code 目录 / Cherry Studio 备份 zip / 手工 md 文件），
  不替用户猜路径；来源不在默认位置时把路径填到 admin 设置或 `config.json` 的 `sources`

---

## mid/ 中间层（纯脚本确定性，可整删重建）

    mid/wechat/decrypted/            decrypt_wechat_db.py 输出的明文 SQLite（按库分子目录；不合并 -wal）
    mid/wechat/export/messages.jsonl 每条消息一行（全字段，含 meta）
    mid/wechat/export/chats/*.md    每会话一篇可读 Markdown
    mid/wechat/export/index.md      导出索引
    mid/wechat/media/images_thumb/<md5>.<ext>   图片缩略图
    mid/wechat/media/media_index.jsonl          图片资源索引（并回填 messages.jsonl 的 meta.thumb）
    mid/wechat/media/stickers/<md5>.<ext>       表情包（增量下载；失败跳过）
    mid/wechat/media/stickers_index.jsonl
    mid/wechat/media/sticker_semantics.jsonl    可选：OCR + Vision 标签（macOS Vision，失败则无）
    mid/wechat/avatars/<username>.<ext> + index.json  联系人头像缩略图
    mid/claude-code/<id8>_<slug>.md + index.md
    mid/cherry-studio/<id8>_<slug>.md + index.md
    mid/sync_state/claude-code.txt    sync.py 的最新快照指针（丢了可按 manifest mtime 找到）
    mid/records.sqlite               统一记录表 + 分面 + FTS5（records / records_fts）
    mid/build_meta.json              build.py 的构建元数据（输入指纹/计数）
    mid/style/{turns.jsonl,my_text.jsonl,style_card.md,style_tech_card.md,fewshot_samples.md,style_tech_samples.md}
    mid/knowledge/candidates.jsonl + chunks/chunk_*.jsonl   知识抽取的候选与分块（纯代码）

`mid/records.sqlite` 的统一记录字段：`id, uid, channel, src, ts, time_iso, conv, conv_name, conv_kind,
sender, sender_name, is_me, kind, text, text_seg, meta`；`uid` 稳定（微信 `wechat:<server_id>`；
md 渠道 `<channel>:<文件名>:<序号>`，不依赖目录层名）。

重建：删掉 `mid/` 下的任何内容后跑 `scripts/views/refresh.py [--force]`（或 admin 的更新/重建）即可；
微信渠道需要 raw 快照 + keys（见 `docs/wechat.md`），claude-code/cherry-studio 需要对应 raw 快照。

---

## model/ 模型层（mid + 模型产出，按管线独立）

    model/style/style_profile.md + style_tech_profile.md
        风格要点（给 archive_style 读）。文字源在代码仓 scripts/views/profiles/，由 style.py 每次复制过来；
        可手改，改源文件后重跑 refresh 即可同步
    model/knowledge/out/chunk_*.json      claude -p 抽取出的断言（昂贵、非确定）
    model/knowledge/processed.json        已抽取的 uid 账本（增量）
    model/knowledge/assertions.jsonl      由 out/*.json + candidates 纯代码归并（assertions）
    model/vec/items.jsonl + vec.f16 + meta.json
        bge-m3 语义向量（float16, 1024 维, L2 归一化）；items 顺序固定、只追加新文本
        meta.json: {"model","dim","count","min_len","built_at"}

- 删 `mid` 不会连带删 `model`；模型层子目录可各自重建/清空（vec 可 `embed.py --restart` 重嵌；knowledge 清 `out/processed`
  会触发全量重抽；style profile 可从仓内 profiles 恢复）
- `vec` 换嵌入模型时必须全量重嵌（`--restart`，并同步 `config.json` 的 `embed_model` / 环境变量）；
  只在 `refresh.py --semantic`（admin 勾选 P5）时才跑

---

## config.json（控制面配置）

```json
{
  "sources": {
    "wechat": "~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files",
    "cherry-studio": "~/st/cherry_studio"
  },
  "ollama_url": "http://127.0.0.1:11434",
  "embed_model": "bge-m3"
}
```

- 由 admin 管理页写入（保存源路径 / Ollama 配置），`scripts/admin/channels.py`、`scripts/views/embed.py`、
  `archive_mcp/semantic.py` 读取；环境变量 `WECHAT_DB_DIR` / `OLLAMA_URL` / `ARCHIVE_EMBED_MODEL` 优先于文件
- `sources` 三项都可省略：省略时用各渠道默认路径；家目录下的路径统一存成 `~/…`（跨机器同步配置仍可用）
- 不属于 raw/mid/model 任何一层，是运行时配置；`.admin.json`（repo 根，gitignore）只存 `archive_root`

---

## 规则

- raw 只增不改；同一渠道重复导入按 manifest 增量（new / appended / modified / unchanged / removed）
  - 全量镜像来源（claude-code 会话目录）：只保留一份当前快照，原地更新，不保留历史
  - 一次性导出（cherry-studio zip、wechat snapshot）：每次另存一份快照
- mid 是 raw 的纯脚本函数：可整删重建，不人工编辑
- model 按管线独立管理：style（来源明确，可复制恢复）/ knowledge（贵）/ vec（贵）
- 系统不删用户数据；剔除只做标记
- 未经用户明确要求，不主动摄入新快照 / 新渠道
- 数据根不保存任何本机绝对路径（源码、文档、配置均用 `~/…` 或环境变量）
