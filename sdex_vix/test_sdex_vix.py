from datetime import datetime
from zoneinfo import ZoneInfo
import pandas as pd
import sdex_vix as M

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 4, 17, 0, tzinfo=KST)


def series(last_ratio=1.9, drop_sdex=(), conflict=None):
    ss = M.closed_sessions(NOW, "2026-06-01")
    sdex = {d: 60.0 for d in ss}
    vc = {d: 20.0 for d in ss}
    vc[ss[-1]] = 60.0 / last_ratio
    vf = {d: 20.0 for d in ss[:-1]}
    for i in drop_sdex:
        sdex.pop(ss[i])
    if conflict is not None:
        vf[ss[conflict]] = 20.5
    return ss, sdex, vc, vf


def init():
    return {"initialized": True, "signals": []}


def t_new_and_dedupe():
    ss, s, vc, vf = series()
    r, led = M.run(NOW, s, vc, vf, init())
    assert r["data_status"] == "OK" and [e["kind"] for e in r["alerts_today"]] == ["NEW"], r
    assert r["alerts_today"][0]["signal_date"] == ss[-1].strftime("%Y-%m-%d")
    r2, led = M.run(NOW, s, vc, vf, led)
    assert len(led["signals"]) == 1 and len(r2["alerts_today"]) == 1
    r3, led = M.run(datetime(2026, 12, 5, 17, 0, tzinfo=KST), s, vc, vf, led)
    assert r3["alerts_today"] == [] and len(led["signals"]) == 1


def t_bootstrap_suppressed():
    ss, s, vc, vf = series()
    r, led = M.run(NOW, s, vc, vf, {})
    assert r["alerts_today"] == [] and led["signals"][0]["kind"] == "BOOTSTRAP" and led["initialized"]


def t_gap_indeterminate():
    ss, s, vc, vf = series(drop_sdex=(-5,))
    r, led = M.run(NOW, s, vc, vf, init())
    assert r["data_status"] == "INDETERMINATE" and r["alerts_today"] == [] and led["signals"] == [], r


def t_stale_latest():
    ss, s, vc, vf = series(drop_sdex=(-1,))
    r, _ = M.run(NOW, s, vc, vf, init())
    assert r["data_status"] == "STALE" and r["alerts_today"] == []
    assert any("Nasdaq" in x for x in M.render_line(r, {}))


def t_recovered_while_stale():
    ss = M.closed_sessions(NOW, "2026-06-01")
    s = {d: 60.0 for d in ss[:-1]}
    vc = {d: 20.0 for d in ss}
    vc[ss[-4]] = 60.0 / 1.85
    r, led = M.run(NOW, s, vc, {}, init())
    a = r["alerts_today"]
    assert r["data_status"] == "STALE" and len(a) == 1 and a[0]["kind"] == "RECOVERED" and a[0]["delay_sessions"] == 3, r
    lines = M.render_line(r, {})
    assert any("복구" in x for x in lines) and any("지연" in x for x in lines)


def t_conflict():
    ss, s, vc, vf = series(last_ratio=2.5, conflict=-2)
    r, _ = M.run(NOW, s, vc, vf, init())
    assert "conflict" in r["window_status"] and r["window_status"]["conflict"] == [ss[-2].strftime("%Y-%m-%d")], r


def t_threshold_side_conflict_within_tol():
    ss = M.closed_sessions(NOW, "2026-06-01")
    s = {d: 60.0 for d in ss}
    vc = {d: 20.0 for d in ss}
    vf = dict(vc)
    vc[ss[-1]] = 30.01
    vf[ss[-1]] = 29.995
    r, _ = M.run(NOW, s, vc, vf, init())
    assert r["data_status"] == "CONFLICT", r


def t_tolerance_ok():
    ss = M.closed_sessions(NOW, "2026-06-01")
    s = {d: 60.0 for d in ss}
    vc = {d: 20.0 for d in ss}
    vf = {d: 20.01 for d in ss}
    r, _ = M.run(NOW, s, vc, vf, init())
    assert r["data_status"] == "OK" and r["window_status"]["conflict"] == []


def t_holiday_ignored():
    ss = M.closed_sessions(NOW, "2026-06-01")
    s = {d: 60.0 for d in ss}
    vc = {d: 20.0 for d in ss}
    vc[pd.Timestamp("2026-11-26")] = 99.0
    r, _ = M.run(NOW, s, vc, {}, init())
    assert r["data_status"] == "OK"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("t_"):
            fn()
            print("ok", name)
