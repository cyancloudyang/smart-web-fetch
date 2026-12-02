#!/usr/bin/env python3
"""Deprecated path. The engine now lives inside the skill directory:

    skills/smart-web-fetch/scripts/searx_pro_engine.py

Keeping the engine next to SKILL.md means "copy the skill directory" is a
complete install (v5 shipped the script only at the repo root, so an installed
skill could not run). This shim stays for existing clones and will be removed
in v7.
"""

import runpy
import sys
from pathlib import Path

TARGET = (Path(__file__).resolve().parent.parent
          / "skills" / "smart-web-fetch" / "scripts" / "searx_pro_engine.py")

if not TARGET.exists():
    sys.exit(f"engine not found at {TARGET} — re-clone the repository")

print("[deprecated] scripts/searx_pro_engine.py moved to "
      "skills/smart-web-fetch/scripts/searx_pro_engine.py", file=sys.stderr)

runpy.run_path(str(TARGET), run_name="__main__")
