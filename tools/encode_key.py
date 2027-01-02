#!/usr/bin/env python3
"""Reversible key obfuscation for the static AI Q&A config.

Usage:
  python3 tools/encode_key.py <plain>
  python3 tools/encode_key.py --decode <obfuscated>

Encoding: reverse the UTF-8 text, then Base64. This is not encryption.
"""

from __future__ import annotations

import argparse
import base64
import sys


def encode_key(plain: str) -> str:
    return base64.b64encode(plain[::-1].encode("utf-8")).decode("ascii")


def decode_key(obfuscated: str) -> str:
    raw = base64.b64decode(obfuscated.encode("ascii"), validate=True)
    return raw.decode("utf-8")[::-1]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Obfuscate or restore an API key.")
    parser.add_argument("value", help="Plain key, or obfuscated string with --decode")
    parser.add_argument("--decode", action="store_true", help="Restore the original key")
    args = parser.parse_args(argv)
    try:
        out = decode_key(args.value) if args.decode else encode_key(args.value)
    except Exception as exc:  # noqa: BLE001 - CLI should print a short error
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
