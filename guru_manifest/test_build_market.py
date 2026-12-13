from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import build_market as bm

KST = ZoneInfo("Asia/Seoul")


def k(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=KST)


def test_last_closed_weekend_and_morning():
    # Sun 12/13 11:00 KST -> Fri 12/11 is the newest closed US session
    assert bm.last_closed(k(2026, 12, 13, 11)) == date(2026, 12, 11)
    # Mon 12/14 11:00 KST = Sun 21:00 NY -> still Fri 12/11 (the timezone bug the old rule had)
    assert bm.last_closed(k(2026, 12, 14, 11)) == date(2026, 12, 11)
    # Tue 12/15 06:30 KST = Mon 16:30 NY -> Mon 12/14 closed
    assert bm.last_closed(k(2026, 12, 15, 6, 30)) == date(2026, 12, 14)
    # Tue 12/15 05:30 KST = Mon 15:30 NY -> Mon not closed yet
    assert bm.last_closed(k(2026, 12, 15, 5, 30)) == date(2026, 12, 11)


def test_holidays_skipped():
    # Sat 12/26 KST morning: 12/25 is a holiday, newest close is Thu 12/24
    assert bm.last_closed(k(2026, 12, 26, 11)) == date(2026, 12, 24)
    fwd = bm.sessions_forward(date(2026, 12, 24), 3)
    assert fwd == [date(2026, 12, 28), date(2026, 12, 29), date(2026, 12, 30)]
    assert date(2027, 1, 18) not in bm.sessions_forward(date(2027, 1, 14), 5)


def test_spx_block_math():
    start = date(2026, 11, 1)
    days = [d for d in (start + timedelta(i) for i in range(60)) if bm.is_session(d)]
    rows = [(d, 100.0 + i) for i, d in enumerate(days)]
    closed = days[-1]
    rows[-5] = (rows[-5][0], 1000.0)  # 20-day high
    b = bm.spx_block(rows, closed, "test")
    assert b["market_date"] == closed.isoformat()
    assert b["high_20d"] == 1000.0
    assert b["dd_from_20d_high_pct"] < 0
    assert b["stale"] is False
    short = bm.spx_block(rows[-10:], closed, "test")
    assert short["close"] is not None and short["chg_5d_pct"] is not None and short["high_20d"] is None


def test_build_runs():
    out = bm.build(now=k(2026, 12, 13, 8, 30), rows=[], source=None, errs=["x"])
    assert out["runs"]["report_1100"]["at_kst"].startswith("2026-12-13T11:00")
    assert out["runs"]["next_report_1100"]["at_kst"].startswith("2026-12-14T11:00")
    assert out["runs"]["next_report_1100"]["last_closed_session"] == "2026-12-11"
    assert out["sessions"]["upcoming"][0] == {"n": 1, "date": "2026-12-14"}
    assert out["spx"]["close"] is None and out["errors"] == ["x"]


def test_build_at_1040_weekday():
    # Tue 12/15 10:40 KST build: today's report is 11:00 Tue; the next report is Wed 11:00, by when Tue 12/15 has closed
    out = bm.build(now=k(2026, 12, 15, 10, 40), rows=[], source=None, errs=[])
    assert out["runs"]["report_1100"]["last_closed_session"] == "2026-12-14"
    assert out["runs"]["next_report_1100"]["at_kst"].startswith("2026-12-16T11:00")
    assert out["runs"]["next_report_1100"]["last_closed_session"] == "2026-12-15"
    # Fri 12/18 10:40 KST: next report is Sat 11:00, by when Fri 12/18 US has closed
    out = bm.build(now=k(2026, 12, 18, 10, 40), rows=[], source=None, errs=[])
    assert out["runs"]["next_report_1100"]["last_closed_session"] == "2026-12-18"


def test_pick_prefers_current_complete_source():
    closed = date(2026, 12, 11)
    days = bm.sessions_back(closed, 30)
    full = [(d, 100.0) for d in days]
    stale = full[:-1]
    assert bm.good(full, closed) and not bm.good(stale, closed) and not bm.good(full[-10:], closed)
    rows, name = bm.pick([("yf", stale), ("stooq", full)], closed)
    assert name == "stooq"
    rows, name = bm.pick([("yf", stale), ("stooq", [])], closed)
    assert name == "yf"   # best available, spx_block marks it stale
    assert bm.pick([("yf", []), ("stooq", [])], closed) == ([], None)


def test_good_needs_every_recent_session():
    closed = date(2026, 12, 11)
    days = bm.sessions_back(closed, 30)
    gap = [(d, 1.0) for d in days if d != days[-5]]   # one session missing in the middle
    assert not bm.good(gap, closed)


def test_spx_block_gap_nulls_only_affected_figures():
    closed = date(2026, 12, 11)
    days = bm.sessions_back(closed, 25)
    rows = [(d, 100.0 + i) for i, d in enumerate(days) if d != days[-6]]   # the 5-sessions-ago close is missing
    b = bm.spx_block(rows, closed, "t")
    assert b["chg_1d_pct"] is not None and b["chg_5d_pct"] is None and b["high_20d"] is None
