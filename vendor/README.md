# vendor

第三方解码库，原样拷贝（MIT license，见 `LICENSE.*`）：

- `ccl_chromium_reader/` ← https://github.com/cclgroupltd/ccl_chromium_reader （master, 2026-12-16 下载）
  功能：读 Chromium/Electron 的 LevelDB、V8 序列化、Blink 值、IndexedDB。
- `ccl_simplesnappy/` ← https://github.com/cclgroupltd/ccl_simplesnappy
  依赖：LevelDB 块 Snappy 解压。

用途：解码 Cherry Studio 等 Electron 应用导出的 IndexedDB（`IndexedDB/file__0.indexeddb.leveldb`）。
脚本：`scripts/read_cherrystudio.py`。
注意：包 `__init__` 会 import brotli/zstd（未用到），脚本里用 stub 绕过。
