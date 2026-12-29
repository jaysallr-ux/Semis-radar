"""Second free source for T1 posts that X itself now gives only in part.

X's single-post endpoint closed on 2026-12-19 (KST). oEmbed returns text only and cuts long posts at 280 characters.
FxTwitter (https://docs.fxembed.com/api/introduction/, public, no key, volunteer-run) still returns the whole post.
It is not X, so nothing from it is taken on trust:
- the post ID and author must match, and the text we already have from X must be the beginning of its text;
- the text from X stays in "text" untouched. The longer version goes to "full_text", labelled with its source;
- answered and quoted posts: only their IDs come from FxTwitter, their words are read from X oEmbed;
- image and video addresses are kept only when they are on X's own servers (twimg.com).
If it is down or anything does not match, the post stays exactly as it was.
"""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from typing import Callable
from urllib.parse import urlparse

import requests

try:
    from guru_x import grok_source as gs
except ImportError:
    import grok_source as gs

API = "https://api.fxtwitter.com/2/status/{id}"
UA = {"User-Agent": "guru-stance-watch/1.0 (personal reading, twice a day)"}
SOURCE = "fxtwitter"
MAX_TEXT = 25000  # the longest post X allows
LINK_RE = re.compile(r"(?:https?://|pic\.(?:twitter|x)\.com/|(?:www\.)?[\w-]+\.(?:com|co|be|org|net)/)\S*", re.I)


def _get(url: str) -> tuple[int, dict]:
    r = requests.get(url, headers=UA, timeout=20)
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, {}


def _norm(text: str) -> str:
    """Letters and digits only, without links and without the @names X puts in front of a reply."""
    t = re.sub(r"^(?:\s*@\w+)+", "", text or "")
    return re.sub(r"[\W_]+", "", LINK_RE.sub(" ", t)).lower()


def same_post(ours: str, theirs: str, cut: bool) -> bool:
    """Is their text the post we have from X? A cut post must be the beginning of theirs, a whole one must equal it.
    A post without words (emoji, a link) matches only a text that has no words either: nothing is taken unchecked."""
    a, b = _norm(ours), _norm(theirs)
    return b.startswith(a) if a and cut else a == b


def _x_host(url: str) -> bool:
    return urlparse(url or "").netloc.lower().endswith(".twimg.com") and url.startswith("https://")


def media_of(s: dict) -> tuple[list[dict], list[dict]]:
    """(images, videos) in the feed's shape: photos and video poster frames, and one mp4 for audio."""
    pics, vids = [], []
    for m in (s.get("media") or {}).get("all") or []:
        if not isinstance(m, dict):
            continue
        if m.get("type") == "photo" and _x_host(m.get("url")):
            pics.append({"kind": "photo", "url": m["url"].split("?")[0]})
        elif m.get("type") in ("video", "gif"):
            if _x_host(m.get("thumbnail_url")):
                pics.append({"kind": "video_frame", "url": m["thumbnail_url"]})
            mp4 = [f for f in m.get("formats") or [] if f.get("container") == "mp4" and _x_host(f.get("url"))]
            if m["type"] == "video" and mp4:
                best = min(mp4, key=lambda f: f.get("bitrate") or 10**9)
                vids.append({"mp4": best["url"], "duration_ms": int(float(m.get("duration") or 0) * 1000)})
    return pics[:4], vids[:1]


def _from_x(client, pid: str, who: str | None) -> dict | None:
    """The words of an answered or quoted post, read from X oEmbed (or the public list page)."""
    t = client.list_tweets.get(pid)
    if t:
        author, text, cut = (t.get("user") or {}).get("screen_name"), t.get("text") or "", gs.body_len(t.get("text") or "") >= gs.LONG_BODY
    else:
        emb = client.oembed(pid, who)
        if not emb:
            return None
        author, text = gs.handle_from_author_url(emb.get("author_url", "")), gs.oembed_text(emb["html"])
        cut = gs.looks_cut(text)
    if not author or (who and author.lower() != who.lower()):
        return None
    return {"id": pid, "author": author, "created_at": gs.snowflake_time(pid), "url": f"https://x.com/{author}/status/{pid}",
            "text": gs.htmllib.unescape(text).strip(), "available": bool(text.strip()), "possibly_truncated": cut}


def alive(post_id: str, handle: str, get: Callable = _get, sleep: Callable = time.sleep) -> bool:
    """Does the service still return a known old post correctly? Asked twice before saying no."""
    for wait in (0, 15):
        sleep(wait)
        try:
            code, body = get(API.format(id=post_id))
            s = (body or {}).get("status") if code == 200 else None
            if isinstance(s, dict) and str(s.get("id")) == post_id and (s.get("text") or s.get("media")) \
                    and ((s.get("author") or {}).get("screen_name") or "").lower() == handle.lower():
                return True
        except Exception:
            pass
    return False


def needs_fill(p: dict) -> bool:
    fx = p.get("fx") or {}
    if fx.get("status") in ("ok", "mismatch") or fx.get("tries", 0) >= 3:
        return False
    return p.get("verification") == "oembed" or bool(p.get("possibly_truncated"))


def apply(p: dict, s: dict, client, at: str) -> str:
    """Fill one post. Returns ok or mismatch. The text from X is never replaced."""
    author = ((s.get("author") or {}).get("screen_name") or "").lower()
    theirs = (s.get("text") or "").strip()
    raw = ((s.get("raw_text") or {}).get("text") or "").strip()
    cut = bool(p.get("possibly_truncated")) or gs.looks_cut(p.get("text") or "")
    # raw_text is the same post before links are written out; an absent one must not pass as "no words"
    match = next((t for t in ([theirs, raw] if raw else [theirs]) if same_post(p.get("text") or "", t, cut)), None)
    if str(s.get("id")) != p["id"] or author != p["handle"].lower() or match is None:
        return "mismatch"
    if cut:
        p["possibly_truncated"] = True
        if len(_norm(match)) > len(_norm(p["text"])):
            p["full_text"], p["full_text_source"], p["full_text_at"] = match[:MAX_TEXT], SOURCE, at
            # X cuts at about 280 characters; an ellipsis at the end of a longer text is the author's own
            p["full_text_complete"] = len(match) <= MAX_TEXT and not (gs.looks_cut(match) and gs.body_len(match) <= 320)
        else:  # only a link was cut off: no words are missing
            p["possibly_truncated"] = False
    if p.get("verification") != "oembed":
        return "ok"
    pics, vids = media_of(s)
    p["media"], p["videos"], p["has_media"] = pics, vids, bool(pics or vids)
    q = s.get("quote") or {}
    if str(q.get("id") or "").isdigit():
        qp = _from_x(client, str(q["id"]), (q.get("author") or {}).get("screen_name"))
        if qp:
            qpics, qvids = media_of(q)
            qp.update({"has_media": bool(qpics or qvids), "media": qpics, "videos": qvids})
            p["quoted_post_id"], p["quoted_post"] = qp["id"], qp
    r = s.get("replying_to") or {}
    if str(r.get("status") or "").isdigit():
        who, pid = r.get("screen_name"), str(r["status"])
        other = bool(who) and who.lower() != p["handle"].lower()
        p["is_self_reply"], p["is_reply_to_other"] = not other, other
        par = _from_x(client, pid, who)
        p["reply_context"] = [par or {"id": pid, "author": who, "available": False, "url": f"https://x.com/{who or 'i'}/status/{pid}"}]
    p["rev"] = 5
    return "ok"


def fill(posts: list[dict], client, now: datetime, cfg: dict | None = None, get: Callable = _get,
         sleep: Callable = time.sleep, clock: Callable = time.monotonic) -> dict:
    cfg = cfg or {}
    stats = {"status": "ok", "asked": 0, "filled": 0, "full_text": 0, "mismatch": 0, "failed": 0, "pending": 0}
    if not cfg.get("enabled", True):
        return {**stats, "status": "off"}
    age = timedelta(hours=cfg.get("max_age_hours", 72))
    todo = [p for p in posts if p.get("role", "core") == "core" and needs_fill(p)
            and now - datetime.fromisoformat(p["created_at"].replace("Z", "+00:00")) <= age]
    todo.sort(key=lambda p: p["created_at"], reverse=True)
    t0, row = clock(), 0
    for p in todo:
        if row >= 3 or stats["asked"] >= cfg.get("run_cap", 60) or clock() - t0 > cfg.get("time_budget_sec", 240):
            stats["pending"] += 1
            continue
        if stats["asked"]:
            sleep(cfg.get("gap_sec", 1))
        stats["asked"] += 1
        fx = {"tries": (p.get("fx") or {}).get("tries", 0) + 1}
        try:
            code, body = get(API.format(id=p["id"]))
            s = body.get("status") if code == 200 and isinstance(body, dict) else None
            if not isinstance(s, dict) or not s.get("id"):
                raise RuntimeError(f"http {code}")
            row = 0
            fx["status"] = apply(p, s, client, now.isoformat(timespec="seconds"))
        except Exception as e:  # never let the helper source break the feed
            row += 1
            fx["status"], fx["error"] = "error", str(e)[:60]
        p["fx"] = fx
        stats["filled" if fx["status"] == "ok" else "mismatch" if fx["status"] == "mismatch" else "failed"] += 1
        stats["full_text"] += 1 if fx["status"] == "ok" and p.get("full_text") else 0
    if stats["asked"] and stats["failed"] == stats["asked"]:
        stats["status"] = "down"
    return stats
