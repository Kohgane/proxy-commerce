"""영어 화면 가드의 연장통 — 그린 화면(HTML)과 JS·사전·템플릿 파일만 읽는다(파이썬 소스 글자는 안 읽는다).

- `walk`            : 그린 화면을 한 번 훑어 — 사람 눈·귀에 닿는 글자(본문 + 속성)에 남은 한글, `lang="ko"` 섬 개수,
                      스크립트(인라인·데이터·`src`), 인라인 이벤트 손잡이(`onclick=…`), 스타일 글을 모은다.
                      `lang="ko"` 섬, 공통 푸터의 사업자 표기, 심어 둔 사용자 데이터(센티널)는 뺀다.
- `js_literals`     : JS 글의 문자열·정규식 글자와, 그 글자가 `kt(`/`ktn(`의 첫 인자인지. `\\uXXXX`로 적힌 한글도 푼다
                      (`|tojson`이 그렇게 적는다).
- `hangul_in_json`  : `<script type="application/json">` 같은 데이터 스크립트의 글자.
- `hangul_in_css`   : 스타일 글의 문자열(`content: "…"`).
- `hangul_in_api`   : JSON 응답의 사람용 칸에 남은 한글.
- `lang_blocks`     : 템플릿의 `{% if EN %}…{% else %}…{% endif %}` 블록(사전 검사가 잠금표와 견준다).
"""
from __future__ import annotations

import hashlib
import json
import re
from html.parser import HTMLParser

HANGUL = re.compile(r"[\u3131-\u318e\uac00-\ud7a3]")
ATTRS = ("placeholder", "title", "aria-label", "aria-description", "aria-placeholder", "aria-roledescription",
         "aria-valuetext", "alt", "value", "label")
API_FIELDS = ("message", "msg", "error", "errors", "reason", "notice", "detail", "hint", "warning", "label")
#: 문장이 아니라 **등록된 이름**이 들어가는 자리(공통 푸터의 상호·대표자) — 한글이어도 번역 누락이 아니다. 섬으로 세지도 않는다.
DATA_REGIONS = ("site-footer",)
SHELL_MARK = "data-i18n-shell"
#: 사용자 데이터(상품 제목)를 담은 `lang="ko"` 자리(`i18n.ko_data`) — 섬으로 세지 않는다. 그 대신 안의 글자는 **그대로 잰다**:
#: 심어 둔 데이터(센티널)가 아닌 한글이 있으면 번역 누락으로 걸린다(이 표식으로 우리 문장을 숨길 수 없다).
DATA_MARK = "data-i18n-data"
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
#: 닫는 태그를 안 적어도 되는 요소 — 여는 태그를 만나면 앞의 어떤 요소가 닫히는가, 어디까지만 거슬러 올라가는가.
_IMPLIED_END = {
    "li": ({"li"}, {"ul", "ol", "menu"}),
    "dt": ({"dt", "dd"}, {"dl"}),
    "dd": ({"dt", "dd"}, {"dl"}),
    "td": ({"td", "th"}, {"tr", "table"}),
    "th": ({"td", "th"}, {"tr", "table"}),
    "tr": ({"tr", "td", "th"}, {"table", "thead", "tbody", "tfoot"}),
    "thead": ({"thead", "tbody", "tfoot", "tr", "td", "th"}, {"table"}),
    "tbody": ({"thead", "tbody", "tfoot", "tr", "td", "th"}, {"table"}),
    "tfoot": ({"thead", "tbody", "tfoot", "tr", "td", "th"}, {"table"}),
    "option": ({"option"}, {"select", "datalist", "optgroup"}),
    "optgroup": ({"option", "optgroup"}, {"select"}),
    "p": ({"p"}, {"div", "section", "article", "main", "body", "td", "th", "li", "blockquote", "form", "template"}),
}
_JS_TYPES = ("", "text/javascript", "application/javascript", "module")


def _strip(text: str, sentinels) -> str:
    for s in sentinels:
        text = text.replace(s, "")
    return text


class _Walker(HTMLParser):
    def __init__(self, sentinels, data_ok=()):
        super().__init__(convert_charrefs=True)
        self.sentinels = tuple(sentinels)
        self.data_ok = set(data_ok or ())
        self.stack: list[tuple[str, bool]] = []            # (태그, 한국어 섬 안인가)
        self.found: list[tuple[str, str]] = []
        self.islands = 0                                    # 화면 몫의 `lang="ko"` 섬(본문 안팎 어디든)
        self.data_marks = 0                                 # 사용자 데이터 자리(`data-i18n-data`) — 섬이 아니다
        self.shell_islands = 0                              # 껍데기 표식(`data-i18n-shell`)이 붙은 섬
        self.main_lang = None
        self.html_lang = None
        self.scripts: list[dict] = []                       # {"type", "src", "text"}
        self.handlers: list[tuple[str, str]] = []           # (어디, JS 글) — onclick 등
        self.styles: list[str] = []
        self._raw = None                                    # 지금 모으는 script/style

    @property
    def inline_scripts(self) -> list[str]:
        return [s["text"] for s in self.scripts if not s["src"] and s["type"] in _JS_TYPES]

    @property
    def data_scripts(self) -> list[dict]:
        return [s for s in self.scripts if not s["src"] and s["type"] not in _JS_TYPES]

    @property
    def script_srcs(self) -> list[str]:
        return [s["src"] for s in self.scripts if s["src"]]

    def _in_ko(self) -> bool:
        return self.stack[-1][1] if self.stack else False

    def _imply_end(self, tag):
        rule = _IMPLIED_END.get(tag)
        if not rule:
            return
        closes, stops = rule
        for i in range(len(self.stack) - 1, -1, -1):
            name = self.stack[i][0]
            if name in stops:
                return
            if name in closes:
                del self.stack[i:]
                return

    def _note(self, where: str, value: str):
        if value and HANGUL.search(_strip(value, self.sentinels)):
            self.found.append((where, value.strip()[:80]))

    def handle_starttag(self, tag, attrs):
        self._imply_end(tag)
        a = {k: (v or "") for k, v in attrs}
        in_ko = self._in_ko()
        if tag == "html":
            self.html_lang = a.get("lang")
        if tag == "main":
            self.main_lang = a.get("lang") or ""
        is_ko = (a.get("lang") or "").lower().startswith("ko")
        if is_ko and DATA_MARK in a and tag not in ("html", "main"):
            self.data_marks += 1
            is_ko = False
        if a.get("data-role") in DATA_REGIONS:               # 사업자 표기 — 번역할 문장이 아니라 등록된 이름이다
            in_ko = True
        elif is_ko and not in_ko and tag not in ("html", "main"):
            if SHELL_MARK in a:
                self.shell_islands += 1
            else:
                self.islands += 1
        here_ko = in_ko or is_ko
        if not here_ko:
            for name, val in a.items():
                if name.startswith("on"):                    # 인라인 이벤트 손잡이 — JS로 잰다
                    self.handlers.append((f"<{tag} {name}>", val))
                elif name == "value":
                    if tag == "input" and a.get("type") == "hidden":
                        if f"hidden:{a.get('name', '')}" not in self.data_ok:
                            self._note(f"<input type=hidden name={a.get('name', '')}> value", val)
                    elif tag in ("input", "button", "option", "textarea", "data"):
                        self._note(f"<{tag} value>", val)
                elif name in ATTRS or (name.startswith("data-") and name not in self.data_ok):
                    self._note(f"<{tag} {name}>", val)
        if tag in ("script", "style"):
            self._raw = {"tag": tag, "type": (a.get("type") or "").strip().lower(), "src": a.get("src") or "",
                         "text": "", "in_ko": here_ko}
        if tag not in _VOID:
            self.stack.append((tag, here_ko))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and self.stack and self.stack[-1][0] == tag:
            self.stack.pop()
        if tag in ("script", "style"):
            self._close_raw()

    def _close_raw(self):
        raw, self._raw = self._raw, None
        if not raw:
            return
        if raw["tag"] == "script":
            self.scripts.append({"type": raw["type"], "src": raw["src"], "text": raw["text"]})
        else:
            self.styles.append(raw["text"])

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self._close_raw()
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._raw is not None:
            self._raw["text"] += data
            return
        if self._in_ko():
            return
        text = _strip(data, self.sentinels).strip()
        if text and HANGUL.search(text):
            where = self.stack[-1][0] if self.stack else "(root)"
            self.found.append((f"<{where}>", text[:80]))


def walk(html: str, sentinels=(), data_ok=()) -> _Walker:
    w = _Walker(sentinels, data_ok)
    w.feed(html)
    w.close()
    return w


def hangul_in_html(html: str, sentinels=()) -> list[tuple[str, str]]:
    return walk(html, sentinels).found


def ko_islands(html: str) -> int:
    return walk(html).islands


# ── JS ───────────────────────────────────────────────────────────────────────
_REGEX_OK_BEFORE = set("(,=:[!&|?{};+-*%<>~^\n")
_KT_CALL = re.compile(r"\bktn?\s*\(\s*$")
_JS_ESCAPE = re.compile(r"\\u\{([0-9a-fA-F]{1,6})\}|\\u([0-9a-fA-F]{4})|\\x([0-9a-fA-F]{2})")


def js_unescape(text: str) -> str:
    """`\\uBC30` · `\\u{BC30}` · `\\xNN`을 글자로 — 서버가 `|tojson`으로 넣은 한글이 이 모양이다."""
    def one(m):
        try:
            return chr(int(m.group(1) or m.group(2) or m.group(3), 16))
        except (ValueError, OverflowError):
            return m.group(0)
    return _JS_ESCAPE.sub(one, text)


def js_literals(src: str) -> list[dict]:
    """문자열('…' "…" `…`)과 정규식 글자를 차례로 — `{text, kind, kt}`. 주석은 건너뛴다.

    text = 이스케이프(`\\uXXXX`)를 푼 글자, raw = 적힌 그대로. kt = 그 글자가 `kt(`·`ktn(` 바로 뒤(첫 인자)에 있는가.
    """
    out, i, n = [], 0, len(src)
    last_sig = "\n"                                           # 바로 앞의 뜻 있는 글자(정규식인지 나눗셈인지 가른다)
    while i < n:
        c = src[i]
        if c == "/" and src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "/" and src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "'\"`":
            j, buf = i + 1, []
            while j < n and src[j] != c:
                if src[j] == "\\" and j + 1 < n:
                    buf.append(src[j:j + 2])
                    j += 2
                    continue
                if c != "`" and src[j] == "\n":
                    break
                buf.append(src[j])
                j += 1
            raw = "".join(buf)
            out.append({"text": js_unescape(raw), "raw": raw, "kind": "string",
                        "kt": bool(_KT_CALL.search(src[max(0, i - 40):i]))})
            i, last_sig = j + 1, c
            continue
        if c == "/" and (last_sig in _REGEX_OK_BEFORE or re.search(r"\b(return|typeof|case|in|of)\s*$", src[max(0, i - 12):i])):
            j, in_class = i + 1, False
            while j < n and src[j] != "\n":
                if src[j] == "\\":
                    j += 2
                    continue
                if src[j] == "[":
                    in_class = True
                elif src[j] == "]":
                    in_class = False
                elif src[j] == "/" and not in_class:
                    break
                j += 1
            if j < n and src[j] == "/":
                raw = src[i + 1:j]
                out.append({"text": js_unescape(raw), "raw": raw, "kind": "regex", "kt": False})
                i, last_sig = j + 1, "/"
                continue
        if not c.isspace():
            last_sig = c
        elif c == "\n" and last_sig not in ")]}'\"`/" and not (last_sig.isalnum() or last_sig in "_$"):
            last_sig = "\n"
        i += 1
    return out


def js_hangul_report(src: str, dictionary: dict) -> dict:
    """한글이 든 JS 글자를 셋으로 가른다 — ok(kt 첫 인자 + 사전에 있음) · missing(kt인데 사전에 없음) · bare(kt 밖)."""
    ok, missing, bare = [], [], []
    for lit in js_literals(src):
        if not HANGUL.search(lit["text"]):
            continue
        if lit["kt"]:
            key = lit["text"].replace("\\'", "'").replace('\\"', '"')
            (ok if key in dictionary else missing).append(lit["text"])
        else:
            bare.append(lit["text"])
    return {"ok": ok, "missing": missing, "bare": bare}


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(node, (list, tuple)):
        for v in node:
            yield from _strings(v)


def hangul_in_json(text: str, sentinels=()) -> list[str]:
    """데이터 스크립트(`application/json` 등)에 든 한글 글자 — JSON이면 풀어서, 아니면 이스케이프만 풀어서 본다."""
    try:
        values = list(_strings(json.loads(text)))
    except ValueError:
        values = [js_unescape(text)]
    return [v[:80] for v in values if HANGUL.search(_strip(v, sentinels))]


_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_CSS_STRING = re.compile(r"\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'")
_CSS_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?")


def hangul_in_css(text: str) -> list[str]:
    """스타일 글의 문자열(`content: "…"`)에 든 한글 — 화면에 그려지는 글자다."""
    out = []
    for m in _CSS_STRING.finditer(_CSS_COMMENT.sub("", text)):
        val = _CSS_ESCAPE.sub(lambda e: chr(int(e.group(1), 16)) if int(e.group(1), 16) < 0x110000 else "", m.group(1) or m.group(2) or "")
        if HANGUL.search(val):
            out.append(val[:80])
    return out


# ── JSON 응답 ────────────────────────────────────────────────────────────────
def hangul_in_api(payload, path: str = "", sentinels=()) -> list[tuple[str, str]]:
    """사람용 칸(message·msg·error(s)·reason·notice·detail·hint·warning·label)에 남은 한글 — 값이 목록이어도 본다."""
    found = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            here = f"{path}.{k}" if path else str(k)
            if k in API_FIELDS and isinstance(v, str):
                if HANGUL.search(_strip(v, sentinels)):
                    found.append((here, v[:80]))
            elif k in API_FIELDS and isinstance(v, (list, tuple)):
                for idx, item in enumerate(v):
                    if isinstance(item, str):
                        if HANGUL.search(_strip(item, sentinels)):
                            found.append((f"{here}[{idx}]", item[:80]))
                    else:
                        found.extend(hangul_in_api(item, f"{here}[{idx}]", sentinels))
            else:
                found.extend(hangul_in_api(v, here, sentinels))
    elif isinstance(payload, list):
        for idx, v in enumerate(payload):
            found.extend(hangul_in_api(v, f"{path}[{idx}]", sentinels))
    return found


# ── 템플릿의 손으로 가른 블록 ────────────────────────────────────────────────
_IF_EN = re.compile(r"\{%-?\s*if\s+((?:not\s+)?(?:EN|screen_en)\b[^%]*?)\s*-?%\}")
_IF_TOKEN = re.compile(r"\{%-?\s*(if|elif|else|endif)\b[^%]*?-?%\}")


def _digest(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:12]


def lang_blocks(text: str) -> list[dict]:
    """`{% if EN … %}A{% else %}B{% endif %}` 블록들 — `{cond, first, second, line, korean}`.

    korean = 두 갈래 중 한글이 든 쪽(없으면 빈 글). 문장을 통째로 갈라 적은 자리를 찾는 데 쓴다."""
    out = []
    for m in _IF_EN.finditer(text):
        depth, other, end = 1, None, None
        for t in _IF_TOKEN.finditer(text, m.end()):
            kind = t.group(1)
            if kind == "if":
                depth += 1
            elif kind == "endif":
                depth -= 1
                if depth == 0:
                    end = t
                    break
            elif depth == 1 and other is None:
                other = t
        if end is None:
            continue
        first = text[m.end():(other.start() if other else end.start())]
        second = text[other.end():end.start()] if other else ""
        korean = first if HANGUL.search(first) else (second if HANGUL.search(second) else "")
        out.append({"cond": m.group(1).strip(), "first": first, "second": second, "korean": korean,
                    "line": text.count("\n", 0, m.start()) + 1})
    return out


def block_locks(text: str) -> list[dict]:
    """잠금표에 적는 모양 — 한국어 갈래가 있는 블록마다 `{ko, en, at}`(ko·en은 공백을 고른 글의 해시)."""
    locks = []
    for b in lang_blocks(text):
        if not b["korean"]:
            continue
        english = b["second"] if b["korean"] is b["first"] else b["first"]
        locks.append({"ko": _digest(b["korean"]), "en": _digest(english),
                      "at": " ".join(b["korean"].split())[:40]})
    return locks
