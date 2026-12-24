# 微信数据导出（wechat）

状态：已跑通微信 4.2.1（macOS arm64）：密钥 19/30、解密（message_0..6 等）、导出到 `mid/wechat/export/`。

## 数据位置（macOS 沙箱容器）

- 容器：`~/Library/Containers/com.tencent.xinWeChat/Data/`
- 4.x 数据：`.../Data/Documents/xwechat_files/<wxid>/db_storage/`（26 个 SQLCipher 库）
  - `message/message_0..3.db`：每会话一张 `Msg_<md5(username)>` 表，按 hash 分到 4 个 shard
  - `session/session.db`（SessionTable）、`contact/contact.db`（contact：username/remark/nick_name）
  - `message_fts.db`、`message_resource.db`、`favorite/`、`sns/`、`emoticon/`、`biz_message_0..3.db` 等
- 3.x 旧数据仍在 `.../Library/Application Support/com.tencent.xinWeChat/2.0b4.0.9/`（别动）

## 取密钥（4.2.x）

- **4.1+ 起不再在内存里留 `x'<64hex key><32hex salt>'` 字符串** → 内存扫描无效
- 方法：
  1. 复制一份 WeChat.app（`ditto`）到临时目录，只用 entitlement `com.apple.security.get-task-allow` 做 ad-hoc 重签（原 `/Applications/WeChat.app` 不动、不关 SIP）→ 启动副本、扫码登录
  2. `lldb -p <pid>` attach，在 `libcommonCrypto` 的 `CCCrypt` / `CCCryptorCreate` / `CCCryptorCreateWithMode` 下断点
  3. `scripts/wechat/find_keys_lldb.py` 从调用参数抓 `enc_key`，用 page-1 salt 做 HMAC 验证 → 写 `~/dav/archive/raw/wechat/keys.json`
  4. 断点会让微信很卡；用 `run_key_capture.py --seconds 90` 短窗口：期间在微信里操作触发各库解密，到点自动退出
- 校验：`python3 scripts/wechat/find_keys_lldb.py --verify ~/dav/archive/raw/wechat/keys.json`
- 重启微信/手机迁移都不改 salt → key 不用重抓（verify 仍是 13 ok）

## 解密

- SQLCipher 4：page 4096、reserve 80（IV 16 + HMAC 64）、HMAC-SHA512、AES-256-CBC、
  `mac_key = PBKDF2-HMAC-SHA512(enc_key, salt ^ 0x3a, 2)`
- `decrypt_wechat_db.py`：只读、逐页校验 HMAC 后解密；只解主 `.db`（不并 `-wal`）
- 管线输出到 `mid/wechat/decrypted/`（用 `--out-dir` 显式指定）

## 4.2.1 schema 要点（message_*.db）

- 每会话一张表 `Msg_<md5(username)>`；`Name2Id` 把 `real_sender_id` 对回 username；"我" = `wxid_...`
- 列：`local_id, server_id, local_type, sort_seq, real_sender_id, create_time, message_content, compress_content, packed_info_data, source, WCDB_CT_message_content`
- `local_type = (subtype << 32) | base`：1 文本 / 3 图片 / 34 语音 / 42 名片 / 43 视频 / 47 表情 /
  48 位置 / 49 应用消息（57 引用、5 链接、6 文件、19/24 聊天记录、33/36 小程序…）/ 10000 系统
- `WCDB_CT_message_content == 4` → `message_content` 是 **zstd** 压缩字节（magic `28 b5 2f fd`）；= 0 明文
- 非文本消息的 content 是 XML（`<msg><img|emoji|voicemsg|...>`）
- 导出：`export_wechat.py`（import `wechat_lib.py` 的公共函数）→ `mid/wechat/export/`
- 原人工预览 CLI `export_wechat_preview.py` 已删除（`derived/wechat/preview` 也已删）；公共函数拆到 `wechat_lib.py`，预览不再需要

## 管线步骤（`scripts/admin/channels.py` 的 `_wechat_steps`）

1. 从 raw 最新快照的 `db_storage` 解密（`keys.json` 从 raw 取、必需；`backup_list.json` 可选，缺省全量导出）→ `mid/wechat/decrypted/`
2. `export_wechat.py` → `mid/wechat/export/`
3. `export_media_thumbs.py`（图片缩略图，自动取最新 raw 快照）→ `mid/wechat/media/`
4. `fetch_stickers.py`（表情包，缺的才下载；429/418 等错误跳过不中止）→ `mid/wechat/media/`
5. `sticker_semantics.py`（可选：macOS + swift 可用时跑 `sticker_vision.swift` 做 OCR/图像分类，并把 sticker 路径/caption/package/ocr/vision_labels 合并回 `messages.jsonl`；环境不支持则跳过、不阻塞）
6. `fetch_avatars.py`（头像，本地已有跳过、缺的下载；网络不可用跳过）→ `mid/wechat/avatars/`

## 手机备份（`Backup/`）

- 目录：`.../xwechat_files/Backup/<wxid>/<hash>/files/1/<pkg>/{ChatPackage,Index,Media}`
- 文件魔数 `RMFH`（pkg_info.dat 里 `WXGBACKUPPACKAGEPREFIX`）；载荷熵 ~8.0 → 加密
- 不是 SQLite/SQLCipher，用现有 DB 密钥解不了；未找到公开格式资料
- 要读需拿备份密钥（可能要在"恢复"流程时用 lldb 抓 CCCrypt 用的 key）
- 电脑端不会自动同步手机备份（实测）

## 风险

- 个人自用、本地、不外传。chatlog 2025-10 被微信官方函件要求删库 → 生态在收缩
- ad-hoc 重签只影响微信自动更新（官网重装即恢复）；不关 SIP

## raw 快照（2026-12-17）

`~/dav/archive/raw/wechat/2026-12-17_snapshot/` —— 按备份清单瘦身：
- `db_storage/`（30 个加密库，19 有 key / 11 无 key）、`keys.json`、`backup_list.json`
- `msg/attach/<chat-hash>/` 仅 46 个清单会话（45 个有 attach；缩略图+中图+高清，1.7G）
- `business/emoticon/`（69M 表情缓存）
- 不含 `msg/video`、`msg/file`（决策：视频/文件不要）
- `manifest.json`：文件清单 + sha256 + 每 db key 状态
- 生成脚本：`scripts/wechat/make_raw_snapshot.py`
- 验证：`WECHAT_DB_DIR=.../db_storage WECHAT_KEYS_FILE=.../keys.json find_keys_lldb.py --verify .../keys.json` → 19 ok / 0 bad / 11 no-key

快照里的 `keys.json` / `backup_list.json` 现在是管线脚本读取的源头：`keys.json` 必需，
`backup_list.json` 可选（缺省全量导出所有有消息的会话）。

## 从 raw 离线重建

```bash
S=~/dav/archive/raw/wechat/2026-12-17_snapshot
python3 scripts/wechat/decrypt_wechat_db.py --db-dir "$S/db_storage" --keys "$S/keys.json" \
    --out-dir ~/dav/archive/mid/wechat/decrypted        # 19 ok / 11 no-key
python3 scripts/wechat/export_wechat.py \
    --decrypted ~/dav/archive/mid/wechat/decrypted \
    --out ~/dav/archive/mid/wechat/export               # --list 可选，不给则全量
```
（`export_wechat.py` 的 `--decrypted` / `--out` 默认就在 `mid/wechat/` 下；raw snapshot 里也带 `backup_list.json`）
