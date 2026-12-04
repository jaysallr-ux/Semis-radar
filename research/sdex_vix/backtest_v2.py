import json, sys
import pandas as pd
import numpy as np

H = {"1M": 21, "3M": 63, "6M": 126, "1Y": 252}
EVAL_CUTOFF = pd.Timestamp("2026-11-01")


def load(sym, d="."):
    return pd.read_csv(f"{d}/{sym}_ohlc.csv", parse_dates=["date"]).set_index("date")


def first_cross(series, cond, lb):
    ok = (~cond).astype(int)
    run = ok.groupby((ok == 0).cumsum()).cumsum()
    sig = cond & (run.shift(1) >= lb)
    return [x for x in series.index[sig] if x < EVAL_CUTOFF]


def trades(spx, dates, mode):
    rows = []
    idx = spx.index
    for d in dates:
        i = idx.get_loc(d)
        if mode == "close":
            e, j = spx["close"].iloc[i], i
        else:
            if i + 1 >= len(spx):
                continue
            e, j = spx["open"].iloc[i + 1], i + 1
        r = {"date": d.strftime("%Y-%m-%d"), "entry": round(float(e), 2)}
        for k, n in H.items():
            if i + n < len(spx):
                w = spx.iloc[j:i + n + 1] if mode == "open" else spx.iloc[i + 1:i + n + 1]
                r[k] = round(float(spx["close"].iloc[i + n] / e - 1) * 100, 2)
                r["MAEc_" + k] = round(float(min(w["close"].min() / e - 1, 0)) * 100, 2)
                r["MAEl_" + k] = round(float(min(w["low"].min() / e - 1, 0)) * 100, 2)
            else:
                r[k] = r["MAEc_" + k] = r["MAEl_" + k] = None
        rows.append(r)
    return pd.DataFrame(rows)


def summ(df):
    o = {}
    for k in H:
        v = df[k].dropna()
        if not len(v):
            continue
        o[k] = {"n": int(len(v)), "up": round(float((v > 0).mean() * 100), 1), "med": round(float(v.median()), 2), "worst": round(float(v.min()), 2), "MAEc_med": round(float(df["MAEc_" + k].dropna().median()), 2), "MAEl_med": round(float(df["MAEl_" + k].dropna().median()), 2), "MAEl_worst": round(float(df["MAEl_" + k].dropna().min()), 2)}
    return o


def main(d="."):
    spx, vix, sdex = load("SPX", d), load("VIX", d), load("SDEX", d)
    x = pd.concat([sdex["close"].rename("sdex"), vix["close"].rename("vix")], axis=1, join="inner").dropna()
    x = x[x.index.isin(spx.index)]
    spx = spx[spx.index >= x.index[0]]
    ratio = x["sdex"] / x["vix"]
    res = {"source": "TradingView NASDAQ:SDEX, CBOE:VIX, SP:SPX daily", "start": x.index[0].strftime("%Y-%m-%d"), "end": x.index[-1].strftime("%Y-%m-%d")}
    sig = first_cross(ratio, ratio < 2.0, 20)
    for mode in ["close", "open"]:
        t = trades(spx, sig, mode)
        res["sdexvix_" + mode] = {"summary": summ(t), "trades": t.to_dict("records")}
    v = x["vix"]
    dd = spx["close"] / spx["close"].rolling(252, min_periods=60).max() - 1
    comps = {
        "VIX>30": first_cross(v, v > 30, 20),
        "VIX>25": first_cross(v, v > 25, 20),
        "SPX_DD<-10%": first_cross(dd, dd < -0.10, 20),
        "VIX>30_and_ratio>=2": [s for s in first_cross(v, v > 30, 20) if ratio.loc[:s].tail(5).min() >= 2.0],
    }
    res["compare_nextopen"] = {}
    for k, ds in comps.items():
        t = trades(spx, ds, "open")
        res["compare_nextopen"][k] = {"dates": [z.strftime("%Y-%m-%d") for z in ds], "summary": summ(t)}
    res["ratio_at_vix30"] = {z.strftime("%Y-%m-%d"): round(float(ratio.loc[z]), 2) for z in comps["VIX>30"]}
    with open(f"{d}/sdex_vix_backtest_v2.json", "w") as f:
        json.dump(res, f, indent=1, default=str)
    print(json.dumps(res, indent=1, default=str))


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
