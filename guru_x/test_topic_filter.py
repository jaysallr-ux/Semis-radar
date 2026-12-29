"""What the topic filter may and may not drop. Run: python guru_x/test_topic_filter.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import person_index as pi  # noqa: E402
from guru_x import topic_filter as t  # noqa: E402


def p(text, **kw):
    return {"handle": "jam_croissant", "text": text, "verification": "syndication", **kw}


def said(who, text):
    return {"author": who, "text": text, "available": True}


def test_dropped():
    assert t.reason(p("@x China bots 🤖 out in full force.", reply_context=[said("x", "why are you so rude")]))
    assert t.reason(p("🎯", quoted_post={"text": "He was always a Democrat at heart"}))
    assert t.reason(p("Live in 10 minutes on @tastyliveshow 🍒🥐 https://t.co/a")) == "방송 예고"
    assert t.reason(p("Catch me LIVE today at 1pm CT with the Fed in focus. Looking forward!")) == "방송 예고"


def test_kept_when_market_content_is_anywhere():
    for q in (p("Mid-January is when I see\nThose fresh flows fade away."), p("Greetings from London 🇬🇧… 🐻⬇️"),
              p("👇", quoted_post={"text": "He told you when to buy… he's now telling you when to sell…"}),
              p("👂", quoted_post={"text": "Druckenmiller is out of the stock"}),
              p("🎯", reply_context=[said("a", "The Fed is trapped")]),
              p("look", media=[{"url": "u"}], media_summary={"status": "ready", "images": [{"what_it_shows": "A line chart of the S&P 500"}]}),
              p("Live in 10 minutes. I think we go lower into February"),
              p("ICYMI - I joined CNBC today to explain why this hike is a policy mistake")):
        assert t.reason(q) is None, q["text"]


def test_kept_when_something_is_unknown():
    for q in (p("👂 https://t.co/a", verification="oembed"), p("Words that go on", possibly_truncated=True),
              p("👀", media=[{"url": "u"}]), p("clip of me talking to friends today", videos=[{"mp4": "u"}]),
              p("yes", reply_context=[{"author": "a", "available": False}]), p("https://t.co/a"),
              p("👀", quoted_post_id="1")):
        assert t.reason(q) is None, q


def test_announcement_waits_for_its_image_and_text():
    say = "Live in 10 minutes on the show https://t.co/a"
    img = [{"url": "u"}]
    seen = lambda what: {"status": "ready", "images": [{"what_it_shows": what}]}  # noqa: E731
    assert t.reason(p(say, media=img)) is None
    assert t.reason(p(say, media=img, media_summary=seen("Two men at a desk"))) == "방송 예고"
    assert t.reason(p(say, media=img, media_summary=seen("A slide: S&P 500 to 6,200"))) is None
    assert t.reason(p(say, possibly_truncated=True)) is None
    assert t.reason(p(say, possibly_truncated=True, full_text=say + " I expect a crash", full_text_complete=True)) is None


def test_only_opted_in_accounts():
    a, b = p("Happy birthday to my friend"), {**p("Happy birthday to my friend"), "handle": "dampedspring"}
    assert t.mark([a, b], [{"handle": "jam_croissant", "topic_filter": True}, {"handle": "dampedspring"}]) == 1
    assert pi.x_noise(a) and not pi.x_noise(b)
    assert t.mark([a], [{"handle": "jam_croissant"}]) == 0 and "off_topic" not in a


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
