"""Dry run on the real X pages, no keys, nothing committed. Prints counts and field shapes."""
import collections, json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import fetch_x as fx
old = {p["id"]: p for p in json.load(open("guru_x/data/feed_full.json"))["posts"]}
f = fx.run(None)
print("STATS", json.dumps(f["discovery_stats"], ensure_ascii=False))
print("OK", f["data_ok"], f["errors"], "WARN", json.dumps(f["collection_warnings"], ensure_ascii=False), "ALERT", f["new_alerts"], f["oembed_selftest"], "complete", f["discovery_complete"])
new = {p["id"]: p for p in f["posts"]}
c = collections.Counter()
for i, p in new.items():
    if p.get("verified_via") != "list_page": continue
    c[p["handle"], "upgraded" if i in old else "new"] += 1
    q = p.get("quoted_post") or {}
    print("L", "up " if i in old else "new", p["created_at"][5:16], p["handle"], "media", [m["kind"] for m in p["media"]], "vid", len(p["videos"]),
          "q", q.get("author"), len(q.get("text") or ""), len(q.get("media") or []), "cut", p["possibly_truncated"], q.get("possibly_truncated"),
          "len", len(p["text"]), repr(p["text"][-45:]), "first_seen_kept", (old.get(i) or {}).get("first_seen_at") == p.get("first_seen_at"))
print("COUNT", dict(c))
print("LOST", [i for i in old if i not in new and old[i]["handle"] not in ("MenthorqGL",) and fx.parse_ts(old[i]["created_at"]) > fx.now_utc() - fx.timedelta(days=6, hours=20)])
cut = [p for p in new.values() if p.get("possibly_truncated")]
print("CUT flagged", len(cut), "bytes full", Path("guru_x/data/feed_full.json").stat().st_size, "slim", Path("guru_x/data/feed.json").stat().st_size)
