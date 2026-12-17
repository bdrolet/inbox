#!/usr/bin/env python3
"""Write inbox-api's published schema to openapi.json, or check that it is current.

  python scripts/export_openapi.py          # rewrite openapi.json
  python scripts/export_openapi.py --check  # exit 1 when the file differs

Importing api.main needs no database and no network.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api.main import app  # noqa: E402

TARGET = ROOT / "openapi.json"


def render() -> str:
    return json.dumps(app.openapi(), indent=2, sort_keys=True) + "\n"


def main(argv: list[str]) -> int:
    text = render()
    if "--check" in argv:
        current = TARGET.read_text() if TARGET.exists() else None
        if current == text:
            print("openapi.json is current")
            return 0
        print("openapi.json differs: run python scripts/export_openapi.py")
        return 1
    TARGET.write_text(text)
    print(f"wrote {TARGET.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
