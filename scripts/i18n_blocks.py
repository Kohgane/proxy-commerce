"""scripts/i18n_blocks.py — 템플릿에 손으로 가른 영어 블록의 잠금표를 다시 적는다.

문장을 통째로 갈라 적은 자리(`{% if EN %}영어{% else %}한국어{% endif %}`)는 사전을 거치지 않는다. 그래서 한국어 쪽을 고치면
영어 쪽이 옛 뜻으로 남는다. 잠금표(`src/seller_console/locale/en/blocks.lock.json`)에 두 갈래의 해시를 적어 두고,
사전 검사(`tests/test_i18n_catalog_lint.py`)가 템플릿과 견준다 — 어느 한쪽만 바뀌면 떨어진다.

    python scripts/i18n_blocks.py            # 지금 템플릿과 잠금표의 차이를 보여 준다(끝 코드 1 = 다름)
    python scripts/i18n_blocks.py --write    # 두 갈래를 다 읽어 보고 맞췄을 때, 잠금표를 다시 적는다
"""
from __future__ import annotations

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
LOCK = os.path.join(ROOT, "src", "seller_console", "locale", "en", "blocks.lock.json")


def current() -> dict:
    from tests._i18n_guard import block_locks
    out = {}
    src = os.path.join(ROOT, "src")
    for base, _dirs, files in os.walk(src):
        for fn in sorted(files):
            if not fn.endswith(".html"):
                continue
            path = os.path.join(base, fn)
            with open(path, encoding="utf-8") as fh:
                locks = block_locks(fh.read())
            if locks:
                out[os.path.relpath(path, src).replace("\\", "/")] = locks
    return dict(sorted(out.items()))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    now = current()
    if args.write:
        with open(LOCK, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(now, ensure_ascii=False, indent=1) + "\n")
        print(f"잠금표를 적었다: 템플릿 {len(now)}개, 블록 {sum(len(v) for v in now.values())}개")
        return 0
    try:
        with open(LOCK, encoding="utf-8") as fh:
            locked = json.load(fh)
    except (OSError, ValueError):
        locked = {}
    if locked == now:
        print("잠금표와 템플릿이 같다")
        return 0
    for name in sorted(set(now) | set(locked)):
        if now.get(name) != locked.get(name):
            print(f"다르다: {name}\n  템플릿 {now.get(name)}\n  잠금표 {locked.get(name)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
