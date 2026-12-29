import os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import health as h
api = h.GitHub(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
print("CLOSE", h.sync({"list": {"ok": True, "alert": False}}, api, "jaysallr-ux", datetime.now(timezone.utc)))
