"""Marks posts that say nothing about markets, for accounts with "topic_filter": true in accounts.json (Cem Karsan).

A post is marked only when its own text, the quoted and answered posts, the description of its images and the
transcript of its video are all known and none of them holds a market word. Anything not fully known is kept.
Announcements of a show ("live in 10 minutes") are marked too, under the same condition, unless they, their image or
their clip carry a view.
Marked posts stay in the feed; the morning ledger lists them under auto_excluded with their link.
"""
from __future__ import annotations

import re

MARKET = re.compile(r"""
    \$[A-Z]{1,6}\b | S&P | \b[4-9],?\d{3}\b | \d(?:\.\d+)?\s?% | \bQ[1-4]\b | [\U0001F43B\U0001F402\U0001F4C9\U0001F4C8]
  | \b(?:SPX|SPY|ES|QQQ|NDX|NQ|VIX|IWM|RUT|TLT|BTC|USD|yen|DXY|CTAs?|FOMC|CPI|PCE|GDP|QT|QE|AI|IPOs?|ETFs?|0DTE|opex)\b
  | nasdaq | \bdow\b | russell | bitcoin | crypto | \bgold\b | \bsilver\b | \boil\b | crude | dollar | currenc
  | \bstocks?\b | \bshares?\b | equit | market | \bbull | \bbear | \brall(?:y|ies|ied) | sell-?off | crash | correct(?:ion|ed) | drawdown
  | \blows?\b | \blower\b | \bhighs?\b | \bhigher\b | bottom | \bpeak | \btop(?:s|ped|ping)?\b | \bdip\b | squeeze | melt | \bpivot
  | \bbuy | \bsell | \bsold\b | \bbought\b | \blong\b | \bshort | hedg | \bputs?\b | \bcalls?\b | option | strike | expir
  | gamma | vanna | charm | \bskew | \bvol\b | volatil | dealer | \bflows?\b | liquidity | leverag | margin
  | \bfed\b | powell | warsh | \brates?\b | \bhikes?\b | \bcuts?\b | yield | treasur | \bbonds?\b | credit | spread | refinanc
  | inflation | recession | econom | macro | earnings | valuation | capex | \bchips?\b | semis?\b | semiconductor | nvidia | bubble
  | \brisk | asset | portfolio | invest | position | \btrad(?:e|es|ed|ing|ers?)\b | target | window | cycle | regime
  | \bjan(?:uary)?\b | \bfeb(?:ruary)?\b | \bmar(?:ch)?\b | \bapr(?:il)?\b | \bjune?\b | \bjuly?\b | \bsept?(?:ember)?\b | \boct(?:ober)?\b
  | tariff | deficit | \bdebt | fiscal | monetary | payroll | unemploy | balance\ sheet | \bwar\b.{0,40}\b(?:price|supply)
""", re.I | re.X)
ANNOUNCE = re.compile(r"\blive (?:in|on|at)\b|\bgoes live\b|\bI[’']ll be on\b|\bcatch me live\b|\bis back (?:today|at|on)\b|\bjoin (?:us|me) (?:from|at|live)\b", re.I)
VIEW = re.compile(r"\b(?:I think|I see|I expect|my view|lower|higher|buy|sell|sold|long|short|hedge|crash|rall\w+|bull\w*|bear\w*|bottom|top|window|risk|mistake)\b|\b[4-9],?\d{3}\b|\d\s?%", re.I)
NOISE = re.compile(r"https?://\S+|pic\.(?:twitter|x)\.com/\S+|@\w+")


def _clean(*parts) -> str:
    return " ".join(NOISE.sub(" ", str(p)) for p in parts if p).strip()


def _known(p: dict, bare_link_ok: bool = False) -> bool:
    """False while any part of the post is missing: then it is kept for the reader."""
    if p.get("verification") == "oembed" and (p.get("fx") or {}).get("status") != "ok":
        return False
    if p.get("possibly_truncated") and not p.get("full_text_complete"):
        return False
    q = p.get("quoted_post") or {}
    if (p.get("quoted_post_id") and not q.get("text") and not q.get("media")) or q.get("possibly_truncated"):
        return False
    if any(not c.get("available") for c in (p.get("reply_context") or [])[:1]):
        return False
    if (p.get("media") or q.get("media")) and (p.get("media_summary") or {}).get("status") != "ready":
        return False
    if (p.get("videos") or q.get("videos")) and (p.get("video_transcript") or {}).get("status") != "ready":
        return False
    words = _clean(p.get("text"))
    if not bare_link_ok and (p.get("links") or "http" in (p.get("text") or "")) and not q and not p.get("media") and not p.get("reply_context") and len(words) < 25:
        return False  # a bare link to something nobody has read
    return True


def reason(p: dict) -> str | None:
    text = _clean(p.get("full_text") or p.get("text"))
    announce = bool(ANNOUNCE.search(text)) and not p.get("quoted_post")
    if not _known(p, bare_link_ok=announce):  # an announcement's link is the show itself, still to come
        return None
    q, vt = p.get("quoted_post") or {}, p.get("video_transcript") or {}
    parts = [p.get("text"), p.get("full_text"), q.get("text"), *p.get("links", [])]
    parts += [c.get("text") for c in p.get("reply_context") or []]
    for i in (p.get("media_summary") or {}).get("images") or []:
        parts += [i.get("image_text"), i.get("what_it_shows")]
    parts += [vt.get(k) for k in ("quotes", "key_points", "transcript", "summary")]
    if announce and not VIEW.search(_clean(*parts)):  # also looks for a view inside the image or the clip
        return "방송 예고"
    return None if MARKET.search(_clean(*parts)) else "시장 얘기 없음"


def mark(posts: list[dict], accounts: list[dict]) -> int:
    on = {a["handle"].lower() for a in accounts if a.get("topic_filter")}
    n = 0
    for p in posts:
        p.pop("off_topic", None)
        r = reason(p) if (p.get("handle") or "").lower() in on else None
        if r:
            p["off_topic"] = r
            n += 1
    return n
