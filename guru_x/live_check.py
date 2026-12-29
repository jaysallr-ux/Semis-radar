import json, sys
from datetime import datetime
from pathlib import Path
R = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(R)); sys.path.insert(0, str(R / "guru_manifest"))
from guru_x import fetch_x as fx, fx_fill
import build_manifest as bm
real, seen = fx_fill.same_post, []
def spy(a, b, cut):
    r = real(a, b, cut); seen.append((r, cut, a, b)); return r
fx_fill.same_post = spy
f = fx.run(None)
print("FX", json.dumps(f["fx_fill"]), "marked", f["off_topic_marked"], f["errors"], [w["text"] for w in f["collection_warnings"]])
for r, cut, a, b in seen:
    if not r: print("NO", cut, repr(a[-90:]), "||", repr(b[-90:]))
for p in f["posts"]:
    if p.get("full_text"): print("FULL", p["created_at"][5:16], p["handle"], len(p["text"]), len(p["full_text"]), p["full_text_complete"], p["full_text_at"])
    if (p.get("fx") or {}).get("status") == "mismatch": print("MISMATCH", p["url"])
m, _ = bm.build(datetime.now(bm.KST))
print("MAN", m["expected_records"], m["auto_excluded_count"], [(r["person"], r["at"]) for r in m["records"] if r.get("late_full_text")])
