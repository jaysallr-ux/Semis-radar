"""Build guru_manifest/data/market.json: SPX figures and the US trading-session calendar, computed in code so the
report writer never counts sessions or searches the web for closes.

Fields
  spx: market_date (last US session close), close, chg_1d_pct, chg_5d_pct, high_20d (highest close of the last
       20 sessions incl. today), dd_from_20d_high_pct, source. null values mean the fetch failed. A close older than
       the last session is shown with stale=true; one older than the last 60 sessions (about 3 months) is not shown.
  sessions: last_completed (US date of the newest finished session at generated_at), recent (last 25 finished
       sessions, newest last) and upcoming (next 40 sessions, index 1 = the next session to trade).
  runs: report_1100 = the 11:00 KST report this file is built for (the first 11:00 after generated_at; the file is
       built at 10:40), next_report_1100 = the 11:00 report after that. Each has last_closed_session, the newest US
       session closed by then.
  spx_history: closes of the last 252 finished sessions as {US date: close}, oldest first. missing lists every session of
       that window without a usable close; it is never filled, estimated or taken from another source.
An expiry is the session N sessions after the source date in recent+upcoming; a stance is expired once
sessions.last_completed >= expiry. "Expires before the next report" means expiry <= runs.next_report_1100.last_closed_session.

Usage: python guru_manifest/build_market.py
"""
from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
OUT = REPO / "guru_manifest" / "data" / "market.json"
KST = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")
CLOSE = time(16, 0)
HISTORY = 252
MAX_AGE = 60    # sessions: an older newest close is treated as no close at all

# NYSE full-day holidays. Extend each December.
HOLIDAYS = {
    date(2025, 1, 1), date(2025, 1, 9), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18), date(2025, 5, 26),
    date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25), date(2026, 6, 19),
    date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31), date(2027, 6, 18),
    date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
}


def is_session(d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS


def last_closed(at: datetime) -> date:
    """Newest US session whose 16:00 New York close is at or before `at`."""
    ny = at.astimezone(NY)
    d = ny.date() if ny.time() >= CLOSE else ny.date() - timedelta(days=1)
    while not is_session(d):
        d -= timedelta(days=1)
    return d


def sessions_back(end: date, n: int) -> list[date]:
    out, d = [], end
    while len(out) < n:
        if is_session(d):
            out.append(d)
        d -= timedelta(days=1)
    return out[::-1]


def sessions_forward(after: date, n: int) -> list[date]:
    out, d = [], after + timedelta(days=1)
    while len(out) < n:
        if is_session(d):
            out.append(d)
        d += timedelta(days=1)
    return out


def next_run(now_kst: datetime, hour: int) -> datetime:
    t = now_kst.replace(hour=hour, minute=0, second=0, microsecond=0)
    return t if t > now_kst else t + timedelta(days=1)


def _yfinance(errs: list[str]) -> list[tuple[date, float]]:
    try:
        import yfinance as yf
        df = yf.download("^GSPC", period="2y", auto_adjust=False, progress=False, threads=False)
        if df is not None and not df.empty:
            col = df["Close"]
            if hasattr(col, "columns"):
                col = col.iloc[:, 0]
            return [(i.date(), float(v)) for i, v in col.dropna().items()]
        errs.append("yfinance: empty")
    except Exception as e:  # noqa: BLE001
        errs.append(f"yfinance: {str(e)[:150]}")
    return []


def _stooq(errs: list[str]) -> list[tuple[date, float]]:
    try:
        import csv
        import io
        import requests
        r = requests.get("https://stooq.com/q/d/l/", params={"s": "^spx", "i": "d"}, timeout=20)
        rows = [(date.fromisoformat(x["Date"]), float(x["Close"])) for x in csv.DictReader(io.StringIO(r.text))
                if x.get("Close") not in (None, "", "null")]
        if rows:
            return rows[-400:]
        errs.append("stooq: empty")
    except Exception as e:  # noqa: BLE001
        errs.append(f"stooq: {str(e)[:150]}")
    return []


def clean(rows: list[tuple[date, float]], closed: date) -> dict[date, float]:
    """The one filter behind every SPX figure and the history. Left out: dates after `closed`, days without a session,
    values that are not finite and positive, and days for which the source gives two different closes."""
    seen: dict[date, dict[float, float]] = {}
    for d, c in rows:
        if d <= closed and is_session(d) and math.isfinite(c) and c > 0:
            seen.setdefault(d, {}).setdefault(round(c, 2), c)
    return {d: next(iter(v.values())) for d, v in sorted(seen.items()) if len(v) == 1}


def good(rows: list[tuple[date, float]], closed: date) -> bool:
    """At least 21 usable sessions up to `closed` and the newest one is `closed` itself."""
    have = clean(rows, closed)
    return all(d in have for d in sessions_back(closed, 21))   # the last 21 sessions, each present


def pick(sources: list[tuple[str, list[tuple[date, float]]]], closed: date):
    """First source that is complete and current; otherwise the one with the newest usable date."""
    for name, rows in sources:
        if good(rows, closed):
            return rows, name
    usable = [(max(px), name, rows) for name, rows in sources if (px := clean(rows, closed))]
    if not usable:
        return [], None
    _, name, rows = max(usable, key=lambda u: u[0])
    return rows, name


def fetch_spx(closed: date) -> tuple[list[tuple[date, float]], str | None, list[str]]:
    errs: list[str] = []
    yf_rows = _yfinance(errs)
    if good(yf_rows, closed):
        return yf_rows, "yfinance ^GSPC", errs
    if yf_rows:
        errs.append("yfinance: incomplete or not current, trying stooq")
    rows, name = pick([("yfinance ^GSPC", yf_rows), ("stooq ^spx", _stooq(errs))], closed)
    return rows, name, errs


def spx_block(rows: list[tuple[date, float]], closed: date, source: str | None) -> dict:
    """Each figure only when every session it needs is present (calendar from sessions_back); otherwise null."""
    px = clean(rows, closed)
    blank = {"market_date": None, "close": None, "chg_1d_pct": None, "chg_5d_pct": None, "high_20d": None,
             "dd_from_20d_high_pct": None, "source": source, "stale": None}
    if not px or max(px) < sessions_back(closed, MAX_AGE)[0]:
        return blank
    md = max(px)
    s = sessions_back(md, 21)            # s[-1] == md
    last = px[md]
    out = {**blank, "market_date": md.isoformat(), "close": round(last, 2), "stale": md != closed}
    if s[-2] in px:
        out["chg_1d_pct"] = round((last / px[s[-2]] - 1) * 100, 2)
    if s[-6] in px:
        out["chg_5d_pct"] = round((last / px[s[-6]] - 1) * 100, 2)
    if all(d in px for d in s[-20:]):
        hi = max(px[d] for d in s[-20:])
        out["high_20d"], out["dd_from_20d_high_pct"] = round(hi, 2), round((last / hi - 1) * 100, 2)
    return out


def history_block(rows: list[tuple[date, float]], closed: date, source: str | None) -> dict:
    """Closes of the last HISTORY sessions up to `closed`; a session without a usable close is listed in missing."""
    px, window = clean(rows, closed), sessions_back(closed, HISTORY)
    closes = {d.isoformat(): round(px[d], 2) for d in window if d in px}
    return {"source": source, "sessions": HISTORY, "first": window[0].isoformat(), "last": window[-1].isoformat(),
            "count": len(closes), "missing": [d.isoformat() for d in window if d not in px], "closes": closes}


def build(now: datetime | None = None, rows=None, source=None, errs=None) -> dict:
    now = (now or datetime.now(KST)).astimezone(KST)
    closed = last_closed(now)
    if rows is None:
        rows, source, errs = fetch_spx(closed)
    report = next_run(now, 11)
    runs = {}
    for key, t in (("report_1100", report), ("next_report_1100", report + timedelta(days=1))):
        runs[key] = {"at_kst": t.isoformat(timespec="minutes"), "last_closed_session": last_closed(t).isoformat()}
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "spx": spx_block(rows, closed, source),
        "errors": errs or [],
        "sessions": {"last_completed": closed.isoformat(),
                     "recent": [d.isoformat() for d in sessions_back(closed, 25)],
                     "upcoming": [{"n": i + 1, "date": d.isoformat()} for i, d in enumerate(sessions_forward(closed, 40))]},
        "runs": runs,
        "spx_history": history_block(rows, closed, source),
    }


def main() -> int:
    out = build()
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("generated_at", "spx", "errors")}, ensure_ascii=False))
    print("spx_history:", {k: v for k, v in out["spx_history"].items() if k != "closes"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
