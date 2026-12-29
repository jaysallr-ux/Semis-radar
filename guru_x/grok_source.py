"""무료 X 수집 경로: 게시물 ID 탐색 + X 공개 엔드포인트로 원문 검증.

탐색 (어떤 글이 새로 올라왔나)
- X 공개 프로필 임베드 타임라인 (무료, 막히면 건너뜀)
- Grok(xAI) x_search (XAI_API_KEY 있을 때만). Grok 이 쓴 문장은 쓰지 않고 출처 URL 만 뽑는다

검증 (그 글이 진짜 그 사람 글인가, 원문은 뭔가)
- 1순위 X syndication tweet-result: 작성자, 정확한 시각, 원문, 답글/인용 여부 (2026-12-19 KST 부터 전부 403)
- 2순위 X syndication 공개 리스트 화면: 작성자, 원문, 사진, 영상, 인용 글. 최근 약 60개만, 280자 넘는 글은 잘림
- 3순위 X oEmbed: 작성자, 원문 HTML (시각은 게시물 ID snowflake 로 계산). 글자만 나옴
작성자가 추적 대상 핸들과 다르면 버린다. 남에게 단 답글도 버린다.
"""

from __future__ import annotations

import html as htmllib
import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

import requests

import math

XAI_URL = "https://api.x.ai/v1/responses"
SYNDICATION_URL = "https://cdn.syndication.twimg.com/tweet-result"
TIMELINE_URL = "https://syndication.twitter.com/srv/timeline-profile/screen-name/{handle}"
LIST_URL = "https://syndication.twitter.com/srv/timeline-list/list-id/{list_id}"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/126.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}
OEMBED_URL = "https://publish.twitter.com/oembed"
STATUS_RE = re.compile(r"(?:x|twitter)\.com/(?:(?P<handle>[A-Za-z0-9_]{1,15})|i(?:/web)?)/status/(?P<id>\d{5,25})")
TWITTER_EPOCH_MS = 1288834974657


def snowflake_time(post_id: str) -> str:
    ms = (int(post_id) >> 22) + TWITTER_EPOCH_MS
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _to_base36(x: float) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    ip, fp = int(x), x - int(x)
    out = ""
    while ip:
        ip, r = divmod(ip, 36)
        out = digits[r] + out
    out = out or "0"
    if fp:
        out += "."
        for _ in range(12):
            fp *= 36
            d = int(fp)
            out += digits[d]
            fp -= d
            if not fp:
                break
    return out


def syndication_token(post_id: str) -> str:
    return re.sub(r"(0+|\.)", "", _to_base36((int(post_id) / 1e15) * math.pi))


def extract_status_ids(resp: dict) -> dict[str, str | None]:
    """{post_id: handle_or_None} from citations, annotations, and output text."""
    urls: list[str] = []
    for c in resp.get("citations") or []:
        urls.append(c if isinstance(c, str) else (c.get("url") or ""))
    for item in resp.get("output") or []:
        if not isinstance(item, dict):
            continue
        for part in item.get("content") or []:
            if not isinstance(part, dict):
                continue
            for ann in part.get("annotations") or []:
                if isinstance(ann, dict) and ann.get("url"):
                    urls.append(ann["url"])
            if isinstance(part.get("text"), str):
                urls.append(part["text"])
    found: dict[str, str | None] = {}
    for u in urls:
        for m in STATUS_RE.finditer(u or ""):
            pid, h = m.group("id"), m.group("handle")
            if h and h.lower() in ("i", "intent", "home", "search"):
                h = None
            if pid not in found or (found[pid] is None and h):
                found[pid] = h
    return found


def oembed_text(html: str) -> str:
    m = re.search(r"<p[^>]*>(.*?)</p>", html or "", re.S)
    if not m:
        return ""
    body = m.group(1)
    body = re.sub(r"<br\s*/?>", "\n", body)
    body = re.sub(r"<a [^>]*>(.*?)</a>", r"\1", body, flags=re.S)
    body = re.sub(r"<[^>]+>", "", body)
    return htmllib.unescape(body).strip()


TAIL_LINK_RE = re.compile(r"(?:\s*(?:https?://\S+|pic\.(?:twitter|x)\.com/\S+))+\s*$")


def looks_cut(text: str) -> bool:
    """X shortens posts over 280 characters to text ending in an ellipsis, often followed by a link."""
    body = TAIL_LINK_RE.sub("", text or "").rstrip()
    return len(body) >= 200 and body.endswith(("…", "..."))


LONG_BODY = 240


def body_len(text: str) -> int:
    return len(TAIL_LINK_RE.sub("", text or "").rstrip())


def from_list(t: dict) -> dict:
    """A tweet from the public list page in the shape of a syndication tweet-result, so one reader handles both.
    The list page keeps media under extended_entities, the quoted post under quoted_status, the text in full_text."""
    media = (t.get("extended_entities") or {}).get("media") or (t.get("entities") or {}).get("media") or []
    out = {k: t.get(k) for k in ("id_str", "user", "entities", "in_reply_to_screen_name", "in_reply_to_status_id_str",
                                 "note_tweet") if t.get(k)}
    out["text"] = t.get("full_text") or t.get("text") or ""
    out["created_at"] = snowflake_time(t["id_str"])
    out["mediaDetails"] = [m for m in media if isinstance(m, dict) and m.get("media_url_https")]
    q = t.get("quoted_status")
    if isinstance(q, dict) and q.get("id_str"):
        out["quoted_tweet"] = from_list({k: v for k, v in q.items() if k != "quoted_status"})
    return out


def media_list(syn: dict) -> list[dict]:
    """Image URLs from a syndication tweet: photos, plus the poster frame of a video/GIF (kind marks which)."""
    out, seen = [], set()
    for ph in syn.get("photos") or []:
        u = ph.get("url")
        if u and u not in seen:
            seen.add(u); out.append({"kind": "photo", "url": u})
    for md in syn.get("mediaDetails") or []:
        u = md.get("media_url_https")
        if u and u not in seen:
            seen.add(u); out.append({"kind": "photo" if md.get("type") == "photo" else "video_frame", "url": u})
    v = syn.get("video") or {}
    if v.get("poster") and v["poster"] not in seen:
        out.append({"kind": "video_frame", "url": v["poster"]})
    return out[:4]


def video_list(syn: dict) -> list[dict]:
    """Public mp4 of an attached video (lowest bitrate, enough for audio and still frames) with its duration."""
    out = []
    for md in syn.get("mediaDetails") or []:
        if md.get("type") not in ("video", "animated_gif"):
            continue
        vi = md.get("video_info") or {}
        mp4 = [v for v in vi.get("variants") or [] if v.get("content_type") == "video/mp4" and v.get("url")]
        if mp4 and md.get("type") == "video":
            best = min(mp4, key=lambda v: v.get("bitrate") or 10**9)
            out.append({"mp4": best["url"], "duration_ms": vi.get("duration_millis") or 0})
    if not out:
        v = syn.get("video") or {}
        mp4 = [x for x in v.get("variants") or [] if (x.get("type") or "") == "video/mp4" and x.get("src")
               and "/tweet_video/" not in x["src"]]  # tweet_video = animated GIF: no audio, poster frame is enough
        if mp4:
            out.append({"mp4": mp4[0]["src"], "duration_ms": v.get("durationMs") or 0})
    return out[:1]


def handle_from_author_url(url: str) -> str | None:
    m = re.search(r"(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/?$", url or "")
    return m.group(1) if m else None


class GrokOembed:
    def __init__(self, api_key: str | None, http_post: Callable | None = None, http_get: Callable | None = None):
        self.api_key = api_key
        self._post = http_post or self._requests_post
        self._get = http_get or self._requests_get
        self.list_tweets: dict[str, dict] = {}  # posts on the public list page (reposts skipped), syndication shape

    def _requests_post(self, url: str, payload: dict) -> tuple[int, dict]:
        r = requests.post(url, json=payload, headers={"Authorization": f"Bearer {self.api_key}"}, timeout=180)
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"raw": r.text[:300]}

    @staticmethod
    def _requests_get(url: str, params: dict) -> tuple[int, dict]:
        r = requests.get(url, params=params, headers=UA, timeout=20)
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"raw": r.text}

    def syndication(self, post_id: str) -> dict | None:
        status, body = self._get(SYNDICATION_URL, {"id": post_id, "lang": "en", "token": syndication_token(post_id)})
        if status == 200 and isinstance(body, dict) and body.get("id_str") == post_id and body.get("user"):
            return body
        return None

    def list_ids(self, list_id: str) -> tuple[list[tuple[str, str]], str]:
        """Public X list embed. Returns ([(post_id, author_screen_name)], status). Reposts are skipped."""
        status, body = self._get(LIST_URL.format(list_id=list_id), {})
        raw = body.get("raw") if isinstance(body, dict) else None
        if status != 200 or not raw:
            return [], f"blocked_{status}"
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
        if not m:
            return [], "no_data"
        try:
            entries = json.loads(m.group(1))["props"]["pageProps"]["timeline"]["entries"]
        except Exception:
            return [], "no_data"
        if not entries:
            return [], "empty (list private?)"
        out, all_ids = [], []
        for e in entries:
            t = (e.get("content") or {}).get("tweet") or {}
            if not t.get("id_str"):
                continue
            all_ids.append(int(t["id_str"]))
            if t.get("retweeted_status"):
                continue
            try:
                self.list_tweets[t["id_str"]] = from_list(t)
            except Exception:  # an unexpected shape costs this post's media, never the post or the run
                pass
            out.append((t["id_str"], (t.get("user") or {}).get("screen_name") or ""))
        self.list_oldest = snowflake_time(str(min(all_ids))) if all_ids else None
        self.list_newest = snowflake_time(str(max(all_ids))) if all_ids else None
        return out, f"ok ({len(entries)} entries)"

    def timeline_ids(self, handle: str) -> tuple[list[str], str]:
        """Returns (ids authored by handle, status). status: ok / blocked_<code> / no_data."""
        status, body = self._get(TIMELINE_URL.format(handle=handle), {})
        raw = body.get("raw") if isinstance(body, dict) else None
        if status != 200 or not raw:
            return [], f"blocked_{status}"
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
        if not m:
            return [], "no_data"
        try:
            d = json.loads(m.group(1))
            entries = d["props"]["pageProps"]["timeline"]["entries"]
        except Exception:
            return [], "no_data"
        ids = []
        for e in entries:
            t = (e.get("content") or {}).get("tweet") or {}
            if t.get("id_str") and ((t.get("user") or {}).get("screen_name") or "").lower() == handle.lower():
                ids.append(t["id_str"])
        return ids, "ok"

    def search(self, model: str, handles: list[str], from_date: str, to_date: str) -> dict:
        prompt = (
            "List every post published by the following X accounts between "
            f"{from_date} and {to_date} (UTC): " + ", ".join("@" + h for h in handles) + ". "
            "Include original posts, quote posts, and the author's own thread continuations. "
            "Exclude reposts and replies to other people. "
            "For each post output only its URL in the form https://x.com/<handle>/status/<id>, one per line. "
            "Do not summarize."
        )
        payload = {
            "model": model,
            "input": [{"role": "user", "content": prompt}],
            "tools": [{"type": "x_search", "allowed_x_handles": handles, "from_date": from_date, "to_date": to_date}],
        }
        status, body = self._post(XAI_URL, payload)
        if status != 200:
            msg = body.get("error") if isinstance(body, dict) else None
            if isinstance(msg, dict):
                msg = msg.get("message")
            raise RuntimeError(f"xAI {status} {msg or json.dumps(body, ensure_ascii=False)[:200]}")
        return body

    def oembed(self, post_id: str, handle: str | None) -> dict | None:
        candidates = [f"https://twitter.com/{handle}/status/{post_id}"] if handle else []
        candidates.append(f"https://twitter.com/i/status/{post_id}")
        for url in candidates:
            status, body = self._get(OEMBED_URL, {"url": url, "omit_script": "true", "dnt": "true"})
            if status == 200 and isinstance(body, dict) and body.get("html"):
                return body
        return None


def usage_cost(resp: dict, prices: dict) -> dict:
    u = resp.get("usage") or {}
    tin = u.get("input_tokens") or u.get("prompt_tokens") or 0
    tout = u.get("output_tokens") or u.get("completion_tokens") or 0
    tool = u.get("server_side_tool_usage_details") or {}
    posts = tool.get("x_posts_fetched") or 0
    users = tool.get("x_users_fetched") or 0
    usd = (tin * prices["input_per_m"] + tout * prices["output_per_m"]) / 1e6 + posts * prices["x_post"] + users * prices["x_user"]
    return {"input_tokens": tin, "output_tokens": tout, "x_posts_fetched": posts, "x_users_fetched": users,
            "usd_estimate": round(usd, 4)}


def reply_context(client: GrokOembed, syn: dict, depth: int = 2) -> list[dict]:
    """The posts this reply answers, nearest first (parent, then grandparent). Each is fetched from X syndication,
    so author and text are verbatim. A reply's own text often makes no sense without them (e.g. "12/31 for 6ish")."""
    chain, cur = [], syn
    for _ in range(depth):
        pid = cur.get("in_reply_to_status_id_str")
        if not pid:
            break
        par = client.syndication(pid) or client.list_tweets.get(pid)
        if not par:
            chain.append({"id": pid, "author": cur.get("in_reply_to_screen_name"), "available": False,
                          "url": f"https://x.com/{cur.get('in_reply_to_screen_name') or 'i'}/status/{pid}"})
            break
        note = (((par.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}).get("text")
        author = (par.get("user") or {}).get("screen_name")
        chain.append({"id": pid, "author": author, "created_at": par.get("created_at") or snowflake_time(pid),
                      "url": f"https://x.com/{author or 'i'}/status/{pid}",
                      "text": htmllib.unescape(note or par.get("text") or "").strip(), "available": True,
                      "has_media": bool(par.get("photos") or par.get("mediaDetails") or par.get("video"))})
        cur = par
    return chain


def record_from(client: GrokOembed, post_id: str, syn: dict, by_handle: dict, via: str = "tweet_result") -> tuple[dict | None, str]:
    """Feed record from a syndication tweet. via = which syndication page it came from (tweet_result or list_page)."""
    h = (syn.get("user") or {}).get("screen_name") or ""
    acc = by_handle.get(h.lower())
    if not acc:
        return None, "rejected_author"
    reply_to = syn.get("in_reply_to_screen_name")
    reply_other = bool(reply_to) and reply_to.lower() != h.lower()
    note = (((syn.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}).get("text")
    text = htmllib.unescape(note or syn.get("text") or "").strip()
    qt = syn.get("quoted_tweet") or {}
    quoted = qt.get("id_str")
    quoted_post = None
    if quoted:
        qnote = (((qt.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {}).get("text")
        qauthor = (qt.get("user") or {}).get("screen_name")
        qtext = htmllib.unescape(qnote or qt.get("text") or "").strip()
        quoted_post = {
            "id": quoted,
            "author": qauthor,
            "created_at": qt.get("created_at") or snowflake_time(quoted),
            "url": f"https://x.com/{qauthor or 'i'}/status/{quoted}",
            "text": qtext,
            "available": bool(qtext),
            "possibly_truncated": (not qnote) and (looks_cut(qtext) or (via == "list_page" and body_len(qtext) >= LONG_BODY)),
            "has_media": bool(qt.get("photos") or qt.get("mediaDetails") or qt.get("video")),
            "media": media_list(qt),
            "videos": video_list(qt),
        }
    links = [u.get("expanded_url") for u in ((syn.get("entities") or {}).get("urls") or []) if u.get("expanded_url")]
    return {
        "id": post_id, "person": acc["person"], "handle": acc["handle"], "tier": acc["tier"], "role": acc.get("role", "core"),
        "author_id": (syn.get("user") or {}).get("id_str"),
        "created_at": syn.get("created_at") or snowflake_time(post_id),
        "url": f"https://x.com/{acc['handle']}/status/{post_id}",
        "text": text, "quoted_post_id": quoted, "quoted_post": quoted_post, "links": links,
        "has_media": bool(syn.get("photos") or syn.get("mediaDetails") or syn.get("video")), "thread": [],
        "media": media_list(syn),
        "videos": video_list(syn),
        "is_self_reply": bool(reply_to) and not reply_other,
        "is_reply_to_other": reply_other,
        "reply_context": reply_context(client, syn) if reply_to else [],
        "verification": "syndication",
        "verified_via": via,
        "rev": 5,
        "possibly_truncated": (not note) and looks_cut(text),
    }, ("reply_other" if reply_other else "list_page" if via == "list_page" else "syndication")


def list_record(client: GrokOembed, post_id: str, by_handle: dict) -> tuple[dict | None, str]:
    """Record from the list page. That page cuts long posts at about 280 characters without any mark; oEmbed ends the
    same text with an ellipsis, so it is asked only for long ones to tell a cut post from a complete one."""
    rec, outcome = record_from(client, post_id, client.list_tweets[post_id], by_handle, via="list_page")
    if rec and body_len(rec["text"]) >= LONG_BODY:
        emb = client.oembed(post_id, rec["handle"])
        rec["possibly_truncated"] = looks_cut(oembed_text(emb["html"])) if emb else True
    return rec, outcome


def verify(client: GrokOembed, post_id: str, hint: str | None, by_handle: dict) -> tuple[dict | None, str]:
    """Returns (record or None, outcome). outcome: syndication / list_page / reply_other / oembed / rejected_author / failed.
    Replies to other accounts are kept (outcome reply_other) with the answered posts in reply_context: tracked
    people disclose trades and views in replies."""
    syn = client.syndication(post_id)
    if syn:
        return record_from(client, post_id, syn, by_handle)
    if (client.list_tweets.get(post_id) or {}).get("text"):
        return list_record(client, post_id, by_handle)
    emb = client.oembed(post_id, hint)
    if not emb:
        return None, "failed"
    h = handle_from_author_url(emb.get("author_url", ""))
    acc = by_handle.get((h or "").lower())
    if not acc:
        return None, "rejected_author"
    text = oembed_text(emb["html"])
    return {
        "id": post_id, "person": acc["person"], "handle": acc["handle"], "tier": acc["tier"], "role": acc.get("role", "core"),
        "author_id": None, "created_at": snowflake_time(post_id),
        "url": f"https://x.com/{acc['handle']}/status/{post_id}",
        "text": text, "quoted_post_id": None, "quoted_post": None, "links": [], "thread": [], "is_self_reply": None,
        "verification": "oembed",
        "rev": 3,
        "possibly_truncated": looks_cut(text),
    }, "oembed"


def collect(client: GrokOembed, cfg: dict, accounts: list[dict], now: datetime, known_ids: set[str],
            manual_ids: dict[str, str | None] | None = None,
            refresh_ids: dict[str, str | None] | None = None,
            inbox_ids: dict[str, str | None] | None = None,
            text_only_ids: set[str] | None = None) -> dict:
    """Free discovery (profile embed) + optional Grok discovery, then free verification.
    text_only_ids: known posts stored from oEmbed; re-read once when the list page shows them with media and quote.
    Returns {"records", "cost", "stats", "discovered_by_handle"}. Grok failure is recorded, not raised."""
    g = cfg.get("grok", {})
    by_handle = {a["handle"].lower(): a for a in accounts}
    window = timedelta(days=cfg.get("window_days", 7))
    stats = {"list": None, "timeline": {}, "grok": None, "manual": len(manual_ids or {}), "urls_found": 0, "already_known": 0, "too_old": 0,
             "verified_syndication": 0, "verified_list": 0, "upgraded_from_list": 0, "verified_oembed": 0, "rejected_author": 0, "reply_other_kept": 0, "verify_failed": 0}
    found: dict[str, str | None] = {}
    sources: dict[str, set] = {}

    list_id = cfg.get("x_list_id")
    if list_id:
        try:
            pairs, st = client.list_ids(str(list_id))
        except Exception as e:
            pairs, st = [], f"error_{type(e).__name__}"
        stats["list"] = st
        if not st.startswith("ok"):  # one short hiccup is not a block: ask again before saying so
            time.sleep(cfg.get("list_retry_sec", 30))
            try:
                pairs, st = client.list_ids(str(list_id))
            except Exception as e:
                pairs, st = [], f"error_{type(e).__name__}"
            stats["list"] = st
        stats["list_oldest"] = getattr(client, "list_oldest", None)
        stats["list_newest"] = getattr(client, "list_newest", None)
        for pid, h in pairs:
            if h.lower() in by_handle:
                found.setdefault(pid, by_handle[h.lower()]["handle"])
                sources.setdefault(pid, set()).add("list_embed")

    if cfg.get("try_profile_embed", False):
        for a in accounts:
            try:
                ids, st = client.timeline_ids(a["handle"])
            except Exception as e:
                ids, st = [], f"error_{type(e).__name__}"
            stats["timeline"][a["handle"]] = st
            for pid in ids:
                found.setdefault(pid, a["handle"])
                sources.setdefault(pid, set()).add("profile_embed")

    for pid, h in (refresh_ids or {}).items():
        found.setdefault(pid, h)
        sources.setdefault(pid, set()).add("refresh")
    stats["refreshed"] = len(refresh_ids or {})

    for pid, h in (manual_ids or {}).items():
        if pid not in found or (found[pid] is None and h):
            found[pid] = h
        sources.setdefault(pid, set()).add("manual_browser")
    # post IDs from the Pickle agent (twstalker, sees replies the list embed drops); verified below like any other ID
    for pid, h in (inbox_ids or {}).items():
        if pid not in found or (found[pid] is None and h):
            found[pid] = h
        sources.setdefault(pid, set()).add("pickle_inbox")
    stats["inbox"] = len(inbox_ids or {})

    cost = None
    if client.api_key:
        lookback = timedelta(days=g.get("lookback_days", 2))
        try:
            resp = client.search(g.get("model", "grok-4.3"), [a["handle"] for a in accounts],
                                 (now - lookback).strftime("%Y-%m-%d"), (now + timedelta(days=1)).strftime("%Y-%m-%d"))
            cost = usage_cost(resp, g.get("prices", {"input_per_m": 1.25, "output_per_m": 2.5, "x_post": 0.005, "x_user": 0.01}))
            gids = extract_status_ids(resp)
            stats["grok"] = f"ok ({len(gids)} urls)"
            for pid, h in gids.items():
                if pid not in found or (found[pid] is None and h):
                    found[pid] = h
                sources.setdefault(pid, set()).add("grok")
        except RuntimeError as e:
            stats["grok"] = f"fail: {e}"
    else:
        stats["grok"] = "skipped (no XAI_API_KEY)"

    stats["urls_found"] = len(found)
    records = []
    for pid, hint in found.items():
        if pid in known_ids:
            stats["already_known"] += 1
            if pid in (text_only_ids or ()) and (client.list_tweets.get(pid) or {}).get("text"):
                rec, _ = list_record(client, pid, by_handle)
                if rec:
                    stats["upgraded_from_list"] += 1
                    rec["discovered_via"] = sorted(sources.get(pid, []))
                    records.append(rec)
            continue
        if now - datetime.fromisoformat(snowflake_time(pid).replace("Z", "+00:00")) > window:
            stats["too_old"] += 1
            continue
        rec, outcome = verify(client, pid, hint, by_handle)
        key = {"syndication": "verified_syndication", "list_page": "verified_list", "oembed": "verified_oembed", "rejected_author": "rejected_author",
               "reply_other": "reply_other_kept", "failed": "verify_failed"}[outcome]
        stats[key] += 1
        if rec:
            rec["discovered_via"] = sorted(sources.get(pid, []))
            records.append(rec)
    listed = list(client.list_tweets.values())
    stats["list_posts"] = len(listed)
    stats["list_with_media_or_quote"] = sum(1 for t in listed if t.get("mediaDetails") or t.get("quoted_tweet"))
    return {"records": records, "cost": cost, "stats": stats}


def oembed_selftest(client: GrokOembed, post_id: str, expect_handle: str) -> str:
    syn = client.syndication(post_id)
    syn_ok = bool(syn) and ((syn.get("user") or {}).get("screen_name") or "").lower() == expect_handle.lower()
    return ("syndication ok" if syn_ok else "syndication fail") + ", " + _oembed_check(client, post_id, expect_handle)


def _oembed_check(client: GrokOembed, post_id: str, expect_handle: str) -> str:
    emb = client.oembed(post_id, expect_handle)
    if not emb:
        return "oembed fail: 응답 없음"
    h = handle_from_author_url(emb.get("author_url", ""))
    if (h or "").lower() != expect_handle.lower():
        return f"oembed fail: author 불일치 ({h})"
    return "oembed ok" if oembed_text(emb["html"]) else "oembed fail: 본문 파싱 실패"
