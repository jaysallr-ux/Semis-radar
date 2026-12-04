"""SDEX/VIX 투매 바닥 관측 레인 (OBSERVATION_ONLY / NO_ACTION_SIGNAL).

룰 동결: SDEX/VIX 일봉 종가 < 2.0 이고 직전 20 NYSE 거래일 모두 유효·2.0 이상이면 신호.
기존 RSM·ACKKS·반도체·PBR 판정과 무관. 매매·포지션 판단에 쓰지 않음.
데이터 수집 상태(data_status)와 신호 이벤트(장부·active_alerts)는 분리돼 있음.
"""
import csv, io, json, os, sys, time
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pandas_market_calendars as mcal
import requests

from report import build_alert_view, render_lines, KST, report_slot

THR, LB = 2.0, 20
TOL = {"VIX": 0.02, "SDEX": 0.01}
SCHEMA = "sdex-vix/v2"
HIST_START = "2017-05-01"
HORIZONS = {"1M": 21, "3M": 63, "6M": 126, "1Y": 252}
TRACK_KINDS = ("NEW", "RECOVERED", "LIVE_OBS_REGISTERED")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JSON = os.path.join(ROOT, "output", "sdex_vix.json")
LEDGER = os.path.join(ROOT, "sdex_vix", "state", "ledger.json")
FETCH_LOG = os.path.join(ROOT, "output", "sdex_vix_fetch_log.csv")
STATS = os.path.join(ROOT, "sdex_vix", "history_stats.json")
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
FRED_API = "https://api.stlouisfed.org/fred/"
UA = {"User-Agent": "Mozilla/5.0 (semis-radar sdex-vix observer)"}

_CAL = mcal.get_calendar("NYSE")
_SCH = _CAL.schedule("2013-01-01", "2040-12-31")
_SCH.index = pd.DatetimeIndex(_SCH.index).tz_localize(None).normalize()


def closed_sessions(now, start):
    m = (_SCH.index >= pd.Timestamp(start)) & (_SCH["market_close"] <= pd.Timestamp(now))
    return list(_SCH.index[m])


def sessions_after(day):
    return list(_SCH.index[_SCH.index > pd.Timestamp(day)])


def open_ts(day):
    return _SCH.at[pd.Timestamp(day), "market_open"].to_pydatetime()


def close_ts(day):
    return _SCH.at[pd.Timestamp(day), "market_close"].to_pydatetime()


def _get(url, params=None, tries=3, timeout=(15, 90)):
    err = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout)
            r.raise_for_status()
            return r
        except Exception as e:
            err = e
            time.sleep(5 * (i + 1))
    raise RuntimeError(str(err).replace(os.environ.get("FRED_API_KEY") or "\x00", "***"))


def fetch_fred(sid, start=HIST_START):
    key = os.environ.get("FRED_API_KEY")
    if not key:
        raise RuntimeError("FRED_API_KEY 없음")
    j = _get(FRED_API + "series/observations", {"series_id": sid, "observation_start": start, "api_key": key, "file_type": "json"}).json()
    s = {pd.Timestamp(o["date"]): float(o["value"]) for o in j["observations"] if o["value"] not in (".", "")}
    try:
        m = _get(FRED_API + "series", {"series_id": sid, "api_key": key, "file_type": "json"}).json()["seriess"][0]
        meta = {"last_updated": m.get("last_updated"), "observation_end": m.get("observation_end")}
    except Exception as e:
        meta = {"meta_error": str(e)[:200]}
    return s, meta


def fetch_cboe(start=HIST_START):
    r = _get(CBOE_URL)
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = [c.strip().upper() for c in df.columns]
    df["DATE"] = pd.to_datetime(df["DATE"], format="%m/%d/%Y")
    df = df[df["DATE"] >= pd.Timestamp(start)]
    return {d: float(v) for d, v in zip(df["DATE"], df["CLOSE"]) if pd.notna(v)}, {"last_modified": r.headers.get("Last-Modified")}


def fetch_spx(start):
    """SPX 일봉 OHLC (성과 추적 전용). 실패하면 빈 DataFrame → 성과값 null 유지."""
    errs = []
    try:
        import yfinance as yf
        df = yf.download("^GSPC", start=start, auto_adjust=False, progress=False, threads=False)
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)[["open", "low", "close"]].dropna()
        df.index = pd.DatetimeIndex(df.index).tz_localize(None).normalize()
        if len(df):
            return df, {"source": "yfinance ^GSPC", "latest_obs": df.index.max().strftime("%Y-%m-%d")}
    except Exception as e:
        errs.append(f"yfinance: {str(e)[:150]}")
    try:
        r = _get("https://stooq.com/q/d/l/", {"s": "^spx", "i": "d"}, tries=2)
        df = pd.read_csv(io.StringIO(r.text))
        df.columns = [c.lower() for c in df.columns]
        df["date"] = pd.to_datetime(df["date"])
        df = df[df["date"] >= pd.Timestamp(start)].set_index("date")[["open", "low", "close"]].dropna()
        if len(df):
            return df, {"source": "stooq ^spx", "latest_obs": df.index.max().strftime("%Y-%m-%d")}
    except Exception as e:
        errs.append(f"stooq: {str(e)[:150]}")
    return pd.DataFrame(columns=["open", "low", "close"]), {"source": None, "error": " | ".join(errs)}


def build_rows(sess, sdex, vix_primary, vix_backup):
    rows = []
    for d in sess:
        s, vp, vb = sdex.get(d), vix_primary.get(d), vix_backup.get(d)
        st, v, note = "VALID", None, None
        if s is None:
            st, note = "MISSING", "SDEX 없음"
        elif vp is None and vb is None:
            st, note = "MISSING", "VIX 없음"
        else:
            v = vp if vp is not None else vb
            if vp is not None and vb is not None and (abs(vp - vb) > TOL["VIX"] or ((s / vp) < THR) != ((s / vb) < THR)):
                st, note = "CONFLICT", f"VIX CBOE {vp} vs FRED {vb}"
            if v <= 0:
                st, note = "MISSING", "VIX<=0"
        rows.append({"date": d, "sdex": s, "vix": v, "ratio": (s / v) if st == "VALID" else None, "status": st, "note": note, "vix_src": None if v is None else ("CBOE" if vp is not None else "FRED")})
    return rows


def evaluate(rows):
    sig, indet = [], []
    for i in range(LB, len(rows)):
        r = rows[i]
        if r["status"] != "VALID" or r["ratio"] >= THR:
            continue
        prev = rows[i - LB:i]
        if any(p["status"] != "VALID" for p in prev):
            if all(p["ratio"] is None or p["ratio"] >= THR for p in prev):
                indet.append(r["date"])
            continue
        if all(p["ratio"] >= THR for p in prev):
            sig.append(r["date"])
    return sig, indet


def _hold(spx, now, es, n):
    """진입 세션 시가 → 진입 세션 포함 n번째 거래일 종가. 마감 안 된 봉·미수신이면 None."""
    after = [es] + sessions_after(es)
    if len(after) < n:
        return None, None, None
    win = after[:n]
    end = win[-1]
    if close_ts(end) > now or any(d not in spx.index for d in win):
        return None, None, end
    e = float(spx.at[es, "open"])
    return round((float(spx.at[end, "close"]) / e - 1) * 100, 2), round(min(min(float(spx.at[d, "low"]) for d in win) / e - 1, 0) * 100, 2), end


def _to_end(spx, now, es, end):
    if end is None or es > end or close_ts(end) > now:
        return None
    win = [es] + [d for d in sessions_after(es) if d <= end]
    if any(d not in spx.index for d in win):
        return None
    return round((float(spx.at[end, "close"]) / float(spx.at[es, "open"]) - 1) * 100, 2)


def track(entry, spx, now):
    """OOS 성과. ideal/actual 각각 자기 진입일 시가부터 21/63/126/252거래일 보유 성과.
    actual의 same_end_as_ideal은 ideal 종료일 종가 기준 비교(actual 진입이 그보다 늦으면 null).
    미마감 봉·미수신은 null. SPX 데이터가 없으면 기존 값을 유지."""
    if spx is None or not len(spx):
        return entry
    old = entry.get("perf") or {}
    perf = {}
    ideal_ends = {}
    for label, key in (("ideal", "ideal_entry_session"), ("actual", "actual_entry_session")):
        es = entry.get(key)
        p = {"entry_session": es, "entry_open": None, "basis": None}
        if label == "actual":
            p["basis"] = "RESEARCH_REPLAY_APPROX" if entry.get("kind") == "LIVE_OBS_REGISTERED" else "LIVE_DETECTION"
        else:
            p["basis"] = "SIGNAL_NEXT_OPEN"
        for h in HORIZONS:
            p[h] = None
            p["MAE_low_" + h] = None
            p["end_" + h] = None
        if es:
            es_t = pd.Timestamp(es)
            if es_t in spx.index and open_ts(es_t) <= now:
                p["entry_open"] = round(float(spx.at[es_t, "open"]), 2)
                for h, n in HORIZONS.items():
                    r, m, end = _hold(spx, now, es_t, n)
                    p[h], p["MAE_low_" + h] = r, m
                    p["end_" + h] = end.strftime("%Y-%m-%d") if end is not None and r is not None else None
                    if label == "ideal":
                        ideal_ends[h] = end
            if label == "actual":
                p["same_end_as_ideal"] = {h: (_to_end(spx, now, es_t, ideal_ends.get(h)) if p["entry_open"] is not None else None) for h in HORIZONS}
        prev = old.get(label) or {}
        for k, v in prev.items():
            if p.get(k) is None and v is not None and k not in ("basis",) and prev.get("entry_session") == es:
                p[k] = v
        perf[label] = p
    entry["perf"] = perf
    return entry


def run(now, sdex, vix_cboe, vix_fred, ledger_doc, spx=None):
    sess = closed_sessions(now, HIST_START)
    rows = build_rows(sess, sdex, vix_cboe, vix_fred)
    sig, indet = evaluate(rows)
    if not ledger_doc.get("initialized"):
        ledger_doc["initialized"] = True
        ledger_doc["initialized_at"] = now.astimezone(KST).isoformat()
    cutoff = pd.Timestamp(ledger_doc["initialized_at"][:10]) - pd.Timedelta(days=7)
    entries = ledger_doc.setdefault("signals", [])
    known = {e["signal_date"] for e in entries}
    for d in sig:
        k = d.strftime("%Y-%m-%d")
        if k in known:
            continue
        closed_after = sum(1 for s in sess if s > d)
        nxt = sessions_after(d)
        act = next((s for s in nxt if open_ts(s) > now), None)
        boot = d < cutoff
        entries.append({"signal_date": k, "ratio": round(next(r["ratio"] for r in rows if r["date"] == d), 4), "first_detected_at": now.astimezone(KST).isoformat(timespec="seconds"), "delay_sessions": closed_after, "kind": "BOOTSTRAP" if boot else ("NEW" if closed_after == 0 else "RECOVERED"), "alert": not boot, "ideal_entry_session": nxt[0].strftime("%Y-%m-%d"), "actual_entry_session": act.strftime("%Y-%m-%d") if act is not None else None, "status": "OBSERVATION_ONLY", "action": "NO_ACTION_SIGNAL"})
    entries.sort(key=lambda e: e["signal_date"])
    for e in entries:
        if e.get("kind") in TRACK_KINDS:
            track(e, spx, now)
    latest = rows[-1] if rows else None
    if latest is None or latest["status"] == "MISSING":
        data_status = "STALE"
    elif latest["status"] == "CONFLICT":
        data_status = "CONFLICT"
    elif latest["date"] in indet:
        data_status = "INDETERMINATE"
    else:
        data_status = "OK"
    recent = rows[-LB - 1:]
    return {
        "data_status": data_status,
        "expected_latest_session": sess[-1].strftime("%Y-%m-%d") if sess else None,
        "latest_session": latest["date"].strftime("%Y-%m-%d") if latest else None,
        "latest": None if latest is None else {"sdex": latest["sdex"], "vix": latest["vix"], "vix_src": latest["vix_src"], "ratio": None if latest["ratio"] is None else round(latest["ratio"], 4), "note": latest["note"]},
        "window_status": {"sessions": len(recent), "valid": sum(r["status"] == "VALID" for r in recent), "missing": [r["date"].strftime("%Y-%m-%d") for r in recent if r["status"] == "MISSING"], "conflict": [r["date"].strftime("%Y-%m-%d") for r in recent if r["status"] == "CONFLICT"]},
        "indeterminate_recent": [d.strftime("%Y-%m-%d") for d in indet if recent and d >= recent[0]["date"]],
    }, ledger_doc


def load_json(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def write_out(out, ledger_doc=None):
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False, default=str)
    if ledger_doc is not None:
        os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
        with open(LEDGER, "w") as f:
            json.dump(ledger_doc, f, indent=1, ensure_ascii=False)


def assemble(now, res, ledger_doc, stats, src):
    view = build_alert_view(now, ledger_doc)
    out = {
        "schema": SCHEMA, "mode": "OBSERVATION_ONLY", "action": "NO_ACTION_SIGNAL",
        "generated_at_kst": now.astimezone(KST).isoformat(timespec="seconds"),
        "run_date_kst": now.astimezone(KST).date().isoformat(),
        "run_slot": report_slot(now),
        "valid_for_report_date": now.astimezone(KST).date().isoformat() if report_slot(now) != "OFF_WINDOW" else None,
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "rule": {"threshold": THR, "lookback_sessions": LB, "frozen": True, "basis": "daily close confirmed, next-session open tracking"},
        "tolerance": TOL, "sources": src, **res, **view, "history_stats": stats,
    }
    out["report_lines"] = render_lines(out, stats)
    return out


def main():
    now = datetime.now(timezone.utc)
    src = {}
    try:
        sdex, src["SDEX_FRED"] = fetch_fred("NASDAQSDEX")
    except Exception as e:
        sdex, src["SDEX_FRED"] = {}, {"error": str(e)[:300]}
    try:
        vix_c, src["VIX_CBOE"] = fetch_cboe()
    except Exception as e:
        vix_c, src["VIX_CBOE"] = {}, {"error": str(e)[:300]}
    try:
        vix_f, src["VIX_FRED"] = fetch_fred("VIXCLS")
    except Exception as e:
        vix_f, src["VIX_FRED"] = {}, {"error": str(e)[:300]}
    for k, s in (("SDEX_FRED", sdex), ("VIX_CBOE", vix_c), ("VIX_FRED", vix_f)):
        src[k]["latest_obs"] = max(s).strftime("%Y-%m-%d") if s else None
    ledger_doc = load_json(LEDGER, {})
    tracked = [e["signal_date"] for e in ledger_doc.get("signals", []) if e.get("kind") in TRACK_KINDS]
    spx, src["SPX"] = fetch_spx(min(tracked)) if tracked else (None, {"source": None, "note": "추적 대상 없음"})
    res, ledger_doc = run(now, sdex, vix_c, vix_f, ledger_doc, spx)
    if not sdex:
        res["data_status"] = "STALE"
    out = assemble(now, res, ledger_doc, load_json(STATS, {}), src)
    write_out(out, ledger_doc)
    new = not os.path.exists(FETCH_LOG)
    with open(FETCH_LOG, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_kst", "source", "latest_obs", "last_updated_or_modified", "error"])
        for k, v in src.items():
            w.writerow([out["generated_at_kst"], k, v.get("latest_obs"), v.get("last_updated") or v.get("last_modified") or v.get("source"), v.get("error") or v.get("meta_error")])
    print("\n".join(out["report_lines"]))


if __name__ == "__main__":
    main()
