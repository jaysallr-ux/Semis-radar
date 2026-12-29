"""Dry run with the real sources, then one clearly labelled test notice to see that it reaches the owner."""
import json, os, sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import fetch_x as fx, health as h
f = fx.run(None)
print("HEALTH", json.dumps(f["source_health"], ensure_ascii=False)); print("WARN", f["collection_warnings"], f["errors"], [a["handle"] for a in f["accounts"]])
repo = os.environ["GITHUB_REPOSITORY"]; api = h.GitHub(repo, os.environ["GITHUB_TOKEN"]); now = datetime.now(timezone.utc)
print("REAL", h.sync(f["source_health"], api, "jaysallr-ux", now))
fake = {**f["source_health"], "fx": {"ok": False, "alert": True, "detail": "시험 알림입니다. 실제로 막힌 게 아닙니다", "since": now.isoformat(timespec="seconds"), "fails": 2}}
print("TEST", h.sync(fake, api, "jaysallr-ux", now)); print("AGAIN", h.sync(fake, api, "jaysallr-ux", now))
