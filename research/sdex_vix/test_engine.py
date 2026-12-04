from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import obs_engine as E

KST = ZoneInfo("Asia/Seoul")


def build(n_ok=25, gap_at=None, last=1.9):
    ss = E.sessions("2026-09-01", "2026-12-03")[-(n_ok + 1):]
    sdex = {d: 60.0 for d in ss}
    vix = {d: 20.0 for d in ss}
    vix[ss[-1]] = 60.0 / last
    if gap_at is not None:
        sdex.pop(ss[gap_at])
    return ss, sdex, vix


def test():
    now = datetime(2026, 12, 4, 17, 0, tzinfo=KST)
    ss, s, v = build()
    st, led = E.run(now, s, v, [], start=str(ss[0].date()))
    assert [e["signal_date"] for e in st["new_signals"]] == ["2026-12-03"], st
    st2, led = E.run(now, s, v, led, start=str(ss[0].date()))
    assert st2["new_signals"] == [] and len(led) == 1, "duplicate"
    ss, s, v = build(gap_at=-5)
    st, _ = E.run(now, s, v, [], start=str(ss[0].date()))
    assert st["new_signals"] == [] and "2026-12-03" in st["indeterminate_recent"], st
    ss, s, v = build()
    s.pop(ss[-1])
    st, _ = E.run(now, s, v, [], start=str(ss[0].date()))
    assert st["data_status"] == "STALE" and st["new_signals"] == [], st
    print("engine tests ok: signal, dedupe, gap blocks run (INDETERMINATE), stale latest")


if __name__ == "__main__":
    test()
