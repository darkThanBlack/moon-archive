# archive 数据根

数据根默认 `~/dav/archive`（可用 `ARCHIVE_ROOT` 覆盖），与代码仓完全分离。

## 收录范围

raw = 与我相关的所有资料（不只是我写的）：
- 我写的：聊天、会话、回答、回帖、文档
- 我关注的 / 收藏的：收藏夹内容、剪藏、读过的文章
- 指针：书签、链接（以后再说）

## 分层

数据根只有三层 + 一个控制面配置文件：

    raw/       原始层 —— 唯一真源，只增不改；按 <channel>/<date>_<method>/ 组织快照
    mid/       中间层 —— 从 raw 用纯脚本确定性生成，可整体删除重建
    model/     模型层 —— mid + 模型产出（昂贵产物，按管线独立）
    config.json 控制面配置 —— archives 源路径、Ollama 地址与嵌入模型

各层内容：

    raw/wechat/<date>_snapshot/
        db_storage/  keys.json  backup_list.json  manifest.json
        msg/attach/  msg/attach 等会话附件
        business/emoticon/
    mid/wechat/{decrypted,export,media,avatars}/
    mid/claude-code/*.md
    mid/cherry-studio/*.md
    mid/sync_state/
    mid/records.sqlite
    mid/build_meta.json
    mid/style/{turns.jsonl,my_text.jsonl,style_card.md,style_tech_card.md,fewshot_samples.md,style_tech_samples.md}
    mid/knowledge/{candidates.jsonl,chunks/}
    model/style/{style_profile.md,style_tech_profile.md}   ← 文字源在代码仓 scripts/views/profiles/，style.py 复制过来
    model/knowledge/{out/*.json,processed.json,assertions.jsonl}   ← `claude -p` 抽取（昂贵）
    model/vec/{items.jsonl,vec.f16,meta.json}                      ← bge-m3 嵌入（昂贵）

`config.json`（原 `admin_config.json`）字段：

    {"sources": {"wechat": "~/...", "claude-code": "~/...", "cherry-studio": "~/..."},
     "ollama_url": "http://127.0.0.1:11434",
     "embed_model": "bge-m3"}

由 admin 页面写入，`scripts/admin/channels.py` / `scripts/views/embed.py` / `archive_mcp/semantic.py` 读取；
环境变量优先于配置文件。repo 根的 `.admin.json` 只存 `archive_root` 指针。

## 规则

- raw 只增不改；重复导出作为新快照保留，不覆盖；剔除只做标记，不删文件
- mid 是 raw 的纯脚本函数：可整体删除重建，不参与人工编辑
- model 是模型层产物，按管线独立（风格要点 / 知识断言 / 向量），可按需重跑
- 系统不删用户数据
- 再次导入同一渠道 = 增量同步：以上一份快照的 manifest 为基准，只处理新增/变化；无变化不建快照
- 全量镜像类来源（如 claude-code 会话目录）只保留一份当前快照，原地更新，不保留历史；
  一次性导出类（每次内容不同）每次一份快照
- raw / mid / model 各有各的同步与备份策略，互不混合
- 未经用户明确要求，不主动摄入新快照 / 新渠道（任何渠道都不擅自 ingest）

## 手工资料与投递

系统没有手工投递口。手工资料两种方式进入 raw：

- 直接放到 `raw/<channel>/<date>_manual/`（自己维护文件和 `manifest.json`）
- 用 `scripts/ingest.py <channel> --from <路径>` 复制到 `raw/<channel>/<date>_<method>/`，并算 sha256、写 `manifest.json`

`ingest.py` 的 `--from` 必填；只复制，不动源文件。

## 渠道状态

- 已导入：`dish-rd`、`claude-code`、`cherry-studio`、`wechat`
- 明确排除：obsidian / joplin / llmwiki（用户定：废弃）；Apple 备忘录（无作用）；git 提交信息（会被 AI 提交污染）
- 暂不考虑：QQ、钉钉；浏览器书签/历史（属整理层）
- 低优先 / 暂缓：知乎、NGA、B站、抖音（无自己写的内容，只算兴趣资料；最多收"收藏清单"）
- 专业 / 日常：不在 raw 分；在 mid 元数据里打 `domain` / `relation` 标签

## 代码对应

- 管线：`scripts/`（ingest / sync / 渠道导出 / views 构建 / wechat 脚本）
- 接口层：`archive_mcp/` 只读 `mid/` 与 `model/`（见 `archive_mcp/README.md`、`archive_mcp/root.py`）
- 中间层写入：`scripts/views/*` 写 `mid/`，其中 `knowledge.py` 的 candidates/chunks 写 `mid/knowledge/`，
  out/processed/assertions 写 `model/knowledge/`
