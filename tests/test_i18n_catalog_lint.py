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

SRC = Path(__file__).resolve().parents[1] / "src"
LOCALE = SRC / "seller_console" / "locale" / "en"
HANGUL = re.compile(r"[\u3131-\u318e\uac00-\ud7a3]")
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9]*)\b[^>]*>")
ALLOWED_FIELDS = {"en", "ctx", "one", "other", "critical"}
BARE_COUNTERS = {"건", "개", "장", "원"}

#: 템플릿에 손으로 적은 언어 갈래(`current_lang == 'en'`) 수 — 2026-12-23 실측. 새 문장은 사전 + tx/sx로 간다.
#: 줄면 이 숫자를 내린다(되돌아가지 못하게).
LANG_BRANCH_CEILING = 9


def _files():
    return sorted(LOCALE.glob("*.json"))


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
