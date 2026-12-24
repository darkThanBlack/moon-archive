#!/usr/bin/env python3
"""mid 变了之后跑这一条：build（指纹变了才重建）→ stats → style → [embed] → verify。

embed.py（P5 语义向量）是单独的构建选项，默认不做：
  加 --semantic 才会跑 embed.py（需要 Ollama + bge-m3）。
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def steps(semantic=False):
    s = ["build.py", "stats.py", "style.py"]
    if semantic:
        s.append("embed.py")
    s.append("verify.py")
    return s


def main() -> int:
    argv = sys.argv[1:]
    force = "--force" in argv
    semantic = "--semantic" in argv
    for s in steps(semantic):
        print(f"\n=== {s} ===", flush=True)
        cmd = [sys.executable, str(HERE / s)]
        if force and s == "build.py":
            cmd.append("--force")
        r = subprocess.run(cmd)
        if r.returncode != 0:
            print(f"{s} failed (exit {r.returncode})", file=sys.stderr)
            return r.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
