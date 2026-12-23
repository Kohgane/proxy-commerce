"""scripts/i18n_ab_render.py — 한국어 모드 화면이 **한 글자도 안 바뀌었는지** 본다(영어 작업 PR마다 돌린다).

기준 커밋(기본: origin/main과의 merge-base)과 지금 작업 트리에서 같은 주소를 한국어 모드로 그려 응답 바이트를 견준다.
기준 트리는 `git archive`로 임시 폴더에 풀어 쓴다 — 브랜치를 옮기지 않고, 작업 트리를 건드리지 않는다.

    python scripts/i18n_ab_render.py /seller/dashboard /seller/markets
    python scripts/i18n_ab_render.py --all                 # 인자 없는 /seller GET 주소 전부(지금 트리 기준)
    python scripts/i18n_ab_render.py --admin --all         # 관리자 세션으로(관리자 링크·화면 포함)
    python scripts/i18n_ab_render.py --base <커밋> --lang ko /seller/orders

같은 트리에서 두 번 그려도 달라지는 화면(시각·난수)은 「흔들림」으로, 압축 파일(zip·xlsx)은 「건너뜀」으로 따로 적고 견주지 않는다.
브라우저 영어 사전(`/seller/i18n/en.js`)은 「영어 사전」으로 따로 적고 견주지 않는다 — 한국어 화면은 이 파일을 부르지 않고
(부르는 줄이 한국어 화면에 생기면 그 화면이 「다름」으로 잡힌다), 화면을 영어로 옮길 때마다 문장이 늘어나는 것이 이 파일의 일이다.
Git Bash에서는 주소 인자가 윈도우 경로로 바뀐다(`/seller/m` → `C:/Program Files/Git/seller/m`) — 그러면 양쪽이 같은 404라
「같음」으로 나온다. `MSYS_NO_PATHCONV=1`을 붙여 돌린다(이 스크립트는 `/`로 시작하지 않는 주소를 받으면 멈춘다).
견주는 것은 응답 본문 전체(스크립트 포함)와 상태 코드다.
끝 코드: 0 = 전부 같음 · 1 = 다른 화면 있음 · 2 = 실행 실패.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_ENV = {
    "SELLER_CONSOLE_AUTH": "0", "SECRET_KEY": "i18n-ab", "PERF_LOG": "0", "REQ_PROBE_ASYNC": "0", "AI_REVIEW": "0",
    "FX_USE_LIVE": "0", "FX_DISABLE_NETWORK": "1", "RSS_RELEASE": "0", "MEMPROBE": "0", "TICK_PROBE": "0",
    "TICK_GAP_WATCH": "0", "RESTART_RECOVERY": "0", "SMARTSTORE_LIVE_PROBE": "0", "KGP_SHORT_LINK_RESOLVE": "0",
    "OPTION_TRANSLATE_AUTO_OFF": "1", "BUILD_SHA": "abtest0", "ROOT_REDIRECT": "landing", "PYTHONUTF8": "1",
    "PYTHONDONTWRITEBYTECODE": "1",
}


def _render(root: str, out: str, routes: list[str], lang: str, admin: bool, list_all: bool) -> None:
    """(자식 프로세스) root의 앱을 띄워 routes를 두 번씩 그리고 out에 적는다."""
    for key in ("DATABASE_URL", "POSTGRES_URL", "SUPABASE_DB_URL", "RENDER_GIT_COMMIT", "GIT_COMMIT", "SOURCE_COMMIT"):
        os.environ.pop(key, None)
    os.environ.update(_ENV)
    os.chdir(root)
    sys.path.insert(0, root)
    import logging
    logging.disable(logging.WARNING)
    from src.order_webhook import app
    app.config["TESTING"] = True
    if list_all:
        routes = sorted({r.rule for r in app.url_map.iter_rules()
                         if "GET" in r.methods and not r.arguments and not r.endpoint.endswith("static")
                         and (r.rule == "/seller" or r.rule.startswith("/seller/"))})
    result = {}
    for i, path in enumerate(routes):
        shots = []
        for _ in range(2):
            with app.test_client() as c:
                if lang:
                    c.set_cookie("kgp_lang", lang)
                if admin:
                    with c.session_transaction() as s:
                        s.update(user_id="ab-admin", user_email="ab-admin@example.com", user_name="AB 관리자", user_role="admin")
                r = c.get(path)
                shots.append((r.status_code, r.mimetype, r.get_data()))
        stable = shots[0] == shots[1]
        with open(os.path.join(out, f"{i}.bin"), "wb") as fh:
            fh.write(shots[0][2])
        result[path] = {"i": i, "status": shots[0][0], "mime": shots[0][1], "stable": stable,
                        "sha": hashlib.sha256(shots[0][2]).hexdigest(), "bytes": len(shots[0][2])}
    with open(os.path.join(out, "result.json"), "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False)


def _git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", ROOT, *args])


#: 한국어 화면이 아닌 주소 — 영어 모드의 화면만 부르는 브라우저 영어 사전. 한국어 바이트 견주기의 대상이 아니다.
_EN_ONLY = frozenset({"/seller/i18n/en.js"})

#: 화면에 찍히는 시각(2026-12-23 19:17:38 / 2026-12-23T10:17:39) — 두 트리를 같은 순간에 그릴 수 없어 따로 센다.
_CLOCK = re.compile(rb"\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d")


def _first_diff(a: bytes, b: bytes) -> str:
    n = next((i for i in range(min(len(a), len(b))) if a[i] != b[i]), min(len(a), len(b)))
    lo = max(0, n - 60)
    return (f"첫 차이 바이트 {n}\n    기준: {a[lo:n + 80].decode('utf-8', 'replace')!r}\n"
            f"    지금: {b[lo:n + 80].decode('utf-8', 'replace')!r}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("routes", nargs="*")
    ap.add_argument("--base", default="", help="기준 커밋(기본: origin/main과의 merge-base)")
    ap.add_argument("--lang", default="ko", help="견줄 언어 쿠키(기본 ko). 빈 값이면 쿠키 없이")
    ap.add_argument("--admin", action="store_true", help="관리자 세션으로 그린다")
    ap.add_argument("--all", action="store_true", help="인자 없는 /seller GET 주소 전부")
    ap.add_argument("--_child", nargs=2, metavar=("ROOT", "OUT"), help=argparse.SUPPRESS)
    args = ap.parse_args()

    if args._child:
        _render(args._child[0], args._child[1], args.routes, args.lang, args.admin, args.all)
        return 0
    if not args.routes and not args.all:
        ap.error("주소를 주거나 --all 을 쓰세요")
    for stream in (sys.stdout, sys.stderr):        # 윈도우 콘솔(cp949)에서도 차이 줄을 찍다 죽지 않게
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    mangled = [r for r in args.routes if not r.startswith("/")]
    if mangled:
        print(f"주소가 아니다: {mangled[0]!r} — Git Bash가 `/…` 인자를 윈도우 경로로 바꿨다. `MSYS_NO_PATHCONV=1`을 붙여 다시 돌린다.",
              file=sys.stderr)
        return 2

    base = args.base or _git("merge-base", "HEAD", "origin/main").decode().strip()
    with tempfile.TemporaryDirectory(prefix="i18n_ab_") as tmp:
        base_root = os.path.join(tmp, "base")
        os.makedirs(base_root)
        with tarfile.open(fileobj=io.BytesIO(_git("archive", "--format=tar", base))) as tar:
            try:
                tar.extractall(base_root, filter="data")
            except TypeError:                      # 파이썬 3.11 초기판
                tar.extractall(base_root)
        outs = {}
        routes = list(args.routes)
        for name, root in (("head", ROOT), ("base", base_root)):
            out = os.path.join(tmp, f"out_{name}")
            os.makedirs(out)
            cmd = [sys.executable, os.path.abspath(__file__), "--_child", root, out, "--lang", args.lang]
            if args.admin:
                cmd.append("--admin")
            if args.all and name == "head":
                cmd.append("--all")
            proc = subprocess.run(cmd + routes, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                print(f"[{name}] 그리기 실패\n{proc.stderr[-3000:]}", file=sys.stderr)
                return 2
            with open(os.path.join(out, "result.json"), encoding="utf-8") as fh:
                outs[name] = (out, json.load(fh))
            if args.all and name == "head":
                routes = list(outs["head"][1])          # 기준 트리도 같은 주소 목록으로

        same = diff = shaky = added = binary = clock = endict = 0
        for path, h in outs["head"][1].items():
            b = outs["base"][1].get(path)
            if b is None:
                continue
            if path.partition("?")[0] in _EN_ONLY:
                endict += 1
                print(f"영어 사전 {path}  (영어 화면만 부르는 파일 — 한국어 견주기에서 뺀다 · bytes {b['bytes']}→{h['bytes']})")
                continue
            if not (h["stable"] and b["stable"]):
                shaky += 1
                print(f"흔들림  {path}  (같은 트리에서 두 번 그려도 다름 — 견주지 않음)")
                continue
            if (h["status"], h["sha"]) == (b["status"], b["sha"]):
                same += 1
                continue
            if b["status"] == 404 and h["status"] != 404:
                added += 1
                print(f"새 주소 {path}  (기준에는 없던 주소 — 견주지 않음)")
                continue
            if not (h["mime"].startswith("text/") or h["mime"] in ("application/json", "application/javascript")):
                binary += 1
                print(f"건너뜀  {path}  ({h['mime']} — 압축 파일은 만든 시각이 들어가 매번 다르다)")
                continue
            with open(os.path.join(outs["head"][0], f"{h['i']}.bin"), "rb") as fh:
                hb = fh.read()
            with open(os.path.join(outs["base"][0], f"{b['i']}.bin"), "rb") as fh:
                bb = fh.read()
            if h["status"] == b["status"] and _CLOCK.sub(b"@", hb) == _CLOCK.sub(b"@", bb):
                clock += 1                 # 두 트리를 몇 초 간격으로 그려서 생긴 차이 — 찍힌 시각(초)만 다르다
                print(f"시각만  {path}  (화면에 찍힌 시각만 다름 — 그 밖의 바이트는 같음)")
                continue
            diff += 1
            print(f"다름    {path}  status {b['status']}→{h['status']}  bytes {b['bytes']}→{h['bytes']}\n    {_first_diff(bb, hb)}")
        print(f"\n기준 {base[:9]} ↔ 작업 트리 · 언어 {args.lang or '(쿠키 없음)'}{' · 관리자' if args.admin else ''} · "
              f"같음 {same} · 시각만 다름 {clock} · 다름 {diff} · 흔들림 {shaky} · 새 주소 {added} · 건너뜀 {binary} · "
              f"영어 사전 {endict} · 전체 {len(outs['head'][1])}")
        return 1 if diff else 0


if __name__ == "__main__":
    sys.exit(main())
