"""Write the runtime's OpenAPI schema to packages/contracts/openapi/runtime.json.

The app disables its public /openapi.json route, so the schema is exported here and committed.
CI regenerates it and fails if the committed copy differs (contract drift).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from syrion_runtime.api.app import create_app

OUTPUT = Path(__file__).resolve().parents[3] / "packages" / "contracts" / "openapi" / "runtime.json"


def main() -> int:
    schema = create_app().openapi()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(schema, indent=2, sort_keys=True) + "\n"
    OUTPUT.write_text(text, encoding="utf-8", newline="\n")
    sys.stdout.write(f"wrote {OUTPUT}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
