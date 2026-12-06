"""감독 2026-12-06 아침 6 — 「결과를 안 읽고 보고」 재발 방지: outbox 의 12-06 이후 절은 「### 운영 줄 결과」 칸을 반드시 둔다.

12-05: `photo_check_load`가 운영에서 「모르는 작업」으로 버려졌는데 「줄에 넣음」만 보고 「15줄 넣음」으로 보고했다.
칸이 있으면 넣은 작업마다 결과 원문(ok · why · 건수)을 붙여야 하고, 붙일 원문이 없으면 「결과 미확인」이라고 적게 된다.
"""
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTBOX = os.path.join(ROOT, "docs", "briefs", "outbox.md")
SINCE = "2026-12-06"
COL = "### 운영 줄 결과"


def _sections(text):
    heads = [(m.start(), m.group(1), m.group(0)) for m in re.finditer(r"^## (\d{4}-\d{2}-\d{2})[^\n]*", text, flags=re.M)]
    for i, (pos, day, head) in enumerate(heads):
        nxt = re.search(r"^## ", text[pos + 3:], flags=re.M)
        yield day, head, text[pos: pos + 3 + nxt.start()] if nxt else text[pos:]


def test_template_is_in_the_header():
    head = open(OUTBOX, encoding="utf-8").read().split("\n---", 1)[0]
    assert COL in head and "결과 미확인" in head


def test_sections_since_1206_have_ops_result_column():
    text = open(OUTBOX, encoding="utf-8").read()
    missing = [head[:60] for day, head, body in _sections(text) if day >= SINCE and COL not in body]
    assert not missing, f"「{COL}」 칸이 없는 절: {missing}"


def test_ops_result_rows_carry_raw_result_or_say_unread():
    """칸의 표 줄은 결과 원문({…} 또는 ok/why 글자)이 있거나 「결과 미확인」·「없음」이어야 한다(빈 칸 금지)."""
    text = open(OUTBOX, encoding="utf-8").read()
    bad = []
    for day, head, body in _sections(text):
        if day < SINCE or COL not in body:
            continue
        table = body.split(COL, 1)[1].split("\n\n", 1)[0]
        for ln in [x for x in table.splitlines() if x.startswith("|")][2:]:
            cells = [c.strip() for c in ln.strip("|").split("|")]
            if cells and cells[0].startswith("없음"):
                continue
            raw = cells[2] if len(cells) > 2 else ""
            if not (("ok" in raw) or ("why" in raw) or ("결과 미확인" in raw) or ("rc=" in raw)):
                bad.append(ln[:80])
    assert not bad, bad
