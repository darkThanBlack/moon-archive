"""数据根解析：接口层对数据目录的唯一假设。

数据根（默认 ~/dav/archive，可用 ARCHIVE_ROOT 覆盖）分三层：
  raw/    原始数据（只增不改）
  mid/    中间层（raw → 纯脚本生成的确定性派生）
  model/  模型层（mid + 模型产出：风格要点、知识断言、向量）
接口层只读 mid/ 和 model/。
"""
import os
from pathlib import Path


def archive_root() -> Path:
    v = os.environ.get("ARCHIVE_ROOT")
    return Path(v).expanduser() if v else Path.home() / "dav/archive"


def mid_dir() -> Path:
    return archive_root() / "mid"


def model_dir() -> Path:
    return archive_root() / "model"


def records_db() -> Path:
    return mid_dir() / "records.sqlite"


def turns_file() -> Path:
    return mid_dir() / "style" / "turns.jsonl"


def assertions_file() -> Path:
    return model_dir() / "knowledge" / "assertions.jsonl"


def style_file(scene: str = "chat") -> Path:
    name = "style_tech_profile.md" if scene == "tech" else "style_profile.md"
    return model_dir() / "style" / name


def vec_dir() -> Path:
    return model_dir() / "vec"
