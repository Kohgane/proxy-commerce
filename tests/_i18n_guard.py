"""영어 화면 가드의 연장통 — 그린 화면(HTML)과 JS·사전 파일만 읽는다(파이썬 소스 글자는 안 읽는다).

- `hangul_in_html` : 사람 눈에 닿는 글자(본문 글자 + 정해 둔 속성)에 남은 한글. 스크립트·스타일·주석,
  `lang="ko"` 섬, 공통 푸터의 사업자 표기, 그리고 심어 둔 사용자 데이터(센티널)는 뺀다.
- `ko_islands`     : `<main>` 안의 `lang="ko"` 섬 개수(껍데기 표식 `data-i18n-shell`은 안 센다).
- `js_literals`    : JS 글의 문자열·정규식 글자와, 그 글자가 `kt(`/`ktn(`의 첫 인자인지.
- `hangul_in_api`  : JSON 응답의 사람용 칸(message·error·reason·notice)에 남은 한글.
"""
from __future__ import annotations

import re
from html.parser import HTMLParser

HANGUL = re.compile(r"[\u3131-\u318e\uac00-\ud7a3]")
ATTRS = ("placeholder", "title", "aria-label", "alt", "value", "data-label", "data-bs-title")
API_FIELDS = ("message", "error", "reason", "notice")
#: 문장이 아니라 **등록된 이름**이 들어가는 자리(공통 푸터의 상호·대표자) — 한글이어도 번역 누락이 아니다. 섬으로 세지도 않는다.
DATA_REGIONS = ("site-footer",)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_SILENT = {"script", "style", "template", "noscript"}


def _strip(text: str, sentinels) -> str:
    for s in sentinels:
        text = text.replace(s, "")
    return text


class _Walker(HTMLParser):
    def __init__(self, sentinels):
        super().__init__(convert_charrefs=True)
        self.sentinels = tuple(sentinels)
        self.stack: list[tuple[str, bool, bool]] = []      # (태그, 한국어 섬 안인가, 안 보이는 태그 안인가)
        self.found: list[tuple[str, str]] = []
        self.islands = 0
        self.main_lang = None
        self.html_lang = None
        self.inline_scripts: list[str] = []
        self._script_inline = False

    def _state(self):
        return self.stack[-1][1:] if self.stack else (False, False)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        in_ko, silent = self._state()
        if tag == "html":
            self.html_lang = a.get("lang")
        if tag == "main":
            self.main_lang = a.get("lang") or ""
        is_ko = (a.get("lang") or "").lower().startswith("ko")
        if a.get("data-role") in DATA_REGIONS:               # 사업자 표기 — 번역할 문장이 아니라 등록된 이름이다
            in_ko = True
        if is_ko and not in_ko and tag not in ("html", "main") and "data-i18n-shell" not in a \
                and any(t == "main" for t, _k, _s in self.stack):
            self.islands += 1
        here_ko = in_ko or is_ko
        if not here_ko and not silent:
            for name in ATTRS:
                val = a.get(name)
                if name == "value" and (tag not in ("input", "button", "option") or a.get("type") == "hidden"):
                    continue
                if val and HANGUL.search(_strip(val, self.sentinels)):
                    self.found.append((f"<{tag} {name}>", val.strip()[:80]))
        if tag == "script":
            self._script_inline = "src" not in a and (a.get("type") or "text/javascript") in ("text/javascript", "module")
        if tag not in _VOID:
            self.stack.append((tag, here_ko, silent or tag in _SILENT))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and self.stack and self.stack[-1][0] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self.stack and self.stack[-1][0] == "script":
            if self._script_inline:
                self.inline_scripts.append(data)
            return
        in_ko, silent = self._state()
        if in_ko or silent:
            return
        text = _strip(data, self.sentinels).strip()
        if text and HANGUL.search(text):
            where = self.stack[-1][0] if self.stack else "(root)"
            self.found.append((f"<{where}>", text[:80]))


def walk(html: str, sentinels=()) -> _Walker:
    w = _Walker(sentinels)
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


def js_literals(src: str) -> list[dict]:
    """문자열('…' "…" `…`)과 정규식 글자를 차례로 — `{text, kind, kt}`. 주석은 건너뛴다.

    kt = 그 글자가 `kt(`·`ktn(` 바로 뒤(첫 인자)에 있는가.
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
            out.append({"text": "".join(buf), "kind": "string", "kt": bool(_KT_CALL.search(src[max(0, i - 40):i]))})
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
                out.append({"text": src[i + 1:j], "kind": "regex", "kt": False})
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


# ── JSON ─────────────────────────────────────────────────────────────────────
def hangul_in_api(payload, path: str = "") -> list[tuple[str, str]]:
    found = []
    if isinstance(payload, dict):
        for k, v in payload.items():
            here = f"{path}.{k}" if path else str(k)
            if k in API_FIELDS and isinstance(v, str) and HANGUL.search(v):
                found.append((here, v[:80]))
            else:
                found.extend(hangul_in_api(v, here))
    elif isinstance(payload, list):
        for idx, v in enumerate(payload):
            found.extend(hangul_in_api(v, f"{path}[{idx}]"))
    return found
