#!/usr/bin/env python3
"""archive admin：渠道定义、源路径校验、环境探测、更新/重建动作。"""
import hashlib
import json
import os
import platform
import plistlib
import sqlite3
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
ADMIN_CFG = REPO / ".admin.json"


def _saved_root():
    try:
        return json.loads(ADMIN_CFG.read_text(encoding="utf-8")).get("archive_root")
    except Exception:
        return None


def default_archive_root():
    return str(Path.home() / "dav/archive")


ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or _saved_root() or default_archive_root()).expanduser()
PY = sys.executable
SCRIPTS = REPO / "scripts"
VIEWS = SCRIPTS / "views"
WX = SCRIPTS / "wechat"
CONFIG = ARCHIVE / "config.json"

ORDER = ["wechat", "claude-code", "cherry-studio", "dish-rd"]
META = {
    "wechat": ("微信", "微信 4.x 本地加密库 → 解密 → 导出消息"),
    "claude-code": ("Claude Code", "~/.claude/projects 的会话转录 → raw 快照 → Markdown 视图"),
    "cherry-studio": ("Cherry Studio", "Cherry Studio 备份 zip → raw → 每个 topic 一篇 Markdown"),
    "dish-rd": ("菜品研发台账", "手工提供的 Markdown 台账（无自动来源）"),
}


def default_source(ch):
    if ch == "wechat":
        return os.environ.get("WECHAT_DB_DIR") or str(
            Path.home() / "Library/Containers/com.tencent.xinWeChat/Data/Documents/xwechat_files")
    if ch == "claude-code":
        return str(Path.home() / ".claude/projects")
    if ch == "cherry-studio":
        return str(Path.home() / "st/cherry_studio")
    return ""


def _portable_path(path) -> str:
    """家目录内的路径存成 ~/…，这样同一份配置跨机器同步可用。"""
    p = Path(path).expanduser()
    try:
        rel = p.relative_to(Path.home())
    except ValueError:
        return str(p)
    return "~" if str(rel) == "." else "~/" + str(rel)


def set_archive_root(path: str):
    """切换数据根（记在 repo/.admin.json；环境变量 ARCHIVE_ROOT 优先于文件）。"""
    global ARCHIVE, CONFIG
    p = Path(path).expanduser()
    cfg = {}
    try:
        cfg = json.loads(ADMIN_CFG.read_text(encoding="utf-8"))
    except Exception:
        pass
    cfg["archive_root"] = _portable_path(p)
    ADMIN_CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    ARCHIVE = p
    CONFIG = p / "config.json"
    os.environ["ARCHIVE_ROOT"] = str(p)


def ollama_conf():
    """(base_url, model)：环境变量 > config.json > 默认值。"""
    cfg = _load_cfg()
    url = (os.environ.get("OLLAMA_URL") or cfg.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/")
    model = os.environ.get("ARCHIVE_EMBED_MODEL") or cfg.get("embed_model") or "bge-m3"
    return url, model


def set_ollama(url: str, model: str):
    cfg = _load_cfg()
    cfg["ollama_url"] = (url or "").rstrip("/")
    cfg["embed_model"] = (model or "").strip()
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


def ollama_installed():
    import shutil
    return bool(shutil.which("ollama") or Path("/Applications/Ollama.app").exists())


def _ollama_models():
    base, _ = ollama_conf()
    try:
        with urllib.request.urlopen(base + "/api/tags", timeout=1.5) as r:
            return [m.get("name", "") for m in json.loads(r.read()).get("models", [])]
    except Exception:
        return None


def _model_present(names, model):
    return any(n == model or n == model + ":latest" or n.startswith(model + ":") for n in names)


def _ollama_ready():
    names = _ollama_models()
    _, model = ollama_conf()
    return bool(names is not None and _model_present(names, model))


def _load_cfg():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def source_path(ch) -> Path:
    p = _load_cfg().get("sources", {}).get(ch) or default_source(ch)
    return Path(p).expanduser() if p else Path("")


def set_source(ch, path: str):
    cfg = _load_cfg()
    cfg.setdefault("sources", {})[ch] = _portable_path(path) if (path or "").strip() else ""
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")


# ---------- validators ----------

def _wx_db(p: Path):
    """给 xwechat_files 或 .../db_storage，返回 db_storage 目录或 None。"""
    p = Path(p).expanduser()
    if not p.exists():
        return None
    if p.name == "db_storage" and (p / "message").is_dir():
        return p
    c = sorted(p.glob("*/db_storage"))
    if c:
        return c[0]
    if (p / "db_storage").is_dir():
        return p / "db_storage"
    return None


def _cs_zip(p: Path):
    p = Path(p).expanduser()
    if p.is_file() and p.suffix.lower() == ".zip":
        return p
    if not p.is_dir():
        return None
    zs = sorted(p.glob("*.zip"), key=lambda x: x.stat().st_mtime, reverse=True)
    return zs[0] if zs else None


def validate(ch, p: Path):
    """-> (status: ok|warn|error|na, message)"""
    if ch == "dish-rd":
        return "na", "手工维护，无自动更新来源"
    if ch == "wechat":
        # raw 快照优先：有快照时不需要本机安装微信/源路径存在
        snap = _latest_snapshot("wechat")
        if snap and (snap / "db_storage").is_dir():
            if not _wechat_keys_path():
                return "error", "raw 微信快照缺少 keys.json"
            bl = _wechat_backup_list_path()
            return "ok", "raw 快照 %s · keys ✓ · %s" % (
                snap.name, ("backup_list: " + bl.name) if bl else "backup_list 无（全量导出）")
    if not str(p):
        return "error", "未设置路径"
    if not p.exists():
        return "error", f"路径不存在：{p}"
    if ch == "wechat":
        db = _wx_db(p)
        if not db:
            return "error", "找不到 db_storage（raw/wechat 无快照，源路径也没有 xwechat_files）"
        if not _wechat_keys_path():
            return "warn", "db_storage 找到，但 raw 缺少 keys.json（需先抓密钥）"
        return "ok", f"db_storage: {db.name}（{db.parent.name}）"
    if ch == "claude-code":
        js = list(p.glob("*/*.jsonl")) or list(p.glob("*.jsonl"))
        if not js:
            return "error", "没找到 *.jsonl 会话文件（应指向 ~/.claude/projects）"
        return "ok", f"{len(js)} 个会话 jsonl"
    if ch == "cherry-studio":
        z = _cs_zip(p)
        if not z:
            return "error", "没找到 cherry-studio*.zip 备份（应指向备份 zip 或其所在目录）"
        return "ok", f"最新备份：{z.name}"
    return "ok", ""


def effective_size_path(ch, p: Path):
    if ch == "wechat":
        db = _wx_db(p)
        return db or p
    if ch == "cherry-studio":
        return _cs_zip(p) or p
    return p


def _du(path: Path) -> int:
    try:
        out = subprocess.check_output(["du", "-sk", str(path)], stderr=subprocess.DEVNULL)
        return int(out.split()[0]) * 1024
    except Exception:
        return 0


def human_size(n: int) -> str:
    v = float(n)
    for u in ("B", "KB", "MB", "GB"):
        if v < 1024 or u == "GB":
            return (f"{v:.1f} {u}" if v < 100 else f"{v:.0f} {u}").replace(".0 ", " ")
        v /= 1024
    return ""


def estimate(size: int) -> str:
    mb = size / 1e6
    if mb < 20:
        return "很快"
    if mb < 300:
        return "快"
    if mb < 2000:
        return "中等"
    return "慢"


# ---------- environment ----------

def _has_fts5():
    try:
        sqlite3.connect(":memory:").execute("create virtual table t using fts5(x)")
        return True
    except Exception:
        return False


def _ollama_status():
    base, model = ollama_conf()
    names = _ollama_models()
    if names is None:
        return "未运行 / 连不上 %s" % base
    if _model_present(names, model):
        return "运行中 · %s ✓" % model
    return "运行中 · 缺模型 %s（ollama pull %s）" % (model, model)


_cache = {}


def _claude_version():
    if "cc" not in _cache:
        try:
            _cache["cc"] = subprocess.check_output(["claude", "--version"], text=True,
                                                    stderr=subprocess.DEVNULL).strip()
        except Exception:
            _cache["cc"] = "未安装"
    return _cache["cc"]


def _app_version(app):
    try:
        with open(Path("/Applications") / app / "Contents/Info.plist", "rb") as f:
            return plistlib.load(f).get("CFBundleShortVersionString") or "?"
    except Exception:
        return None


def system_env():
    return [
        {"label": "系统", "value": f"macOS {platform.mac_ver()[0]} · {platform.machine()}"},
        {"label": "Python", "value": platform.python_version()},
        {"label": "SQLite", "value": f"{sqlite3.sqlite_version} · FTS5 {'✓' if _has_fts5() else '✗'}"},
        {"label": "Ollama", "value": _ollama_status()},
    ]


def channel_env(ch, p: Path):
    out = []
    if ch == "wechat":
        v = _app_version("WeChat.app")
        out.append({"label": "微信", "value": v or "未找到 /Applications/WeChat.app"})
        db = _wx_db(p)
        if db:
            out.append({"label": "账号目录", "value": db.parent.name})
        kp = _wechat_keys_path()
        if kp:
            try:
                n = len([k for k in json.loads(kp.read_text()) if not k.startswith("_")])
                out.append({"label": "密钥", "value": f"{n} 把"})
            except Exception:
                pass
    elif ch == "claude-code":
        out.append({"label": "Claude Code", "value": _claude_version()})
    elif ch == "cherry-studio":
        v = _app_version("Cherry Studio.app")
        out.append({"label": "Cherry Studio", "value": v or "未找到应用"})
        if p.is_dir():
            out.append({"label": "备份 zip", "value": f"{len(list(p.glob('*.zip')))} 个"})
    elif ch == "dish-rd":
        out.append({"label": "来源", "value": "手工维护"})
    return out


def _fmt_ts(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else None


def last_update(ch):
    p = {
        "wechat": ARCHIVE / "mid/wechat/export/messages.jsonl",
        "claude-code": ARCHIVE / "mid/claude-code",
        "cherry-studio": ARCHIVE / "mid/cherry-studio",
        "dish-rd": ARCHIVE / "raw/dish-rd",
    }[ch]
    if not p.exists():
        return None
    if p.is_file():
        return _fmt_ts(p.stat().st_mtime)
    mt = max((f.stat().st_mtime for f in p.rglob("*") if f.is_file()), default=None)
    return _fmt_ts(mt)


def state():
    chs = []
    for ch in ORDER:
        name, desc = META[ch]
        p = source_path(ch)
        st, msg = validate(ch, p)
        size = 0
        if st in ("ok", "warn") and p.exists():
            size = _du(effective_size_path(ch, p))
        chs.append({
            "id": ch, "name": name, "desc": desc,
            "source": str(p), "default_source": default_source(ch),
            "is_default": str(p) == str(Path(default_source(ch)).expanduser()) if default_source(ch) else True,
            "status": st, "message": msg,
            "size": size, "size_text": human_size(size) if size else "",
            "estimate": estimate(size) if size else "",
            "env": channel_env(ch, p),
            "last_update": last_update(ch),
        })
    return {"archive_root": str(ARCHIVE), "default_root": default_archive_root(),
            "sys_env": system_env(), "channels": chs,
            "mid_exists": (ARCHIVE / "mid/records.sqlite").exists(),
            "vec_exists": (ARCHIVE / "model/vec/vec.f16").exists(),
            "ollama_ready": _ollama_ready(),
            "ollama": _ollama_status(),
            "ollama_installed": ollama_installed(),
            "ollama_url": ollama_conf()[0],
            "embed_model": ollama_conf()[1]}


# ---------- actions ----------

def _run(cmd, env, log):
    log("$ " + " ".join(str(c) for c in cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         bufsize=1, env=env)
    for line in p.stdout:
        log(line.rstrip("\n"))
    rc = p.wait()
    if rc != 0:
        raise RuntimeError("命令失败 (exit %d): %s" % (rc, cmd[1]))


def _latest_snapshot(channel):
    d = ARCHIVE / "raw" / channel
    cands = sorted(d.glob("*/manifest.json"), key=lambda x: x.stat().st_mtime)
    return cands[-1].parent if cands else None


def _wechat_keys_path():
    """keys.json 以 raw 为准：raw/wechat/keys.json > 最新快照里的 keys.json。"""
    cands = [ARCHIVE / "raw/wechat/keys.json"]
    snap = _latest_snapshot("wechat")
    if snap:
        cands.append(snap / "keys.json")
    for c in cands:
        if c.exists():
            return c
    return None


def _wechat_backup_list_path():
    """backup_list.json 可选：raw/wechat/backup_list.json > 最新快照里的；都没有返回 None（全量导出）。"""
    cands = [ARCHIVE / "raw/wechat/backup_list.json"]
    snap = _latest_snapshot("wechat")
    if snap:
        cands.append(snap / "backup_list.json")
    for c in cands:
        if c.exists():
            return c
    return None


def _sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _zip_in_raw(channel, zip_path: Path):
    h = _sha256(zip_path)
    for m in (ARCHIVE / "raw" / channel).glob("*/manifest.json"):
        try:
            d = json.loads(m.read_text(encoding="utf-8"))
        except Exception:
            continue
        for f in d.get("files", []):
            if f.get("sha256") == h:
                return True
    return False


def _run_soft(cmd, env, log, what):
    """可选出错不阻塞主流水线：失败只记 WARN。"""
    try:
        _run(cmd, env, log)
    except Exception as e:  # noqa: BLE001
        log("WARN %s 失败，跳过：%s" % (what, e))


def _wechat_me(snap, db):
    """从 raw 快照 manifest.source 或 db 路径里的 <wxid>_<digits> 推出我的 wxid。"""
    import re as _re
    cand = []
    if snap and (snap / "manifest.json").exists():
        try:
            cand.append(str(json.loads((snap / "manifest.json").read_text(encoding="utf-8")).get("source", "")))
        except Exception:  # noqa: BLE001
            pass
    if db:
        cand.append(str(db))
    for c in cand:
        for part in c.split("/"):
            m = _re.match(r"^(wxid_[a-z0-9]+)_\d+$", part)
            if m:
                return m.group(1)
    return ""


def _wechat_steps(env, log):
    mid = ARCHIVE / "mid/wechat"
    snap = _latest_snapshot("wechat")
    db = (snap / "db_storage") if snap and (snap / "db_storage").is_dir() else _wx_db(source_path("wechat"))
    if not db:
        raise RuntimeError("找不到微信 db_storage（raw/wechat 无快照，源路径也没有）")
    keys = _wechat_keys_path()
    if not keys:
        raise RuntimeError("raw/wechat 缺少 keys.json")
    bl = _wechat_backup_list_path()
    env["WECHAT_DB_DIR"] = str(db)
    log(f"db: {db} | keys: {keys} | backup_list: {bl or '(无 → 全量导出)'}")
    _run([PY, str(WX / "decrypt_wechat_db.py"), "--db-dir", str(db), "--keys", str(keys),
          "--out-dir", str(mid / "decrypted")], env, log)
    me = _wechat_me(snap, db)
    cmd = [PY, str(WX / "export_wechat.py"), "--decrypted", str(mid / "decrypted"),
           "--out", str(mid / "export")]
    if bl:
        cmd += ["--list", str(bl)]
    if me:
        cmd += ["--me", me]
    else:
        log("WARN 无法确定我的 wxid（--me 未传），from_me 将全部为 false")
    _run(cmd, env, log)
    if snap:
        cmd = [PY, str(WX / "export_media_thumbs.py"), "--snapshot", str(snap),
               "--decrypted", str(mid / "decrypted"),
               "--bytes-jsonl", str(mid / "export/messages.jsonl"),
               "--out", str(mid / "media")]
        if bl:
            cmd += ["--list", str(bl)]
        _run_soft(cmd, env, log, "export_media_thumbs")
    else:
        log("WARN 无 raw 快照，跳过图片缩略图（export_media_thumbs）")
    _run_soft([PY, str(WX / "fetch_stickers.py"), "--messages", str(mid / "export/messages.jsonl"),
               "--emoticon-db", str(mid / "decrypted/emoticon/emoticon.db"),
               "--out", str(mid / "media")], env, log, "fetch_stickers")
    _run_soft([PY, str(WX / "sticker_semantics.py"), "--media", str(mid / "media"),
               "--messages", str(mid / "export/messages.jsonl")], env, log, "sticker_semantics")
    _run_soft([PY, str(WX / "fetch_avatars.py")], env, log, "fetch_avatars")


def _claude_code_steps(env, log):
    src = source_path("claude-code")
    hist = src.parent / "history.jsonl"
    cmd = [PY, str(SCRIPTS / "sync.py"), "claude-code", "--method", "local-transcript", "--from", str(src)]
    if hist.exists():
        cmd += ["--from", str(hist)]
    _run(cmd, env, log)
    snap = _latest_snapshot("claude-code")
    if not snap:
        raise RuntimeError("raw/claude-code 下没有快照")
    out = ARCHIVE / "mid/claude-code"
    out.mkdir(parents=True, exist_ok=True)
    for f in out.glob("*.md"):
        f.unlink()
    _run([PY, str(SCRIPTS / "export_claude_code.py"), str(snap), "--out", str(out)], env, log)


def _cherry_steps(env, log):
    z = _cs_zip(source_path("cherry-studio"))
    if not z:
        raise RuntimeError("找不到 cherry-studio 备份 zip")
    if _zip_in_raw("cherry-studio", z):
        log(f"zip 已在 raw 中：{z.name}（跳过 ingest）")
    else:
        _run([PY, str(SCRIPTS / "ingest.py"), "cherry-studio", "--method", "export",
              "--fidelity", "full", "--from", str(z)], env, log)
    snap = _latest_snapshot("cherry-studio")
    if not snap:
        raise RuntimeError("raw/cherry-studio 下没有快照")
    zip_in_snap = next(snap.glob("*.zip"), None)
    if not zip_in_snap:
        raise RuntimeError("raw/cherry-studio 快照里没有 zip")
    _run([PY, str(SCRIPTS / "export_cherrystudio.py"), str(zip_in_snap),
          "--out-dir", str(ARCHIVE / "mid/cherry-studio")], env, log)


def run_channel(ch: str, mode: str, log, semantic=False):
    """mode: update | rebuild · semantic: 是否执行 P5（embed.py）"""
    if semantic and not _ollama_ready():
        _, _m = ollama_conf()
        raise RuntimeError("Ollama 未运行或没有模型 %s，无法执行 P5（语义向量）——先 ollama pull %s 并保持 ollama serve" % (_m, _m))
    env = os.environ.copy()
    env["ARCHIVE_ROOT"] = str(ARCHIVE)
    env["PYTHONUNBUFFERED"] = "1"
    log(f"== {ch} · {'全量重建' if mode == 'rebuild' else '更新'} ==")
    if ch == "wechat":
        _wechat_steps(env, log)
    elif ch == "claude-code":
        _claude_code_steps(env, log)
    elif ch == "cherry-studio":
        _cherry_steps(env, log)
    elif ch == "dish-rd":
        log("dish-rd 没有外部源，跳过 raw 导出（直接用 raw/dish-rd）")
    log("== mid refresh ==")
    cmd = [PY, str(VIEWS / "refresh.py")]
    if mode == "rebuild":
        cmd.append("--force")
    if semantic:
        cmd.append("--semantic")
        log("P5 语义向量：本次包含 embed.py")
    else:
        log("P5 语义向量：跳过（未勾选）")
    _run(cmd, env, log)
    log("== knowledge（增量抽取）==")
    _run([PY, str(VIEWS / "knowledge.py"), "candidates"], env, log)
    _run([PY, str(VIEWS / "knowledge.py"), "extract"], env, log)
    _run([PY, str(VIEWS / "knowledge.py"), "stats"], env, log)
    log("== done ==")
