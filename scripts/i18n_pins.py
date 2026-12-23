"""scripts/i18n_pins.py — 어떤 파일을 고치면 어느 테스트를 돌려야 하는지 적어 준다.

템플릿·JS·CSS를 **글자로 읽는** 테스트가 많다(소스 핀). 영어 작업으로 그 파일을 건드리면 그 테스트들을 돌려야 한다.

    python scripts/i18n_pins.py src/seller_console/templates/_base.html src/seller_console/static/seller.js
    python scripts/i18n_pins.py --run-list <파일…>      # pytest에 그대로 넘길 한 줄

찾는 법 둘.
  ① 이름으로 — tests/*.py 본문에 그 파일의 이름(경로 끝 조각 또는 파일 이름)이 글자로 나오면 「읽는다」.
  ② 폴더를 훑어서 — 파일 이름을 적지 않고 폴더째 읽는 테스트(`rglob`·`glob`·`os.walk`·`listdir`·`iterdir`)가
     그 파일이 든 폴더 이름(templates·static·locale·scripts …)을 적어 두었으면 「읽을 수 있다」.
넓게 잡는다 — 놓치는 것보다 몇 개 더 돌리는 편이 싸다. ②를 빼려면 `--no-walkers`.
"""
from __future__ import annotations

import argparse
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_SKIP = re.compile(r"^test_percenty_takeover")


def needles(path: str) -> list[str]:
    norm = path.replace("\\", "/").strip("/")
    name = norm.rsplit("/", 1)[-1]
    out = {name}
    parts = norm.split("/")
    if len(parts) >= 2:
        out.add("/".join(parts[-2:]))
    stem = name.rsplit(".", 1)[0]
    if name.endswith((".html", ".js", ".css", ".json")) and len(stem) >= 5:
        out.add(stem)
    return sorted(out, key=len, reverse=True)


_WALK = re.compile(r"\b(?:rglob|glob|iglob|walk|listdir|scandir|iterdir)\s*\(")


def folders(path: str) -> list[str]:
    """그 파일이 든 폴더 이름들(가까운 것부터, 맨 위 `src`·`scripts`·`tests`까지)."""
    return [p for p in reversed(path.replace("\\", "/").strip("/").split("/")[:-1]) if p]


def readers(path: str, walkers: bool = True) -> list[str]:
    keys = needles(path)
    dirs = folders(path) if walkers else []
    ext = "." + path.rsplit(".", 1)[-1] if "." in path else ""
    hits = []
    tests_dir = os.path.join(ROOT, "tests")
    for fn in sorted(os.listdir(tests_dir)):
        if not (fn.startswith("test_") and fn.endswith(".py")) or _SKIP.match(fn):
            continue
        try:
            with open(os.path.join(tests_dir, fn), encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        if any(k in text for k in keys):
            hits.append(f"tests/{fn}")
        elif dirs and _WALK.search(text) and (not ext or ext in text) and any(
                re.search(r"[\"'/\\]%s[\"'/\\]" % re.escape(d), text) for d in dirs):
            hits.append(f"tests/{fn}")
    return hits


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("files", nargs="+")
    ap.add_argument("--run-list", action="store_true", help="pytest 인자로 쓸 한 줄만 낸다")
    ap.add_argument("--no-walkers", action="store_true", help="폴더째 훑는 테스트는 빼고 이름으로 찾은 것만")
    args = ap.parse_args()
    union: dict[str, list[str]] = {}
    for f in args.files:
        for t in readers(f, walkers=not args.no_walkers):
            union.setdefault(t, []).append(f)
    if args.run_list:
        print(" ".join(sorted(union)))
        return 0
    for f in args.files:
        mine = [t for t, fs in union.items() if f in fs]
        print(f"{f}  ← 테스트 {len(mine)}개")
        for t in sorted(mine):
            print(f"  {t}")
    print(f"\n합계 {len(union)}개 (겹침 제외)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
