"""Offline-only catalog verification for an independently authorized local pack."""

import argparse
import base64
import hashlib
import re
from pathlib import Path

from .art import CATALOG


def extract(source, folder):
    """Only take pinned PNGs. Never interpret or execute AHK."""
    folder.mkdir(exist_ok=True, parents=True)
    found = []
    for line in source.read_text(encoding="utf-8-sig").splitlines():
        match = re.fullmatch(
            r'bitmaps\["pBM(\w+)"\]\s*:=\s*Gdip_BitmapFromBase64\("([A-Za-z0-9+/=]+)"\)',
            line.strip(),
        )
        if not match:
            continue
        key = match[1].lower()
        if key not in CATALOG:
            continue
        raw = base64.b64decode(match[2], validate=True)
        if hashlib.sha256(raw).hexdigest() != CATALOG[key].get("sha256"):
            raise ValueError(key)
        path = folder / (key + ".png")
        if not path.exists():
            path.write_bytes(raw)
        if path.read_bytes() != raw:
            raise ValueError(path.name)
        found.append(key)
    return found


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--authorized",
        required=True,
        action="store_true",
        help="Use only for assets you have permission to use locally",
    )
    args = parser.parse_args()
    print("Local bitmaps verified:", len(extract(args.source, args.directory)))
