"""영어 사전(`src/seller_console/locale/en/*.json`) 검사 — 사전이 틀리면 화면이 틀린다.

사전의 열쇠는 한국어 원문이고(자리 구분이 필요하면 `원문##자리`), 값은 영어 문장이거나
`{en, ctx, one, other, critical}`이다. 여기서는 사전 파일(JSON)과 템플릿만 읽는다.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path

import pytest

from src.seller_console import i18n, nav
from tests import _i18n_guard as G

SRC = Path(__file__).resolve().parents[1] / "src"
LOCALE = SRC / "seller_console" / "locale" / "en"
HANGUL = re.compile(r"[\u3131-\u318e\uac00-\ud7a3]")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9]*)\b[^>]*>")
ALLOWED_FIELDS = {"en", "ctx", "one", "other", "critical"}
BARE_COUNTERS = {"건", "개", "장", "원"}

#: 템플릿에 손으로 적은 언어 갈래(`current_lang == 'en'`) 수 — 2026-12-23 실측. 새 문장은 사전 + tx/sx로 간다.
#: 줄면 이 숫자를 내린다(되돌아가지 못하게).
LANG_BRANCH_CEILING = 5
#: 같은 일을 다르게 적은 모양까지(`lang == 'en'`, `current_lang != 'ko'`, `'en' == current_lang` …) 센 수 —
#: origin/main의 19에서 마켓 현황(`markets.html`)의 둘(`L(ko, en)` 매크로와 빈 목록 문장)이 사전으로 옮겨 가 17.
LANG_COMPARE_CEILING = 14
#: `{% if EN … %}` · `{% if screen_en … %}` 블록 수 — 껍데기의 표시(lang="ko"·알림·사전 싣기)와 통째로 가른 문장 둘.
#: 화면 문장은 사전으로 간다. 꼭 통째로 갈라야 하는 문장을 더하면 이 수와 잠금표(blocks.lock.json)를 함께 고친다.
#: 1단계 b(+7): 마켓 현황 6 — 스크립트의 어순이 바뀌는 문장 다섯(개수·실패 수·점검 시각·요약 줄)과 관리자 진단 원문 목록의 lang="ko",
#: 기본 등록 마켓 1 — 네이버가 준 승인 대기 사유 원문의 lang="ko".
#: 1단계 b(+8): 마켓 연결 8 — 11번가 허용 IP 문장(조사 「를」과 주소 목록이 한 문장에 끼어 있다) 하나와, 스크립트에서 값이 문장 가운데
#: 들어가거나 개수·조사가 붙는 문장 일곱(계정에 저장 버튼 · 서버 응답 코드 · 묶음 개수 · N번째 · 칸 채움 토스트 · 저장/해제 토스트).
#: 1단계 b(+5): 장부 · 정산 5 — 금액 둘(표의 숫자 · 띠의 큰 숫자: 한국어는 숫자 뒤 작은 「원」, 영어는 앞에 ₩), 순이익 칸의 금액,
#: 확인 보류 줄의 이유 문장(값 뒤에 문장이 붙는다 — 소스 핀이 한국어 줄을 글자 그대로 본다), 빈 달 안내(달 뒤에 조사 「에는」).
#: 2단계(+1): 첫 화면 1 — 관리자 카드가 스스로 숫자를 바꾸는 스크립트(한국어는 조각을 이어 붙이고, 영어는 어순 · 단복수가 달라
#: 서버가 사전 문장으로 만든 두 줄을 꽂는다).
#: 2단계(+4): 폰 홈 2 — 제 문서 머리의 영어 연장(작은 KO 표 · 사전 싣기)과, 공유로 받은 줄의 개수 문장(「공유로 받은 N건을
#: 담는 중」 — 영어는 단복수가 갈린다. `partials/_share_inbox.html`이라 한국어인 수집 목록에서는 한국어 갈래가 나간다).
#: 처음 안내 2 — 제 문서 머리의 같은 연장과, 첫 단계의 설명(한국어가 스크립트 조각 셋으로 문장 가운데에서 끊겨 있다).
#: 3단계(+4): 로그인 · 가입 3 — 제 문서 머리의 영어 연장(작은 KO 표 · 사전 싣기, `auth/_auth_head.html`) 하나와, 운영자 진단 묶음
#: (`?diag=1` · 관리자 세션에서만 — 설정 이름과 원문을 한국어로 둔다)의 lang="ko" 둘(로그인 · 가입).
#: 서버 오류(500) 1 — 「문제가 지속되면 도움말을 보시거나 …」: 링크가 문장 가운데 끼어 있고 조사 「을」이 링크 뒤에 붙는다.
#: 상품 수집 1 — 영어 화면에서만 도는 짧은 스크립트(한국어 갈래 없음): 가져온 상품 제목 · 소싱처가 준 글자처럼 **데이터로 온 한국어**를
#: 브라우저에서 lang="ko" data-i18n-data 로 싸고, 다른 말로 기억된 아마존 나라 이름을 비운다. 한국어 화면에는 한 바이트도 안 나간다.
#: 3단계(+4): 북마클릿 받는 화면 2 — 스크립트의 개수 문장 둘(「이미지 N장」「리뷰 N개」 — 한국어는 조각을 이어 붙이고 영어는 단복수가 갈려
#: `ktn`으로 센다. 같은 갈래가 수집한 제목이 한글인지도 본다)과, 그 제목 칸에 붙이는 lang="ko" data-i18n-data(한국어 갈래 없음).
#: 북마클릿 수집 결과 1 — 「로그인이 필요한 쇼핑몰…」: 한 문장이 템플릿에서 줄을 넘어가 적혀 있어 사전 열쇠(한 줄)로 적을 수 없다.
#: 고가수집기 설치 1 — 「버튼이 안 보이면: ① … ④ …」: 같은 까닭(줄을 넘는 한 문장 · 영어는 어순이 달라 조각으로 못 가른다).
#: 계정 삭제 1 — 제 문서 머리의 영어 연장(작은 KO 표 · 사전 싣기 — 폰 홈 · 처음 안내와 같은 두 줄. 한국어 갈래 없음).
EN_BLOCK_CEILING = 56
LOCK_FILE = LOCALE / "blocks.lock.json"


def _files():
    return sorted(f for f in LOCALE.glob("*.json") if f.name != LOCK_FILE.name)


def _entries():
    for f in _files():
        for key, val in json.loads(f.read_text(encoding="utf-8")).items():
            yield f.name, key, val


def _forms(val) -> dict:
    """값 → {자리: 영어 문장}."""
    if isinstance(val, str):
        return {"en": val}
    return {k: val[k] for k in ("en", "one", "other") if k in val}


def test_catalog_files_exist_and_parse():
    names = [f.name for f in _files()]
    assert "_shell.json" in names and "glossary.json" in names
    for f in _files():
        data = json.loads(f.read_text(encoding="utf-8"))
        assert isinstance(data, dict) and data, f.name
    assert "glossary" not in i18n.catalog_names(), "용어집은 사람이 보는 표다 — 화면 사전으로 읽히면 안 된다"
    assert LOCK_FILE.is_file() and "blocks.lock" not in i18n.catalog_names(), "잠금표는 사전이 아니다"
    assert i18n.OWNER_SHELL_CATALOG in i18n.catalog_names() and i18n.OWNER_SHELL_CATALOG in i18n.SERVER_ONLY_CATALOGS


def test_entry_shape():
    bad = []
    for fname, key, val in _entries():
        ko = key.split(i18n.CTX_SEP)[0]
        if not ko.strip() or key.count(i18n.CTX_SEP) > 1:
            bad.append(f"{fname}: 열쇠 모양이 틀렸다 {key!r}")
        if not HANGUL.search(ko):
            bad.append(f"{fname}: 열쇠에 한글이 없다 {key!r} — 열쇠는 한국어 원문이다")
        if isinstance(val, str):
            if not val.strip():
                bad.append(f"{fname}: 빈 값 {key!r}")
        elif isinstance(val, dict):
            extra = set(val) - ALLOWED_FIELDS
            if extra:
                bad.append(f"{fname}: 모르는 칸 {sorted(extra)} {key!r}")
            if not any(isinstance(val.get(k), str) and val[k].strip() for k in ("en", "one", "other")):
                bad.append(f"{fname}: 영어 문장이 없다 {key!r}")
            if ("one" in val) != ("other" in val):
                bad.append(f"{fname}: one·other는 둘 다 있어야 한다 {key!r}")
            if "critical" in val and not isinstance(val["critical"], bool):
                bad.append(f"{fname}: critical은 true/false {key!r}")
        else:
            bad.append(f"{fname}: 값이 문장도 표도 아니다 {key!r}")
    assert not bad, "\n".join(bad)


def test_no_korean_in_english_values():
    bad = [f"{fname}: {key!r} → {form}={text!r}" for fname, key, val in _entries()
           for form, text in _forms(val).items() if HANGUL.search(text)]
    assert not bad, "영어 값에 한글이 남았다:\n" + "\n".join(bad)


def test_placeholders_match():
    bad = []
    for fname, key, val in _entries():
        want = set(PLACEHOLDER.findall(key.split(i18n.CTX_SEP)[0]))
        for form, text in _forms(val).items():
            got = set(PLACEHOLDER.findall(text))
            if form == "one":
                ok = got <= want and (want - got) <= {"n"}     # 「1 product」 대신 「One product」도 된다
            else:
                ok = got == want
            if not ok:
                bad.append(f"{fname}: {key!r} {form} — 원문 {sorted(want)} ≠ 영어 {sorted(got)}")
    assert not bad, "끼워 넣는 자리({name})가 원문과 다르다:\n" + "\n".join(bad)


def test_tags_match():
    bad = []
    for fname, key, val in _entries():
        want = Counter(m.group(0).lower() for m in TAG.finditer(key.split(i18n.CTX_SEP)[0]))
        for form, text in _forms(val).items():
            got = Counter(m.group(0).lower() for m in TAG.finditer(text))
            if got != want:
                bad.append(f"{fname}: {key!r} {form} — 태그가 다르다 {dict(want)} ≠ {dict(got)}")
    assert not bad, "\n".join(bad)


def test_english_values_are_plain_markup_safe():
    """값은 템플릿 본문·속성·JS 문자열에 그대로 들어간다 — 태그 밖에 따옴표·역슬래시·꺾쇠가 있으면 깨진다."""
    bad = []
    for fname, key, val in _entries():
        if fname == "glossary.json":
            continue
        for form, text in _forms(val).items():
            outside = TAG.sub("", text)
            if re.search(r"[\"'\\<>]", outside):
                bad.append(f"{fname}: {key!r} {form}={text!r}")
    assert not bad, "태그 밖에 \" ' \\ < > 가 있다(’ 같은 글자를 쓴다):\n" + "\n".join(bad)


def test_counts_need_plural_forms():
    bad = [f"{fname}: {key!r}" for fname, key, val in _entries()
           if "{n}" in key and not (isinstance(val, dict) and val.get("one") and val.get("other"))]
    assert not bad, "{n}이 든 문장은 one·other 둘 다 적는다:\n" + "\n".join(bad)


def test_bare_counters_are_not_keys():
    bad = [f"{fname}: {key!r}" for fname, key, _v in _entries() if key.split(i18n.CTX_SEP)[0].strip() in BARE_COUNTERS]
    assert not bad, "단위만 떼어 옮기면 어순이 깨진다 — 문장째(「상품 {n}개」)로 적는다:\n" + "\n".join(bad)


def test_short_keys_need_context():
    """한글 두 글자 이하의 짧은 열쇠(전체 네 글자 이하)는 자리마다 뜻이 다르다 — 어디에 쓰는 말인지(ctx) 적어야 한다."""
    bad = []
    for fname, key, val in _entries():
        ko, _, ctx = key.partition(i18n.CTX_SEP)
        if len(HANGUL.findall(ko)) <= 2 and len(ko.strip()) <= 4 and not ctx and not (isinstance(val, dict) and str(val.get("ctx") or "").strip()):
            bad.append(f"{fname}: {key!r}")
    assert not bad, "짧은 열쇠에 ctx가 없다:\n" + "\n".join(bad)


def test_same_key_same_english_across_catalogs():
    seen, bad = {}, []
    for fname, key, val in _entries():
        if fname == "glossary.json":
            continue
        forms = _forms(val)
        if key in seen and seen[key][1] != forms:
            bad.append(f"{key!r}: {seen[key][0]} {seen[key][1]} ≠ {fname} {forms}")
        seen.setdefault(key, (fname, forms))
    assert not bad, "같은 원문이 사전마다 다르게 옮겨졌다(자리가 다르면 ##자리를 붙인다):\n" + "\n".join(bad)


def test_glossary_follows_the_menu():
    """용어집의 메뉴 이름은 메뉴 표(nav.GROUPS)의 영어 이름과 같다 — 메뉴 표가 정본이다."""
    glossary = json.loads((LOCALE / "glossary.json").read_text(encoding="utf-8"))

    def en_of(ko, ctx):
        val = glossary.get(f"{ko}{i18n.CTX_SEP}{ctx}", glossary.get(ko))
        return val.get("en") if isinstance(val, dict) else val

    bad = []
    for g in nav.GROUPS:
        if en_of(g["ko"], "menu group") != g["en"]:
            bad.append(f"묶음 {g['ko']!r}: 용어집 {en_of(g['ko'], 'menu group')!r} ≠ 메뉴 {g['en']!r}")
        for it in g["items"]:
            if en_of(it["ko"], "menu item") != it["en"]:
                bad.append(f"메뉴 {it['ko']!r}: 용어집 {en_of(it['ko'], 'menu item')!r} ≠ 메뉴 {it['en']!r}")
    assert not bad, "\n".join(bad)
    for ko, en in (("쿠팡", "Coupang"), ("스마트스토어", "Naver Smart Store"), ("11번가", "11st")):
        assert en_of(ko, "") == en


def test_lookup_rules(tmp_path, monkeypatch):
    """찾기 규칙 — 자리(ctx) 열쇠가 먼저, 앞 사전이 먼저, 개수는 1만 one, 없으면 None."""
    (tmp_path / "a.json").write_text(json.dumps({
        "확인": {"en": "OK", "ctx": "button"}, "확인##title": "Confirm",
        "상품 {n}개": {"one": "{n} product", "other": "{n} products"}}, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"확인": "Check", "취소": {"en": "Cancel", "ctx": "button"}},
                                                ensure_ascii=False), encoding="utf-8")
    (tmp_path / "broken.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(i18n, "_LOCALE_DIR", str(tmp_path))
    monkeypatch.setattr(i18n, "_catalog_cache", {})
    assert i18n.lookup("확인", ["a", "b"]) == "OK" and i18n.lookup("확인", ["b", "a"]) == "Check"
    assert i18n.lookup("확인", ["a"], ctx="title") == "Confirm" and i18n.lookup("확인", ["a"], ctx="nowhere") == "OK"
    assert i18n.lookup("취소", ["a", "b"]) == "Cancel" and i18n.lookup("없는 말", ["a", "b"]) is None
    assert i18n.lookup("상품 {n}개", ["a"], n=1) == "{n} product" and i18n.lookup("상품 {n}개", ["a"], n=0) == "{n} products"
    assert i18n.catalog("broken") == {} and i18n.catalog("missing") == {}
    merged = i18n.js_dictionary()
    assert merged["확인"] == "OK" and merged["상품 {n}개"] == {"one": "{n} product", "other": "{n} products"}


def test_no_new_handwritten_language_branches():
    """`current_lang == 'en'`으로 문장을 가르는 자리를 더 늘리지 않는다 — 새 문장은 사전에 적고 tx/sx로 부른다."""
    pat = re.compile(r"current_lang\s*==\s*['\"]en['\"]")
    counts = {}
    for f in sorted(SRC.rglob("*.html")):
        n = len(pat.findall(f.read_text(encoding="utf-8")))
        if n:
            counts[f.relative_to(SRC).as_posix()] = n
    total = sum(counts.values())
    assert total <= LANG_BRANCH_CEILING, (
        f"손으로 가른 언어 갈래가 늘었다 {total} > {LANG_BRANCH_CEILING}: {counts}\n"
        "문장은 사전(locale/en/*.json)에 적고 tx()/sx()로 부른다.")
    assert total == LANG_BRANCH_CEILING, f"갈래가 {total}로 줄었다 — LANG_BRANCH_CEILING을 {total}로 내린다: {counts}"
    wide = re.compile(r"""\b(?:current_lang|page_lang|_?lang)\s*(?:==|!=)\s*['"](?:en|ko)['"]"""
                      r"""|['"](?:en|ko)['"]\s*(?:==|!=)\s*(?:current_lang|page_lang|_?lang)\b""")
    wide_counts = {f.relative_to(SRC).as_posix(): len(wide.findall(f.read_text(encoding="utf-8"))) for f in sorted(SRC.rglob("*.html"))}
    wide_total = sum(wide_counts.values())
    assert wide_total == LANG_COMPARE_CEILING, (
        f"언어를 견줘 가르는 자리가 {wide_total}곳(기준 {LANG_COMPARE_CEILING}): { {k: v for k, v in wide_counts.items() if v} }")


def _templates():
    return {f.relative_to(SRC).as_posix(): f.read_text(encoding="utf-8") for f in sorted(SRC.rglob("*.html"))}


def test_handwritten_english_blocks_are_locked():
    """`{% if EN %}영어{% else %}한국어{% endif %}`로 통째 가른 문장은 잠금표와 같아야 한다 — 한쪽만 고치면 떨어진다.

    사전을 안 거치는 문장이라 한국어를 고쳐도 영어가 옛 뜻으로 남는다. 두 갈래를 함께 읽고 `python scripts/i18n_blocks.py --write`."""
    locked = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    now, total = {}, 0
    for name, text in _templates().items():
        total += len(G.lang_blocks(text))
        locks = G.block_locks(text)
        if locks:
            now[name] = locks
    diff = sorted(n for n in set(now) | set(locked) if now.get(n) != locked.get(n))
    assert not diff, ("손으로 가른 영어 블록이 잠금표와 다르다(한국어·영어 두 갈래를 같이 맞춘 뒤 "
                      "`python scripts/i18n_blocks.py --write`): " + ", ".join(diff))
    assert total == EN_BLOCK_CEILING, (
        f"`{{% if EN|screen_en %}}` 블록이 {total}개(기준 {EN_BLOCK_CEILING}) — 화면 문장은 사전 + tx()/sx()로 적는다.")


def test_block_finder_rules():
    text = ("{% if EN %}Hello{% else %}안녕{% endif %} x {% if screen_en %} lang=\"ko\"{% endif %}\n"
            "{% if EN and not screen_en %}<p>{% if a %}A{% else %}B{% endif %}한글</p>{% endif %}{% if other %}가{% endif %}")
    blocks = G.lang_blocks(text)
    assert [(b["cond"], b["first"], b["second"], b["line"]) for b in blocks] == [
        ("EN", "Hello", "안녕", 1), ("screen_en", ' lang="ko"', "", 1),
        ("EN and not screen_en", "<p>{% if a %}A{% else %}B{% endif %}한글</p>", "", 2)]
    locks = G.block_locks(text)
    assert [l["at"] for l in locks] == ["안녕", "<p>{% if a %}A{% else %}B{% endif %}한글</p>"[:40]]
    assert G.block_locks(text.replace("안녕", "안녕 ") )[0]["ko"] == locks[0]["ko"]            # 공백만 다르면 같은 글
    assert G.block_locks(text.replace("안녕", "안녕히"))[0]["ko"] != locks[0]["ko"]
    assert G.block_locks(text.replace("Hello", "Hi"))[0]["en"] != locks[0]["en"]


def test_helper_first_argument_is_a_literal():
    """`tx`·`txn`·`sx`의 첫 인자는 템플릿에 **글자 그대로 적은 문장**이어야 한다.

    이 도우미들은 첫 인자를 이스케이프하지 않는다(템플릿 본문이던 글자라서). 변수를 넘기면 그 값이 HTML로 나간다."""
    call = re.compile(r"\b(?:tx|txn|sx)\(")
    literal = re.compile(r"""\s*(?:'(?:[^'\\\n]|\\.)*'|"(?:[^"\\\n]|\\.)*")\s*[,)]""")
    bad = []
    for name, text in _templates().items():
        for m in call.finditer(text):
            if not literal.match(text, m.end()):
                bad.append(f"{name}:{text.count(chr(10), 0, m.start()) + 1}: {text[m.start():m.start() + 50]!r}")
    assert not bad, "첫 인자가 글자 그대로 적은 문장이 아니다:\n" + "\n".join(bad)
    assert not literal.match("label)") and not literal.match("'a' ~ x)") and literal.match("'저장', n=1)")


def test_lookup_does_not_touch_the_file_system_per_string(tmp_path, monkeypatch):
    """문장마다 파일 시스템을 부르지 않는다 — 사전 파일이 바뀌었는지는 몇 초에 한 번만 본다."""
    (tmp_path / "a.json").write_text(json.dumps({"저장": "Save"}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(i18n, "_LOCALE_DIR", str(tmp_path))
    monkeypatch.setattr(i18n, "_catalog_cache", {})
    calls = []
    real = i18n._os.path.getmtime
    monkeypatch.setattr(i18n._os.path, "getmtime", lambda p: calls.append(p) or real(p))
    for _ in range(200):
        assert i18n.lookup("저장", ["a", "missing"]) == "Save" and i18n.lookup("없는 말", ["a", "missing"]) is None
    assert len(calls) == 2, f"파일 시각을 {len(calls)}번 물었다"
    # 간격이 지나면 다시 보고, 바뀐 파일은 다시 읽는다
    (tmp_path / "a.json").write_text(json.dumps({"저장": "Store"}, ensure_ascii=False), encoding="utf-8")
    import os
    os.utime(tmp_path / "a.json", (1, 1))
    monkeypatch.setattr(i18n, "_RECHECK_SEC", 0.0)
    assert i18n.lookup("저장", ["a"]) == "Store"
