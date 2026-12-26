"""src/db/orders_pg.py — 주문(orders) Postgres 백엔드(이관 3단계).

SheetsOrderAdapter가 pg_enabled면 이리로 위임. 행 dict는 ORDERS_HEADERS 키(시트와 동일)라
어댑터의 _row_to_order/_order_to_row·필터·KPI 로직을 그대로 재사용한다. 트랜잭션 커밋 후에만 성공.
키=(order_id, marketplace) upsert. 정산 KPI(마진 등)는 이 행에서 파생(별도 테이블 불필요).
"""
from __future__ import annotations

import logging

from . import pg
from src.seller_console.orders.models import SHIPPED_STATUSES, local_fields_for, pending_sync, SYNC_HOLDS

logger = logging.getLogger(__name__)

# 저장 컬럼(= ORDERS_HEADERS). 시트 행 dict와 1:1.
_COLS = [
    "order_id", "marketplace", "status", "placed_at", "paid_at",
    "buyer_name_masked", "buyer_phone_masked", "buyer_address_masked",
    "total_krw", "shipping_fee_krw", "items_json", "courier", "tracking_no",
    "shipped_at", "landed_cost_krw", "margin_krw", "margin_pct", "last_synced_at", "notes",
    # v87-S2 후속 통관 축. 아직 이 값을 채우는 동기화 배선이 없어 실서비스에선 빈 값이다 —
    # 그래서 화면이 '미수신'으로 표기한다(빈 값을 숨겨서 필드가 없는 척하지 않는다).
    "pcc", "country",
    # v87-S4 드로어 3칩 대상 주소. 채워지면 칩이 살고, 비면 '원본 미연결' 비활성으로 남는다.
    "source_url", "market_url", "detail_url",
]


# Z7: 행의 주인. 빈 값 = 오너 서버 마켓 동기화분(오너 풀). 넣을 때만 쓰고 upsert 갱신으로는 바꾸지 않는다 —
#   오너 동기화가 같은 키를 다시 써도 셀러 행이 오너 풀로 넘어가지 않게(소유는 처음 정해진 그대로).
_OWNER_COL = "user_id"
_INSERT_COLS = [_OWNER_COL] + _COLS


def upsert_rows(rows: list, *, protected=None) -> int:
    """행 dict(ORDERS_HEADERS 키) 목록을 (order_id, marketplace)로 upsert. 처리 건수 반환."""
    n = 0
    with pg.tx() as cur:
        for r in rows or []:
            saved = upsert_order(cur, r)
            n += saved
            if not saved and protected is not None and pending_sync(r):
                # ON CONFLICT가 잠근 행을 같은 트랜잭션에서 대조한다.
                from src.seller_console.orders.accounts import protected_shipment
                cur.execute("SELECT user_id, status, tracking_no, items_json FROM orders "
                            "WHERE order_id=%s AND marketplace=%s AND deleted_at IS NULL "
                            "AND COALESCE(user_id, '')=%s",
                            (r["order_id"], r["marketplace"], r.get("user_id") or ""))
                row = cur.fetchone()
                if row and protected_shipment(r, dict(zip(("user_id", "status", "tracking_no", "items_json"), row))):
                    protected.append(r["order_id"])
    return n


def upsert_order(cur, r: dict) -> int:
    vals = [str(r.get(c, "") if r.get(c) is not None else "") for c in _INSERT_COLS]
    local = local_fields_for(r.get("marketplace"), r)
    set_clause = ", ".join(
        f"{c}=COALESCE(NULLIF(orders.{c}, ''), EXCLUDED.{c})" if c in local
        else f"{c}=EXCLUDED.{c}"
        for c in _COLS if c not in ("order_id", "marketplace"))
    # 조회 시점이 아닌 충돌 행을 잠근 시점의 발송 상태로 판정한다.
    guard = ""
    args = vals + [list(SYNC_HOLDS), r.get("_release_hold")]
    if pending_sync(r):
        guard = " AND COALESCE(orders.status, '') <> ALL(%s) AND COALESCE(orders.tracking_no, '') = ''"
        args.append(list(SHIPPED_STATUSES))
    cur.execute(
        f"""INSERT INTO orders ({', '.join(_INSERT_COLS)})
            VALUES ({', '.join(['%s'] * len(_INSERT_COLS))})
            ON CONFLICT (order_id, marketplace) WHERE deleted_at IS NULL
            DO UPDATE SET {set_clause}
            WHERE (orders.status <> ALL(%s) OR orders.status = %s)
              AND COALESCE(orders.user_id, '') = COALESCE(EXCLUDED.user_id, ''){guard}""",
        args)
    return cur.rowcount


def sync_rows(marketplace, order_ids, account) -> list:
    """이번에 읽은 주문번호의 행 + 같은 가게 표시(`account`)가 붙은 다른 주인의 행 하나씩. 주인은 가리지 않는다(남의 행인지 봐야 하므로)."""
    cols = ", ".join(_INSERT_COLS)
    with pg.query() as cur:
        cur.execute(f"SELECT {cols} FROM orders WHERE marketplace=%s AND deleted_at IS NULL AND order_id = ANY(%s) "
                    f"UNION SELECT * FROM (SELECT DISTINCT ON (COALESCE(user_id, '')) {cols} FROM orders "
                    "WHERE marketplace=%s AND deleted_at IS NULL AND strpos(items_json, %s) > 0 "
                    "ORDER BY COALESCE(user_id, '')) same_store",
                    (marketplace, list(order_ids), marketplace, account))
        return [dict(zip(_INSERT_COLS, ["" if v is None else v for v in r])) for r in cur.fetchall()]


def all_row_dicts() -> list:
    """활성 주문 전부를 ORDERS_HEADERS 키 dict(+ `user_id`)로 반환 — 어댑터가 범위·필터·정렬·KPI에 재사용."""
    with pg.query() as cur:
        cur.execute(f"SELECT {', '.join(_INSERT_COLS)} FROM orders WHERE deleted_at IS NULL")
        return [dict(zip(_INSERT_COLS, row)) for row in cur.fetchall()]


def mark_sync_hold(row: dict, status: str) -> bool:
    with pg.tx() as cur:
        cur.execute("UPDATE orders SET status=%s WHERE order_id=%s AND marketplace=%s "
                    "AND COALESCE(user_id, '')=%s AND deleted_at IS NULL "
                    "AND items_json IS NOT DISTINCT FROM %s RETURNING id",
                    (status, row["order_id"], row["marketplace"], row.get("user_id") or "", row.get("items_json")))
        return cur.fetchone() is not None


def update_tracking(order_id: str, marketplace: str, courier: str, tracking_no: str, shipped_status: str, *, expected=None) -> bool:
    guard = ""
    args = [courier, tracking_no, shipped_status, order_id, marketplace, list(SYNC_HOLDS)]
    if expected is not None:
        guard = (" AND status IS NOT DISTINCT FROM %s AND user_id IS NOT DISTINCT FROM %s"
                 " AND items_json IS NOT DISTINCT FROM %s AND tracking_no IS NOT DISTINCT FROM %s")
        args.extend(expected.get(k) for k in ("status", "user_id", "items_json", "tracking_no"))
    with pg.tx() as cur:
        cur.execute(
            "UPDATE orders SET courier=%s, tracking_no=%s, status=%s WHERE order_id=%s AND marketplace=%s AND deleted_at IS NULL "
            "AND status <> ALL(%s)" + guard + " RETURNING id", args)
        return cur.fetchone() is not None


def set_notes(order_id, marketplace, notes, *, expected, owner):
    """읽은 뒤 다른 메모나 소유자가 들어왔으면 덮어쓰지 않는다."""
    with pg.tx() as cur:
        cur.execute("UPDATE orders SET notes=%s WHERE order_id=%s AND marketplace=%s "
                    "AND deleted_at IS NULL AND status <> ALL(%s) "
                    "AND COALESCE(notes, '')=%s AND COALESCE(user_id, '')=%s RETURNING id",
                    (notes, order_id, marketplace, list(SYNC_HOLDS), expected, owner))
        return cur.fetchone() is not None


def update_status(order_id: str, marketplace: str, status: str, note: str, last_synced_at: str) -> bool:
    with pg.tx() as cur:
        cur.execute("SELECT notes FROM orders WHERE order_id=%s AND marketplace=%s AND deleted_at IS NULL LIMIT 1",
                    (order_id, marketplace))
        r = cur.fetchone()
        if not r:
            return False
        notes = str(r[0] or "")
        if note:
            notes = (f"{notes} | {note}" if notes.strip() else note)[-2000:]
        cur.execute("UPDATE orders SET status=%s, notes=%s, last_synced_at=%s WHERE order_id=%s AND marketplace=%s AND deleted_at IS NULL "
                    "AND status <> ALL(%s) RETURNING id",
                    (status, notes, last_synced_at, order_id, marketplace, list(SYNC_HOLDS)))
        return cur.fetchone() is not None


def update_cost(order_id: str, marketplace: str, landed_cost_krw: str, source_url: str, owner: str) -> bool:
    """주인이 직접 적은 주문 원가. upsert 는 이미 있는 값을 지키므로(LOCAL_ORDER_FIELDS) 고칠 때는 여기로 온다."""
    with pg.tx() as cur:
        cur.execute("UPDATE orders SET landed_cost_krw=%s, source_url=%s WHERE order_id=%s AND marketplace=%s "
                    "AND COALESCE(user_id, '')=%s AND deleted_at IS NULL RETURNING id",
                    (landed_cost_krw, source_url, order_id, marketplace, owner))
        return cur.fetchone() is not None
