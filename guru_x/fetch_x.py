"""guru_x: 추적 대상 X 계정의 원문 게시물을 X 공식 API로 수집해 guru_x/data/feed.json 에 기록.

역할 분담 (semis-radar 와 동일)
- X API = 사실 (원문, 작성자 user_id, 시각, URL)
- Python = 수집/중복제거/보관 기간 관리
- GPT = feed.json 을 읽고 판정 (요약/해석은 GPT 몫, 여기서는 하지 않음)

비용 (2026-09 기준 pay-per-use): 게시물 1개 반환당 $0.005, 사용자 조회 1명당 $0.01.
같은 리소스는 UTC 하루 1회만 과금. since_id 로 이미 받은 글은 다시 받지 않음.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import requests
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import person_index  # noqa: E402

try:
    from guru_x import fx_fill, grok_source, media_vision, topic_filter, video_audio
except ImportError:  # 직접 실행 시
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from guru_x import fx_fill, grok_source, media_vision, topic_filter, video_audio

BASE = "https://api.x.com/2"
KST = ZoneInfo("Asia/Seoul")
ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "accounts.json"
DATA_DIR = ROOT / "data"
STATE_PATH = DATA_DIR / "state.json"
FEED_PATH = DATA_DIR / "feed.json"          # slim: what GPT reads (posts touched in the last SLIM_HOURS)
FULL_PATH = DATA_DIR / "feed_full.json"     # full 7-day archive: collector state and manifest input
SLIM_HOURS = 72  # the 11/22 report failed when GPT's read of a 1.06 MB feed got cut off; 72 h is ~0.45 MB
RUNS_PATH = DATA_DIR / "runs.csv"
MANUAL_PATH = DATA_DIR / "manual_ids.json"
INBOX_DIR = DATA_DIR / "inbox"  # pickle-YYYYMMDD-HHMM.json from the Pickle agent: post IDs only


def read_inbox(now: datetime, keep_days: int = 3, delete_days: int = 7) -> tuple[dict, dict]:
    """IDs from inbox files collected within keep_days; files older than delete_days are deleted.
    Text is never taken from the file: every ID is re-read from X syndication by the normal verify path."""
    ids, info = {}, {"files": 0, "ids": 0, "latest_collected_at": None, "blocked": [], "bad_files": []}
    # Pickle writes to its own public repo (jaysallr-ux/pickle-inbox, cloned by the workflow into PICKLE_INBOX_DIR)
    # so it never needs write access to this repo; the local inbox folder is still read for manual drops.
    ext = Path(os.environ["PICKLE_INBOX_DIR"]) if os.environ.get("PICKLE_INBOX_DIR") else None
    files = [(f, True) for f in sorted(INBOX_DIR.glob("*.json"))] if INBOX_DIR.exists() else []
    files += [(f, False) for f in sorted(ext.rglob("pickle-*.json"))] if ext and ext.exists() else []
    for f, local in files:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
            at = parse_ts(d["collected_at"])
        except Exception:
            info["bad_files"].append(f.name)
            continue
        if now - at > timedelta(days=delete_days):
            if local:
                f.unlink()
            continue
        if now - at > timedelta(days=keep_days):
            continue
        info["files"] += 1
        if not info["latest_collected_at"] or at > parse_ts(info["latest_collected_at"]):
            info["latest_collected_at"] = at.isoformat()
            info["blocked"] = [str(b)[:40] for b in (d.get("blocked") or [])][:20]
        for m in (d.get("ids") or [])[:500]:
            pid = str((m or {}).get("id", "")) if isinstance(m, dict) else str(m)
            if pid.isdigit() and 15 <= len(pid) <= 20:
                ids.setdefault(pid, (m.get("handle_hint") if isinstance(m, dict) else None))
    info["ids"] = len(ids)
    return ids, info

PRICE_PER_POST = 0.005
PRICE_PER_USER = 0.010
TWEET_FIELDS = "created_at,note_tweet,referenced_tweets,conversation_id,author_id"


class BudgetExceeded(Exception):
    pass


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"{status} {message}")
        self.status = status


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso_kst(dt: datetime) -> str:
    return dt.astimezone(KST).isoformat(timespec="seconds")


def parse_ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def load_json(path: Path, default):
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default
    return default


def write_json(path: Path, obj, compact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) if compact else json.dumps(obj, ensure_ascii=False, indent=2)
    tmp.write_text(text + "\n", encoding="utf-8")
    tmp.replace(path)


def collection_warnings(stats: dict | None, selftest: str | None, posts: list[dict], now: datetime,
                        fx: dict | None = None) -> list[dict]:
    """Plain warnings when a free X source stops working. alert=True ones also turn the workflow red once."""
    if not stats:
        return []
    out = []
    lst = str(stats.get("list") or "미설정")
    if not lst.startswith("ok"):
        out.append({"code": "list_blocked", "alert": True,
                    "text": f"X 공개 리스트가 막힘 ({lst}). 새 글의 사진, 영상, 인용 글을 받지 못함"})
    elif stats.get("list_posts", 0) >= 15 and not stats.get("list_with_media_or_quote"):
        out.append({"code": "list_changed", "alert": True,
                    "text": "X 공개 리스트 형식이 바뀐 것으로 보임. 사진, 영상, 인용 글이 하나도 읽히지 않음"})
    if selftest and "oembed ok" not in selftest:
        out.append({"code": "oembed_blocked", "alert": True,
                    "text": "X 예비 통로(oEmbed)가 막힘. 리스트에 없는 글과 답글을 받지 못함"})
    day = [p for p in posts if now - parse_ts(p["created_at"]) <= timedelta(hours=24) and p.get("role", "core") == "core"]
    if fx and fx.get("status") not in ("ok", "off"):
        out.append({"code": "fx_down", "alert": False, "text": "보조 통로(FxTwitter)가 응답하지 않음. 잘린 글은 앞부분만 있음"})
    half = sum(1 for p in day if p.get("verification") == "oembed" and (p.get("fx") or {}).get("status") != "ok")
    if half:
        out.append({"code": "text_only", "alert": False,
                    "text": f"최근 24시간 T1 글 {len(day)}개 중 {half}개는 글자만 받음 (사진, 인용, 답글 맥락 없음)"})
    cut = sum(1 for p in day if p.get("possibly_truncated") and not p.get("full_text"))
    if cut:
        out.append({"code": "truncated", "alert": False,
                    "text": f"최근 24시간 T1 글 {cut}개는 뒤가 잘림 (possibly_truncated=true, 전문은 링크에서 확인)"})
    return out


def slim_feed(feed: dict, now: datetime) -> dict:
    """Posts whose created_at, first_seen_at, transcript or image reading falls in the last SLIM_HOURS."""
    lo = now - timedelta(hours=SLIM_HOURS)

    def recent(p: dict) -> bool:
        for v in (p.get("created_at"), p.get("first_seen_at"), (p.get("video_transcript") or {}).get("at"),
                  (p.get("media_summary") or {}).get("at")):
            try:
                if v and datetime.fromisoformat(str(v).replace("Z", "+00:00")) > lo:
                    return True
            except ValueError:
                continue
        return False

    slim = {k: v for k, v in feed.items() if k != "posts"}
    slim["posts"] = [p for p in feed.get("posts", []) if recent(p)]
    slim["posts_scope"] = (f"posts touched in the last {SLIM_HOURS} hours ({len(slim['posts'])} of "
                           f"{len(feed.get('posts', []))}); the full {feed.get('window_days', 7)}-day archive is "
                           "guru_x/data/feed_full.json. person_index covers the full archive.")
    return slim


class XClient:
    def __init__(self, token: str, budget_posts: int, http_get: Callable | None = None):
        self.token = token
        self.budget_posts = budget_posts
        self.posts_billed = 0
        self.users_billed = 0
        self._get = http_get or self._requests_get

    def _requests_get(self, url: str, params: dict) -> tuple[int, dict]:
        r = requests.get(url, params=params, headers={"Authorization": f"Bearer {self.token}"}, timeout=30)
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:300]}
        return r.status_code, body

    def get(self, path: str, params: dict) -> dict:
        url = f"{BASE}{path}"
        for attempt in range(2):
            status, body = self._get(url, params)
            if status == 200:
                return body
            if status >= 500 and attempt == 0:
                time.sleep(3)
                continue
            msg = ""
            if isinstance(body, dict):
                msg = body.get("detail") or body.get("title") or json.dumps(body, ensure_ascii=False)[:200]
            raise ApiError(status, msg)
        raise ApiError(599, "retry exhausted")

    def charge_posts(self, n: int) -> None:
        self.posts_billed += n

    def remaining(self) -> int:
        return self.budget_posts - self.posts_billed

    def lookup_users(self, handles: list[str]) -> dict[str, str]:
        body = self.get("/users/by", {"usernames": ",".join(handles), "user.fields": "username"})
        out = {}
        for u in body.get("data", []) or []:
            self.users_billed += 1
            out[u["username"].lower()] = u["id"]
        return out

    def user_posts(self, user_id: str, since_id: str | None, start_time: str | None, cap: int) -> list[dict]:
        posts: list[dict] = []
        token = None
        while len(posts) < cap:
            if self.remaining() <= 0:
                raise BudgetExceeded()
            page = max(5, min(100, cap - len(posts), self.remaining()))
            params = {"max_results": page, "exclude": "retweets,replies", "tweet.fields": TWEET_FIELDS}
            if since_id:
                params["since_id"] = since_id
            elif start_time:
                params["start_time"] = start_time
            if token:
                params["pagination_token"] = token
            body = self.get(f"/users/{user_id}/tweets", params)
            data = body.get("data", []) or []
            self.charge_posts(len(data))
            posts.extend(data)
            token = (body.get("meta") or {}).get("next_token")
            if not token or not data:
                break
        return posts[:cap]

    def self_thread(self, conversation_id: str, handle: str, user_id: str, cap: int) -> list[dict]:
        if self.remaining() <= 0:
            raise BudgetExceeded()
        params = {
            "query": f"conversation_id:{conversation_id} from:{handle} is:reply",
            "max_results": max(10, min(100, cap)),
            "tweet.fields": TWEET_FIELDS,
        }
        body = self.get("/tweets/search/recent", params)
        data = body.get("data", []) or []
        self.charge_posts(len(data))
        return [t for t in data if t.get("author_id") == user_id][:cap]


def post_text(t: dict) -> str:
    note = t.get("note_tweet") or {}
    return note.get("text") or t.get("text", "")


def quoted_id(t: dict) -> str | None:
    for ref in t.get("referenced_tweets") or []:
        if ref.get("type") == "quoted":
            return ref.get("id")
    return None


def to_record(t: dict, acc: dict) -> dict:
    return {
        "id": t["id"],
        "person": acc["person"],
        "handle": acc["handle"],
        "tier": acc["tier"],
        "role": acc.get("role", "core"),
        "author_id": t.get("author_id"),
        "created_at": t.get("created_at"),
        "url": f"https://x.com/{acc['handle']}/status/{t['id']}",
        "text": post_text(t),
        "quoted_post_id": quoted_id(t),
        "thread": [],
        "verification": "x_api",
        "possibly_truncated": False,
    }


def merge_thread(rec: dict, replies: list[dict], acc: dict) -> None:
    by_id = {r["id"]: r for r in rec.get("thread", [])}
    for t in replies:
        by_id[t["id"]] = {
            "id": t["id"],
            "created_at": t.get("created_at"),
            "url": f"https://x.com/{acc['handle']}/status/{t['id']}",
            "text": post_text(t),
        }
    rec["thread"] = sorted(by_id.values(), key=lambda r: r.get("created_at") or "")


def run(token: str | None, http_get: Callable | None = None, now: datetime | None = None,
        xai_key: str | None = None, grok_client=None) -> dict:
    now = now or now_utc()
    cfg = load_json(CONFIG_PATH, {})
    accounts = cfg["accounts"]
    window = timedelta(days=cfg.get("window_days", 7))
    recheck = timedelta(hours=cfg.get("thread_recheck_hours", 12))
    state = load_json(STATE_PATH, {"user_ids": {}, "since_id": {}})
    old_feed = load_json(FULL_PATH, None) or load_json(FEED_PATH, {})
    # people removed from the roster drop out; everyone else takes the current tier and role (roster changes)
    by_person = {a["person"]: a for a in accounts}
    handles = {a["handle"].lower() for a in accounts}  # one person can have several accounts: drop only the removed one
    posts = {p["id"]: p for p in old_feed.get("posts", [])
             if p.get("person") in by_person and (p.get("handle") or "").lower() in handles}
    for p in posts.values():
        p["tier"], p["role"] = by_person[p["person"]]["tier"], by_person[p["person"]].get("role", "core")

    errors: dict[str, str] = {}
    acc_status: dict[str, dict] = {a["handle"]: {"last_fetch_ok": False, "new_originals": 0} for a in accounts}
    prev_status = {a.get("handle"): a for a in old_feed.get("accounts", [])}
    budget_stop = False

    provider = "x_api" if token else "free"
    client = XClient(token, cfg.get("max_posts_billed_per_run", 300), http_get) if provider == "x_api" else None

    if client:
        missing = [a["handle"] for a in accounts if a["handle"].lower() not in state["user_ids"]]
        if missing:
            try:
                found = client.lookup_users(missing)
                for h in missing:
                    if h.lower() in found:
                        state["user_ids"][h.lower()] = found[h.lower()]
                    else:
                        errors[h] = "계정 조회 실패 (핸들 확인 필요)"
            except ApiError as e:
                errors["_global"] = f"사용자 조회 실패: {e}"

        if "_global" not in errors:
            start_time = (now - window).strftime("%Y-%m-%dT%H:%M:%SZ")
            for acc in accounts:
                h = acc["handle"]
                uid = state["user_ids"].get(h.lower())
                if not uid or h in errors:
                    continue
                try:
                    new = client.user_posts(uid, state["since_id"].get(h.lower()), start_time,
                                            cfg.get("max_originals_per_account_per_run", 20))
                    for t in new:
                        if t.get("author_id") and t["author_id"] != uid:
                            continue
                        posts[t["id"]] = {**to_record(t, acc), "thread": posts.get(t["id"], {}).get("thread", [])}
                    if new:
                        state["since_id"][h.lower()] = str(max(int(t["id"]) for t in new))
                    acc_status[h]["new_originals"] = len(new)

                    recent = [p for p in posts.values()
                              if p["handle"] == h and p.get("created_at") and now - parse_ts(p["created_at"]) <= recheck]
                    for p in recent:
                        replies = client.self_thread(p["id"], h, uid, cfg.get("max_thread_replies_per_post", 15))
                        merge_thread(p, replies, acc)
                    acc_status[h]["last_fetch_ok"] = True
                except BudgetExceeded:
                    budget_stop = True
                    errors[h] = "이번 실행 과금 한도 도달로 중단"
                    break
                except ApiError as e:
                    errors[h] = str(e)
                    if e.status in (401, 403):
                        errors["_global"] = f"인증 실패: {e}"
                        break

    grok_cost, grok_stats, selftest = None, None, None
    inbox_info: dict = {}
    gclient = grok_client or (grok_source.GrokOembed(xai_key) if provider == "free" else None)
    if provider == "free":
        manual = {m["id"]: m.get("handle_hint") for m in load_json(MANUAL_PATH, {}).get("ids", [])
                  if str(m.get("id", "")).isdigit()}
        # rev 4 added image URLs, rev 5 video mp4 URLs: re-verify (once) only older posts that lack them
        def has_video_frame(r: dict) -> bool:
            return any(m.get("kind") == "video_frame" for m in (r.get("media") or []) + ((r.get("quoted_post") or {}).get("media") or []))
        current = {pid for pid, r in posts.items()
                   if r.get("verification") == "x_api" or r.get("rev", 1) >= 5
                   or (r.get("rev", 1) >= 4 and not has_video_frame(r))
                   or (r.get("rev", 1) >= 3 and not r.get("has_media") and not (r.get("quoted_post") or {}).get("has_media"))}
        refresh = {pid: r.get("handle") for pid, r in posts.items() if pid not in current}
        inbox, inbox_info = read_inbox(now)
        text_only = {pid for pid, r in posts.items() if r.get("verification") == "oembed" and (r.get("fx") or {}).get("status") != "ok"}
        res = grok_source.collect(gclient, cfg, accounts, now, current, manual, refresh, inbox_ids=inbox,
                                  text_only_ids=text_only)
        for r in res["records"]:
            old_rec = posts.get(r["id"])
            if old_rec:
                for k in ("full_text", "full_text_source", "fx"):
                    if old_rec.get(k) and k not in r:
                        r[k] = old_rec[k]
                r["discovered_via"] = sorted((set(old_rec.get("discovered_via", [])) | set(r["discovered_via"])) - {"refresh"})
                if old_rec.get("first_seen_at"):
                    r["first_seen_at"] = old_rec["first_seen_at"]
            else:
                acc_status[r["handle"]]["new_originals"] += 1
                r["first_seen_at"] = now.isoformat(timespec="seconds")
            posts[r["id"]] = r
        # every kept post gets first_seen_at. Posts known before the field existed (11/15) and found only via the
        # Pickle inbox are stamped now so the next manifest shows them; all others count from created_at.
        for r in posts.values():
            if not r.get("first_seen_at"):
                r["first_seen_at"] = (now.isoformat(timespec="seconds") if r.get("discovered_via") == ["pickle_inbox"]
                                      else r.get("created_at"))
        grok_cost, grok_stats = res["cost"], res["stats"]
        grok_ok = (grok_stats.get("grok") or "").startswith("ok")
        manual_at = load_json(MANUAL_PATH, {}).get("updated_at")
        manual_fresh = bool(manual_at) and now - parse_ts(manual_at) <= timedelta(hours=14)
        inbox_at = inbox_info.get("latest_collected_at")
        manual_fresh = manual_fresh or (bool(inbox_at) and now - parse_ts(inbox_at) <= timedelta(hours=14))
        list_ok = (grok_stats.get("list") or "").startswith("ok")
        for a in accounts:
            tl = grok_stats["timeline"].get(a["handle"], "")
            if list_ok or tl == "ok" or grok_ok or manual_fresh:
                acc_status[a["handle"]]["last_fetch_ok"] = True
            else:
                errors[a["handle"]] = (f"탐색 실패 (리스트 임베드: {grok_stats.get('list') or '미설정'}, "
                                       f"Grok: {grok_stats.get('grok')}, 수동 ID: {'최신' if manual_fresh else '없음/만료'})")
    if gclient is not None and cfg.get("oembed_selftest"):
        st_cfg = cfg["oembed_selftest"]
        try:
            selftest = grok_source.oembed_selftest(gclient, st_cfg["post_id"], st_cfg["handle"])
        except Exception as e:
            selftest = f"fail: {e}"

    for a in accounts:
        h = a["handle"]
        if not acc_status[h]["last_fetch_ok"] and h not in errors and "_global" not in errors:
            errors[h] = "이번 실행 미수집 (과금 한도 도달)" if budget_stop else "이번 실행 미수집"

    cutoff = now - window
    kept = [p for p in posts.values() if p.get("created_at") and parse_ts(p["created_at"]) >= cutoff]
    # carry previous image descriptions forward, then describe new images (context only, never evidence)
    old_ms = {p["id"]: p.get("media_summary") for p in old_feed.get("posts", []) if p.get("media_summary")}
    old_vt = {p["id"]: p.get("video_transcript") for p in old_feed.get("posts", []) if p.get("video_transcript")}
    for p in kept:
        if not p.get("media_summary") and p["id"] in old_ms:
            p["media_summary"] = old_ms[p["id"]]
        if not p.get("video_transcript") and p["id"] in old_vt:
            p["video_transcript"] = old_vt[p["id"]]
    fx_stats = None
    if provider == "free":  # before the image and video readers, so they also see what this adds
        try:
            fx_stats = fx_fill.fill(kept, gclient, now, cfg.get("fx_fill"))
        except Exception as e:
            fx_stats = {"status": f"error: {str(e)[:80]}"}
    vision_stats = media_vision.describe_posts(kept, state, now, os.environ.get("GEMINI_API_KEY") or None,
                                               cfg.get("media_vision", {}))
    try:
        video_stats = video_audio.transcribe_posts(kept, state, now, os.environ.get("GEMINI_API_KEY") or None,
                                                   cfg.get("video_audio", {}))
        video_stats["linked_to_youtube"] = video_audio.link_youtube(
            kept, load_json(ROOT.parent / "guru_yt" / "data" / "youtube_feed.json", {"videos": []}))
    except Exception as e:  # never let video work break the feed
        video_stats = {"status": f"error: {str(e)[:80]}"}
    try:  # after the image and video readers: a post is judged on everything it holds
        off_topic = topic_filter.mark(kept, accounts)
    except Exception as e:
        off_topic = f"error: {str(e)[:60]}"
    kept.sort(key=lambda p: p["created_at"], reverse=True)

    discovery_complete = provider == "x_api"
    if provider == "free" and grok_stats and (grok_stats.get("list") or "").startswith("ok") and grok_stats.get("list_oldest"):
        oldest = parse_ts(grok_stats["list_oldest"])
        prev_ok = (old_feed.get("discovery_stats") or {}).get("list", "") or ""
        if prev_ok.startswith("ok") and old_feed.get("generated_at"):
            discovery_complete = oldest <= parse_ts(old_feed["generated_at"])
        else:
            discovery_complete = oldest <= now - timedelta(hours=24)

    warnings = collection_warnings(grok_stats, selftest, kept, now, fx_stats) if provider == "free" else []
    was = {w.get("code") for w in old_feed.get("collection_warnings") or []}

    fetched_at = iso_kst(now)
    acc_out = []
    for a in accounts:
        h = a["handle"]
        st = acc_status[h]
        prev = prev_status.get(h, {})
        acc_out.append({
            "person": a["person"],
            "handle": h,
            "tier": a["tier"],
            "role": a.get("role", "core"),
            "user_id": state["user_ids"].get(h.lower()),
            "last_fetch_ok": st["last_fetch_ok"],
            "last_success_at": fetched_at if st["last_fetch_ok"] else prev.get("last_success_at"),
            "new_originals_this_run": st["new_originals"],
            "error": errors.get(h) or errors.get("_global"),
        })

    posts_billed = client.posts_billed if client else 0
    users_billed = client.users_billed if client else 0
    if grok_cost:
        cost = {"posts_billed": grok_cost["x_posts_fetched"], "users_billed": grok_cost["x_users_fetched"],
                "input_tokens": grok_cost["input_tokens"], "output_tokens": grok_cost["output_tokens"],
                "usd_estimate": grok_cost["usd_estimate"]}
    else:
        cost = {"posts_billed": posts_billed, "users_billed": users_billed,
                "usd_estimate": round(posts_billed * PRICE_PER_POST + users_billed * PRICE_PER_USER, 4)}
    sources = {
        "x_api": "X API v2 (official). author verified by user_id. text is verbatim.",
        "free": "Post IDs discovered via X profile embed and/or Grok x_search (URLs only, Grok wording discarded). "
                "Text, author, and time come from X syndication (single post or public list page; oEmbed fallback, "
                "text only), verbatim. Posts over 280 characters may be cut: see possibly_truncated. "
                "full_text (when present) is the whole post via FxTwitter, a third party: author, post ID and the "
                "beginning were matched to the text from X. "
                "Discovery may miss posts; absence from this feed does not mean the person posted nothing.",
    }
    feed = {
        "schema": "guru-x/v1",
        "generated_at": fetched_at,
        "data_ok": not errors and not budget_stop,
        "provider": provider,
        "source": sources[provider],
        "oembed_selftest": selftest,
        "discovery_stats": grok_stats,
        "discovery_complete": discovery_complete,
        "manual_ids_updated_at": load_json(MANUAL_PATH, {}).get("updated_at"),
        "pickle_inbox": inbox_info,
        "window_days": cfg.get("window_days", 7),
        "budget_stop": budget_stop,
        "errors": errors,
        "collection_warnings": warnings,
        "new_alerts": [w["text"] for w in warnings if w["alert"] and w["code"] not in was],
        "accounts": acc_out,
        "cost_this_run": cost,
        "fx_fill": fx_stats,
        "off_topic_marked": off_topic,
        "media_vision": vision_stats,
        "video_audio": video_stats,
        "posts": kept,
    }
    feed["person_index"] = person_index.for_x(kept, fetched_at)

    write_json(STATE_PATH, state)
    write_json(FULL_PATH, feed, compact=True)
    write_json(FEED_PATH, slim_feed(feed, datetime.fromisoformat(fetched_at)), compact=True)
    new_file = not RUNS_PATH.exists()
    with RUNS_PATH.open("a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["generated_at", "provider", "data_ok", "posts_billed", "users_billed", "usd_estimate",
                        "oembed_selftest", "errors"])
        w.writerow([fetched_at, provider, feed["data_ok"], cost["posts_billed"], cost["users_billed"],
                    cost["usd_estimate"], selftest or "", "; ".join(f"{k}: {v}" for k, v in errors.items())])
    return feed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.parse_args()
    feed = run(os.environ.get("X_BEARER_TOKEN") or None, xai_key=os.environ.get("XAI_API_KEY") or None)
    print(json.dumps({k: feed[k] for k in ("generated_at", "provider", "data_ok", "errors", "cost_this_run",
                                           "oembed_selftest", "discovery_stats", "collection_warnings")},
                     ensure_ascii=False, indent=2))
    print(f"posts in window: {len(feed['posts'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
