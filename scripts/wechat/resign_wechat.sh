#!/bin/sh
# 把 /Applications/WeChat.app 复制一份并 ad-hoc 重签（只加 get-task-allow），方便 lldb attach。
# 原 /Applications/WeChat.app 不动，不需要关闭 SIP。
# 用法: scripts/wechat/resign_wechat.sh [目标目录，默认 ~/.cache/wechat-resign]
set -eu
SRC="${WECHAT_APP:-/Applications/WeChat.app}"
BASE="${1:-$HOME/.cache/wechat-resign}"
DEST="$BASE/WeChat.app"
[ -d "$SRC" ] || { echo "not found: $SRC" >&2; exit 1; }
mkdir -p "$BASE"
rm -rf "$DEST"
ditto "$SRC" "$DEST"
ENT="$BASE/entitlements.plist"
cat > "$ENT" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>com.apple.security.get-task-allow</key>
  <true/>
</dict>
</plist>
PLIST
codesign --force --deep --sign - --entitlements "$ENT" "$DEST"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
codesign -dv --entitlements - "$DEST" 2>&1 | grep -E 'Identifier|Signature|flags|get-task-allow' || true
echo "resigned copy: $DEST"
echo "next: open \"$DEST\"  （扫码登录后，用 docs/wechat.md 的 lldb 流程抓 key）"
