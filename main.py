#!/usr/bin/env python3
"""Sandbox entrypoint for the predicted-stocks-race-01 make.fun bounty.

The only scored sandbox action is publishing the bind receipt: copy the
PREDICTED.json that ships next to this script into the output directory,
byte for byte. The live trading runner is bot.py and runs outside the
sandbox on the entrant's own infrastructure.

Paths are resolved relative to this file, never the current working
directory, so the copy works no matter where the sandbox launches us.
OUTPUT_DIR may override the destination for local testing; in the
sandbox it is unset and /output is used.
"""

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    source = script_dir / "PREDICTED.json"
    if not source.is_file():
        print(f"error: bind file not found: {source}", file=sys.stderr)
        return 1

    output_dir = Path(os.environ.get("OUTPUT_DIR") or "/output")
    output_dir.mkdir(parents=True, exist_ok=True)
    destination = output_dir / "PREDICTED.json"

    # copyfile moves raw bytes only: no newline or encoding translation,
    # so repeated sandbox runs produce a byte-identical output file.
    shutil.copyfile(source, destination)
    print(f"copied {source} -> {destination} ({destination.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
