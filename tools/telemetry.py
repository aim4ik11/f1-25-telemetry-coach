"""Run capture tools directly from a checkout without installing the server."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/server/src"))
    from telemetry_coach.cli import main

    sys.exit(main())
