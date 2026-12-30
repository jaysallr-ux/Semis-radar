import json
import random
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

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


CLOSED = date(2026, 12, 28)


def year(n=bm.HISTORY + 40, closed=CLOSED):
    return [(d, 5000.0 + i) for i, d in enumerate(bm.sessions_back(closed, n))]


def test_history_window_order_and_values():
    rows = year()
    h = bm.history_block(rows[::-1], CLOSED, "t")          # source order does not matter
    days = [date.fromisoformat(d) for d in h["closes"]]
    assert days == bm.sessions_back(CLOSED, 252) and len(set(days)) == 252
    assert h["count"] == 252 and h["missing"] == [] and h["source"] == "t"
    assert (h["first"], h["last"]) == (days[0].isoformat(), "2026-12-28")
    assert h["closes"] == {d.isoformat(): c for d, c in rows[-252:]}


def test_history_never_contains_a_future_or_unfinished_session():
    rows = year() + [(date(2026, 12, 29), 9999.0), (date(2027, 1, 4), 9999.0)]
    h = bm.history_block(rows, CLOSED, "t")
    assert max(h["closes"]) == "2026-12-28" and 9999.0 not in h["closes"].values()
    assert h == bm.history_block(year(), CLOSED, "t")
    # 05:30 KST: New York is still trading, so that day's price is not a close
    out = bm.build(now=k(2026, 12, 29, 5, 30), rows=year(), source="t", errs=[])
    assert out["sessions"]["last_completed"] == max(out["spx_history"]["closes"]) == "2026-12-24"


def test_history_lists_gaps_and_does_not_fill_them():
    rows = year()
    gone = {rows[-1][0], rows[-30][0], rows[-252][0]}
    h = bm.history_block([r for r in rows if r[0] not in gone], CLOSED, "t")
    assert h["missing"] == sorted(d.isoformat() for d in gone) and h["count"] == 249
    assert not set(h["missing"]) & set(h["closes"])
    short = bm.history_block(rows[-60:], CLOSED, "t")
    assert short["count"] == 60 and len(short["missing"]) == 192
    empty = bm.history_block([], CLOSED, None)
    assert empty["count"] == 0 and len(empty["missing"]) == 252 and empty["closes"] == {}


def test_history_duplicates_bad_values_and_non_sessions():
    rows = year()
    same, differ, nan, zero, neg = (rows[-i][0] for i in (2, 3, 4, 5, 6))
    rows = [(d, {nan: float("nan"), zero: 0.0, neg: -1.0}.get(d, c)) for d, c in rows]
    rows += [(same, dict(rows)[same]), (differ, 1.0)]
    rows += [(date(2026, 12, 25), 1.0), (date(2026, 12, 26), 1.0)]    # holiday, Saturday
    h = bm.history_block(rows, CLOSED, "t")
    assert same.isoformat() in h["closes"], "an identical duplicate is harmless"
    assert h["missing"] == sorted(d.isoformat() for d in (differ, nan, zero, neg))
    assert "2026-12-25" not in h["closes"] and "2026-12-26" not in h["closes"]


def test_history_is_the_only_change_to_the_file():
    rows = year()
    out = bm.build(now=k(2026, 12, 29, 10, 40), rows=rows, source="t", errs=[])
    assert list(out) == ["generated_at", "spx", "errors", "sessions", "runs", "spx_history"]
    assert out["spx"] == bm.spx_block(rows[-60:], CLOSED, "t"), "a longer download does not change the figures"
    assert list(out["spx"]) == ["market_date", "close", "chg_1d_pct", "chg_5d_pct", "high_20d", "dd_from_20d_high_pct",
                                "source", "stale"]
    assert len(out["sessions"]["recent"]) == 25 and len(out["sessions"]["upcoming"]) == 40
    assert out["spx_history"]["closes"][out["spx"]["market_date"]] == out["spx"]["close"]


def test_calendar_covers_the_whole_history_window():
    first = bm.sessions_back(date(2026, 1, 5), bm.HISTORY)[0]
    assert first.year == 2025 and not bm.is_session(date(2025, 12, 25)) and not bm.is_session(date(2025, 1, 9))


NOW = k(2026, 12, 29, 10, 40)      # newest finished session = CLOSED


def file_for(rows, now=NOW):
    """build() as it is written to disk; NaN and Infinity are not valid JSON and would break the reader."""
    out = bm.build(now=now, rows=rows, source="t", errs=[])
    return json.loads(json.dumps(out, allow_nan=False))


def agree(out):
    """The figures and the history must come from the same closes."""
    spx, closes = out["spx"], out["spx_history"]["closes"]
    if spx["close"] is None:
        return
    assert spx["market_date"] == max(closes) and spx["close"] == closes[spx["market_date"]]
    s = [d.isoformat() for d in bm.sessions_back(date.fromisoformat(spx["market_date"]), 21)]
    for key, back in (("chg_1d_pct", s[-2]), ("chg_5d_pct", s[-6])):
        assert (spx[key] is None) == (back not in closes), key
        if spx[key] is not None:
            assert abs(spx[key] - (spx["close"] / closes[back] - 1) * 100) < 0.02
    full = all(d in closes for d in s[-20:])
    assert (spx["high_20d"] is not None) == full
    if full:
        assert spx["high_20d"] == max(closes[d] for d in s[-20:])


BAD = [0.0, -1.0, float("nan"), float("inf"), float("-inf")]


@pytest.mark.parametrize("bad", BAD)
def test_build_bad_previous_close_gives_null_not_a_crash(bad):
    rows = year()
    rows[-2] = (rows[-2][0], bad)
    out = file_for(rows)
    assert out["spx"]["close"] == rows[-1][1] and out["spx"]["chg_1d_pct"] is None and out["spx"]["high_20d"] is None
    assert out["spx"]["chg_5d_pct"] is not None
    assert out["spx_history"]["missing"] == [rows[-2][0].isoformat()]
    agree(out)


@pytest.mark.parametrize("bad", BAD)
def test_build_bad_last_close_falls_back_to_the_day_before_as_stale(bad):
    rows = year()
    rows[-1] = (rows[-1][0], bad)
    out = file_for(rows)
    assert out["spx"]["market_date"] == rows[-2][0].isoformat() and out["spx"]["stale"] is True
    assert out["spx_history"]["missing"] == [CLOSED.isoformat()]
    agree(out)


def test_build_conflicting_closes_are_used_nowhere():
    rows = year()
    for i in (1, 6, 10):                                     # today, 5 sessions ago, inside the 20-day high
        out = file_for(rows + [(rows[-i][0], 9999.0)])
        assert out == file_for([(rows[-i][0], 9999.0)] + rows), "the order of the two values does not matter"
        assert 9999.0 not in out["spx"].values() and rows[-i][0].isoformat() in out["spx_history"]["missing"]
        agree(out)
    assert file_for(rows + rows) == file_for(rows), "identical duplicates are harmless"


def test_build_ignores_holidays_weekends_and_the_future():
    extra = [(date(2026, 12, 25), 9999.0), (date(2026, 12, 26), 9999.0), (date(2026, 12, 29), 9999.0)]
    assert file_for(year() + extra) == file_for(year())
    # Saturday 12/26: the newest calendar day is a holiday, the newest close is still Thursday 12/24
    rows = year(closed=date(2026, 12, 24)) + extra[:2]
    out = file_for(rows, now=k(2026, 12, 26, 10, 40))
    assert out["spx"]["market_date"] == "2026-12-24" and out["spx"]["close"] == rows[-3][1]


def test_build_random_damage_never_crashes_or_disagrees():
    rng = random.Random(32)
    for _ in range(300):
        rows = year()
        for _ in range(rng.randint(1, 12)):
            i = rng.randrange(len(rows) - 25, len(rows)) if rng.random() < 0.7 else rng.randrange(len(rows))
            d = rows[i][0]
            kind = rng.randrange(4)
            if kind == 0:
                rows[i] = (d, rng.choice(BAD))
            elif kind == 1:
                rows.append((d, rng.uniform(1, 9999)))
            elif kind == 2:
                rows.pop(i)
            else:
                rows.append((d + timedelta(days=rng.randint(1, 400)), 9999.0))
        rng.shuffle(rows)
        agree(file_for(rows))


def test_old_closes_are_stale_up_to_60_sessions_and_absent_after_that():
    days = bm.sessions_back(CLOSED, bm.HISTORY)
    at = lambda n: file_for([(d, 100.0) for d in days if d <= days[-n]])     # newest close = n-th session from the end
    assert at(1)["spx"]["stale"] is False
    assert at(2)["spx"]["stale"] is True and at(60)["spx"]["close"] == 100.0 and at(60)["spx"]["stale"] is True
    gone = at(61)
    assert all(v is None for key, v in gone["spx"].items() if key != "source")
    assert gone["spx_history"]["count"] == bm.HISTORY - 60, "the history still shows what it has"


def test_damaged_source_loses_to_a_complete_one():
    rows = year()
    broken = [(d, 0.0) if d == rows[-3][0] else (d, c) for d, c in rows]
    assert not bm.good(broken, CLOSED) and bm.pick([("a", broken), ("b", rows)], CLOSED)[1] == "b"
    assert bm.pick([("a", [(CLOSED, float("nan"))]), ("b", rows[:-1])], CLOSED)[1] == "b"
    assert bm.pick([("a", [(CLOSED, 0.0)]), ("b", [])], CLOSED) == ([], None)
