"""SDEX/VIX 투매 바닥 관측 레인 (OBSERVATION_ONLY / NO_ACTION_SIGNAL).

룰 동결: SDEX/VIX 일봉 종가 < 2.0 이고 직전 20 NYSE 거래일 모두 유효·2.0 이상이면 신호.
기존 RSM·ACKKS·반도체·PBR 판정과 무관. 매매·포지션 판단에 쓰지 않음.
"""
import csv, io, json, os, sys, time
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import pandas_market_calendars as mcal
import requests

THR, LB = 2.0, 20
TOL = {"VIX": 0.02, "SDEX": 0.01}
SCHEMA = "sdex-vix/v1"
KST = ZoneInfo("Asia/Seoul")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JSON = os.path.join(ROOT, "output", "sdex_vix.json")
LEDGER = os.path.join(ROOT, "sdex_vix", "state", "ledger.json")
FETCH_LOG = os.path.join(ROOT, "output", "sdex_vix_fetch_log.csv")
STATS = os.path.join(ROOT, "sdex_vix", "history_stats.json")
CBOE_URL = "https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv"
FRED_API = "https://api.stlouisfed.org/fred/"
NASDAQ_MANUAL = "https://indexes.nasdaq.com/Index/Overview/SDEX"
UA = {"User-Agent": "Mozilla/5.0 (semis-radar sdex-vix observer)"}
LOOKBACK_DAYS = 400

_CAL = mcal.get_calendar("NYSE")
_SCH = _CAL.schedule("2013-01-01", "2035-12-31")
_SCH.index = pd.DatetimeIndex(_SCH.index).tz_localize(None).normalize()


def closed_sessions(now, start):
    m = (_SCH.index >= pd.Timestamp(start)) & (_SCH["market_close"] <= pd.Timestamp(now))
    return list(_SCH.index[m])


def sessions_after(day, n=10):
    return list(_SCH.index[_SCH.index > pd.Timestamp(day)][:n])


def open_ts(day):
    return _SCH.at[pd.Timestamp(day), "market_open"].to_pydatetime()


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
    raise RuntimeError(str(err).replace(os.environ.get("FRED_API_KEY", "\x00"), "***"))


def fetch_fred(sid, start):
    key = os.environ.get("FRED_API_KEY")
    if not key:
        raise RuntimeError("FRED_API_KEY 없음")
    j = _get(FRED_API + "series/observations", {"series_id": sid, "observation_start": start, "api_key": key, "file_type": "json"}).json()
    s = {pd.Timestamp(o["date"]): float(o["value"]) for o in j["observations"] if o["value"] not in (".", "")}
    meta = {}
    try:
        m = _get(FRED_API + "series", {"series_id": sid, "api_key": key, "file_type": "json"}).json()["seriess"][0]
        meta = {"last_updated": m.get("last_updated"), "observation_end": m.get("observation_end")}
    except Exception as e:
        meta = {"meta_error": str(e)[:200]}
    return s, meta


def fetch_cboe(start):
    r = _get(CBOE_URL)
    df = pd.read_csv(io.StringIO(r.text))
    df.columns = [c.strip().upper() for c in df.columns]
    df["DATE"] = pd.to_datetime(df["DATE"], format="%m/%d/%Y")
    df = df[df["DATE"] >= pd.Timestamp(start)]
    return {d: float(v) for d, v in zip(df["DATE"], df["CLOSE"]) if pd.notna(v)}, {"last_modified": r.headers.get("Last-Modified")}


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
            if vp is not None and vb is not None:
                if abs(vp - vb) > TOL["VIX"] or ((s / vp) < THR) != ((s / vb) < THR):
                    st, note = "CONFLICT", f"VIX CBOE {vp} vs FRED {vb}"
        if v is not None and v <= 0:
            st, note = "MISSING", "VIX<=0"
        ratio = (s / v) if st == "VALID" else None
        rows.append({"date": d, "sdex": s, "vix": v, "ratio": ratio, "status": st, "note": note, "vix_src": None if v is None else ("CBOE" if vp is not None else "FRED")})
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


def load_json(p, default):
    try:
        with open(p) as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def run(now, sdex, vix_cboe, vix_fred, ledger_doc, spx_open=None):
    start = (now - timedelta(days=LOOKBACK_DAYS)).date()
    sess = closed_sessions(now, start)
    rows = build_rows(sess, sdex, vix_cboe, vix_fred)
    sig, indet = evaluate(rows)
    bootstrap = not ledger_doc.get("initialized")
    entries = ledger_doc.setdefault("signals", [])
    known = {e["signal_date"] for e in entries}
    today_kst = now.astimezone(KST).date().isoformat()
    for d in sig:
        k = d.strftime("%Y-%m-%d")
        if k in known:
            continue
        closed_after = sum(1 for s in sess if s > d)
        nxt = sessions_after(d, 10)
        act = [s for s in nxt if open_ts(s) > now]
        e = {"signal_date": k, "ratio": round(next(r["ratio"] for r in rows if r["date"] == d), 4), "first_detected_at": now.astimezone(KST).isoformat(), "delay_sessions": closed_after, "kind": "BOOTSTRAP" if bootstrap else ("NEW" if closed_after == 0 else "RECOVERED"), "alert": not bootstrap, "ideal_entry_session": nxt[0].strftime("%Y-%m-%d") if nxt else None, "actual_entry_session": act[0].strftime("%Y-%m-%d") if act else None, "status": "OBSERVATION_ONLY", "action": "NO_ACTION_SIGNAL"}
        entries.append(e)
    ledger_doc["initialized"] = True
    entries.sort(key=lambda e: e["signal_date"])
    latest = rows[-1] if rows else None
    if latest is None:
        data_status = "STALE"
    elif latest["status"] == "VALID":
        data_status = "OK"
    elif latest["status"] == "CONFLICT":
        data_status = "CONFLICT"
    else:
        data_status = "STALE"
    if data_status == "OK" and latest["date"] in indet:
        data_status = "INDETERMINATE"
    alerts = [e for e in entries if e.get("alert") and e["first_detected_at"][:10] == today_kst]
    recent = rows[-LB - 1:]
    return {
        "data_status": data_status,
        "latest_session": latest["date"].strftime("%Y-%m-%d") if latest else None,
        "latest": None if latest is None else {"sdex": latest["sdex"], "vix": latest["vix"], "vix_src": latest["vix_src"], "ratio": None if latest["ratio"] is None else round(latest["ratio"], 4), "note": latest["note"]},
        "window_status": {"sessions": len(recent), "valid": sum(r["status"] == "VALID" for r in recent), "missing": [r["date"].strftime("%Y-%m-%d") for r in recent if r["status"] == "MISSING"], "conflict": [r["date"].strftime("%Y-%m-%d") for r in recent if r["status"] == "CONFLICT"]},
        "indeterminate_recent": [d.strftime("%Y-%m-%d") for d in indet if d >= recent[0]["date"]] if recent else [],
        "alerts_today": alerts,
        "last_signal": entries[-1] if entries else None,
    }, ledger_doc


def render_line(res, stats):
    st, lt = res["data_status"], res.get("latest") or {}
    lines = []
    for e in res["alerts_today"]:
        if e["kind"] == "NEW":
            lines.append(f"🔔 SDEX/VIX {e['ratio']:.2f} — 투매 신호 발생 (신호일 {e['signal_date']}, 20거래일 유지 조건 충족) | 과거 1개월 상승률 {stats['1M_up_pct']}% / 중앙값 {stats['1M_median_pct']:+.2f}% | 역사적 최악 추가 하락 {stats['worst_MAE_pct']:.2f}% | 관측 전용")
        else:
            lines.append(f"🔔 과거 투매 신호 복구 탐지 — 신호일 {e['signal_date']} / 탐지일 {e['first_detected_at'][:10]} / 지연 {e['delay_sessions']}거래일 (비율 {e['ratio']:.2f}) | 관측 전용")
    if st == "OK":
        if not res["alerts_today"]:
            lines.append(f"🟢 SDEX/VIX {lt['ratio']:.2f} | 신규 투매 신호 없음")
    elif st == "INDETERMINATE":
        lines.append(f"⚠️ SDEX/VIX {lt['ratio']:.2f} 판정 보류 — 최근 20거래일 결측으로 판정 불가 ({', '.join(res['window_status']['missing'])})")
    elif st == "CONFLICT":
        lines.append(f"⚠️ SDEX/VIX 판정 보류 — 원천 데이터 충돌 ({lt.get('note')})")
    else:
        lines.append(f"⚠️ SDEX/VIX 판정 보류 — 데이터 갱신 지연 ({res['latest_session']} {lt.get('note') or '미수신'}) | Nasdaq 공식 SDEX 수동 확인: {NASDAQ_MANUAL} (수동 확인값은 자동 판정에 반영 안 함)")
    return lines


def main():
    now = datetime.now(timezone.utc)
    start = (now - timedelta(days=LOOKBACK_DAYS)).date().isoformat()
    src = {}
    try:
        sdex, src["SDEX_FRED"] = fetch_fred("NASDAQSDEX", start)
    except Exception as e:
        sdex, src["SDEX_FRED"] = {}, {"error": str(e)[:300]}
    try:
        vix_c, src["VIX_CBOE"] = fetch_cboe(start)
    except Exception as e:
        vix_c, src["VIX_CBOE"] = {}, {"error": str(e)[:300]}
    try:
        vix_f, src["VIX_FRED"] = fetch_fred("VIXCLS", start)
    except Exception as e:
        vix_f, src["VIX_FRED"] = {}, {"error": str(e)[:300]}
    for k, s in (("SDEX_FRED", sdex), ("VIX_CBOE", vix_c), ("VIX_FRED", vix_f)):
        src[k]["latest_obs"] = max(s).strftime("%Y-%m-%d") if s else None
    ledger_doc = load_json(LEDGER, {})
    res, ledger_doc = run(now, sdex, vix_c, vix_f, ledger_doc)
    stats = load_json(STATS, {})
    if not sdex:
        res["data_status"] = "STALE"
    out = {
        "schema": SCHEMA,
        "mode": "OBSERVATION_ONLY",
        "action": "NO_ACTION_SIGNAL",
        "generated_at_kst": now.astimezone(KST).isoformat(timespec="seconds"),
        "run_date_kst": now.astimezone(KST).date().isoformat(),
        "run_id": os.environ.get("GITHUB_RUN_ID"),
        "rule": {"threshold": THR, "lookback_sessions": LB, "frozen": True, "basis": "daily close confirmed, next-session open tracking"},
        "tolerance": TOL,
        "sources": src,
        **res,
        "history_stats": stats,
        "report_lines": render_line(res, stats),
    }
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    os.makedirs(os.path.dirname(LEDGER), exist_ok=True)
    with open(OUT_JSON, "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False, default=str)
    with open(LEDGER, "w") as f:
        json.dump(ledger_doc, f, indent=1, ensure_ascii=False)
    new = not os.path.exists(FETCH_LOG)
    with open(FETCH_LOG, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_kst", "source", "latest_obs", "last_updated_or_modified", "error"])
        for k, v in src.items():
            w.writerow([out["generated_at_kst"], k, v.get("latest_obs"), v.get("last_updated") or v.get("last_modified"), v.get("error") or v.get("meta_error")])
    print("\n".join(out["report_lines"]))


if __name__ == "__main__":
    main()
