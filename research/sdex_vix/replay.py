import json, os, sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import obs_engine as E

BASE = os.path.dirname(os.path.abspath(__file__))
KST = ZoneInfo("Asia/Seoul")
START = "2025-08-01"


def tv(sym, col="close"):
    return pd.read_csv(os.path.join(BASE, "tv_data", f"{sym}_ohlc.csv"), parse_dates=["date"]).set_index("date")[col]


def main(first_release_csv):
    fr = pd.read_csv(first_release_csv, parse_dates=["date", "realtime_start"])
    fr = fr[fr["value"] != "."]
    fr["v"] = fr["value"].astype(float)
    fr["avail_kst"] = fr["realtime_start"] + pd.Timedelta(days=1, hours=14)
    vix_all, sdex_tv, spx_open = tv("VIX"), tv("SDEX"), tv("SPX", "open")
    start = fr["date"].min()
    ledger, log = [], []
    day = pd.Timestamp(START)
    end = pd.Timestamp("2026-12-04")
    hist = sdex_tv[sdex_tv.index < start]
    while day <= end:
        now = datetime(day.year, day.month, day.day, 17, 0, tzinfo=KST)
        nn = pd.Timestamp(now.replace(tzinfo=None))
        known = fr[fr["avail_kst"] <= nn]
        sdex = pd.concat([hist, known.set_index("date")["v"]])
        vix = vix_all[vix_all.index + pd.Timedelta(days=1, hours=7) <= nn]
        st, ledger = E.run(now, sdex.to_dict(), vix.to_dict(), ledger, spx_open, start="2023-06-01")
        log.append({"run": day.strftime("%Y-%m-%d"), "status": st["data_status"], "latest": st["latest_session"], "new": [e["signal_date"] for e in st["new_signals"]]})
        day += pd.Timedelta(days=1)
    stale = [l for l in log if l["status"] == "STALE" and pd.Timestamp(l["run"]).weekday() < 5]
    out = {"window": f"{START}..2026-12-04 daily 17:00 KST (approx: FRED vintage is date-level)", "assumption": "SDEX avail = FRED first-release US date + 1 day 14:00 KST; VIX(CBOE) avail = session date + 1 day 07:00 KST", "ledger": ledger, "calendar_runs": len(log), "weekday_runs": sum(1 for l in log if pd.Timestamp(l["run"]).weekday() < 5), "nyse_sessions_in_window": len(E.sessions(START, "2026-12-03")), "weekday_stale_runs": len(stale), "stale_examples": stale[:30]}
    return out


if __name__ == "__main__":
    o = main(sys.argv[1])
    os.makedirs(os.path.join(BASE, "output"), exist_ok=True)
    json.dump(o, open(os.path.join(BASE, "output", "replay.json"), "w"), indent=1, default=str)
    print(json.dumps({k: v for k, v in o.items() if k != "stale_examples"}, indent=1, default=str))
