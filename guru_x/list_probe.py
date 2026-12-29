"""One-off: which fields does the public X list embed already carry? Field names, counts and lengths."""
import json, re, collections, requests, sys
sys.path.insert(0, "guru_x")
import grok_source as g
cfg = json.load(open("guru_x/accounts.json"))
c = g.GrokOembed(None)
st, body = c._get(g.LIST_URL.format(list_id=cfg["x_list_id"]), {})
raw = body.get("raw") or ""
print("status", st, "bytes", len(raw))
m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
if not m:
    print(raw[:300]); raise SystemExit
es = json.loads(m.group(1))["props"]["pageProps"]["timeline"]["entries"]
keys = collections.Counter()
for e in es:
    t = (e.get("content") or {}).get("tweet") or {}
    keys.update(t.keys())
print("KEYS", dict(keys))
for e in es:
    t = (e.get("content") or {}).get("tweet") or {}
    ent = t.get("extended_entities") or {}
    med = ent.get("media") or (t.get("entities") or {}).get("media") or []
    txt = t.get("full_text") or t.get("text") or ""
    q = t.get("quoted_status") or {}
    print("T", t.get("id_str"), (t.get("user") or {}).get("screen_name"), "RT" if t.get("retweeted_status") else "", "len", len(txt), repr(txt[-40:]),
          "trunc", t.get("truncated"), "note", bool(t.get("note_tweet")), "media", [(x.get("type"), len((x.get("video_info") or {}).get("variants") or [])) for x in med],
          "quoted", len(q.get("full_text") or q.get("text") or "") if q else None, "reply", t.get("in_reply_to_screen_name"))
s = json.dumps(es)
print("note_tweet anywhere", s.count("note_tweet"))
i = s.find("note_tweet")
if i > 0: print(s[i - 50:i + 500])
