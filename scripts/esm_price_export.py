#!/usr/bin/env python3
"""Prepare reviewed ESM price plans in the verified official workbook; never upload."""
import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.services.percenty_takeover_esm import export_prices


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("template", "output", "plans", "audits"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    plans = json.loads(Path(args.plans).read_text())
    audits = json.loads(Path(args.audits).read_text())
    print(json.dumps(export_prices(args.template, args.output, plans, audits, now=int(time.time()))))


if __name__ == "__main__":
    main()
