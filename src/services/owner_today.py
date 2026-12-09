"""오너 12-03 감독 5 — 스토어 화면 맨 위 「오늘 누를 것」 한 묶음.

버튼이 14줄로 흩어져 있었다. 스토어마다 권장 순서대로 한 줄씩(순서 번호 · 건수 · 한 줄 설명 · 지금/권한 뒤 · 그 칸으로 가는 링크).
  권장 순서 = 자리 비우기 → 품절 처리 → 값 맞추기 → 출고지 → 카테고리 → 재개 → 값 올려 켜기 → 다시 등록.
  · 앞 단계가 뒤 단계 건수를 바꾸면 화면이 다시 계산한다 — 자리 비우기로 판매중지한 줄(목록 만든 뒤 성공분)만큼 빈자리가 늘고,
    아직 안 누른 자리 비우기 건수는 「자리 비우기 뒤 n건」으로 따로 보인다.
  · 끝난 단계(지난 실행이 끝나고 남은 건수 0)는 「성공 a · 실패 b · 되돌리기 c」 한 줄로 접힌다.
읽기만 — 이 모듈은 아무것도 보내지 않는다(보내기는 각 칸의 버튼 · 오너 탭).
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

ORDER = ("confirm", "free", "soldout", "price", "ship", "cat", "relist", "price_on", "rereg")
LABEL = {"confirm": "상품 확인 필요 — 재고 0", "free": "자리 비우기", "soldout": "품절 처리", "price": "판매중 값 맞추기", "ship": "해외 출고지 맞추기",
         "cat": "카테고리 고치기", "relist": "판매 재개", "price_on": "값 올려 켜기", "rereg": "다시 등록"}
ANCHOR = {"confirm": "rl-sale", "free": "rl-sale", "soldout": "rl-sale", "price": "rl-sale", "ship": "rl-ship", "cat": "rl-cat", "relist": "rl-actions",
          "price_on": "rl-price", "rereg": "rl-rereg"}


def _tally_nums(rec: Dict) -> Dict:
    """지난 실행 → 성공·건너뜀·실패 수(완료 건만). 감독 12-08 후속 3: 건너뛴 줄은 성공이 아니다 — 따로 센다(전에는 성공에 섞였다)."""
    done = [d for d in (rec or {}).get("done") or [] if isinstance(d, dict)]
    return {"ok": sum(1 for d in done if d.get("ok") and not d.get("skipped")), "skip": sum(1 for d in done if d.get("skipped")),
            "fail": sum(1 for d in done if not d.get("ok"))}


def _when(locked: bool, probe_decides: bool = False) -> str:
    if locked:
        return "권한 뒤"
    return "1건 먼저가 권한 판정" if probe_decides else "지금"


def freed_since(sale_done: List[Dict], plan_at: str) -> int:
    """목록(판매 재개 목록) 만든 뒤 자리 비우기로 판매중지한 줄 수 — 그만큼 빈자리가 늘었다(되돌린 줄 빼고)."""
    at = str(plan_at or "")
    return sum(1 for d in sale_done or [] if isinstance(d, dict) and d.get("mode") == "free" and not d.get("reverted")
               and str(d.get("at") or "") > at)


def steps(d: Dict, *, sale_done: Optional[List[Dict]] = None) -> Dict:
    """`admin_smartstore_relist` 화면 재료(`d`)에서 오늘 누를 것 8줄. `sale_done` = 판매중 고치기 기록(빈자리 다시 계산용)."""
    p = d.get("plan") or {}
    au = d.get("auth") or {}
    locked = bool(au.get("locked"))
    sm = d.get("sale") or {}
    modes = sm.get("modes") or {}
    smr = sm.get("run") or {}
    sale_locked = bool((sm.get("auth") or {}).get("locked"))
    # 판매중 줄 작업: 이 작업만의 잠금이 있으면 권한 뒤 · 그 밖엔 「지금」.
    #   12-04 감독 5: 셰고가(판매 재개 잠금 스토어)도 가격 수정 38/38(12-03 자동) · 판매중지 104(11-30)가 권한 없이 됐다 —
    #   재고 0도 같은 원상품 PUT이라 「1건 먼저가 권한 판정」 대신 「지금」(막히면 1건 먼저가 멈추고 원문을 보여 준다).
    sale_when = _when(sale_locked)

    def n_of(m):
        return int((modes.get(m) or {}).get("n") or 0)

    def undo_of(*ms):
        return sum(int((modes.get(m) or {}).get("undo") or 0) for m in ms)

    def sale_rec(*ms):
        return smr if (smr.get("mode") in ms and smr.get("state") in ("done", "stopped")) else {}

    out: List[Dict] = []

    def add(key, n, line, when, rec=None, undo=0, sub=""):
        t = _tally_nums(rec or {})
        finished = bool(rec) and n == 0
        from src.services.run_age import run_skips
        sk = run_skips(rec or {}, cap=3) if t["skip"] else {}
        out.append({"key": key, "label": LABEL[key], "n": int(n or 0), "line": line, "when": when, "anchor": ANCHOR[key],
                    "sub": sub, "done": finished, "ok": t["ok"], "fail": t["fail"], "undo": int(undo or 0),
                    # 감독 12-08 후속 3: 건너뜀 수 + 사유 묶음(원문에서 숫자만 지운 것) — 줄마다 원문은 그 칸의 실행 기록에
                    "skip": t["skip"], "skip_why": [f"{g['why']} {g['n']}" for g in (sk.get("groups") or [])[:3]],
                    "running": (rec or {}).get("state") == "running"})

    # 감독 12-05 밤 3: 이름과 대표 사진이 서로 다른 상품(손님이 다른 상품을 받을 수 있음) — 가려질 때까지 맨 위에 품절 처리(재고 0) 후보
    if n_of("confirm") or undo_of("confirm"):
        add("confirm", n_of("confirm"), "이름과 대표 사진이 서로 다른 상품 — 가려질 때까지 재고 0(판매중지 아님 · 되돌리기 = 원래 재고)",
            sale_when, sale_rec("confirm"), undo_of("confirm"))
    free_n = n_of("free")
    # 12-03 오후 감독 6: 판매중지(`change-status SUSPENSION`)는 권한에 안 걸린다 — 11-30 셰고가 중복 104건 판매중지 성공(권한 없는 채).
    #   권한에 걸린 건 판매 재개(SALE · 해외 출고지 배송 칸 검사 `salesAuthority`)였다. 값·재고는 상품 몸통을 통째로 다시 보내서 1건 먼저가 판정.
    add("free", free_n, "소싱처에서 내려간 상품 · 같은 상품 중복을 판매중지(되돌리기 = 판매 재개) — 빈자리가 늘어요",
        _when(sale_locked), sale_rec("free"), undo_of("free"))
    add("soldout", n_of("soldout") + n_of("suspect"), "소싱처 품절인 상품 재고 0(판매중지 아님)",
        sale_when, sale_rec("soldout", "suspect"), undo_of("soldout", "suspect"),
        sub=" · ".join(x for x in ((f"품절 {n_of('soldout')} · 원가 의심 · 역마진 가능 {n_of('suspect')}" if n_of("suspect") else ""),
                                     (f"재입고 — 재고 되살리기 {n_of('restock')}" if n_of("restock") else "")) if x))
    add("price", n_of("price") + n_of("price_big"), "판매중인데 마진 하한 미만 — 지금가 → 맞춘가(역마진 먼저)",
        sale_when, sale_rec("price", "price_big"), undo_of("price", "price_big"),
        sub=(f"인상 30% 이하 {n_of('price')} · 인상 30%↑ {n_of('price_big')}(따로 누름)" if n_of("price_big") else ""))
    sp = d.get("ship") or {}
    sw_o = {x.get("origin_no") for x in d.get("ship_switched") or []}
    # 감독 12-08: 품절이라 네이버가 수정을 안 받는 줄(재입고 대기)은 「누를 것」이 아니다 — 눌러도 전부 건너뛴다.
    #   매일 실측 뒤 판매중으로 돌아온 줄만 자동으로 맞춘다(restock_switch). 그래서 건수에서 빼고 따로 적는다.
    held_o = set(d.get("ship_held") or [])
    ship_left = [t for t in sp.get("targets") or [] if t.get("origin_no") not in sw_o]
    ship_wait = sum(1 for t in ship_left if t.get("origin_no") in held_o)
    ship_n = len(ship_left) - ship_wait
    sr = d.get("ship_run") or {}
    add("ship", ship_n, "판매중 국내 출고지 상품을 해외 출고지로(6칸 · 1건 먼저 대조)", _when(locked),
        sr if sr.get("state") in ("done", "stopped") else {}, len(d.get("ship_switched") or []),
        sub=(f"재입고 대기 {ship_wait} — 품절이라 지금은 못 보내요 · 판매중이 되면 자동으로 맞춰요" if ship_wait else ""))
    cf = d.get("catfix") or {}
    cr = d.get("catfix_run") or {}
    cat_now = sum(int(g.get("now_n") or 0) for g in cf.get("groups") or [])
    cat_n = int(cf.get("fix_n") or 0)
    # 감독 12-08 밤 15: 품절이라 네이버가 수정을 안 받는 줄(재입고 대기)과 이미 고친 줄은 「누를 것」이 아니다 — 출고지 맞추기와 같은 규칙.
    #   (전에는 목록의 「고칠 수 있음」 수를 그대로 써서, 고친 뒤에도 같은 건수가 남았다.) 목록에 줄이 있으면 줄로 세고, 없으면 예전 수 그대로.
    cat_done_o = {str(x.get("origin_no")) for x in d.get("catfix_done") or []}
    cat_held_o = {str(o) for o in d.get("catfix_held") or []}
    cat_rows = [r for g in cf.get("groups") or [] for r in g.get("rows") or []]
    cat_open = [r for r in cat_rows if str(r.get("origin_no")) not in cat_done_o]
    cat_wait = sum(1 for r in cat_open if str(r.get("origin_no")) in cat_held_o)
    if cat_rows:
        cat_todo = [r for r in cat_open if str(r.get("origin_no")) not in cat_held_o]
        cat_show = sum(1 for r in cat_todo if r.get("when") == "지금 가능") if locked else len(cat_todo)
        cat_later = (len(cat_todo) - cat_show) if locked else 0
    else:
        cat_show, cat_later = (cat_now if locked else cat_n), (cat_n - cat_now if locked and cat_n > cat_now else 0)
    add("cat", cat_show, "같은 대분류 안에서 카테고리만 고치기(묶음별)",
        "지금" if (cat_show or not locked) else "권한 뒤", cr if cr.get("state") in ("done", "stopped") else {},
        len(d.get("catfix_done") or []),
        sub=" · ".join(x for x in ((f"권한 뒤 {cat_later}" if cat_later else ""),
                                   (f"재입고 대기 {cat_wait} — 품절이라 지금은 못 고쳐요 · 판매중이 되면 자동으로 고쳐요" if cat_wait else "")) if x))
    r = d.get("run") or {}
    on = int(p.get("on_now") if (locked and p.get("on_now") is not None) else (p.get("on") or 0))
    add("relist", on, "판매중지 상품 중 켤 것 판매 재개", "지금" if (not locked or on) else "권한 뒤",
        r if r.get("state") in ("finished", "stopped") and str(r.get("plan_at") or "") == str(p.get("at") or "") else {}, 0,
        sub=(f"권한 뒤 {p.get('on_after_auth')}" if locked and p.get("on_after_auth") else ""))
    pc = d.get("price") or {}
    prr = d.get("price_run") or {}
    freed = freed_since(sale_done or [], pc.get("room_at") or p.get("at"))   # 빈자리를 잰 때(실측이 있으면 그때) 뒤로 비운 자리만 더한다
    room_left = pc.get("room_left")
    total = int(pc.get("total") or 0)
    if isinstance(room_left, int):
        room_now = room_left + freed
        n_now = min(total, max(0, room_now))
        n_after = min(total, max(0, room_now + free_n))
        sub = f"빈자리 {room_now} · 후보 {total}"
        if freed:
            sub += f" (자리 비우기로 {freed}자리 늘어 다시 셈)"
        if free_n and n_after > n_now:
            sub += f" · 자리 비우기 뒤 {n_after}건"
    else:
        n_now, sub = int(pc.get("n") or 0), ""
    add("price_on", n_now, "마진만 걸린 판매중지 상품 — 값을 맞춘가로 올리고 판매 재개", _when(locked),
        prr if prr.get("state") in ("done", "stopped") else {}, len(d.get("price_done") or []), sub=sub)
    rg = d.get("rereg") or {}
    rgr = d.get("rereg_run") or {}
    add("rereg", int(rg.get("candidates") or 0), "대분류가 틀린 상품을 새로 등록(옛 상품은 지우지 않고 판매중지 + 대체됨)",
        _when(locked), rgr if rgr.get("state") in ("done", "stopped") else {}, 0)
    for i, s in enumerate(out, 1):
        s["no"] = i
    todo = [s for s in out if s["n"] and not s["done"]]
    return {"steps": out, "todo_n": len(todo), "now_n": sum(1 for s in todo if s["when"] != "권한 뒤"),
            "first": (todo[0]["label"] if todo else "")}


def done_line(s: Dict) -> str:
    """접힌 한 줄 — 「성공 a · 실패 b · 되돌리기 c」."""
    parts = [f"성공 {s.get('ok', 0)}", f"실패 {s.get('fail', 0)}"]
    if s.get("undo"):
        parts.append(f"되돌리기 {s['undo']}")
    return " · ".join(parts)


def _ship_held(store: str) -> List:
    """맞추기 목록 줄 중 판매 상태 때문에 못 보낸 줄의 원상품 번호(목록에 적힌 꼴 그대로 — 화면·건수가 같은 값으로 거른다)."""
    SS = __import__("src.services.ss_ship_switch", fromlist=["plan"])
    held = SS.held_origins(store)
    return [t.get("origin_no") for t in (SS.plan(store).get("targets") or []) if str(t.get("origin_no")) in held]


#: 화면 한 번에 읽는 상태 칸(스토어 이름을 끼워 쓴다) — 처음에 **한 조회로** 다 가져온다(감독 12-09 아침 1·3 · 실측 70번 읽기 → 1번).
#: 여기 없는 칸을 읽어도 틀리지 않는다(그 칸만 따로 한 번 읽는다) — 느려질 뿐이다. 새 칸을 화면에 붙이면 여기도 넣는다.
STATE_KEYS = ("smartstore_relist:plan:{}", "smartstore_relist:run:{}", "smartstore_relist:build:{}", "smartstore_relist:counts:{}",
              "smartstore_relist:cert_needed:{}", "ss_price_relist:run:{}", "ss_price_relist:done:{}", "row_drop:price:{}",
              "ss_sale_fix:run:{}", "ss_sale_fix:done:{}", "ss_sale_margin:plan:{}", "ss_sale_margin:daily:{}",
              "ss_rep:plan:{}", "ss_rep:done:{}", "ss_rep:run:{}", "ss_rep:bad:{}",
              "ss_ship_switch:plan:{}", "ss_ship_switch:run:{}", "ss_ship_switch:switched:{}", "ss_ship_switch:held_status:{}",
              "ss_ship_switch:rebuild_due:{}", "ss_cat_fix:plan:{}", "ss_cat_fix:run:{}", "ss_cat_fix:done:{}", "ss_cat_fix:held:{}",
              "ss_tag_drop:{}", "ss_rereg:plan:{}", "ss_rereg:run:{}", "owner_today:chain:{}", "relist:ledger:{}")
STATE_KEYS_SHARED = ("smartstore:routing",)


def state_keys(store: str) -> list:
    return [k.format(store) for k in STATE_KEYS] + list(STATE_KEYS_SHARED)


def screen_data(store: str, p: Optional[Dict] = None) -> Dict:
    """판매 재개 화면 재료 전부 + 「오늘 누를 것」(`today`). 화면과 진단 `sstoday`가 같이 쓴다(읽기만).
    감독 12-09 아침: 상태 칸은 한 묶음으로 읽고(`read_scope` · 미리 읽기), 끝나면 대시보드 카드에 막 센 값을 적는다."""
    import time as _time
    from src.db import image_translate_queue_pg as _stq
    t0 = _time.perf_counter()
    with _stq.read_scope(prefetch=state_keys(store)):
        data = _screen_data(store, p)
    try:
        from src.services import today_card as _TC
        _TC.put(store, data.get("today") or {}, ms=(_time.perf_counter() - t0) * 1000.0)
    except Exception as exc:                                       # noqa: BLE001 — 카드 적기 실패가 화면을 막지 않는다
        logger.warning("[오늘 누를 것] 카드 적기 실패(계속): %s", type(exc).__name__)
    return data


def _screen_data(store: str, p: Optional[Dict] = None) -> Dict:
    from src.seller_console import smartstore_routing as R
    from src.services import smartstore_relist as SR
    if p is None:
        p = SR.plan(store)
    data = {"store": store, "label": R.store_label(store), "can_run": store in SR.RUN_STORES,
            "plan": {k: v for k, v in p.items() if k != "rows"}, "run": __import__("src.services.durable_job", fromlist=["status"]).status(SR._RUN_KEY.format(store)),
            "build": SR.build_state(store), "why_zero": SR.why_zero(p), "auth": SR.authority(store),
            "age_days": SR._plan_age_days(p), "stale_days": SR.STALE_DAYS,
            "ship": __import__("src.services.ss_ship_switch", fromlist=["plan"]).plan(store),
            "ship_switched": [d for d in __import__("src.services.ss_ship_switch", fromlist=["switched"]).switched(store) if not d.get("reverted")],
            "ship_label": __import__("src.services.ss_ship_switch", fromlist=["LABEL"]).LABEL,
            "ship_held": _ship_held(store),
            "ship_rebuild": __import__("src.services.ss_ship_switch", fromlist=["rebuild_due"]).rebuild_due(store),
            "counts_live": SR.counts_live(store, p),
            "catfix": __import__("src.services.ss_category_fix", fromlist=["plan"]).plan(store),
            "catfix_run": __import__("src.services.ss_category_fix", fromlist=["run_state"]).run_state(store),
            "catfix_done": [d for d in __import__("src.services.ss_category_fix", fromlist=["done_rows"]).done_rows(store) if not d.get("reverted")],
            "catfix_held": sorted(__import__("src.services.ss_category_fix", fromlist=["held"]).held(store)),
            "tag_drops": __import__("src.uploaders.naver_tags", fromlist=["listing"]).listing(store),
            "cert_needed": [{"channel_no": c, **v} for c, v in SR.cert_needed(store).items()],
            "ship_run": __import__("src.services.ss_ship_switch", fromlist=["run_state"]).run_state(store),
            "rereg": __import__("src.services.ss_reregister", fromlist=["plan"]).plan(store),
            "rereg_run": __import__("src.services.ss_reregister", fromlist=["run_state"]).run_state(store),
            "price": __import__("src.services.ss_price_relist", fromlist=["candidates"]).candidates(store, plan=p),
            "price_run": __import__("src.services.ss_price_relist", fromlist=["run_state"]).run_state(store),
            "price_done": [d for d in __import__("src.services.ss_price_relist", fromlist=["done_rows"]).done_rows(store) if not d.get("reverted")],
            "sale": __import__("src.services.ss_sale_margin", fromlist=["view"]).view(store),
            "rep": __import__("src.services.ss_rep_photo", fromlist=["view"]).view(store),
            "policy_on": SR.policy_on(p.get("rows") or []),
            "ledger": __import__("src.services.relist_ledger", fromlist=["summary"]).summary(store)}
    data["today"] = steps(data, sale_done=__import__("src.services.ss_sale_margin", fromlist=["done_rows"]).done_rows(store))
    # 오너 12-03 오후 감독 4: 한 번 누름 — 단계마다 이어서 돌 건수(30%↑ · 다시 등록 빼고) · 지금 이어서 상태
    from src.services import today_chain as TC
    for st_ in data["today"].get("steps") or []:
        if st_.get("key") in TC.AUTO and st_.get("n") and st_.get("when") != "권한 뒤":
            try:
                st_["chain_n"] = sum(int(x["n"]) for x in TC.parts(store, st_["key"]))
            except Exception:                                      # noqa: BLE001 — 건수 못 세면 버튼만 안 보인다
                st_["chain_n"] = 0
    data["today"]["chain"] = TC.view(store)        # 감독 12-08 오전 4: 멈춘 시각 · 그 뒤 실행이 끝났는지
    try:                                                           # 12-04 감독 5: 빈자리 넘칠 때 자를 순서(읽기만)
        data["today"]["overflow"] = overflow(store, p)
    except Exception as exc:                                       # noqa: BLE001
        data["today"]["overflow"] = {"ok": False, "why": str(exc)[:120]}
    return data


def overflow(store: str, p: Optional[Dict] = None) -> Dict:
    """오너 12-04 감독 5 — 판매 재개 「켤 것」 + 값 올려 켜기 후보가 빈자리를 넘칠 때 **어느 줄부터 자르나**(읽기만).
    순서(남기는 쪽 먼저) = 팔린 줄 → 스토어 주제 → 인상 폭 작은 줄(판매 재개는 인상 0) → 상품번호. 빈자리 밖 줄 = 자를 줄.
    권한 뒤(셰고가)엔 지금은 0건이라도 「권한 뒤 켤 수 있음」 숫자로 미리 센다."""
    from collections import Counter
    from src.services import smartstore_relist as SR
    from src.services import ss_price_relist as PR
    p = p if p is not None else SR.plan(store)
    room = p.get("room")
    if not isinstance(room, int):
        return {"ok": False, "why": "빈자리를 아직 몰라요(목록 만들기 전)"}

    def sold(x):
        return int(x.get("sold_ss") or 0) + int(x.get("sold_cp") or 0) > 0 or x.get("tier") == 1
    pool = [{"kind": "판매 재개", "channel_no": x.get("channel_no"), "name": str(x.get("name") or "")[:40], "sold": sold(x),
             "theme": x.get("tier") == 3, "pct": 0.0} for x in (p.get("rows") or []) if x.get("action") == "on"]
    try:
        cd = PR.candidates(store, plan=p)
    except Exception:                                              # noqa: BLE001
        cd = {}
    pool += [{"kind": "값 올려 켜기", "channel_no": x.get("channel_no"), "name": str(x.get("name") or "")[:40], "sold": sold(x),
              "theme": x.get("tier") == 3, "pct": float(x.get("fit_pct") or 0)} for x in (cd.get("all_rows") or cd.get("rows") or [])
             if not x.get("over30")]
    pool.sort(key=lambda x: (not x["sold"], not x["theme"], x["pct"], str(x["channel_no"])))
    if isinstance(cd.get("room_left"), int):                       # 12-08 밤: 값 올려 켜기와 같은 빈자리(다시 읽은 수 · 켠 줄만큼 뺀 수) — 켤 목록 몫은 도로 더한다
        room = cd["room_left"] + sum(1 for x in pool if x["kind"] == "판매 재개")
    keep, cut = pool[:room], pool[room:]

    def why(x):
        return "팔린 줄" if x["sold"] else ("주제" if x["theme"] else "나머지")
    return {"ok": True, "room": room, "total": len(pool), "cut_n": len(cut), "keep_n": len(keep),
            "cut_by_kind": dict(Counter(x["kind"] for x in cut)), "cut_by_why": dict(Counter(why(x) for x in cut)),
            "keep_by_kind": dict(Counter(x["kind"] for x in keep)),
            "last_kept": keep[-3:], "first_cut": cut[:3], "order": "팔린 줄 → 스토어 주제 → 인상 폭 작은 줄"}
