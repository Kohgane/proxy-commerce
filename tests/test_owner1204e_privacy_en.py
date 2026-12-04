"""감독 12-04 저녁 8 — 출시 174개국: /privacy · /contact 영어판(같은 주소 `?lang=en` · 언어 쿠키) · 한국어판과 같은 항목·받는 곳·국외 이전."""
import re


def _get(path, cookie=None):
    from src.order_webhook import app
    app.config["TESTING"] = True
    c = app.test_client()
    if cookie:
        c.set_cookie("kgp_lang", cookie)
    r = c.get(path)
    assert r.status_code == 200
    return r.get_data(as_text=True)


def _table(html, role=None, idx=0):
    if role:
        t = html[html.index(f'data-role="{role}"'):]
    else:
        t = html[html.index('id="p1"'):]
    return t[:t.index("</table>")]


def _rows(t):
    return t.count("<tr>")


def test_english_privacy_has_same_sections_and_rows_as_korean():
    ko, en = _get("/privacy"), _get("/privacy?lang=en")
    assert '<html lang="ko"' in ko and '<html lang="en"' in en
    assert "개인정보처리방침" in ko and "Privacy Policy" in en and "Korean version governs" in en
    assert re.findall(r'<h2 id="(p\d)"', ko) == re.findall(r'<h2 id="(p\d)"', en) == [f"p{i}" for i in range(1, 9)]
    for role in (None, "vendors", "overseas"):
        assert _rows(_table(ko, role)) == _rows(_table(en, role)), role
    pairs = (("Render", "Render"), ("Supabase", "Supabase"), ("텐센트", "Tencent"), ("OpenAI", "OpenAI"), ("Anthropic", "Anthropic"),
             ("Cloudinary", "Cloudinary"), ("Resend", "Resend"), ("APNs", "APNs"), ("DeepL", "DeepL"), ("MyMemory", "MyMemory"),
             ("Telegram", "Telegram"), ("파파고", "Papago"), ("Azure", "Azure"), ("万邦", "万邦"), ("쇼핑 검색", "Shopping search"))
    for k, e in pairs:                                            # 받는 곳 표마다 같은 곳이 같은 표에
        for role in ("vendors", "overseas"):
            assert (k in _table(ko, role)) == (e in _table(en, role)), (role, k)
    for country in ("Singapore", "China", "United States", "Germany"):
        assert country in _table(en, "overseas")


def test_language_switch_cookie_and_contact():
    ko = _get("/privacy")
    assert 'data-role="lang-switch"' in ko and 'href="/privacy?lang=en"' in ko and 'hreflang="en"' in ko
    assert "Privacy Policy" in _get("/privacy", cookie="en")                     # 언어 쿠키도
    assert "개인정보처리방침" in _get("/privacy?lang=ko", cookie="en")            # 주소의 lang이 먼저
    c_en = _get("/contact?lang=en")
    assert '<html lang="en"' in c_en and "Contact" in c_en and 'href="/privacy?lang=en"' in c_en and "Business registration no." in c_en
    assert "문의" in _get("/contact") and "상호" in _get("/contact")
