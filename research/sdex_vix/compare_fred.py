import io, json, re, os, time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import requests
import pandas as pd
import pandas_market_calendars as mcal

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "output")
UA = {"User-Agent": "Mozilla/5.0 (semis-radar research)"}
SERIES = {"SDEX": "NASDAQSDEX", "VIX": "VIXCLS"}
THR, LB = 2.0, 20
KST, CT = ZoneInfo("Asia/Seoul"), ZoneInfo("America/Chicago")


def get(url, tries=4):
    err = None
    for i in range(tries):
        try:
            r = requests.get(url, headers=UA, timeout=(15, 180))
            r.raise_for_status()
            return r
        except Exception as e:
            err = e
            print(f"retry {i+1}/{tries} {url}: {e}")
            time.sleep(15 * (i + 1))
    raise err


def fred_csv(sid):
    r = get(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={sid}&cosd=2013-01-01")
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = ["date", "v"]
    df["date"] = pd.to_datetime(df["date"])
    raw_missing = df[pd.to_numeric(df["v"], errors="coerce").isna()]["date"].dt.strftime("%Y-%m-%d").tolist()
    df["v"] = pd.to_numeric(df["v"], errors="coerce")
    return df.dropna().set_index("date")["v"], raw_missing


def fred_updated(sid):
    try:
        r = get(f"https://fred.stlouisfed.org/series/{sid}", tries=2)
    except Exception as e:
        return {"raw": None, "error": str(e)}
    m = re.search(r"Updated:\s*</?[^>]*>?\s*([A-Z][a-z]{2} \d{1,2}, \d{4} \d{1,2}:\d{2} [AP]M) (CST|CDT)", r.text) or re.search(r"([A-Z][a-z]{2} \d{1,2}, \d{4} \d{1,2}:\d{2} [AP]M) (CST|CDT)", r.text)
    if not m:
        return {"raw": None}
    t = datetime.strptime(m.group(1), "%b %d, %Y %I:%M %p").replace(tzinfo=CT)
    return {"raw": f"{m.group(1)} {m.group(2)}", "utc": t.astimezone(timezone.utc).isoformat(), "kst": t.astimezone(KST).isoformat()}


def tv(sym):
    df = pd.read_csv(os.path.join(BASE, "tv_data", f"{sym}_ohlc.csv"), parse_dates=["date"]).set_index("date")
    return df["close"]


def signals(ratio):
    ok = (ratio >= THR).astype(int)
    run = ok.groupby((ok == 0).cumsum()).cumsum()
    return set(ratio.index[(ratio < THR) & (run.shift(1) >= LB)].strftime("%Y-%m-%d"))


def main():
    now = datetime.now(timezone.utc)
    res = {"run_utc": now.isoformat(), "run_kst": now.astimezone(KST).isoformat(), "rule": {"thr": THR, "lookback": LB}}
    fred, tvd = {}, {}
    nyse = mcal.get_calendar("NYSE")
    for k, sid in SERIES.items():
        f, raw_missing = fred_csv(sid)
        t = tv(k)
        fred[k], tvd[k] = f, t
        lo, hi = max(f.index.min(), t.index.min()), min(f.index.max(), t.index.max())
        f2, t2 = f[(f.index >= lo) & (f.index <= hi)], t[(t.index >= lo) & (t.index <= hi)]
        j = pd.concat([f2.rename("fred"), t2.rename("tv")], axis=1, join="inner")
        diff = (j["fred"] - j["tv"]).abs()
        sess = nyse.valid_days(lo.strftime("%Y-%m-%d"), hi.strftime("%Y-%m-%d")).tz_localize(None).normalize()
        res[k] = {
            "fred_id": sid,
            "fred_range": [f.index.min().strftime("%Y-%m-%d"), f.index.max().strftime("%Y-%m-%d")],
            "tv_range": [t.index.min().strftime("%Y-%m-%d"), t.index.max().strftime("%Y-%m-%d")],
            "common_range": [lo.strftime("%Y-%m-%d"), hi.strftime("%Y-%m-%d")],
            "n_common": int(len(j)),
            "abs_diff_max": round(float(diff.max()), 6),
            "abs_diff_p99": round(float(diff.quantile(.99)), 6),
            "n_diff_gt_0.01": int((diff > 0.01).sum()),
            "n_diff_gt_0.1": int((diff > 0.1).sum()),
            "worst_days": {d.strftime("%Y-%m-%d"): [float(j.loc[d, "fred"]), float(j.loc[d, "tv"])] for d in diff.sort_values(ascending=False).head(10).index},
            "only_fred": sorted(set(f2.index.strftime("%Y-%m-%d")) - set(t2.index.strftime("%Y-%m-%d"))),
            "only_tv": sorted(set(t2.index.strftime("%Y-%m-%d")) - set(f2.index.strftime("%Y-%m-%d"))),
            "fred_dot_missing_in_range": [d for d in raw_missing if lo.strftime("%Y-%m-%d") <= d <= hi.strftime("%Y-%m-%d")],
            "nyse_sessions_missing_fred": sorted(set(sess.strftime("%Y-%m-%d")) - set(f2.index.strftime("%Y-%m-%d"))),
            "nyse_sessions_missing_tv": sorted(set(sess.strftime("%Y-%m-%d")) - set(t2.index.strftime("%Y-%m-%d"))),
            "non_nyse_days_in_fred": sorted(set(f2.index.strftime("%Y-%m-%d")) - set(sess.strftime("%Y-%m-%d"))),
            "fred_updated": fred_updated(sid),
        }
    rf = (fred["SDEX"] / fred["VIX"]).dropna()
    rt = (tvd["SDEX"] / tvd["VIX"]).dropna()
    rf = rf[rf.index.isin(fred["SDEX"].index) & rf.index.isin(fred["VIX"].index)]
    lo, hi = max(rf.index.min(), rt.index.min()), min(rf.index.max(), rt.index.max())
    jr = pd.concat([rf.rename("fred"), rt.rename("tv")], axis=1, join="inner")
    jr = jr[(jr.index >= lo) & (jr.index <= hi)]
    flip = jr[(jr["fred"] < THR) != (jr["tv"] < THR)]
    sf = {s for s in signals(rf) if lo.strftime("%Y-%m-%d") <= s <= hi.strftime("%Y-%m-%d")}
    st = {s for s in signals(rt) if lo.strftime("%Y-%m-%d") <= s <= hi.strftime("%Y-%m-%d")}
    res["ratio"] = {
        "n_common": int(len(jr)),
        "abs_diff_max": round(float((jr["fred"] - jr["tv"]).abs().max()), 6),
        "threshold_side_mismatch_days": {d.strftime("%Y-%m-%d"): [round(float(a), 4), round(float(b), 4)] for d, a, b in zip(flip.index, flip["fred"], flip["tv"])},
        "signals_fred": sorted(sf),
        "signals_tv": sorted(st),
        "signal_mismatch_only_fred": sorted(sf - st),
        "signal_mismatch_only_tv": sorted(st - sf),
        "latest_fred": {"sdex_date": fred["SDEX"].index.max().strftime("%Y-%m-%d"), "vix_date": fred["VIX"].index.max().strftime("%Y-%m-%d")},
    }
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "fred_vs_tv.json"), "w") as fp:
        json.dump(res, fp, indent=1, ensure_ascii=False)
    log = os.path.join(OUT, "fred_update_log.csv")
    new = not os.path.exists(log)
    with open(log, "a") as fp:
        if new:
            fp.write("run_utc,run_kst,series,fred_updated_raw,fred_updated_kst,latest_obs\n")
        for k, sid in SERIES.items():
            u = res[k]["fred_updated"]
            fp.write(f"{res['run_utc']},{res['run_kst']},{sid},{u.get('raw')},{u.get('kst')},{fred[k].index.max().strftime('%Y-%m-%d')}\n")
    print(json.dumps({k: {kk: vv for kk, vv in v.items() if kk not in ("worst_days",)} if isinstance(v, dict) else v for k, v in res.items()}, indent=1, ensure_ascii=False)[:6000])


if __name__ == "__main__":
    main()
