"""Source checks and the one GitHub issue. Run: python guru_x/test_health.py"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from guru_x import fx_fill, health as h  # noqa: E402

NOW = datetime(2026, 12, 29, 12, 0, tzinfo=timezone.utc)
ago = lambda **k: (NOW - timedelta(**k)).isoformat()  # noqa: E731
GOOD = {"list": "ok (70 entries)", "list_posts": 22, "list_with_media_or_quote": 14, "list_newest": ago(hours=2)}
INBOX = {"latest_collected_at": ago(hours=3)}


def bad(stats=GOOD, st="syndication fail, oembed ok", fx=True, inbox=INBOX, prev=None):
    r = h.check(stats, st, fx, inbox, prev, NOW)
    return r, sorted(k for k, v in r.items() if v["alert"])


def test_each_source():
    assert bad()[1] == []
    assert bad({"list": "blocked_403"})[1] == ["list"]
    assert bad({"list": "empty (list private?)"})[1] == ["list"]
    assert bad({**GOOD, "list_with_media_or_quote": 0})[1] == ["list"]
    assert bad({**GOOD, "list_newest": ago(hours=60)})[1] == ["list"]
    assert bad(st="syndication fail, oembed fail: 응답 없음")[1] == ["oembed"]
    assert bad(inbox={"latest_collected_at": ago(hours=40)})[1] == ["inbox"] and bad(inbox={})[1] == ["inbox"]


def test_fx_needs_two_runs_and_since_is_kept():
    r1, a1 = bad(fx=False)
    assert a1 == [] and r1["fx"]["fails"] == 1 and h.warnings(r1)
    r1["fx"]["since"] = "first"
    r2, a2 = bad(fx=False, prev=r1)
    assert a2 == ["fx"] and r2["fx"]["since"] == "first"
    assert bad(prev=r2)[0]["fx"]["fails"] == 0


class Hub:
    def __init__(self): self.issues, self.log = [], []

    def __call__(self, m, path, **d):
        self.log.append((m, path))
        if m == "GET":
            return [i for i in self.issues if i["state"] == "open"]
        if m == "POST" and path == "/issues":
            self.issues.append({**d, "number": 1, "state": "open", "user": {"type": "Bot"}})
        if m == "PATCH":
            self.issues[0].update(d)
        return {}


def test_issue_life():
    hub, go = Hub(), lambda r, **k: h.sync(r, hub, "owner", NOW + timedelta(**k))
    ok, down = bad()[0], bad({"list": "blocked_403"})[0]
    both = bad({"list": "blocked_403"}, "oembed fail")[0]
    assert go(ok) == "nothing to report" and not hub.issues
    assert go(down) == "opened: list" and hub.issues[0]["assignees"] == ["owner"] and "blocked_403" in hub.issues[0]["body"]
    assert go(down, hours=12) == "already reported"
    assert go(both, hours=24) == "updated: list,oembed"
    assert go(both, hours=36) == "already reported" and go(both, days=5) == "updated: list,oembed"
    assert go(bad(fx=False)[0], days=5) == "nothing to report" and hub.issues[0]["state"] == "open"
    assert go(ok, days=6) == "closed" and hub.issues[0]["state"] == "closed"


def test_duplicates_are_closed():
    hub = Hub()
    hub.issues = [{"title": h.TITLE, "body": f"x {h.MARK}list|{NOW.isoformat()} -->", "number": n, "state": "open", "user": {"type": "Bot"}} for n in (2, 1)]
    assert h.sync(bad({"list": "blocked_403"})[0], hub, "owner", NOW) == "already reported"
    assert [x for x in hub.log if x[0] == "PATCH"] == [("PATCH", "/issues/1")]


def test_someone_elses_issue_is_left_alone():
    hub = Hub()
    hub.issues = [{"title": h.TITLE, "body": h.MARK, "number": 9, "state": "open", "user": {"type": "User"}}]
    assert h.sync(bad()[0], hub, "owner", NOW) == "nothing to report" and hub.log == [("GET", "/issues")]


def test_fx_alive():
    good = {"status": {"id": "5", "text": "t", "author": {"screen_name": "A"}}}
    assert fx_fill.alive("5", "a", get=lambda u: (200, good), sleep=lambda s: None)
    for r in ((500, {}), (200, {"status": {"id": "6", "text": "t", "author": {"screen_name": "A"}}}), (200, {})):
        assert not fx_fill.alive("5", "a", get=lambda u, r=r: r, sleep=lambda s: None)


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
