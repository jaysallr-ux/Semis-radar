"""Read-only: response shape of the public FxTwitter status API for a few posts already in the feed."""
import json, re, sys, time, requests
feed = json.load(open("guru_x/data/feed_full.json"))["posts"]
def shape(v, d=0):
    if isinstance(v, dict): return {k: shape(x, d + 1) for k, x in v.items()} if d < 5 else "{}"
    if isinstance(v, list): return [shape(v[0], d + 1)] if v else []
    return v[:46] if isinstance(v, str) else v
pick = [p for p in feed if p["role"] == "core" and p.get("verification") == "oembed"]
seen = set()
for p in pick[:60]:
    r = requests.get(f"https://api.fxtwitter.com/2/status/{p['id']}", headers={"User-Agent": "guru-stance-watch/1.0"}, timeout=30)
    try: s = r.json().get("status") or {}
    except Exception: s = {}
    if not isinstance(s, dict): s = {}
    m = s.get("media") or {}
    kind = ("reply" if s.get("replying_to") else "") + ("quote" if s.get("quote") else "") + ("+" + "/".join(sorted(k for k in m if m.get(k))) if m else "")
    print("K", r.status_code, p["handle"], kind or "plain", len(p["text"]), len(s.get("text") or ""), repr(p["text"][:40]), "|", repr((s.get("text") or "")[:40]))
    if kind not in seen and len(seen) < 7:
        seen.add(kind)
        print("SHAPE", kind, json.dumps({k: shape(v) for k, v in s.items() if k not in ("author",)}, ensure_ascii=False)[:2600])
    time.sleep(0.7)
