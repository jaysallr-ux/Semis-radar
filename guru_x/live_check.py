"""Full dry run on the real pages, no keys, nothing committed."""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import fetch_x as fx
import guru_manifest.build_manifest as bm
old = {p["id"]: p for p in json.load(open("guru_x/data/feed_full.json"))["posts"]}
t0 = time.time(); f = fx.run(None); print("TIME", round(time.time() - t0))
print("FX", json.dumps(f["fx_fill"])); print("WARN", json.dumps(f["collection_warnings"], ensure_ascii=False), f["new_alerts"], f["errors"])
n = {p["id"]: p for p in f["posts"]}
for p in f["posts"]:
    x = p.get("fx")
    if not x: continue
    rc = (p.get("reply_context") or [{}])[0]; q = p.get("quoted_post") or {}
    print("P", x["status"], p["created_at"][5:16], p["handle"], "len", len(p["text"]), "->", len(p.get("full_text") or ""), "media", len(p.get("media") or []), "vid", len(p.get("videos") or []), "| re", rc.get("author"), repr((rc.get("text") or "")[:50]), "| q", q.get("author"), repr((q.get("text") or "")[:50]), "|", repr(p["text"][:30]) if x["status"] != "ok" else "")
print("LOST", [i for i in old if i not in n and old[i]["handle"] != "MenthorqGL" and fx.parse_ts(old[i]["created_at"]) > fx.now_utc() - fx.timedelta(days=6, hours=20)])
print("TEXTCHANGED", sum(1 for i in n if i in old and n[i]["text"] != old[i]["text"]))
f2 = fx.run(None); print("FX2", json.dumps(f2["fx_fill"]), "full kept", sum(1 for p in f2["posts"] if p.get("full_text")), "of", sum(1 for p in f["posts"] if p.get("full_text")))
