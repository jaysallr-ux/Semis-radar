"""Full dry run, then today's ledger built from it. No keys, nothing committed."""
import json, sys
from datetime import datetime
from pathlib import Path
R = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(R)); sys.path.insert(0, str(R / "guru_manifest"))
from guru_x import fetch_x as fx
import build_manifest as bm
f = fx.run(None)
print("RUN", f["data_ok"], f["errors"], f["fx_fill"], "marked", f["off_topic_marked"], [w["code"] for w in f["collection_warnings"]])
for p in f["posts"]:
    if p["handle"] == "jam_croissant": print("KAR", p["created_at"][5:16], p.get("off_topic"), (p.get("fx") or {}).get("status"), "media", (p.get("media_summary") or {}).get("status") or len(p.get("media") or []), repr(p["text"][:80]))
print("OTHERS", [p["handle"] for p in f["posts"] if p.get("off_topic") and p["handle"] != "jam_croissant"])
m, c = bm.build(datetime.now(bm.KST))
print("MAN", m["expected_records"], m["auto_excluded_count"], {k: len(v) for k, v in m["by_person"].items()})
for a in m["auto_excluded"]: print("AUTO", json.dumps(a, ensure_ascii=False))
for s in c["sets"]: print("SET", s["set"], s["expected_records"], s["auto_excluded_count"], len([a for a in s["auto_excluded"] if a.get("why")]))
