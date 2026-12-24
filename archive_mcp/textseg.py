"""检索切分：中文 bigram + 类型化数字实体。

- CJK 连续段切成 bigram（两字窗口），单字段保留自身；
- 拉丁/数字连续段保留为单个 token（转小写）；
- **有显著特征的数字按类型识别并校验**，生成专用 token：
    手机号  -> tel:<11位>  tel4:<后4位>  + 数字 3-gram（供任意片段搜索）
    身份证  -> id:<18/15位>  idbirth:<出生日期>  id4:<后4位>  + 3-gram
    银行卡  -> card:<16-19位>  card4:<后4位>  + 3-gram
    日期    -> date:<YYYYMMDD>（2024-01-01 / 2024年1月1日 / 独立 8 位日期）
    验证码  -> otp:<4-6位>（附近有「验证码/code/verification」等关键词）
  其余数字串不做 3-gram，保留完整 token，避免把普通数字当敏感号段搜索。
为什么不用 FTS5 自带分词：unicode61 把整句当一个 token，
中文子串搜不到；trigram 又对少于 3 字的查询返回 0 行。
"""
import datetime
import re

_CJK_RANGES = "㐀-䶿一-鿿豈-﫿぀-ヿ가-힯"
_CJK = re.compile("[" + _CJK_RANGES + "]")
_CJK_RUN = re.compile("[" + _CJK_RANGES + "]+")
_LATIN = re.compile(r'[A-Za-z0-9][A-Za-z0-9_\-.+#]*')
_W = r"(?<![0-9A-Za-z])"
_E = r"(?![0-9A-Za-z])"

_RE_DATE_SEP = re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)")
_RE_DATE_CN = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日")
_RE_DATE8 = re.compile(r"(?<!\d)(\d{4})(\d{2})(\d{2})(?!\d)")
_RE_PHONE = re.compile(_W + r"(?:\+?86[-\s]?)?1[3-9]\d(?:[-\s]?\d{4}){2}" + _E)
_RE_ID18 = re.compile(_W + r"\d{17}[\dXx]" + _E)
_RE_ID15 = re.compile(_W + r"\d{15}" + _E)
_RE_CARD = re.compile(_W + r"\d{16,19}" + _E)
_OTP_CTX = re.compile(r"验证码|校验码|动态码|确认码|安全码|短信码|验证代码|(?<![A-Za-z])(?:code|verification|otp)(?![A-Za-z])", re.I)
_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_ID_CHECK = "10X98765432"
_QUERY_TOKEN = re.compile(r"([" + _CJK_RANGES + r"]+)|([A-Za-z0-9][A-Za-z0-9_\-.+#]*)")
_NUM_QUERY = re.compile(r"^[+\d][\d\s\-.]*[Xx]?$")


def _is_cjk(ch):
    return bool(_CJK.match(ch))


def _valid_date(y, m, d):
    if not (1900 <= y <= 2100):
        return False
    try:
        datetime.date(y, m, d)
        return True
    except ValueError:
        return False


def _id18_ok(s):
    if not re.fullmatch(r"\d{17}[\dXx]", s):
        return False
    chk = _ID_CHECK[sum(int(c) * w for c, w in zip(s[:17], _ID_WEIGHTS)) % 11]
    if chk != s[17].upper():
        return False
    return _valid_date(int(s[6:10]), int(s[10:12]), int(s[12:14]))


def _id15_ok(s):
    if not re.fullmatch(r"\d{15}", s):
        return False
    return _valid_date(1900 + int(s[6:8]), int(s[8:10]), int(s[10:12]))


def _luhn_ok(s):
    total = 0
    for i, ch in enumerate(reversed(s)):
        n = ord(ch) - 48
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def _trigrams(digits, positions=None):
    """digits 的 3-gram：[(gram, start, end)]。"""
    if positions is None:
        positions = list(range(len(digits)))
    return [(digits[k:k + 3], positions[k], positions[k + 2] + 1)
            for k in range(len(digits) - 2)]


def _typed_matches(text):
    """找出所有类型化数字实体（互不重叠，按位置顺序）。"""
    cands = []

    def add(start, end, prio, kind, payload):
        cands.append((start, end, prio, kind, payload))

    for m in _RE_DATE_SEP.finditer(text):
        y, mo, d = map(int, m.groups())
        if _valid_date(y, mo, d):
            add(m.start(), m.end(), 0, "date", "%04d%02d%02d" % (y, mo, d))
    for m in _RE_DATE_CN.finditer(text):
        y, mo, d = map(int, m.groups())
        if _valid_date(y, mo, d):
            add(m.start(), m.end(), 0, "date", "%04d%02d%02d" % (y, mo, d))
    for m in _RE_PHONE.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if len(digits) == 13 and digits.startswith("86"):
            digits = digits[2:]
        if len(digits) == 11 and digits[0] == "1" and digits[1] in "3456789":
            add(m.start(), m.end(), 1, "phone", digits)
    for m in _RE_ID18.finditer(text):
        if _id18_ok(m.group(0)):
            add(m.start(), m.end(), 2, "id", m.group(0).lower())
    for m in _RE_ID15.finditer(text):
        if _id15_ok(m.group(0)):
            add(m.start(), m.end(), 2, "id", m.group(0))
    for m in _RE_DATE8.finditer(text):
        y, mo, d = map(int, m.groups())
        if _valid_date(y, mo, d):
            add(m.start(), m.end(), 3, "date", "%04d%02d%02d" % (y, mo, d))
    for m in _RE_CARD.finditer(text):
        if _luhn_ok(m.group(0)):
            add(m.start(), m.end(), 4, "card", m.group(0))

    cands.sort(key=lambda c: (c[0], c[2], -(c[1] - c[0])))
    out, end = [], -1
    for c in cands:
        if c[0] < end:
            continue
        out.append(c)
        end = c[1]
    return out


def _typed_units(c):
    s, e, _prio, kind, payload = c
    out = []
    if kind == "date":
        out.append(("date:" + payload, s, e))
    elif kind == "phone":
        n = payload
        out.append(("tel:" + n, s, e))
        out.append(("tel4:" + n[-4:], s, e))
        out.extend(_trigrams(n, [s] * len(n)))
    elif kind == "id":
        n = payload
        out.append(("id:" + n, s, e))
        if re.fullmatch(r"\d{17}[\dx]", n):
            out.append(("idbirth:" + n[6:14], s, e))
        out.append(("id4:" + n[-4:], s, e))
        d = re.sub(r"\D", "", n)
        out.extend(_trigrams(d, [s] * len(d)))
    elif kind == "card":
        n = payload
        out.append(("card:" + n, s, e))
        out.append(("card4:" + n[-4:], s, e))
        out.extend(_trigrams(n, [s] * len(n)))
    return out


def _latin_units(s, start, text):
    if s.isdigit() and 4 <= len(s) <= 6:
        lo = max(0, start - 12)
        hi = min(len(text), start + len(s) + 12)
        if _OTP_CTX.search(text[lo:hi]):
            return [("otp:" + s, start, start + len(s))]
    return [(s, start, start + len(s))]


def _units(text):
    """返回 [(单元, 起始下标, 结束下标)]。"""
    typed = _typed_matches(text)
    nt = len(typed)
    ti = 0
    out = []
    i, n = 0, len(text)
    while i < n:
        if ti < nt and i == typed[ti][0]:
            out.extend(_typed_units(typed[ti]))
            i = typed[ti][1]
            ti += 1
            continue
        if ti < nt and i > typed[ti][0]:
            ti += 1
            continue
        if _is_cjk(text[i]):
            j = i + 1
            while j < n and _is_cjk(text[j]) and not (ti < nt and j == typed[ti][0]):
                j += 1
            run = text[i:j]
            if len(run) == 1:
                out.append((run, i, i + 1))
            else:
                for k in range(len(run) - 1):
                    out.append((run[k:k + 2], i + k, i + k + 2))
            i = j
            continue
        m = _LATIN.match(text, i)
        if m:
            end = m.end()
            if ti < nt and typed[ti][0] < end:
                end = typed[ti][0]
            if end <= i:
                i += 1
                continue
            out.extend(_latin_units(text[i:end].lower(), i, text))
            i = end
            continue
        i += 1
    return out


def segment(text):
    """返回空格分隔的检索单元串（索引侧）。"""
    return " ".join(u for u, _, _ in _units(text))


def terms(query):
    """查询切分，返回单元列表（用于兜底打分 / 摘要定位）。"""
    return segment(query).split()


def spans(text):
    """返回 [(单元, 起始下标, 结束下标)]。"""
    return _units(text)


def segments(query):
    """按空白与标点把查询切成片段，每段带上单元及其位置。"""
    parts = [p for p in re.split(r"[\s,，。、;；:：|/]+", query or "") if p]
    out = []
    for p in parts:
        sp = spans(p)
        if sp:
            out.append((p, sp))
    return out


def _q(t):
    return '"' + t.replace('"', '""') + '"'


def _num_clause(raw):
    """数字型查询片段 -> FTS5 括号子句（OR 各种可能的类型化 token）。"""
    low = raw.strip().lower()
    digits = re.sub(r"\D", "", low)
    cands = []

    def add(c):
        if c and c not in cands:
            cands.append(c)

    if len(digits) == 11 and digits[0] == "1" and digits[1] in "3456789":
        add("tel:" + digits)
    if len(digits) == 13 and digits.startswith("86"):
        rest = digits[2:]
        if rest[0] == "1" and rest[1] in "3456789":
            add("tel:" + rest)
    if re.fullmatch(r"\d{17}[\dx]", low):
        add("id:" + low)
        add("idbirth:" + digits[6:14])
        add("id4:" + low[-4:])
    elif re.fullmatch(r"\d{15}", low):
        add("id:" + low)
        add("id4:" + low[-4:])
    if 16 <= len(digits) <= 19:
        add("card:" + digits)
        add("card4:" + digits[-4:])
    if len(digits) == 4:
        add("tel4:" + digits)
        add("card4:" + digits)
        add("id4:" + digits)
    if 4 <= len(digits) <= 6:
        add("otp:" + digits)
    if len(digits) == 8 and _valid_date(int(digits[:4]), int(digits[4:6]), int(digits[6:8])):
        add("date:" + digits)
        add("idbirth:" + digits)
    add(low)
    if len(digits) >= 3:
        add(" ".join(digits[k:k + 3] for k in range(len(digits) - 2)))
    if not cands:
        return ""
    return "(" + " OR ".join(_q(c) for c in cands) + ")"


def query_expr(query):
    """查询 -> FTS5 MATCH 表达式（匹配 text_seg 列）。"""
    q = (query or "").strip()
    if not q:
        return ""
    if _NUM_QUERY.match(q) and any(c.isdigit() for c in q):
        return _num_clause(q)

    def _cn_date(m):
        y, mo, d = map(int, m.groups())
        return ("%04d%02d%02d" % (y, mo, d)) if _valid_date(y, mo, d) else m.group(0)

    q = _RE_DATE_CN.sub(_cn_date, q)
    parts = []
    for m in _QUERY_TOKEN.finditer(q):
        if m.group(1):
            run = m.group(1)
            if len(run) == 1:
                parts.append(_q(run))
            else:
                for k in range(len(run) - 1):
                    parts.append(_q(run[k:k + 2]))
        else:
            tok = m.group(2)
            if re.fullmatch(r"[+\d][\d\-.]*[Xx]?", tok) and any(c.isdigit() for c in tok):
                parts.append(_num_clause(tok) or _q(tok.lower()))
            else:
                parts.append(_q(tok.lower()))
    return " AND ".join(parts)
