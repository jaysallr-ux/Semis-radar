"""List page records, text-only upgrades and warnings. Run: python guru_x/test_list_page.py"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import fetch_x as fx, grok_source as g  # noqa: E402

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
ACC = [{"person": "Cem Karsan", "handle": "jam_croissant", "tier": 1, "role": "core"}]


def pid(hours_ago: float, n: int = 0) -> str:
    ms = int((NOW - timedelta(hours=hours_ago)).timestamp() * 1000) - g.TWITTER_EPOCH_MS
    return str((ms << 22) + n)


def tw(i, text, who="jam_croissant", **kw):
    return {"id_str": i, "full_text": text, "user": {"screen_name": who, "id_str": "1"}, "entities": {}, **kw}


PHOTO = {"media": [{"type": "photo", "media_url_https": "https://pbs.twimg.com/media/a.jpg"}]}
VIDEO = {"media": [{"type": "video", "media_url_https": "https://pbs.twimg.com/v.jpg", "video_info": {
    "duration_millis": 40000, "variants": [{"content_type": "video/mp4", "url": "https://video.twimg.com/hi.mp4", "bitrate": 9},
                                           {"content_type": "video/mp4", "url": "https://video.twimg.com/lo.mp4", "bitrate": 1}]}}]}


OEMBED: dict[str, str] = {}


def client(tweets, list_status=200):
    page = '<script id="__NEXT_DATA__" type="application/json">%s</script>' % json.dumps(
        {"props": {"pageProps": {"timeline": {"entries": [{"content": {"tweet": t}} for t in tweets]}}}})

    def get(url, params):
        if "timeline-list" in url:
            return list_status, {"raw": page}
        if "tweet-result" in url:
            return 403, {"raw": ""}
        i = params["url"].rsplit("/", 1)[1]
        return 200, {"html": f"<p>{OEMBED.get(i, 'oembed ' + i)}</p>", "author_url": "https://twitter.com/jam_croissant"}
    return g.GrokOembed(None, http_get=get)


def run(tweets, known=(), text_only=(), inbox=None, **kw):
    return g.collect(client(tweets, **kw), {"x_list_id": "9"}, ACC, NOW, set(known), inbox_ids=inbox, text_only_ids=set(text_only))


def test_photo_video_quote():
    a, b, c, q = pid(1), pid(2), pid(3), pid(50)
    r = {x["id"]: x for x in run([tw(a, "👂", extended_entities=PHOTO), tw(b, "clip", extended_entities=VIDEO),
                                  tw(c, "this", quoted_status=tw(q, "S&amp;P view", who="other", extended_entities=PHOTO))])["records"]}
    assert r[a]["has_media"] and r[a]["media"] == [{"kind": "photo", "url": "https://pbs.twimg.com/media/a.jpg"}]
    assert r[b]["videos"] == [{"mp4": "https://video.twimg.com/lo.mp4", "duration_ms": 40000}]
    assert r[c]["quoted_post"]["author"] == "other" and r[c]["quoted_post"]["text"] == "S&P view" and r[c]["quoted_post"]["media"]
    assert all(x["verification"] == "syndication" and x["verified_via"] == "list_page" for x in r.values())
    assert all(fx.parse_ts(x["created_at"]) <= NOW for x in r.values())


def test_repost_and_stranger_skipped():
    out = run([tw(pid(1), "RT", retweeted_status={"id_str": "1"}), tw(pid(2), "hi", who="stranger")])
    assert out["records"] == []


def test_off_list_uses_oembed_and_broken_shape_survives():
    i, b = pid(1), pid(2)
    r = {x["id"]: x for x in run([tw(b, "x", extended_entities={"media": ["bad"]}, quoted_status="bad")], inbox={i: "jam_croissant"})["records"]}
    assert r[i]["verification"] == "oembed" and b in r


def test_upgrade_only_text_only_posts():
    a, b = pid(1), pid(2)
    out = run([tw(a, "new", extended_entities=PHOTO), tw(b, "new")], known=[a, b], text_only=[a])
    assert [x["id"] for x in out["records"]] == [a] and out["stats"]["upgraded_from_list"] == 1


def test_cut_marker():
    long = "a" * 250
    assert g.looks_cut(long + "… https://t.co/x pic.twitter.com/y") and g.looks_cut(long + "…")
    assert not g.looks_cut("Hmm…") and not g.looks_cut(long) and not g.looks_cut(long + " https://t.co/x")


def test_unmarked_cut_on_list_page():
    a, b, c, q = pid(1), pid(2), pid(3), pid(9)
    body = "a" * 270
    OEMBED.update({a: body + "… https://t.co/x", b: body})
    r = {x["id"]: x for x in run([tw(a, body + " https://t.co/z"), tw(b, body), tw(c, "hi", quoted_status=tw(q, body, who="o"))])["records"]}
    assert r[a]["possibly_truncated"] is True and r[b]["possibly_truncated"] is False and r[c]["possibly_truncated"] is False
    assert r[c]["quoted_post"]["possibly_truncated"] is True


def codes(stats, st="syndication fail, oembed ok", posts=()):
    return [w["code"] for w in fx.collection_warnings(stats, st, list(posts), NOW)]


def test_warnings():
    ok = {"list": "ok (60 entries)", "list_posts": 50, "list_with_media_or_quote": 20}
    assert codes(ok) == []
    assert codes({"list": "blocked_403"}) == ["list_blocked"]
    assert codes({**ok, "list_with_media_or_quote": 0}) == ["list_changed"]
    assert codes(ok, "syndication fail, oembed fail: 응답 없음") == ["oembed_blocked"]
    p = {"created_at": g.snowflake_time(pid(1)), "role": "core", "verification": "oembed", "possibly_truncated": True}
    assert codes(ok, posts=[p]) == ["text_only", "truncated"]
    assert codes(ok, posts=[{**p, "role": "observer"}]) == []


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
