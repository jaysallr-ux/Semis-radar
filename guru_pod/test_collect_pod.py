import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import collect_pod as cp


def rss(*eps):
    items = "".join(f"<item><title>{t}</title><pubDate>{p}</pubDate><description>{d}</description>"
                    f"<enclosure url='https://a/{t}.mp3'/></item>" for t, p, d in eps)
    return f"<?xml version='1.0' encoding='UTF-8'?><rss><channel>{items}</channel></rss>"


CB = cp.parse_rss(rss(
    ("overtime16", "Wed, 16 Dec 2026 22:29:19 +0000", "December 16, 2026; 4pm ET: Overtime"),
    ("main16", "Wed, 16 Dec 2026 21:26:44 +0000", "December 16, 2026; 3pm: Closing Bell"),
    ("main11", "Fri, 11 Dec 2026 22:33:50 +0000", "December 11, 2026; 3pm: x"),
    ("overtime11", "Fri, 11 Dec 2026 22:27:07 +0000", "December 11, 2026; 4p ET: x")), "Closing Bell")
SQ = cp.parse_rss(rss(("squawk11", "Fri, 11 Dec 2026 18:00:00 +0000", "December 11, 2026; 11am: x")), "Squawk on the Street")


def first(at, text=""):
    return cp.rank_episodes(CB + SQ, cp.ts(at), text)[0]["title"]


def test_episode_by_time_and_show():
    assert first("2026-12-16T20:27:42+00:00") == "main16"  # page went up at 3:27pm ET, before Overtime began
    assert first("2026-12-11T22:17:02+00:00") == "overtime11"
    assert first("2026-12-11T22:17:02+00:00", "joins 'Closing Bell Overtime' to share") == "overtime11"
    assert first("2026-12-11T16:30:00+00:00", "joins 'Squawk on the Street'") == "squawk11"
    assert cp.rank_episodes(CB, cp.ts("2026-12-20T20:00:00+00:00"), "") == []


def tr(text, host="Warren Pies joins us now. Where do stocks go?", basis="introduced_by_host", quotes=None):
    return {"speakers": [{"name": "Warren Pies", "basis": basis}, {"name": "Host", "basis": "voice_only_unidentified"}],
            "turns": [{"speaker": "Host", "t": "0:01", "text": host}, {"speaker": "Warren Pies", "t": "0:09", "text": text}],
            "quotes": quotes or [text], "direction_hint": "bearish"}


Q = "I think we are going to make new lows, probably in the first quarter, and stay below 7,700."


def test_quote_needs_both_transcripts():
    kept, bad = cp.verify(tr(Q), tr(Q.replace("going to", "gonna")), "Warren Pies", 600)
    assert bad == 0 and kept[0]["t"] == "10:09" and kept[0]["asked"].endswith("Where do stocks go?")
    assert cp.verify(tr(Q), tr("Something else entirely was said about housing and the consumer here today."), "Warren Pies", 0)[0] == []


def test_number_mismatch_rejected():
    assert cp.verify(tr(Q), tr(Q.replace("7,700", "7,500")), "Warren Pies", 0) == ([], 1)


def test_host_words_and_unnamed_speaker_rejected():
    host = "So you are saying the market makes new lows in the first quarter of next year, is that right?"
    assert cp.verify(tr(Q, host=host, quotes=[host]), tr(Q, host=host), "Warren Pies", 0)[0] == []
    assert cp.verify(tr(Q, basis="voice_only_unidentified"), tr(Q), "Warren Pies", 0)[0] == []


def test_only_free_models_and_cap(monkeypatch):
    g = cp.Gemini("k", {"calls": 0}, 1)
    with pytest.raises(ValueError):
        g.ask("models/gemini-3.1-pro", "x", b"", {})

    class R:
        status_code, text = 429, '{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}'
    monkeypatch.setattr(cp.requests, "post", lambda *a, **k: R())
    with pytest.raises(cp.Quota):
        g.ask(cp.FREE_MODELS[0], "x", b"", {})
    with pytest.raises(cp.Quota, match="daily cap"):
        g.ask(cp.FREE_MODELS[0], "x", b"", {})


def test_quota_keeps_item_waiting(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "page_text", lambda u: "")
    monkeypatch.setattr(cp, "FEED_PATH", tmp_path / "f.json")
    monkeypatch.setattr(cp, "STATE_PATH", tmp_path / "s.json")
    monkeypatch.setattr(cp, "WEB_FEED", tmp_path / "w.json")

    class R:
        status_code, text = 200, rss()
    monkeypatch.setattr(cp.requests, "get", lambda *a, **k: R())

    def boom(*a, **k):
        raise cp.Quota("429")
    monkeypatch.setattr(cp, "process", boom)
    it = {"person": "Warren Pies", "tier": 1, "role": "core", "title": "t", "source_kind": "video_page",
          "canonical_url": "https://www.cnbc.com/video/2026/12/16/x.html", "published_at": "2026-12-16T20:27:42+00:00"}
    cp.save(tmp_path / "w.json", {"items": [it]})
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)
    f = cp.run("k", now=now)
    assert f["items"][0]["status"] == "waiting" and f["items"][0]["tries"] == 0
    monkeypatch.setattr(cp, "process", lambda *a, **k: {"status": "ready", "quotes": [1]})
    f = cp.run("k", now=now)
    assert f["items"][0]["status"] == "ready" and f["items"][0]["evidence_ready_at"]


def test_locate_pieces(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "ffmpeg", lambda *a: (tmp_path / "p.mp3").write_bytes(b"x"))
    no = {"speaks": False, "segments": []}
    seg = lambda a, b: {"speaks": True, "segments": [{"start": a, "end": b, "host_words": "Warren Pies"}]}

    class G:
        def __init__(self, *r): self.r, self.n = list(r), 0
        def ask(self, *a): self.n += 1; return self.r.pop(0)
    f = lambda g: cp.locate(g, "m", "s", 2545, "Closing Bell", "Warren Pies", "", str(tmp_path))
    g = G(no, no, no, seg("08:40", "10:25"), seg("00:00", "02:10"))
    assert f(g) == (2320, 2530) and g.n == 5
    g = G(seg("01:40", "04:00"))
    assert f(g) == (100, 240) and g.n == 1
    assert f(G(no, no, no, no, no)) is None


def test_name_must_be_in_both_transcripts():
    silent = "Joining us now is our next guest. Where do stocks go from here?"
    assert cp.verify(tr(Q, host=silent), tr(Q), "Warren Pies", 0) == ([], 1)


def test_wrong_hit_does_not_end_the_search(monkeypatch, tmp_path):
    monkeypatch.setattr(cp, "download", lambda u, p: Path(p).write_bytes(b"x"))
    monkeypatch.setattr(cp, "ffmpeg", lambda *a: Path(a[-1]).write_bytes(b"x"))
    monkeypatch.setattr(cp, "duration_of", lambda p: 2545.0)
    hits = [(200, 260), (2300, 2400)]
    monkeypatch.setattr(cp, "locate", lambda *a: hits.pop(0) if hits else None)
    replies = [tr("x", host="Hello."), tr("x", host="Hello."), tr(Q), tr(Q)]

    class G:
        def ask(self, *a): return replies.pop(0)
    it = {"person": "Warren Pies", "published_at": "2026-12-11T22:17:02+00:00"}
    r = cp.process(it, CB, G(), cp.FREE_MODELS, str(tmp_path))
    assert r["status"] == "ready" and r["clip"].startswith("37:35")


def test_server_busy_is_not_a_used_call(monkeypatch):
    class R:
        status_code, text = 503, ""
    monkeypatch.setattr(cp.requests, "post", lambda *a, **k: R())
    monkeypatch.setattr(cp.time, "sleep", lambda s: None)
    g = cp.Gemini("k", {"calls": 0}, 5)
    with pytest.raises(cp.Busy):
        g.ask(cp.FREE_MODELS[0], "x", b"", {})
    assert g.usage["calls"] == 0 and g.usage["busy"] == 3


def test_stock_sentence_kept_even_if_model_omits_it():
    talk = "The Fed is going to keep going for a while longer, I am sure. " + Q + " Housing looks soft to us in every region we track."
    a = tr(talk, quotes=["Housing looks soft to us in every region we track."])
    kept, _ = cp.verify(a, tr(talk), "Warren Pies", 0)
    assert kept[0]["text"] == Q and kept[0]["about_stocks"] and not kept[1]["about_stocks"]
    assert cp.STOCK_RE.search(cp.norm("For now, we are at benchmark weight equities."))
    assert cp.STOCK_RE.search(cp.norm("the S&P 500 makes new lows"))
