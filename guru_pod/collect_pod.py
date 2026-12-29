"""guru_pod: spoken quotes from official CNBC podcast audio (after guru_x, guru_yt, guru_web).

Why
CNBC interviews are found by guru_web as cnbc.com/video pages, but those pages carry no spoken words and most
clips never reach YouTube. The same broadcast is published, free, in CNBC's own podcast RSS feeds.

What it does
1. Trigger: cnbc.com/video items already in guru_web/data/web_feed.json (tracked person named in the headline).
2. Episode: the official RSS episode of the same show and US date. Nothing else is downloaded.
3. Locate: the episode is heard in 10-minute pieces until the person is found. Only that part is cut out. (One call
   for a whole 43-minute episode missed the guest or got the times wrong in the 2026-12-29 trial.)
4. Transcribe twice, with two different models. A quote is kept only if both transcripts contain it
   (>= QUOTE_MATCH) in the person's own turns and the host named the person on air.

Rules
- FREE_MODELS only. Any other model name in config is ignored, and there is no paid fallback: when the free quota
  is gone the item simply waits for the next run.
- Audio and full transcripts are never stored or printed: only short verified quotes with times and the host
  question before them.
- Output is its own feed (pod_feed.json). It changes no stance, sheet or report rule by itself.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parent
DATA = ROOT / "data"
FEED_PATH = DATA / "pod_feed.json"
STATE_PATH = DATA / "state.json"
CONFIG_PATH = ROOT / "config.json"
WEB_FEED = REPO / "guru_web" / "data" / "web_feed.json"
PEOPLE_PATH = REPO / "guru_yt" / "channels.json"
KST, ET_ZONE = ZoneInfo("Asia/Seoul"), ZoneInfo("America/New_York")
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
UA = {"User-Agent": "Mozilla/5.0 (compatible; guru-pod/1.0)"}

# Models with a free tier on Google's price page (checked 2026-12-29). Flash is left out on purpose: its small daily
# free quota belongs to the YouTube collector.
FREE_MODELS = ("models/gemini-3.5-flash-lite", "models/gemini-3.1-flash-lite")
QUOTE_MATCH = 90
ID_BASES = {"introduced_by_host", "addressed_by_name", "self_introduction"}
# Sentences about stock direction or weight are taken by code, so the model cannot leave the decisive one out.
STOCK_RE = re.compile(
    r"\b(new lows?|new highs?|all time high|s and p|s p 500|benchmark weight|over ?weight|under ?weight|market weight|"
    r"equity (?:exposure|weight|allocation|upside|market)|equities|stocks|stock market|capitulation|sell ?offs?|correction|"
    r"bear market|bull market|bottom|downgrad\w*|upgrad\w*|nasdaq|straight line down|markets sell)\b")
MAX_QUOTES = 12
ACCESS = "공식 방송 음성(CNBC 팟캐스트 RSS)"

LOCATE_SCHEMA = {"type": "OBJECT", "properties": {
    "speaks": {"type": "BOOLEAN"},
    "segments": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "start": {"type": "STRING"}, "end": {"type": "STRING"}, "host_words": {"type": "STRING"}},
        "required": ["start", "end", "host_words"]}}},
    "required": ["speaks", "segments"]}
TURN = {"type": "OBJECT", "properties": {"speaker": {"type": "STRING"}, "t": {"type": "STRING"}, "text": {"type": "STRING"}},
        "required": ["speaker", "t", "text"]}
TRANSCRIPT_SCHEMA = {"type": "OBJECT", "properties": {
    "speakers": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "name": {"type": "STRING"},
        "basis": {"type": "STRING", "enum": sorted(ID_BASES | {"voice_only_unidentified"})}},
        "required": ["name", "basis"]}},
    "turns": {"type": "ARRAY", "items": TURN},
    "quotes": {"type": "ARRAY", "items": {"type": "STRING"}},
    "direction_hint": {"type": "STRING", "enum": ["bullish", "bearish", "neutral", "mixed", "none"]}},
    "required": ["speakers", "turns", "quotes", "direction_hint"]}

LOCATE_PROMPT = (
    "This is a 10-minute piece of the CNBC show {show}. Find every part where {person}{alias} is a guest and speaks. "
    "The name may be spelled differently by ear. A host must introduce or address this person by name; never identify "
    "anyone from voice alone. The piece may start or end in the middle of the interview. "
    "Return speaks (true/false) and segments: start and end as mm:ss from the beginning of this audio, covering the "
    "host's introduction through the end of the conversation with {person}, and host_words = the host's exact words "
    "that name {person}. If {person} is only mentioned or announced for later, speaks=false and segments=[].")
TRANSCRIPT_PROMPT = (
    "This CNBC clip may or may not include the guest {person}{alias}; if a host says that name, write it exactly so. "
    "Label a turn {person} only if a host introduced or addressed that speaker by this name in the clip. "
    "Transcribe the clip word for word in English. Do not summarize, correct or shorten.\n"
    "- speakers: everyone who speaks, name (\"unknown\" if not named on air) and basis. Never identify anyone from "
    "voice alone.\n"
    "- turns: the whole conversation in order; speaker, t = start as m:ss in this clip, text = exact words.\n"
    "- quotes: up to 12 full sentences copied exactly from the turns of {person} about US stocks, index levels, "
    "equity allocation or positioning, the Fed, the economy, or timing. Put stock direction, allocation and timing "
    "first. Never use words of hosts or other guests.\n"
    "- direction_hint: the US-equity direction {person} states for about the next 1 to 3 months, or none.")


class Quota(Exception):
    pass


class Busy(Exception):
    """Google answered 5xx on every retry: wait for the next run, not the item's fault."""


def load(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default
    except Exception:
        return default


def save(p: Path, obj) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def ts(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def norm(s: str) -> str:
    s = (s or "").lower().replace("’", "'").replace("%", " percent ")
    s = re.sub(r"(?<=\d),(?=\d)", "", s)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", s)).strip()


def secs(t: str) -> float | None:
    try:
        v = 0.0
        for part in str(t).strip().split(":"):
            v = v * 60 + float(part)
        return v
    except ValueError:
        return None


def clock(sec: float) -> str:
    return f"{int(sec // 60):02d}:{int(sec % 60):02d}"


def is_person(name: str, person: str) -> bool:
    return bool(name) and re.search(r"\b" + re.escape(person.lower().split()[-1]) + r"\b", name.lower()) is not None


# ---------- episode choice ----------

def parse_rss(xml: str, show: str) -> list[dict]:
    out = []
    for it in ET.fromstring(xml).iter("item"):
        enc = it.find("enclosure")
        try:
            pub = parsedate_to_datetime(it.findtext("pubDate"))
        except Exception:
            continue
        if enc is None or not enc.get("url"):
            continue
        desc = re.sub(r"<[^>]+>", " ", it.findtext("description") or "")
        # "December 16, 2026; 3pm: ..." / "December 16, 2026; 4pm ET: ..."
        m = re.search(r"\b(\d{1,2})\s*(am|pm?)\b", desc[:80], re.I)
        hour = (int(m.group(1)) % 12 + (12 if m.group(2).lower().startswith("p") else 0)) if m else None
        out.append({"show": show, "title": (it.findtext("title") or "").strip(), "published_at": pub.astimezone(timezone.utc),
                    "audio": enc.get("url"), "hour": hour, "guid": it.findtext("guid") or enc.get("url")})
    return out


def rank_episodes(episodes: list[dict], page_at: datetime, page_text: str) -> list[dict]:
    """Episodes of the page's US date, most likely first. The clip page goes up during or shortly after the show."""
    et = page_at.astimezone(ET_ZONE)
    low = (page_text or "").lower()
    named = next((s for s in ("squawk on the street", "closing bell") if s in low), None)
    overtime = bool(re.search(r"closing bell:?\s*overtime", low))
    ranked = []
    for e in episodes:
        pub = e["published_at"]
        if pub < page_at - timedelta(hours=3) or pub > page_at + timedelta(hours=30):
            continue
        hour, score = e["hour"], 0.0
        if named and named not in e["show"].lower():
            score += 100
        if hour is not None:
            start = et.replace(hour=hour, minute=0, second=0, microsecond=0)
            late = (et - start).total_seconds() / 60  # minutes from the show's start to the page
            if late < 0:
                score += 200
            else:
                score += max(0.0, late - 60) / 10
            if named == "closing bell":
                score += 0 if (hour == 16) == overtime else 20
        else:
            score += 10 + abs((pub - page_at).total_seconds()) / 3600
        if pub.astimezone(ET_ZONE).date() != et.date():
            score += 5
        ranked.append((score, e))
    ranked.sort(key=lambda x: x[0])
    return [e for s, e in ranked if s < 100]


# ---------- audio ----------

def ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, timeout=300, stdout=subprocess.DEVNULL,
                   stderr=subprocess.PIPE)


def duration_of(path: str) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         capture_output=True, text=True, timeout=60).stdout.strip()
    return float(out or 0)


def download(url: str, path: str, max_mb: int = 120) -> None:
    n = 0
    with requests.get(url, headers=UA, timeout=120, stream=True) as r:
        if r.status_code != 200:
            raise RuntimeError(f"audio http {r.status_code}")
        with open(path, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                n += len(chunk)
                if n > max_mb * 1_000_000:
                    raise RuntimeError("audio too large")
                f.write(chunk)


# ---------- gemini ----------

class Gemini:
    """Free models only, with a daily cap on calls. A 429 raises Quota; nothing falls back to a paid model."""

    def __init__(self, key: str | None, usage: dict, cap: int):
        self.key, self.usage, self.cap = key, usage, cap

    def ask(self, model: str, prompt: str, mp3: bytes, schema: dict) -> dict:
        if model not in FREE_MODELS:
            raise ValueError(f"not an allowed free model: {model}")
        if not self.key or self.usage["calls"] >= self.cap:
            raise Quota("daily cap" if self.key else "no key")
        body = {"contents": [{"parts": [{"text": prompt},
                                        {"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(mp3).decode()}}]}],
                "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": schema}}
        for attempt in range(3):
            r = requests.post(f"{GEMINI_BASE}/{model}:generateContent", json=body, timeout=420,
                              headers={"x-goog-api-key": self.key, "Content-Type": "application/json"})
            if r.status_code in (500, 502, 503, 504):  # not answered: not a used call
                self.usage["busy"] = self.usage.get("busy", 0) + 1
                if attempt < 2:
                    time.sleep(20 * (attempt + 1))
                continue
            self.usage["calls"] += 1
            if r.status_code == 200:
                j = r.json()
                um = j.get("usageMetadata") or {}
                self.usage["tokens_in"] = self.usage.get("tokens_in", 0) + (um.get("promptTokenCount") or 0)
                self.usage["tokens_out"] = self.usage.get("tokens_out", 0) + (um.get("candidatesTokenCount") or 0)
                self.usage.setdefault("by_model", {})[model] = self.usage.get("by_model", {}).get(model, 0) + 1
                return json.loads("".join(p.get("text", "") for p in j["candidates"][0]["content"]["parts"]))
            if r.status_code == 429:
                ids = sorted(set(re.findall(r'"quotaId":\s*"([^"]+)"', r.text)))
                self.usage["last_429"] = ids[:4]
                raise Quota(f"429 {model} {ids[:2]}")
            raise RuntimeError(f"gemini http {r.status_code}")
        raise Busy("gemini 5xx")


# ---------- verification ----------

def own_text(tr: dict, person: str) -> str:
    return norm(" ".join(t.get("text", "") for t in tr.get("turns") or [] if is_person(t.get("speaker"), person)))


def identified(tr: dict, person: str) -> bool:
    return any(is_person(s.get("name"), person) and s.get("basis") in ID_BASES for s in tr.get("speakers") or [])


def stock_sentences(tr: dict, person: str) -> list[str]:
    out = []
    for t in tr.get("turns") or []:
        if is_person(t.get("speaker"), person):
            for x in re.split(r"(?<=[.?!])\s+", t.get("text", "")):
                if len(norm(x)) >= 40 and STOCK_RE.search(norm(x)):
                    out.append(x.strip())
    return out


def host_named(tr: dict, person: str) -> bool:
    """The transcript itself must show someone else saying the name; the model's own claim is not enough."""
    last = person.lower().split()[-1]
    return any(last in norm(t.get("text", "")).split() for t in tr.get("turns") or [] if not is_person(t.get("speaker"), person))


def verify(a: dict, b: dict, person: str, clip_start: float) -> tuple[list[dict], int]:
    """Quotes proposed by transcript a that both transcripts contain in the person's own turns."""
    from rapidfuzz import fuzz
    ta, tb = own_text(a, person), own_text(b, person)
    named = all(identified(x, person) and host_named(x, person) for x in (a, b))
    kept, rejected, turns, seen = [], 0, a.get("turns") or [], []
    for q in stock_sentences(a, person) + (a.get("quotes") or [])[:12]:
        nq = norm(q)
        if len(nq) < 40 or any(nq in x or x in nq for x in seen):
            continue
        if len(kept) >= MAX_QUOTES:
            break
        seen.append(nq)
        # numbers must agree exactly: "7,500" heard as "7,700" would still score above 90
        nums = re.findall(r"\d+", nq)
        ma = fuzz.partial_ratio(nq, ta) if len(ta) >= len(nq) else 0
        al = fuzz.partial_ratio_alignment(nq, tb) if len(tb) >= 0.8 * len(nq) else None
        mb = al.score if al else 0
        near = tb[max(0, al.dest_start - 15): al.dest_end + 15] if al else ""
        if not named or ma < 97 or mb < QUOTE_MATCH or any(n not in re.findall(r"\d+", near) for n in nums):
            rejected += 1
            continue
        idx = max((i for i, t in enumerate(turns) if is_person(t.get("speaker"), person)),
                  key=lambda i: fuzz.partial_ratio(nq, norm(turns[i]["text"])), default=None)
        t0 = secs(turns[idx]["t"]) if idx is not None else None
        before = next((t["text"] for t in reversed(turns[:idx or 0]) if not is_person(t.get("speaker"), person)), "")
        kept.append({"text": q.strip()[:300], "about_stocks": bool(STOCK_RE.search(nq)), "t": clock(clip_start + t0) if t0 is not None else None,
                     "asked": before.strip()[-200:], "second_transcript_match": round(mb, 1), "speaker_verified": True})
    return kept, rejected


# ---------- run ----------

def page_text(url: str) -> str:
    """Only used to read the show's name; a blocked page is fine."""
    try:
        r = requests.get(url, headers=UA, timeout=25)
        return " ".join(re.findall(r'(?:description|og:description|articleSection)"[^>]*content="([^"]+)"', r.text)) + " " + \
            " ".join(re.findall(r'"description":"([^"]{20,400})"', r.text)[:2]) if r.status_code == 200 else ""
    except Exception:
        return ""


def locate(gem: Gemini, model: str, src: str, total: float, show: str, person: str, alias: str, tmp: str,
           at: float = 0.0, piece: int = 600, overlap: int = 30) -> tuple[float, float] | None:
    """Start and end of the person's appearance. Goes on one piece past the first hit when the talk runs to its edge."""
    prompt, part = LOCATE_PROMPT.format(show=show, person=person, alias=alias), os.path.join(tmp, "p.mp3")
    span = None
    while at < total - 20:
        length = min(piece + overlap, total - at)
        ffmpeg("-ss", f"{at:.1f}", "-t", f"{length:.1f}", "-i", src, "-c", "copy", part)
        loc = gem.ask(model, prompt, Path(part).read_bytes(), LOCATE_SCHEMA)
        segs = [(secs(s["start"]), secs(s["end"])) for s in loc.get("segments") or [] if s.get("host_words") or span]
        segs = [(a, min(b, length)) for a, b in segs if a is not None and b is not None and 0 <= a < b and a < length]
        if loc.get("speaks") and segs:
            lo, hi = at + min(a for a, _ in segs), at + max(b for _, b in segs)
            span = (min(span[0], lo), max(span[1], hi)) if span else (lo, hi)
            if hi < at + length - 60:
                return span
        elif span:
            return span
        at += piece
    return span


def process(item: dict, episodes: list[dict], gem: Gemini, models: tuple[str, str], tmp: str) -> dict:
    person, page_at = item["person"], ts(item["published_at"])
    cands = rank_episodes(episodes, page_at, item.get("page_text", ""))
    if not cands:
        return {"status": "no_episode_yet"}
    alias = f" ({item['alias']})" if item.get("alias") else ""
    tried = []
    for ep in cands[:2]:
        src, small = os.path.join(tmp, "e.mp3"), os.path.join(tmp, "s.mp3")
        download(ep["audio"], src)
        ffmpeg("-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "24k", small)
        total = duration_of(small)
        tried.append(ep["title"])
        at, last = 0.0, None
        for _ in range(3):  # a wrong hit (a preview, another guest) must not end the search
            found = locate(gem, models[0], small, total, ep["show"], person, alias, tmp, at)
            if not found:
                break
            # the model often ends a segment too early, so at least eight minutes from the introduction are kept
            start = max(0.0, found[0] - 45)
            end = min(total, max(found[1] + 60, found[0] + 480), found[0] + 1500)
            clip = os.path.join(tmp, "c.mp3")
            ffmpeg("-ss", f"{start:.1f}", "-t", f"{end - start:.1f}", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", clip)
            audio = Path(clip).read_bytes()
            prompt = TRANSCRIPT_PROMPT.format(person=person, alias=alias)
            a = gem.ask(models[0], prompt, audio, TRANSCRIPT_SCHEMA)
            b = gem.ask(models[1], prompt, audio, TRANSCRIPT_SCHEMA)
            quotes, rejected = verify(a, b, person, start)
            same = a.get("direction_hint") == b.get("direction_hint")
            last = {"status": "ready" if quotes else "no_verified_quotes", "show": ep["show"], "episode_title": ep["title"],
                    "episode_url": ep["audio"].split("?")[0], "episode_published_at": ep["published_at"].isoformat(),
                    "broadcast_date_et": page_at.astimezone(ET_ZONE).date().isoformat(), "clip": f"{clock(start)}-{clock(end)}",
                    "speaker_basis": sorted({s["basis"] for s in a["speakers"] + b["speakers"] if is_person(s["name"], person)}),
                    "host_named": [host_named(a, person), host_named(b, person)],
                    "own_words_heard": [len(own_text(a, person).split()), len(own_text(b, person).split())],
                    "quotes": quotes, "quotes_rejected": rejected, "transcribers": list(models),
                    "direction_hint": (a.get("direction_hint") if same else "mixed") if quotes else None}
            if quotes:
                return last
            at = found[1] + 30
        if last and all(last["host_named"]):
            return last
    return {"status": "person_not_found", "tried": tried}


def run(key: str | None, now: datetime | None = None, test_items: list[dict] | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cfg = load(CONFIG_PATH, {})
    state = load(STATE_PATH, {}) if test_items is None else {}
    day = now.astimezone(KST).date().isoformat()
    usage = state.get("gemini") if (state.get("gemini") or {}).get("date") == day else {"date": day, "calls": 0}
    gem = Gemini(key, usage, cfg.get("daily_calls", 30))
    models = tuple(m for m in cfg.get("models", FREE_MODELS) if m in FREE_MODELS)[:2]
    if len(models) < 2:
        models = FREE_MODELS
    window = timedelta(days=cfg.get("window_days", 7))
    feed = load(FEED_PATH, {}) if test_items is None else {}
    done = {i["article_url"]: i for i in feed.get("items", [])}
    errors: dict[str, str] = {}
    people = {p["person"]: next((a for a in p.get("aliases", []) if " " in a or any(c.isdigit() for c in a)), "")
              for p in load(PEOPLE_PATH, {}).get("people", [])}

    if test_items is None:
        src = [i for i in load(WEB_FEED, {}).get("items", []) if i.get("source_kind") == "video_page"
               and "cnbc.com/video/" in i["canonical_url"].lower() and i["person"] in people]
    else:
        src = test_items
    todo = []
    for i in src:
        url, old = i["canonical_url"], done.get(i["canonical_url"], {})
        if test_items is None and now - ts(i["published_at"]) > window:
            continue
        if old.get("status") in ("ready", "no_verified_quotes", "person_not_found") or old.get("tries", 0) >= 4:
            continue
        todo.append({"person": i["person"], "tier": i.get("tier"), "role": i.get("role"), "title": i["title"],
                     "article_url": url, "alias": people.get(i["person"], ""), "published_at": i["published_at"], "tries": old.get("tries", 0)})
    todo.sort(key=lambda i: (i["tier"] or 9, -ts(i["published_at"]).timestamp()))

    episodes = []
    if todo:
        for f in cfg["feeds"]:
            try:
                r = requests.get(f["rss"], headers=UA, timeout=90)
                if r.status_code != 200:
                    raise RuntimeError(f"rss http {r.status_code}")
                episodes += parse_rss(r.text, f["show"])
            except Exception as e:
                errors[f["show"]] = str(e)[:120]
    stopped = None
    for it in todo:
        rec = {k: it[k] for k in ("person", "tier", "role", "title", "article_url", "published_at")}
        if stopped:
            done.setdefault(it["article_url"], {**rec, "status": "waiting", "tries": it["tries"]})
            continue
        it["page_text"] = page_text(it["article_url"])
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = process(it, episodes, gem, models, tmp)
        except Quota as e:
            stopped = str(e)
            res = {"status": "waiting"}
        except Busy as e:
            res = {"status": "waiting", "note": str(e)}
        except Exception as e:
            res = {"status": "error", "error": f"{type(e).__name__}: {e}"[:160], "tries": it["tries"] + 1}
        rec.update(res)
        rec.setdefault("tries", it["tries"])
        if rec["status"] == "ready":
            rec["evidence_ready_at"] = now.astimezone(KST).isoformat(timespec="seconds")
            rec["evidence_basis"] = ACCESS
        done[it["article_url"]] = rec

    items = [i for i in done.values() if test_items is not None or now - ts(i["published_at"]) <= window]
    items.sort(key=lambda i: i["published_at"], reverse=True)
    out = {"schema": "guru-pod/v1", "generated_at": now.astimezone(KST).isoformat(timespec="seconds"),
           "data_ok": not errors, "errors": errors,
           "source": "Official CNBC podcast RSS audio, only for episodes where guru_web found a cnbc.com/video page naming the "
                     "person. quotes were heard by two separate models and match (numbers exactly). t = time in the episode; "
                     "inserted ads can shift it by up to a few minutes. asked = the words just before, for context. "
                     "direction_hint is a model's reading, never evidence. Audio and transcripts are not stored.",
           "new_statement_clock": "evidence_ready_at", "gemini": {**usage, "daily_cap": gem.cap, "stopped": stopped},
           "items": items}
    if test_items is None:
        state["gemini"] = usage
        save(FEED_PATH, out)
        save(STATE_PATH, state)
    return out


def main() -> int:
    test = os.environ.get("POD_TEST_FILE")
    out = run(os.environ.get("GEMINI_API_KEY") or None, test_items=load(Path(test), []) if test else None)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
