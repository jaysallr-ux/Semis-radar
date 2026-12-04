import io, json, os, time, csv
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
import requests
import pandas as pd

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, "output")
KST = ZoneInfo("Asia/Seoul")
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36", "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
THR, LB = 2.0, 20


def tv(sym):
    return pd.read_csv(os.path.join(BASE, "tv_data", f"{sym}_ohlc.csv"), parse_dates=["date"]).set_index("date")["close"]


def req(method, url, **kw):
    t0 = time.time()
    try:
        r = requests.request(method, url, headers=dict(BROWSER, **kw.pop("headers", {})), timeout=(15, 60), **kw)
        return r, {"url": url, "method": method, "status": r.status_code, "secs": round(time.time() - t0, 2), "content_type": r.headers.get("Content-Type"), "last_modified": r.headers.get("Last-Modified"), "date_hdr": r.headers.get("Date"), "cache": r.headers.get("X-Cache") or r.headers.get("Age"), "bytes": len(r.content), "head": r.text[:300]}
    except Exception as e:
        return None, {"url": url, "method": method, "error": str(e)[:300], "secs": round(time.time() - t0, 2)}


def signals(ratio):
    ok = (ratio >= THR).astype(int)
    run = ok.groupby((ok == 0).cumsum()).cumsum()
    return sorted(ratio.index[(ratio < THR) & (run.shift(1) >= LB)].strftime("%Y-%m-%d"))


def cboe():
    r, meta = req("GET", CBOE_URL)
    out = {"meta": meta}
    if r is None or r.status_code != 200:
        return out, None
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = [c.strip().upper() for c in df.columns]
    df["DATE"] = pd.to_datetime(df["DATE"], format="%m/%d/%Y")
    s = df.set_index("DATE")["CLOSE"].astype(float)
    t = tv("VIX")
    j = pd.concat([s.rename("cboe"), t.rename("tv")], axis=1, join="inner")
    d = (j["cboe"] - j["tv"]).abs()
    lo, hi = max(s.index.min(), t.index.min()), min(s.index.max(), t.index.max())
    s2, t2 = s[(s.index >= lo) & (s.index <= hi)], t[(t.index >= lo) & (t.index <= hi)]
    out.update({"range": [s.index.min().strftime("%Y-%m-%d"), s.index.max().strftime("%Y-%m-%d")], "latest_date": s.index.max().strftime("%Y-%m-%d"), "latest_close": float(s.iloc[-1]), "n_common": int(len(j)), "abs_diff_max": round(float(d.max()), 4), "n_diff_gt_0.01": int((d > 0.01).sum()), "worst": {k.strftime("%Y-%m-%d"): [float(j.loc[k, "cboe"]), float(j.loc[k, "tv"])] for k in d.sort_values(ascending=False).head(8).index}, "only_cboe": sorted(set(s2.index.strftime("%Y-%m-%d")) - set(t2.index.strftime("%Y-%m-%d")))[:40], "only_tv": sorted(set(t2.index.strftime("%Y-%m-%d")) - set(s2.index.strftime("%Y-%m-%d")))[:40]})
    sd = tv("SDEX")
    rc = (sd / s).dropna()
    rt = (sd / t).dropna()
    hi2 = min(rc.index.max(), rt.index.max())
    rc, rt = rc[rc.index <= hi2], rt[rt.index <= hi2]
    jj = pd.concat([rc.rename("c"), rt.rename("t")], axis=1, join="inner")
    out["ratio_threshold_mismatch"] = jj[(jj["c"] < THR) != (jj["t"] < THR)].index.strftime("%Y-%m-%d").tolist()
    out["signals_cboe_vix"] = signals(rc)
    out["signals_tv_vix"] = signals(rt)
    out["signals_equal"] = out["signals_cboe_vix"] == out["signals_tv_vix"]
    return out, s


def nasdaq():
    res = {}
    today = datetime.now(timezone.utc).date()
    cands = [
        ("giw_historydata_post", "POST", "https://indexes.nasdaqomx.com/Index/HistoryData", {"data": {"id": "SDEX", "startDate": "2017-01-01T00:00:00.000", "endDate": f"{today}T00:00:00.000", "timeOfDay": "EOD"}, "headers": {"X-Requested-With": "XMLHttpRequest", "Referer": "https://indexes.nasdaqomx.com/Index/History/SDEX"}}),
        ("giw_historydata_post_nasdaq_host", "POST", "https://indexes.nasdaq.com/Index/HistoryData", {"data": {"id": "SDEX", "startDate": "2017-01-01T00:00:00.000", "endDate": f"{today}T00:00:00.000", "timeOfDay": "EOD"}, "headers": {"X-Requested-With": "XMLHttpRequest", "Referer": "https://indexes.nasdaq.com/Index/History/SDEX"}}),
        ("giw_history_page", "GET", "https://indexes.nasdaq.com/Index/History/SDEX", {}),
        ("giw_overview_page", "GET", "https://indexes.nasdaq.com/Index/Overview/SDEX", {}),
        ("api_nasdaq_historical", "GET", f"https://api.nasdaq.com/api/quote/SDEX/historical?assetclass=index&fromdate=2017-01-01&todate={today}&limit=9999", {"headers": {"Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}}),
        ("api_nasdaq_info", "GET", "https://api.nasdaq.com/api/quote/SDEX/info?assetclass=index", {"headers": {"Origin": "https://www.nasdaq.com", "Referer": "https://www.nasdaq.com/"}}),
    ]
    parsed = None
    for name, m, url, kw in cands:
        r, meta = req(m, url, **kw)
        res[name] = meta
        if r is None or r.status_code != 200:
            continue
        try:
            js = r.json()
        except Exception:
            js = None
        if name.startswith("giw_historydata") and isinstance(js, dict) and js.get("aaData") and parsed is None:
            df = pd.DataFrame(js["aaData"])
            res[name]["keys"] = list(df.columns)[:15]
            res[name]["sample"] = df.head(3).to_dict("records")
            dc = next((c for c in df.columns if c in ("TimeStamp", "Date", "TradeDate")), None)
            vc = next((c for c in ["Value", "value", "Close", "close", "IndexValue"] if c in df.columns), None)
            if dc and vc:
                dates = pd.to_datetime(df[dc].astype(str).str[:10])
                res[name]["null_close_dates"] = dates[pd.to_numeric(df[vc], errors="coerce").isna()].dt.strftime("%Y-%m-%d").tolist()[:20]
                parsed = pd.Series(pd.to_numeric(df[vc], errors="coerce").values, index=dates.dt.normalize()).dropna().sort_index()
                res[name]["parsed_from"] = name
        if name == "api_nasdaq_historical" and js and parsed is None:
            try:
                rows = js["data"]["tradesTable"]["rows"]
                parsed = pd.Series([float(str(x["close"]).replace(",", "")) for x in rows], index=pd.to_datetime([x["date"] for x in rows])).sort_index()
                res[name]["parsed_from"] = name
            except Exception as e:
                res[name]["parse_error"] = str(e)[:200]
        if name == "giw_overview_page":
            import re
            links = sorted(set(re.findall(r'href="([^"]*(?:[Tt]erms|[Ll]egal|[Dd]isclaimer|[Pp]rivacy)[^"]*)"', r.text)))
            res[name]["legal_links"] = links[:10]
            for lk in links[:4]:
                u = lk if lk.startswith("http") else "https://indexes.nasdaq.com" + lk
                rr, mm = req("GET", u)
                if rr is not None and rr.status_code == 200:
                    low = rr.text.lower()
                    mm["mentions"] = {k: low.count(k) for k in ["automated", "scrap", "robot", "spider", "crawl", "redistribut", "commercial", "personal", "non-commercial"]}
                    i = low.find("automated")
                    mm["automated_ctx"] = rr.text[max(i - 300, 0):i + 300] if i >= 0 else None
                    j = low.find("scrap")
                    mm["scrap_ctx"] = rr.text[max(j - 300, 0):j + 300] if j >= 0 else None
                mm.pop("head", None)
                res["legal_" + u.split("/")[-1][:30]] = mm
        if name == "giw_terms":
            low = r.text.lower()
            res[name]["mentions"] = {k: (k in low) for k in ["automated", "scrap", "robot", "spider", "redistribut", "commercial", "personal"]}
    if parsed is not None and len(parsed):
        t = tv("SDEX")
        j = pd.concat([parsed.rename("nq"), t.rename("tv")], axis=1, join="inner")
        d = (j["nq"] - j["tv"]).abs()
        res["parsed"] = {"range": [parsed.index.min().strftime("%Y-%m-%d"), parsed.index.max().strftime("%Y-%m-%d")], "n": int(len(parsed)), "n_common_tv": int(len(j)), "abs_diff_max": round(float(d.max()), 4) if len(d) else None, "n_diff_gt_0.01": int((d > 0.01).sum()), "latest": [parsed.index.max().strftime("%Y-%m-%d"), float(parsed.iloc[-1])], "nov_2026": {k.strftime("%Y-%m-%d"): float(v) for k, v in parsed["2026-11-15":].items()}}
    return res, parsed


def main():
    now = datetime.now(timezone.utc)
    out = {"run_utc": now.isoformat(), "run_kst": now.astimezone(KST).isoformat()}
    out["cboe_vix"], vix = cboe()
    out["nasdaq_sdex"], sdx = nasdaq()
    os.makedirs(OUT, exist_ok=True)
    with open(os.path.join(OUT, "source_probe.json"), "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False, default=str)
    log = os.path.join(OUT, "source_update_log.csv")
    new = not os.path.exists(log)
    with open(log, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_utc", "run_kst", "source", "http_status", "last_modified", "latest_obs"])
        w.writerow([out["run_utc"], out["run_kst"], "CBOE_VIX", out["cboe_vix"]["meta"].get("status"), out["cboe_vix"]["meta"].get("last_modified"), out["cboe_vix"].get("latest_date")])
        p = out["nasdaq_sdex"].get("parsed", {})
        w.writerow([out["run_utc"], out["run_kst"], "NASDAQ_SDEX", ",".join(f"{k}:{v.get('status')}" for k, v in out["nasdaq_sdex"].items() if isinstance(v, dict) and "url" in v), "", (p.get("latest") or [None])[0]])
    print(json.dumps(out, indent=1, ensure_ascii=False, default=str)[:8000])


if __name__ == "__main__":
    main()
