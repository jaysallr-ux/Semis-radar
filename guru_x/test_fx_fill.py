"""FxTwitter helper: matching, filling, falling back. Run: python guru_x/test_fx_fill.py"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import fx_fill as fx, grok_source as g  # noqa: E402

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
LONG = "Stocks look heavy into January. " * 9


def pid(h):
    return str((int((NOW - timedelta(hours=h)).timestamp() * 1000) - g.TWITTER_EPOCH_MS) << 22)


def post(h=1, text="hi", **kw):
    i = pid(h)
    return {"id": i, "handle": "WarrenPies", "role": "core", "created_at": g.snowflake_time(i), "text": text,
            "verification": "oembed", "possibly_truncated": False, **kw}


def ans(p, text, who="WarrenPies", **kw):
    return {"id": p["id"], "author": {"screen_name": who}, "text": text, "media": {}, **kw}


class Client:
    list_tweets: dict = {}

    def oembed(self, i, who):
        return {"author_url": f"https://twitter.com/{who}", "html": f"<p>words of {who}</p>"}


def run(posts, answers, **cfg):
    calls = []

    def get(url):
        calls.append(url)
        a = answers.get(url.rsplit("/", 1)[1], (500, {}))
        return a if isinstance(a, tuple) else (200, {"status": a})
    return fx.fill(posts, Client(), NOW, cfg, get=get, sleep=lambda s: None), calls


def test_long_post():
    p = post(text=LONG[:270] + "… https://t.co/x", possibly_truncated=True)
    st, _ = run([p], {p["id"]: ans(p, LONG + "Lower lows. https://example.com/a")})
    assert p["full_text"].startswith(LONG) and p["text"].startswith(LONG[:270]) and p["full_text_source"] == "fxtwitter"
    assert st["full_text"] == 1 and p["verification"] == "oembed"


def test_wrong_text_author_or_id_is_dropped():
    for bad in ({"text": "Something else entirely"}, {"author": {"screen_name": "someone"}}, {"id": "1"}):
        p = post(text=LONG[:270] + "…", possibly_truncated=True)
        before = dict(p)
        st, _ = run([p], {p["id"]: {**ans(p, LONG + "x"), **bad}})
        assert st["mismatch"] == 1 and {k: v for k, v in p.items() if k != "fx"} == before


def test_post_without_words_is_never_taken_on_trust():
    p = post(text="👂 https://t.co/a")
    st, _ = run([p], {p["id"]: ans(p, "Sell everything tomorrow", media={"all": [{"type": "photo", "url": "https://pbs.twimg.com/a.jpg"}]})})
    assert st["mismatch"] == 1 and "media" not in p
    p = post(text="👂 https://t.co/a")
    assert run([p], {p["id"]: ans(p, "👂")})[0]["filled"] == 1


def test_whole_post_must_be_equal():
    p = post(text="yes")
    assert run([p], {p["id"]: ans(p, "yesterday was the top")})[0]["mismatch"] == 1


def test_complete_flag_and_time():
    for tail, whole in (("Lower lows.", True), ("and the market" + "…", False), ("a" * fx.MAX_TEXT, False)):
        p = post(text=LONG[:270] + "…", possibly_truncated=True)
        run([p], {p["id"]: ans(p, LONG + tail)})
        assert p["full_text_complete"] is whole and len(p["full_text"]) <= fx.MAX_TEXT and p["full_text_at"] == NOW.isoformat()


def test_authors_own_ellipsis_and_old_flag():
    p = post(text=LONG[:270] + "… pic.twitter.com/a", possibly_truncated=False)
    run([p], {p["id"]: ans(p, LONG * 3 + "Not engagement farming…")})
    assert p["possibly_truncated"] is True and p["full_text_complete"] is True


def test_only_a_link_was_cut():
    p = post(text=LONG + "…", possibly_truncated=True)
    run([p], {p["id"]: ans(p, LONG + "https://example.com/book")})
    assert p["possibly_truncated"] is False and "full_text" not in p


def test_reply_words_come_from_x():
    p = post(text="Yes, short")
    run([p], {p["id"]: ans(p, "@friend Yes, short", replying_to={"screen_name": "friend", "status": pid(2)})})
    assert p["is_reply_to_other"] and p["reply_context"][0]["text"] == "words of friend" and "full_text" not in p


def test_quote_and_media_hosts():
    p = post(text="👀 pic.twitter.com/a")
    media = {"all": [{"type": "photo", "url": "https://pbs.twimg.com/media/a.jpg?name=orig"}, {"type": "photo", "url": "https://evil.example/a.jpg"},
                     {"type": "photo", "url": "https://x.twimg.com.evil.example/a.jpg"},
                     {"type": "video", "thumbnail_url": "https://pbs.twimg.com/v.jpg", "duration": 40.5,
                      "formats": [{"container": "mp4", "bitrate": 9, "url": "https://video.twimg.com/h.mp4"}, {"container": "mp4", "bitrate": 1, "url": "https://video.twimg.com/l.mp4"}]}]}
    run([p], {p["id"]: ans(p, "👀", media=media, quote={"id": pid(5), "author": {"screen_name": "desk"}, "text": "fake words", "media": {}})})
    assert [m["url"] for m in p["media"]] == ["https://pbs.twimg.com/media/a.jpg", "https://pbs.twimg.com/v.jpg"]
    assert p["videos"] == [{"mp4": "https://video.twimg.com/l.mp4", "duration_ms": 40500}]
    assert p["quoted_post"]["text"] == "words of desk"


def test_down_stops_after_three_and_changes_nothing():
    ps = [post(h, text=f"post {h}") for h in range(1, 7)]
    st, calls = run(ps, {})
    assert st["status"] == "down" and len(calls) == 3 and st["pending"] == 3 and all("media" not in p for p in ps)


def test_only_t1_recent_and_partial():
    skip = [post(1, role="observer"), post(100), post(2, verification="syndication"), post(3, fx={"status": "ok"}), post(4, fx={"status": "error", "tries": 3})]
    st, calls = run(skip, {})
    assert not calls and st["asked"] == 0
    assert run([post(1)], {}, enabled=False)[0]["status"] == "off"


def test_list_post_keeps_its_own_fields():
    p = post(text=LONG[:270], verification="syndication", possibly_truncated=True, media=[{"kind": "photo", "url": "u"}])
    run([p], {p["id"]: ans(p, LONG + "more")})
    assert p["full_text"] and p["media"] == [{"kind": "photo", "url": "u"}] and "is_reply_to_other" not in p


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
