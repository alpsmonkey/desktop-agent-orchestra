import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for entry in (ROOT / "workers" / "qoder", ROOT / "tools"):
    sys.path.insert(0, str(entry))