#!/bin/sh
# 每台机器跑一次：在仓库根目录建 .venv 并安装依赖（幂等，可重复执行）。
# .venv 是机器本地产物：不进 git，也不参与 Syncthing 同步（见 ~/st/.stignore）。
set -eu
cd "$(dirname "$0")/.."

pick_python() {
  for c in "${PYTHON:-}" python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    [ -n "$c" ] || continue
    command -v "$c" >/dev/null 2>&1 || continue
    if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
      "$c" -c 'import sys; print(sys.executable)'
      return 0
    fi
  done
  return 1
}

PY=$(pick_python) || {
  echo "需要 Python 3.9+（python3 不在 PATH？可用 PYTHON=/path/to/python3 ./scripts/bootstrap.sh）" >&2
  exit 1
}
echo "python: $PY ($("$PY" -V 2>&1))"

if [ ! -x .venv/bin/python ]; then
  "$PY" -m venv .venv
  echo "created .venv"
else
  echo ".venv exists: $(.venv/bin/python -V 2>&1)"
fi

.venv/bin/python -m pip install -q -r requirements.txt
.venv/bin/python - <<'PY'
import sqlite3, sys
import numpy
print("venv python:", sys.version.split()[0], "| numpy:", numpy.__version__,
      "| sqlite:", sqlite3.sqlite_version)
try:
    sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)")
    print("sqlite fts5: ok")
except Exception as e:  # noqa: BLE001
  raise SystemExit("sqlite fts5 missing: %s" % e)
PY
echo "done"
