"""archive MCP 接口层（只读）。

只依赖数据根（默认 ~/dav/archive，可用 ARCHIVE_ROOT 覆盖）下的 mid/ 与 model/ 产物；
不 import 管线脚本，不碰 raw/ 的内部结构。
"""
