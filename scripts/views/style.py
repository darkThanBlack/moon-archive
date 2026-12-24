#!/usr/bin/env python3
"""P3 风格语料：从 mid/records.sqlite 抽「我发的」消息 + 微信回合对 + 风格统计。

产物（mid/style/ 自动部分；风格要点由仓内 scripts/views/profiles/ 复制到 model/style/）:
  my_text.jsonl       我发的文本（所有渠道）
  turns.jsonl         微信回合对：对方上一条 text → 我的回复 text（≤600s）
  style_card.md       风格统计（长度/开头/结尾/标点/口头禅/高频 bigram…）
  fewshot_samples.md  一组（30）多样化回合对样例，供人工/模型挑 few-shot
"""
import os
import json
import re
import sqlite3
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path

ARCHIVE = Path(os.environ.get("ARCHIVE_ROOT") or (Path.home() / "dav/archive")).expanduser()
_SENDER_PREFIX = re.compile(r"^[^\n:]{1,64}:\n")


def strip_sender(t: str) -> str:
    """群聊里别人消息的 text 带 `sender:\n` 前缀，剥掉。"""
    return _SENDER_PREFIX.sub("", t or "", count=1)
HERE = Path(__file__).resolve().parent
DB = ARCHIVE / "mid/records.sqlite"
OUT = ARCHIVE / "mid/style"
MODEL_OUT = ARCHIVE / "model/style"
PROFILES = HERE / "profiles"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    MODEL_OUT.mkdir(parents=True, exist_ok=True)
    for fn in ("style_profile.md", "style_tech_profile.md"):
        src = PROFILES / fn
        if src.exists():
            dst = MODEL_OUT / fn
            if not dst.exists() or dst.read_bytes() != src.read_bytes():
                dst.write_bytes(src.read_bytes())
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)

    # 1) my_text: 所有渠道里 is_me=1 的 text 记录
    my_cols = "id, channel, ts, time_iso, conv, conv_name, conv_kind, kind, text"
    my_rows = c.execute(
        f"SELECT {my_cols} FROM records WHERE is_me=1 AND kind='text' ORDER BY ts, id"
    ).fetchall() if False else c.execute(
        f"SELECT {my_cols} FROM records WHERE is_me=1 AND kind='text'"
    ).fetchall()
    my_rows.sort(key=lambda r: (r[2] is None, r[2], r[0]))
    with (OUT / "my_text.jsonl").open("w", encoding="utf-8") as f:
        for r in my_rows:
            f.write(json.dumps({
                "id": r[0], "channel": r[1], "ts": r[2], "time_iso": r[3], "conv": r[4],
                "conv_name": r[5], "conv_kind": r[6], "text": r[8]}, ensure_ascii=False) + "\n")

    # 2) turns: 微信回合对
    rows = c.execute(
        "SELECT id, conv, conv_name, conv_kind, ts, time_iso, is_me, kind, text "
        "FROM records WHERE channel='wechat' ORDER BY conv, ts, id").fetchall()
    byconv = {}
    for r in rows:
        byconv.setdefault(r[1], []).append(r)

    turns = []
    for conv, rs in byconv.items():
        for i in range(1, len(rs)):
            a, b = rs[i - 1], rs[i]
            if b[6] == 1 and b[7] == "text" and a[6] == 0 and a[7] == "text" and b[4] and a[4]:
                gap = b[4] - a[4]
                if 0 <= gap <= 600:
                    turns.append({
                        "conv": conv, "conv_name": b[2], "conv_kind": b[3],
                        "ts": b[4], "time_iso": b[5],
                        "prompt": strip_sender(a[8]), "reply": strip_sender(b[8]), "gap_sec": gap,
                    })
    turns.sort(key=lambda x: x["ts"])
    with (OUT / "turns.jsonl").open("w", encoding="utf-8") as f:
        for t in turns:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    # 3) style_card.md
    wx = [r for r in my_rows if r[1] == "wechat"]
    texts = [r[8].strip() for r in wx]
    lens = sorted(len(t) for t in texts)
    n = len(lens)

    def pct(p):
        return lens[min(n - 1, int(n * p))]

    def opening(t, k=2):
        return t.strip()[:k]

    def ending(t, k=2):
        return t.strip()[-k:]

    top_exact = Counter(texts).most_common(25)
    top_open = Counter(opening(t) for t in texts if len(t) >= 2).most_common(20)
    top_end = Counter(ending(t) for t in texts if len(t) >= 2).most_common(20)
    punct = Counter()
    for t in texts:
        for ch in "？！…。，、~":
            if ch in t:
                punct[ch] += 1
    bracket_emoji = Counter()
    import re
    for t in texts:
        for m in re.findall(r"\[[^\[\]\s]{1,8}\]", t):
            bracket_emoji[m] += 1

    cjk_bigrams = Counter()
    for t in texts:
        run = ""
        for ch in t + " ":
            if "一" <= ch <= "鿿":
                run += ch
            else:
                for k in range(len(run) - 1):
                    cjk_bigrams[run[k:k + 2]] += 1
                run = ""

    gaps = sorted(t["gap_sec"] for t in turns)
    reply_lens = [len(t["reply"]) for t in turns]

    lines = []
    lines.append("# 风格卡（自动统计，微信·我发的·文本）\n")
    lines.append(f"- 我发的微信文本消息：**{len(texts)}** 条（全部渠道 my_text: {len(my_rows)}）")
    lines.append(f"- 长度：中位 {statistics.median(lens)} 字 · 平均 {statistics.mean(lens):.1f} · p90 {pct(0.9)} · p99 {pct(0.99)} · 最长 {lens[-1]}")
    lines.append(f"- ≤4 字：{sum(1 for l in lens if l <= 4)}（{sum(1 for l in lens if l <= 4)/n*100:.0f}%） · 单字：{sum(1 for l in lens if l <= 1)}\n")
    lines.append("## 最高频的整句 / 短语（Top 25）\n")
    lines.append("| 文本 | 次数 |\n|---|---:|")
    for t, k in top_exact:
        cell = t.replace("|", "\\|")[:40]
        lines.append(f"| {cell} | {k} |")
    lines.append("\n## 常用开头（前 2 字）\n")
    lines.append(" ".join(f"`{w}`×{k}" for w, k in top_open))
    lines.append("\n## 常用结尾（后 2 字）\n")
    lines.append(" ".join(f"`{w}`×{k}" for w, k in top_end))
    lines.append("\n## 标点使用（出现该标点的消息数）\n")
    lines.append(" ".join(f"`{ch}` {punct[ch]}" for ch in "？！…。，、~"))
    lines.append("\n## 方括号表情（Top 20）\n")
    lines.append(" ".join(f"`{w}`×{k}" for w, k in bracket_emoji.most_common(20)))
    lines.append("\n## 高频双字（bigram，Top 40）\n")
    lines.append(" ".join(f"`{w}`×{k}" for w, k in cjk_bigrams.most_common(40)))
    lines.append("\n## 回合对（对方 text → 我的回复 text）\n")
    lines.append(f"- 数量：{len(turns)}")
    lines.append(f"- 回复间隔：中位 {statistics.median(gaps):.0f}s · p25 {gaps[len(gaps)//4]:.0f}s · p75 {gaps[len(gaps)*3//4]:.0f}s")
    lines.append(f"- 我的回复长度：中位 {statistics.median(reply_lens):.0f} 字 · 平均 {statistics.mean(reply_lens):.1f}")
    lines.append(f"- 按会话类型：" + str(dict(Counter(t["conv_kind"] for t in turns))))
    (OUT / "style_card.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    # 4) fewshot samples: 均匀抽样 30 条（按 ts 等距），限制长度
    import random
    random.seed(7)
    pick = [t for t in turns if 0 < len(t["prompt"]) <= 80 and 0 < len(t["reply"]) <= 80]
    sample = random.sample(pick, min(30, len(pick))) if pick else []
    sample.sort(key=lambda x: x["ts"])
    fl = ["# few-shot 样例（随机 30 条回合对，供挑选/人工检查）\n"]
    for i, t in enumerate(sample, 1):
        fl.append(f"### {i}. {t['time_iso']} · {t['conv_name']} [{t['conv_kind']}]")
        fl.append(f"- 对方：{t['prompt']}")
        fl.append(f"- 我：{t['reply']}")
        fl.append("")
    (OUT / "fewshot_samples.md").write_text("\n".join(fl), encoding="utf-8")

    # 5) 技术向风格卡：claude-code / cherry-studio 里我发的「非提问」消息（纠正、指示、判断）
    #    提问/纠正混在一起时问句多只是 session 结构决定的，不算风格；先剔除问句再统计。
    junk_re = re.compile(r"^\s*(<task-notification|<system|<command-name|<local-command|\[Request interrupted|\[Image|/compact|This session is being continued)")
    qend_re = re.compile(r"[？?]\s*$|(吗|对吗|是吧|是不是|能否|是否|如何|怎么|为什么|什么|呢)\s*[？?]?\s*$")
    code_re = re.compile(r"```.*?```", re.S)

    def strip_code(t):
        return code_re.sub("", t).strip()

    tech_rows = [r for r in my_rows if r[1] != "wechat"]
    tech_clean = []
    for r in tech_rows:
        t = r[8].strip()
        if junk_re.search(t):
            continue
        t = strip_code(t)
        if t:
            tech_clean.append((r, t))
    tech_nonq = [(r, t) for r, t in tech_clean if not qend_re.search(t) and "？" not in t and "?" not in t]
    tech_short = [t for _, t in tech_nonq if 0 < len(t) < 400]

    tl = sorted(len(t) for t in tech_short)
    tn = len(tl)

    def tpct(p):
        return tl[min(tn - 1, int(tn * p))]

    markers = ["不要", "应该", "可以", "直接", "不需要", "我的意思是", "不是", "保持", "必须", "不能",
               "别", "先", "再", "但是", "而不是", "因为", "所以", "然后", "用", "即可", "只", "都"]
    mk = Counter()
    for t in tech_short:
        for w in markers:
            if w in t:
                mk[w] += 1
    t_open = Counter(t[:2] for t in tech_short).most_common(15)
    t_end = Counter(t[-2:] for t in tech_short).most_common(15)
    t_punct = Counter()
    for t in tech_short:
        for ch in "？！。，、；：":
            if ch in t:
                t_punct[ch] += 1

    tlines = []
    tlines.append("# 技术向风格卡（自动统计，claude-code / cherry-studio · 我发的 · 非提问消息）\n")
    tlines.append(f"- 技术渠道我发的文本：**{len(tech_rows)}** 条；剔 junk/代码块后 {len(tech_clean)}；再剔问句后 {len(tech_nonq)} 条（统计用 <400 字：{tn} 条）")
    if tn:
        tlines.append(f"- 长度：中位 {statistics.median(tl)} 字 · 平均 {statistics.mean(tl):.1f} · p90 {tpct(0.9)} · 最长 {tl[-1]}")
        tlines.append(f"- 分渠道：" + str(dict(Counter(r[1] for r, _ in tech_nonq))))
        tlines.append("\n## 常用开头（前 2 字）\n")
        tlines.append(" ".join(f"`{w}`×{k}" for w, k in t_open))
        tlines.append("\n## 常用结尾（后 2 字）\n")
        tlines.append(" ".join(f"`{w}`×{k}" for w, k in t_end))
        tlines.append("\n## 句式/态度词（出现该词的消息数）\n")
        tlines.append(" ".join(f"`{w}`×{k}" for w, k in mk.most_common(24)))
        tlines.append("\n## 标点使用（出现该标点的消息数）\n")
        tlines.append(" ".join(f"`{ch}` {t_punct[ch]}" for ch in "？！。，、；："))
    (OUT / "style_tech_card.md").write_text("\n".join(tlines) + "\n", encoding="utf-8")

    # 技术向 few-shot：非提问的纠正/指示/判断，随机 30 条（截断长消息）
    import random as _random
    _random.seed(11)
    tech_pool = [t for t in tech_short if 8 <= len(t) <= 220]
    tech_sample = _random.sample(tech_pool, min(30, len(tech_pool))) if tech_pool else []
    tfl = ["# 技术向样例（随机 30 条非提问消息，供挑选 few-shot）\n"]
    for i, t in enumerate(tech_sample, 1):
        tfl.append(f"### {i}.")
        tfl.append(t.replace("\n", " ")[:200])
        tfl.append("")
    (OUT / "style_tech_samples.md").write_text("\n".join(tfl), encoding="utf-8")

    print(f"my_text: {len(my_rows)} · turns: {len(turns)}")
    print(f"written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
