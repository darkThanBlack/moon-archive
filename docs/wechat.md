# 微信（wechat）采集与重建手册（macOS）

面向要在这台 Mac 上把微信 4.x 本地数据做成 raw / mid 的用户或 agent。全程只读源库，不修改微信原始数据；
不关闭 SIP、不改 `/Applications/WeChat.app`。实测版本：微信 4.2.1（macOS arm64）；其他 4.x 版本 schema 可能略有差异。

变量约定（下文用）：

```bash
ROOT=~/dav/archive                    # 数据根（或你的 ARCHIVE_ROOT）
SNAP="$ROOT/raw/wechat/2026-01-01_snapshot"   # 你自己的快照目录名
```

## 0. 原理与前提

- 微信把聊天记录存在 `~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<账号目录>/db_storage/`，
  是 **SQLCipher 4** 加密的 SQLite 库（每个 `.db` 一把独立 32 字节 key，key 不在内存里长期保存）。
- 4.1+ 起旧的内存扫描法（`wechat_key_scan.c`）失效，必须用调试器在 CommonCrypto 解密调用处断点抓 key。
- 前提：已安装并登录微信 4.x（macOS）；装了 Xcode Command Line Tools（有 `lldb`、`swift`、`codesign`、`ditto`）；
  Python 环境已 `./scripts/bootstrap.sh`。

## 1. 重签一份 WeChat 副本（让 lldb 能 attach）

原版微信带 Hardened Runtime、没有 `get-task-allow`，`lldb -p` 不能直接附加。做法是复制一份副本、只给副本 ad-hoc 重签：

```bash
scripts/wechat/resign_wechat.sh          # 生成 ~/.cache/wechat-resign/WeChat.app（可传目标目录）
# 等价手动步骤：
#   mkdir -p ~/.cache/wechat-resign && ditto /Applications/WeChat.app ~/.cache/wechat-resign/WeChat.app
#   写 entitlements.plist： <key>com.apple.security.get-task-allow</key><true/>
#   codesign --force --deep --sign - --entitlements entitlements.plist ~/.cache/wechat-resign/WeChat.app
#   xattr -dr com.apple.quarantine ~/.cache/wechat-resign/WeChat.app
open ~/.cache/wechat-resign/WeChat.app   # 启动副本、扫码登录
```

- 原 `/Applications/WeChat.app` 完全不动；SIP 保持开启；重签只影响副本的自动更新（重装即恢复）
- 副本与原版共用同一份 `xwechat_files` 沙箱数据（先关掉原版微信再开副本，避免两个进程同时写库）
- 副本进程名仍为 `WeChat`（`pgrep -x WeChat` 能找到）

## 2. 抓数据库密钥（lldb 断点）

SQLCipher 解密每一页最终会调用 CommonCrypto 的 `CCCrypt` / `CCCryptorCreate` / `CCCryptorCreateWithMode`，
key 作为参数传入（arm64：`CCCrypt`/`CCCryptorCreate` 的 key=x3, len=x4；`CCCryptorCreateWithMode` 的 key=x5, len=x6）。
`scripts/wechat/find_keys_lldb.py` 在这些函数下断点，读 32 字节 key，用 SQLCipher page-1 HMAC 验证它属于哪个库，
命中即写入 `raw/wechat/keys.json`（键是 db 相对路径，值 `{"enc_key": "<64hex>", "salt": "<32hex>"}`）。

推荐用驱动器（短窗口，自动 detach）：

```bash
export WECHAT_DB_DIR="$HOME/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<账号目录>/db_storage"
.venv/bin/python scripts/wechat/run_key_capture.py --seconds 90
# 窗口期内去微信里操作 2 分钟：滚动聊天、打开不同会话、搜索、看朋友圈，触发各库解密
```

或手动 lldb：

```bash
lldb -p $(pgrep -x WeChat) \
  -o "command script import $PWD/scripts/wechat/find_keys_lldb.py" \
  -o "process continue"
# 抓到足够多后 Ctrl-C -> (lldb) process detach -> quit
```

- 每抓到一个会打印 `[find_keys_lldb] KEY FOUND (n/total): <db> = <key>`
- 窗口内所有线程会在每次 CCCrypt 时短暂停顿（微信会卡），所以窗口别太长（60–120s）
- 现有 key 会先复验，可以分多次补齐；重启微信/迁移手机不改 salt → key 不用重抓
- 校验已有 key：

```bash
WECHAT_DB_DIR="<...>/db_storage" .venv/bin/python scripts/wechat/find_keys_lldb.py \
    --verify "$ROOT/raw/wechat/keys.json"
# 输出如 verify: 19 ok, 0 bad, 11 no-key, 30 total dbs
```

- 有些库（如 `biz_message_*`、`media_0`、`bizchat`、`chatbot`、`weclaw` 等）在操作窗口里可能不会打开 → `no-key` 是正常的，
  对应数据不参与导出；`--list-dbs` 可列出所有加密库
- key 默认写到 `$ROOT/raw/wechat/keys.json`（可用 `WECHAT_KEYS_FILE` 覆盖）；这是 raw 的必需文件

## 3. 生成 raw 快照 `raw/wechat/<日期>_snapshot/`

```bash
.venv/bin/python scripts/wechat/make_raw_snapshot.py --account <账号目录名>
# 账号目录名形如 wxid_xxx_1234；xwechat_files 下只有一个账号时可省略 --account
```

固定结构（`manifest.json` 记录全部文件 sha256、db_status 等）：

    raw/wechat/<YYYY-MM-DD>_snapshot/
      db_storage/                  db_storage 的原样副本（APFS clone）
      keys.json                    必需；从 raw/wechat/keys.json 或旧快照 keys 拷贝
      manifest.json
      msg/attach/<md5(username)>/  可选：会话附件（缩略图/中图/高清）
      business/emoticon/           可选：表情缓存

**空间范围选项（先问用户）**：

> 「能不能只保留某些范围内的会话（排除大部分群聊、只留私聊或几个指定的人）？接口/媒体能大幅省空间。」

- 只想带部分会话的附件：`make_raw_snapshot.py --only-chats "wxid_a,123456@chatroom"`（逗号分隔 username）
- 完全不要附件：`--no-attach`（之后 `export_media_thumbs.py` 会跳过缩略图，其余照常）
- 不指定则默认把 `msg/attach` 全部复制（可能很大）
- `msg/video`、`msg/file` 默认不复制（原样留在微信目录里）
- 只复制 `db_storage` 与 keys 也是合法的最小 raw（文本照常导出，媒体/头像/表情包缺失或需联网）

## 4. 从 raw 重建 mid（对应 admin `_wechat_steps`）

以下步骤 admin「更新」会自动串联（`scripts/admin/channels.py` 的 `_wechat_steps`）。手动等价：

```bash
# 4.1 解密（逐页 HMAC 校验 + AES-CBC；不合并 -wal，最新消息可能略滞后于微信界面）
.venv/bin/python scripts/wechat/decrypt_wechat_db.py \
  --db-dir "$SNAP/db_storage" --keys "$SNAP/keys.json" \
  --out-dir "$ROOT/mid/wechat/decrypted"

# 4.2 导出消息（默认全量；可按 --exclude-groups / --only-chats 限范围）
ME=wxid_xxx   # 我的 wxid（账号目录名去掉 _<数字> 后缀）；不传则尝试从源路径探测
.venv/bin/python scripts/wechat/export_wechat.py \
  --decrypted "$ROOT/mid/wechat/decrypted" --out "$ROOT/mid/wechat/export" --me "$ME"
  # 可选：[--exclude-groups] [--only-chats "张三,wxid_xxx"]
# 产物：export/messages.jsonl（每条含 uid=wechat:<server_id>）、export/chats/*.md、export/index.md

# 4.3 图片缩略图（从 raw 快照 msg/attach 复制；自动取最新 raw 快照）
.venv/bin/python scripts/wechat/export_media_thumbs.py \
  --snapshot "$SNAP" --decrypted "$ROOT/mid/wechat/decrypted" \
  --bytes-jsonl "$ROOT/mid/wechat/export/messages.jsonl" --out "$ROOT/mid/wechat/media"
  # 可选：[--exclude-groups] [--only-chats ...]

# 4.4 表情包（按 md5 从 CDN 下载；本地已有文件跳过；失败/429 跳过不中止；已知失败下一次跳过）
.venv/bin/python scripts/wechat/fetch_stickers.py \
  --messages "$ROOT/mid/wechat/export/messages.jsonl" \
  --emoticon-db "$ROOT/mid/wechat/decrypted/emoticon/emoticon.db" \
  --out "$ROOT/mid/wechat/media"

# 4.5 可选：表情包 OCR / 图像分类（macOS Vision；非 macOS/无 swift/失败都自动跳过，不阻塞）
.venv/bin/python scripts/wechat/sticker_semantics.py --media "$ROOT/mid/wechat/media" \
  --messages "$ROOT/mid/wechat/export/messages.jsonl"
# 产物：media/sticker_semantics.jsonl（每行 {md5,ocr,labels}）；并把 sticker 路径/caption/package/ocr/vision_labels 并回 messages.jsonl

# 4.6 联系人头像缩略图（先用 head_image.db 的 BLOB，不够再按 contact.db small_head_url 下载；已有跳过；断网跳过）
.venv/bin/python scripts/wechat/fetch_avatars.py
# 产物：mid/wechat/avatars/<username>.<ext> + index.json
```

然后统一建索引（见 `docs/build.md`）：

```bash
.venv/bin/python scripts/views/refresh.py        # build/stats/style/[embed]/verify
.venv/bin/python scripts/views/knowledge.py candidates
```

## 5. SQLCipher / schema 参考（排查用）

- 参数：page size 4096，reserve 80（末 16B IV + 64B HMAC），AES-256-CBC，raw key，HMAC-SHA512；
  `mac_key = PBKDF2-HMAC-SHA512(enc_key, salt ^ 0x3a, 2, dklen=32)`；page1: `[16B salt][4000B ct][16B IV][64B HMAC]`
- `message/message_<N>.db`：每个会话一张 `Msg_<md5(username)>` 表（按 hash 分 shard）；`Name2Id` 映射
  `real_sender_id -> username`；`local_type = (subtype << 32) | base`：1 文本 / 3 图片 / 34 语音 / 42 名片 /
  43 视频 / 47 表情 / 48 位置 / 49 应用消息（57 引用、5 链接、6 文件、19/24 聊天记录、33/36 小程序…）/ 10000 系统
- `WCDB_CT_message_content == 4`：`message_content` 是 zstd 压缩字节；=0 明文；非文本消息 content 是 XML
- 只解主 `.db`，不并 `-wal`（解密库反映最后一次 checkpoint；要最新行可先正常退出/重开微信触发 checkpoint）
- 手机「备份」目录（`xwechat_files/Backup/<wxid>/<hash>/files/1/<pkg>/`）是私有加密包（魔数 `RMFH`），
  不能直接用 DB 密钥解；电脑端也不会自动同步手机备份（实测）
- 4.x 容器目录：`~/Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files/<账号>/db_storage`；
  旧 3.x 数据在 `~/Library/Application Support/com.tencent.xinWeChat/...`（别动）

## 6. 常规脚本清单

| 脚本 | 作用 |
|---|---|
| `scripts/wechat/resign_wechat.sh` | 复制 WeChat.app 并 ad-hoc 重签（get-task-allow） |
| `scripts/wechat/find_keys_lldb.py` | lldb 断点抓 key / `--verify` 校验 / `--list-dbs` |
| `scripts/wechat/run_key_capture.py` | 定时窗口 attach lldb → 抓 key → detach |
| `scripts/wechat/wechat_key_scan.c` | 旧版内存扫描（4.0 有效，4.1+ 无效，仅参考） |
| `scripts/wechat/trace_sslkey_lldb.py` / `trace_datkey_lldb.py` | 抓 BoringSSL / datakey 的探索探针（备用） |
| `scripts/wechat/decrypt_wechat_db.py` | 逐页解密 SQLCipher 库 |
| `scripts/wechat/wechat_lib.py` / `export_wechat.py` | 解密库解析（zstd、XML）与消息导出 |
| `scripts/wechat/make_raw_snapshot.py` | 生成 raw 快照（`--only-chats` / `--no-attach` 可省空间） |
| `scripts/wechat/export_media_thumbs.py` | 图片缩略图 + media_index + 回填 messages meta |
| `scripts/wechat/fetch_stickers.py` | 表情包下载（增量、失败跳过） |
| `scripts/wechat/sticker_semantics.py` + `sticker_vision.swift` | 可选 OCR/图像分类，并回填 messages |
| `scripts/wechat/fetch_avatars.py` | 联系人头像缩略图（增量、可离线 BLOB） |
| `scripts/wechat/rerender_md.py` | 从 messages.jsonl 重渲染 chats/*.md（开发辅助） |

## 7. 常见问题

- `find_keys_lldb` 打印 `cannot locate db_storage`：设 `WECHAT_DB_DIR` 指向 `.../<账号>/db_storage`
- 解出的库比界面上少最新消息：`-wal` 未合并（见第 5 节）
- 导出里 `from_me` 全为 false：没传 `--me` 且自动探测不到（从账号目录名 `<wxid>_<数字>` 取 `wxid_` 部分）
- 表情包大量 403：CDN 链接过期；不影响主流程，文件已有的继续用
- 非 macOS 机器不能重新采集微信；已有 raw 快照/文本仍可在这里做 mid/model/MCP，只要 `keys.json` 在 raw 里
