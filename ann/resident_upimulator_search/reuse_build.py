"""Build once per private staging directory when invoked by uPIMulator."""

import runpy
from pathlib import Path

here = Path(__file__).parent
marker = here / "build" / ".resident_ready"
if not marker.exists():
    runpy.run_path(str(here / "original_build.py"), run_name="__main__")
    marker.touch()
