"""guru_pod: spoken quotes from official CNBC podcast audio (after guru_x, guru_yt, guru_web).

Why
CNBC interviews are found by guru_web as cnbc.com/video pages, but those pages carry no spoken words and most
clips never reach YouTube. The same broadcast is published, free, in CNBC's own podcast RSS feeds.

What it does
1. Trigger: cnbc.com/video items already in guru_web/data/web_feed.json (tracked person named in the headline).
2. Episode: the official RSS episode of the same show and US date. Nothing else is downloaded.
3. Listen once with a speech-to-text model (word times and speaker labels). Code, not a model, looks for the
   person's name in it. In the 2026-12-29 trial, asking a model "does this person speak, and when" was unreliable.
4. Cut the part after the name and have a second, different model write down who says what.
5. A quote is kept only if the second model gives it to the person, the speech-to-text words match
   (>= QUOTE_MATCH, numbers exactly), and its voice label is not the voice that said the person's name.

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
STT_MODEL = "models/gemini-3.5-transcribe"  # speech to text, free tier, its own quota
QUOTE_MATCH = 90
ID_BASES = {"introduced_by_host", "addressed_by_name", "self_introduction"}
# Sentences about stock direction or weight are taken by code, so the model cannot leave the decisive one out.
STOCK_RE = re.compile(
    r"\b(new lows?|new highs?|all time high|s and p|s p 500|benchmark weight|over ?weight|under ?weight|market weight|"
    r"equity (?:exposure|weight|allocation|upside|market)|equities|stocks|stock market|capitulation|sell ?offs?|correction|"
    r"bear market|bull market|bottom|downgrad\w*|upgrad\w*|nasdaq|straight line down|markets sell)\b")
MAX_QUOTES = 12
ACCESS = "공식 방송 음성(CNBC 팟캐스트 RSS)"

TURN = {"type": "OBJECT", "properties": {"speaker": {"type": "STRING"}, "t": {"type": "STRING"}, "text": {"type": "STRING"}},
        "required": ["speaker", "t", "text"]}
TRANSCRIPT_SCHEMA = {"type": "OBJECT", "properties": {
    "speakers": {"type": "ARRAY", "items": {"type": "OBJECT", "properties": {
        "name": {"type": "STRING"},
        "basis": {"type": "STRING", "enum": sorted(ID_BASES | {"voice_only_unidentified"})}},
        "required": ["name", "basis"]}},
    "turns": {"type": "ARRAY", "items": TURN},
    "quotes": {"type": "ARRAY", "items": {"type": "STRING"}}},
    "required": ["speakers", "turns", "quotes"]}

TRANSCRIPT_PROMPT = (
    "This CNBC clip may or may not include the guest {person}{alias}; if a host says that name, write it exactly so. "
    "Label a turn {person} only if a host introduced or addressed that speaker by this name in the clip. "
    "Transcribe the clip word for word in English. Do not summarize, correct or shorten.\n"
    "- speakers: everyone who speaks, name (\"unknown\" if not named on air) and basis. Never identify anyone from "
    "voice alone.\n"
    "- turns: the whole conversation in order; speaker, t = start as m:ss in this clip, text = exact words.\n"
    "- quotes: up to 12 full sentences copied exactly from the turns of {person} about US stocks, index levels, "
    "equity allocation or positioning, the Fed, the economy, or timing. Put stock direction, allocation and timing "
    "first. Never use words of hosts or other guests.")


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
                if late > 150:  # another show's clip: do not spend the quota on this episode
                    score += 100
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

    def _post(self, model: str, body: dict) -> dict:
        if model not in (*FREE_MODELS, STT_MODEL):
            raise ValueError(f"not an allowed free model: {model}")
        if not self.key or self.usage["calls"] >= self.cap:
            raise Quota("daily cap" if self.key else "no key")
        attempt = waits = 0
        while attempt < 3:
            try:
                r = requests.post(f"{GEMINI_BASE}/{model}:generateContent", json=body, timeout=240,
                                  headers={"x-goog-api-key": self.key, "Content-Type": "application/json"})
                code = r.status_code
            except requests.Timeout:
                code = 504
            if code in (500, 502, 503, 504):  # not answered: not a used call
                self.usage["busy"] = self.usage.get("busy", 0) + 1
                attempt += 1
                if attempt < 3:
                    time.sleep(20 * attempt)
                continue
            if code == 200:
                self.usage["calls"] += 1
                by = self.usage.setdefault("by_model", {})
                by[model] = by.get(model, 0) + 1
                return r.json()
            if code == 429:
                ids = sorted(set(re.findall(r'"quotaId":\s*"([^"]+)"', r.text)))
                self.usage["last_429"] = ids[:4]
                self.usage["limits_seen"] = sorted(set(self.usage.get("limits_seen", []) + [
                    f"{a}={b}" for a, b in re.findall(r'"quotaId":\s*"([^"]+)".*?"quotaValue":\s*"([^"]+)"', r.text, re.S)]))[:6]
                if ids and all("PerMinute" in i for i in ids) and waits < 4:  # only the per-minute limit: wait it out
                    waits += 1
                    time.sleep(65)
                    continue
                raise Quota(f"429 {model} {ids[:2]}")
            raise RuntimeError(f"gemini http {code}: {r.text[:200]}")
        raise Busy("gemini 5xx")

    @staticmethod
    def _audio(mp3: bytes) -> dict:
        return {"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(mp3).decode()}}

    def ask(self, model: str, prompt: str, mp3: bytes, schema: dict) -> dict:
        j = self._post(model, {"contents": [{"parts": [{"text": prompt}, self._audio(mp3)]}], "generationConfig": {
            "temperature": 0, "responseMimeType": "application/json", "responseSchema": schema}})
        return json.loads("".join(p.get("text", "") for p in j["candidates"][0]["content"]["parts"]))

    def words(self, mp3: bytes) -> list[tuple[float, str, str]]:
        """[(second, word, voice label)] from the speech-to-text model."""
        j = self._post(STT_MODEL, {"contents": [{"parts": [self._audio(mp3)]}], "generationConfig": {
            "audioTranscriptionConfig": {"diarization": True, "wordTimestamp": True}}})
        out = []
        for part in j["candidates"][0]["content"].get("parts") or []:
            tr = part.get("audioTranscription") or {}
            out += [(float(str(w.get("startOffset", "0s")).rstrip("s") or 0), w.get("word", ""), tr.get("speakerLabel", ""))
                    for w in tr.get("words") or []]
        if not out:
            raise RuntimeError("speech to text: no words")
        return out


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


def flatten(words: list[tuple[float, str, str]]) -> tuple[str, list[int]]:
    """Normalized text of the words, and for each character the index of its word."""
    text, idx = "", []
    for i, (_, w, _) in enumerate(words):
        n = norm(w)
        if n:
            text += n + " "
            idx += [i] * (len(n) + 1)
    return text, idx


def name_hits(words: list[tuple[float, str, str]], person: str) -> list[int]:
    """Word positions where the person's name is said. By ear 'Pies' may be written 'Pyes' or 'Pize'."""
    from rapidfuzz import fuzz
    first, last = norm(person).split()[0], norm(person).split()[-1]
    toks = [norm(w) for _, w, _ in words]
    hits = []
    for i, t in enumerate(toks[:-1]):
        nxt = toks[i + 1].removesuffix("'s")
        if fuzz.ratio(t, first) >= 85 and nxt[:1] == last[:1] and fuzz.ratio(nxt, last) >= 50:
            if not hits or words[i][0] - words[hits[-1]][0] > 90:
                hits.append(i)
    return hits


def verify(tr: dict, words: list[tuple[float, str, str]], person: str, host_label: str) -> tuple[list[dict], int]:
    """words = speech-to-text words of the same clip; host_label = the voice that said the person's name."""
    from rapidfuzz import fuzz
    own, (heard, idx) = own_text(tr, person), flatten(words)
    kept, rejected, seen = [], 0, []
    for q in stock_sentences(tr, person) + (tr.get("quotes") or [])[:12]:
        nq = norm(q)
        if len(nq) < 40 or any(nq in x or x in nq for x in seen):
            continue
        if len(kept) >= MAX_QUOTES:
            break
        seen.append(nq)
        al = fuzz.partial_ratio_alignment(nq, heard) if len(heard) >= len(nq) else None
        score = al.score if al else 0
        nums = re.findall(r"\d+", nq)
        near = re.findall(r"\d+", heard[max(0, al.dest_start - 15): al.dest_end + 15]) if al else []
        span = idx[al.dest_start: al.dest_end] if al else []
        labels = [words[i][2] for i in dict.fromkeys(span)]
        label = max(set(labels), key=labels.count) if labels else ""
        if (not identified(tr, person) or fuzz.partial_ratio(nq, own) < 97 or score < QUOTE_MATCH
                or any(n not in near for n in nums) or not label or label == host_label
                or labels.count(label) < 0.8 * len(labels)):
            rejected += 1
            continue
        first = span[0]
        before = " ".join(w for _, w, lab in words[max(0, first - 400): first] if lab != label)
        kept.append({"text": q.strip()[:300], "about_stocks": bool(STOCK_RE.search(nq)), "t": clock(words[first][0]),
                     "asked": before[-200:].strip(), "second_transcript_match": round(score, 1), "speaker_verified": True})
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


def listen(gem: Gemini, src: str, total: float, tmp: str, piece: int = 900) -> list[tuple[float, str, str]]:
    """The whole episode as words. 15-minute pieces keep the answer well inside the model's output limit."""
    out, n = [], max(1, round(total / piece))
    for k in range(n):
        at, part = total * k / n, os.path.join(tmp, "p.mp3")
        ffmpeg("-ss", f"{at:.2f}", "-t", f"{total / n:.2f}", "-i", src, "-c", "copy", part)
        # voice labels start over in each piece, so they are kept apart by piece
        out += [(at + t, w, f"{k}:{lab}") for t, w, lab in gem.words(Path(part).read_bytes())]
    return out


def process(item: dict, episodes: list[dict], gem: Gemini, model: str, tmp: str) -> dict:
    person, page_at = item["person"], ts(item["published_at"])
    cands = rank_episodes(episodes, page_at, item.get("page_text", ""))
    if not cands:
        return {"status": "no_episode_yet"}
    alias = f" ({item['alias']})" if item.get("alias") else ""
    tried, last = [], None
    for ep in cands[:2]:
        src, small = os.path.join(tmp, "e.mp3"), os.path.join(tmp, "s.mp3")
        download(ep["audio"], src)
        ffmpeg("-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "32k", small)
        total = duration_of(small)
        words = listen(gem, small, total, tmp)
        hits = name_hits(words, person)
        tried.append({"episode": ep["title"], "words": len(words), "name_heard_at": [clock(words[i][0]) for i in hits]})
        for i in hits[:4]:  # an early hit is often only a preview of the guest
            start, end = max(0.0, words[i][0] - 30), min(total, words[i][0] + 540)
            clip = os.path.join(tmp, "c.mp3")
            ffmpeg("-ss", f"{start:.1f}", "-t", f"{end - start:.1f}", "-i", src, "-vn", "-ac", "1", "-ar", "16000", "-b:a", "48k", clip)
            tr = gem.ask(model, TRANSCRIPT_PROMPT.format(person=person, alias=alias), Path(clip).read_bytes(), TRANSCRIPT_SCHEMA)
            part, host = [w for w in words if start <= w[0] < end], words[i][2]
            if len({w[2].split(":")[0] for w in part}) > 1:  # clip crosses two pieces: hear it again as one
                part = [(start + t, w, lab) for t, w, lab in gem.words(Path(clip).read_bytes())]
                again = name_hits(part, person)
                host = part[again[0]][2] if again else host
            quotes, rejected = verify(tr, part, person, host)
            last = {"status": "ready" if quotes else "no_verified_quotes", "show": ep["show"], "episode_title": ep["title"],
                    "episode_url": ep["audio"].split("?")[0], "episode_published_at": ep["published_at"].isoformat(),
                    "broadcast_date_et": page_at.astimezone(ET_ZONE).date().isoformat(), "clip": f"{clock(start)}-{clock(end)}",
                    "speaker_basis": sorted({s["basis"] for s in tr["speakers"] if is_person(s["name"], person)}),
                    "quotes": quotes, "quotes_rejected": rejected, "transcribers": [STT_MODEL, model]}
            if quotes:
                return {**last, "searched": tried}
    return {**(last or {"status": "person_not_found"}), "searched": tried}


def run(key: str | None, now: datetime | None = None, test_items: list[dict] | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    cfg = load(CONFIG_PATH, {})
    state = load(STATE_PATH, {}) if test_items is None else {}
    day = now.astimezone(KST).date().isoformat()
    usage = state.get("gemini") if (state.get("gemini") or {}).get("date") == day else {"date": day, "calls": 0}
    gem = Gemini(key, usage, cfg.get("daily_calls", 30))
    model = next((m for m in cfg.get("models", FREE_MODELS) if m in FREE_MODELS), FREE_MODELS[0])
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
        if old.get("status") == "ready" or old.get("tries", 0) >= 3:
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
    stopped, t0 = None, time.monotonic()
    for it in todo:
        rec = {k: it[k] for k in ("person", "tier", "role", "title", "article_url", "published_at")}
        if not stopped and time.monotonic() - t0 > cfg.get("time_budget_sec", 900):
            stopped = "time budget"  # the job must end in time to save what it has
        if stopped:
            done.setdefault(it["article_url"], {**rec, "status": "waiting", "tries": it["tries"]})
            continue
        it["page_text"] = page_text(it["article_url"])
        try:
            with tempfile.TemporaryDirectory() as tmp:
                res = process(it, episodes, gem, model, tmp)
        except Quota as e:
            stopped = str(e)
            res = {"status": "waiting"}
        except Busy as e:
            res = {"status": "waiting", "note": str(e)}
        except Exception as e:
            res = {"status": "error", "error": f"{type(e).__name__}: {e}"[:160], "tries": it["tries"] + 1}
        rec.update(res)
        rec.setdefault("tries", it["tries"] + (rec["status"] in ("no_verified_quotes", "person_not_found")))
        if rec["status"] == "ready":
            rec["evidence_ready_at"] = now.astimezone(KST).isoformat(timespec="seconds")
            rec["evidence_basis"] = ACCESS
        done[it["article_url"]] = rec

    items = [i for i in done.values() if test_items is not None or now - ts(i["published_at"]) <= window]
    items.sort(key=lambda i: i["published_at"], reverse=True)
    out = {"schema": "guru-pod/v1", "generated_at": now.astimezone(KST).isoformat(timespec="seconds"),
           "data_ok": not errors, "errors": errors,
           "source": "Official CNBC podcast RSS audio, only for episodes where guru_web found a cnbc.com/video page naming the "
                     "person. quotes were written down by two separate models and match (numbers exactly). t = time in the episode; "
                     "inserted ads can shift it by up to a few minutes. asked = the words just before, for context. "
                     "No direction is given: in the trial the model's reading of it changed from run to run. Audio and transcripts are not stored.",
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
