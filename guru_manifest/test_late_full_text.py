"""A post whose whole text arrived later comes back once. Run: python guru_manifest/test_late_full_text.py"""
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_manifest as b  # noqa: E402

D = lambda s: datetime.fromisoformat(s + "+09:00")  # noqa: E731
LO, HI, NEXT = D("2026-12-29T10:15:00"), D("2026-12-30T10:15:00"), D("2026-12-31T10:15:00")


def post(at, seen, full=None, **kw):
    p = {"person": "Darius Dale", "created_at": at + "+09:00", "first_seen_at": seen + "+09:00", "url": "u", "text": "Stocks look heavy", **kw}
    return {**p, "full_text": "Stocks look heavy. More", "full_text_at": full + "+09:00"} if full else p


def got(p, lo=LO, hi=HI):
    return b.x_records({"posts": [p]}, lo, hi)[0]


if __name__ == "__main__":
    late = post("2026-12-28T09:00:00", "2026-12-28T21:15:00", "2026-12-29T21:15:00")
    r = got(late)
    assert len(r) == 1 and r[0]["late_full_text"] and r[0]["at"].startswith("2026-12-28") and not r[0]["late_found"]
    assert got(late, HI, NEXT) == [], "only once"
    assert got(post("2026-12-28T09:00:00", "2026-12-28T21:15:00")) == [], "nothing new, not repeated"
    new = got(post("2026-12-29T20:00:00", "2026-12-29T21:15:00", "2026-12-29T21:15:00"))
    assert len(new) == 1 and not new[0]["late_full_text"], "a new post read whole at once is an ordinary record"
    found = got(post("2026-12-28T09:00:00", "2026-12-29T21:15:00", "2026-12-29T21:15:00"))
    assert len(found) == 1 and found[0]["late_found"] and not found[0]["late_full_text"]
    two = b.bundle_replies(got({**late, "is_reply_to_other": True}) + got({**late, "is_reply_to_other": True}))
    assert len(two) == 1 and all(i["late_full_text"] for i in two[0]["items"])
    print("ok late full text")
