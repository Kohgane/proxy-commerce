#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""URLCANON1129 — 오너 11-29 감독 4: 주소는 이미 정본인 아마존 4행 — 원인(쿠키 없는 새 손님) 수리 배포 뒤 「다시 가져오기」만 다시(force_refetch). `ops:oneshot:queue`에
`{op: url_canon, item_id: <앞 8자리 또는 전체>, refetch: true}`를 덧붙이기만 한다(허용된 운영 DB 쓰기 · 같은 줄이 있으면 안 넣음).
앱 10분 틱이 펴고 · 원래 주소는 raw_url에 보존 · 이어서 서버 「다시 가져오기」. 사용: urlcanon_1128.py <id> [<id> …] | --read(마지막 결과 읽기)"""
import json, subprocess, sys
from datetime import datetime, timezone
SQL = ("BEGIN; INSERT INTO app_state (key, value, updated_at) VALUES ('ops:oneshot:queue', '{}'::jsonb, now()) "
       "ON CONFLICT (key) DO NOTHING; SELECT 1 FROM app_state WHERE key='ops:oneshot:queue' FOR UPDATE; "
       "UPDATE app_state SET value = jsonb_set(value, '{rows}', COALESCE(value->'rows', '[]'::jsonb) || %(row)s::jsonb), "
       "updated_at = now() WHERE key='ops:oneshot:queue' AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(COALESCE(value->'rows', '[]'::jsonb)) r "
       "WHERE r->>'op' = 'url_canon' AND r->>'item_id' = %(item)s AND r->>'force_refetch' = 'true'); COMMIT;")
READ = ("BEGIN READ ONLY; SELECT e::text FROM app_state, jsonb_array_elements(COALESCE(value->'rows', value)) e "
        "WHERE key='ops:oneshot:log' AND e->>'op' = 'url_canon'; COMMIT;")


def _lit(s):
    return "'" + str(s).replace("'", "''") + "'"


def psql(sql):
    r = subprocess.run(["sudo", "-n", "-u", "postgres", "psql", "-d", "gogadb", "-XtAq", "-v", "ON_ERROR_STOP=1", "-f", "-"],
                       input=sql, capture_output=True, text=True, timeout=120)
    return r.stdout.strip() if r.returncode == 0 else ("ERR " + r.stderr.strip()[:300])


args = sys.argv[1:]
if "--read" in args:
    out = psql(READ)
    for line in out.splitlines()[-12:]:
        print(line[:1500])
    print("📌 결과: URLCANON1129 읽기")
    sys.exit(0)
for iid in args:
    row = {"op": "url_canon", "item_id": iid, "refetch": True, "force_refetch": True, "why": "오너 11-29 감독 4 — 아마존 4행 다시 가져오기(세션 수리 뒤)",
           "queued_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    res = psql(SQL % {"row": _lit(json.dumps(row, ensure_ascii=False)), "item": _lit(iid)})
    print(iid, "→", "줄에 넣음(같은 줄이면 그대로)" if not res.startswith("ERR") else res)
print("📌 결과: URLCANON1129")
