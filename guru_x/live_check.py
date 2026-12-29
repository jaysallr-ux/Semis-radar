"""Read-only checks, nothing committed: who is on the list page, how it cuts long posts, and whether the documented
public FxTwitter / vxTwitter status API answers from here."""
import collections, json, re, sys, time, requests
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import grok_source as g
cfg = json.load(open("guru_x/accounts.json")); c = g.GrokOembed(None)
st, body = c._get(g.LIST_URL.format(list_id=cfg["x_list_id"]), {})
es = json.loads(re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', body["raw"], re.S).group(1))["props"]["pageProps"]["timeline"]["entries"]
cn = collections.Counter(); bad = 0
for e in es:
    t = (e.get("content") or {}).get("tweet") or {}
    if not t.get("id_str"): cn["(no tweet)", e.get("type")] += 1; continue
    cn[(t["user"]["screen_name"], "RT" if t.get("retweeted_status") else "own")] += 1
    try: g.from_list(t)
    except Exception as x: bad += 1; print("BAD", x)
    if t.get("retweeted_status"): continue
    x = t.get("full_text") or t.get("text") or ""
    if len(x) > 240:
        o = c.oembed(t["id_str"], t["user"]["screen_name"]); ot = g.oembed_text(o["html"]) if o else ""
        print("LONG", t["user"]["screen_name"], t["id_str"], len(x), "range", t.get("display_text_range"), repr(x[-60:]), "| OE", len(ot), repr(ot[-70:]))
print("WHO", dict(cn), "bad", bad)
feed = json.load(open("guru_x/data/feed_full.json"))["posts"]
cut = [p for p in feed if p.get("verification") == "oembed" and p["role"] == "core" and g.looks_cut(p["text"])][:8]
cut += [p for p in feed if p["handle"] == "WarrenPies" and p.get("verification") == "oembed"][:3]
def norm(s): return re.sub(r"\W+", "", re.sub(r"https?://\S+|pic\.\S+", "", s)).lower()
H = {"User-Agent": "guru-stance-watch/1.0 (personal, twice a day)"}
def get(u):
    t0 = time.time()
    try: r = requests.get(u, headers=H, timeout=40); return r.status_code, r, round(time.time() - t0, 1)
    except Exception as x: return type(x).__name__, None, round(time.time() - t0, 1)
print("N cut", len(cut))
for p in cut:
    for name, u in (("fx", f"https://api.fxtwitter.com/2/status/{p['id']}"), ("vx", f"https://api.vxtwitter.com/{p['handle']}/status/{p['id']}")):
        s, r, dt = get(u)
        try: j = r.json()
        except Exception: j = {}
        d = (j.get("status") if isinstance(j.get("status"), dict) else j.get("tweet")) or j
        tx = d.get("text") or ""; a = d.get("author"); a = a.get("screen_name") if isinstance(a, dict) else d.get("user_screen_name")
        n = norm(p["text"]).rstrip("….")
        print(name, s, dt, "s", p["handle"], a, "ours", len(p["text"]), "theirs", len(tx), "prefix", n[:150] == norm(tx)[:min(150, len(n))], "keys", sorted(d)[:40] if p is cut[0] else "", "replying", bool(d.get("replying_to") or d.get("replying_to_status") or d.get("replyURL")), "quote", bool(d.get("quote") or d.get("qrt")), "err", str(j)[:120] if s != 200 else "")
        time.sleep(1)
for h in ("DariusDale42", "WarrenPies"):
    for u in (f"https://api.fxtwitter.com/2/profile/{h}/statuses", f"https://api.fxtwitter.com/2/profile/{h}/statuses?with_replies=1"):
        s, r, dt = get(u); print("TL", s, dt, u.split("/2/")[1], (r.text[:160] if r is not None else ""))
