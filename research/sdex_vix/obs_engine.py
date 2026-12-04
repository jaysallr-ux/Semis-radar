from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo
import pandas as pd
import pandas_market_calendars as mcal

THR, LB = 2.0, 20
NY, KST = ZoneInfo("America/New_York"), ZoneInfo("Asia/Seoul")
_NYSE = mcal.get_calendar("NYSE")
_SCH = _NYSE.schedule("2013-01-01", "2030-12-31")
_SCH.index = pd.DatetimeIndex(_SCH.index).tz_localize(None).normalize()
_DAYS = list(_SCH.index)


def sessions(start, end):
    a, b = pd.Timestamp(start), pd.Timestamp(end)
    return [d for d in _DAYS if a <= d <= b]


def close_ts(day):
    return _SCH.at[pd.Timestamp(day), "market_close"].to_pydatetime() if pd.Timestamp(day) in _SCH.index else None


def open_ts(day):
    return _SCH.at[pd.Timestamp(day), "market_open"].to_pydatetime() if pd.Timestamp(day) in _SCH.index else None


def closed_sessions(now, lookback_start):
    m = (_SCH.index >= pd.Timestamp(lookback_start)) & (_SCH["market_close"] <= pd.Timestamp(now))
    return list(_SCH.index[m])


def align(sess, sdex, vix):
    rows = []
    for d in sess:
        s, v = sdex.get(d), vix.get(d)
        ok = s is not None and v is not None and pd.notna(s) and pd.notna(v) and v > 0
        rows.append({"date": d, "sdex": s if ok else None, "vix": v if ok else None, "ratio": (s / v) if ok else None, "valid": bool(ok)})
    return rows


def evaluate(rows):
    sig, indeterminate = [], []
    for i, r in enumerate(rows):
        if i < LB:
            continue
        prev = rows[i - LB:i]
        if not r["valid"]:
            continue
        if r["ratio"] >= THR:
            continue
        if any(not p["valid"] for p in prev):
            if all(p["ratio"] is None or p["ratio"] >= THR for p in prev):
                indeterminate.append(r["date"])
            continue
        if all(p["ratio"] >= THR for p in prev):
            sig.append(r["date"])
    return sig, indeterminate


def run(now, sdex, vix, ledger, spx_open=None, start="2013-06-01"):
    sess = closed_sessions(now, start)
    rows = align(sess, sdex, vix)
    latest = sess[-1] if sess else None
    latest_ok = bool(rows and rows[-1]["valid"])
    last_contig = None
    for r in rows:
        if not r["valid"]:
            break
        last_contig = r["date"]
    sig, indet = evaluate(rows)
    known = {e["signal_date"] for e in ledger}
    new = []
    for d in sig:
        key = d.strftime("%Y-%m-%d")
        if key in known:
            continue
        delay = sum(1 for s in sess if s > d)
        e = {"signal_date": key, "first_detected_at": now.astimezone(KST).isoformat(), "delay_sessions": delay, "ratio": round(next(r["ratio"] for r in rows if r["date"] == d), 4), "status": "OBSERVATION_ONLY", "action": "NO_ACTION_SIGNAL"}
        nxt = [s for s in sessions(d + pd.Timedelta(days=1), d + pd.Timedelta(days=20)) if s > d]
        e["ideal_entry_session"] = nxt[0].strftime("%Y-%m-%d") if nxt else None
        act = [s for s in nxt if open_ts(s) > now]
        e["actual_entry_session"] = act[0].strftime("%Y-%m-%d") if act else None
        if spx_open is not None:
            e["ideal_entry_open"] = float(spx_open.get(nxt[0])) if nxt and nxt[0] in spx_open.index else None
            e["actual_entry_open"] = float(spx_open.get(act[0])) if act and act[0] in spx_open.index else None
        ledger.append(e)
        new.append(e)
    missing = [r["date"].strftime("%Y-%m-%d") for r in rows[-60:] if not r["valid"]]
    state = {"run_kst": now.astimezone(KST).isoformat(), "latest_session": latest.strftime("%Y-%m-%d") if latest else None, "data_status": "OK" if latest_ok else "STALE", "latest_ratio": round(rows[-1]["ratio"], 4) if latest_ok else None, "missing_sessions_recent": missing, "indeterminate_recent": [d.strftime("%Y-%m-%d") for d in indet if d >= sess[max(len(sess) - 60, 0)]], "new_signals": new}
    return state, ledger
