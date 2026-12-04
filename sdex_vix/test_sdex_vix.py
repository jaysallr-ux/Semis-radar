from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import sdex_vix as M
import report as R
import failsafe as F

KST = ZoneInfo("Asia/Seoul")
NOW = datetime(2026, 12, 4, 16, 45, tzinfo=KST)
STATS = {"1M_up_pct": 81.8, "1M_median_pct": 6.02, "worst_MAE_pct": -24.86}


def kst(y, m, d, h=16, mi=45):
    return datetime(y, m, d, h, mi, tzinfo=KST)


def init(at="2026-01-01T00:00:00+09:00"):
    return {"initialized": True, "initialized_at": at, "signals": []}


def flat(now=NOW, start="2026-06-01"):
    ss = M.closed_sessions(now, start)
    return ss, {d: 60.0 for d in ss}, {d: 20.0 for d in ss}


def with_signal(now=NOW, ratio=1.9, at=-1):
    ss, s, v = flat(now)
    v[ss[at]] = 60.0 / ratio
    return ss, s, v


def full(now, s, v, led, spx=None):
    res, led = M.run(now, s, v, {}, led, spx)
    return M.assemble(now, res, led, STATS, {}), led


def t_new_reannounce_dedupe():
    ss, s, v = with_signal()
    out, led = full(NOW, s, v, init())
    a = out["active_alerts"]
    assert len(a) == 1 and a[0]["kind"] == "NEW" and a[0]["announce"] == "FIRST", out
    out, led = full(kst(2026, 12, 4, 17, 5), s, v, led)
    assert len(led["signals"]) == 1 and out["active_alerts"][0]["announce"] == "FIRST"
    days = [kst(2026, 12, 7), kst(2026, 12, 8), kst(2026, 12, 9), kst(2026, 12, 10), kst(2026, 12, 11)]
    seen = []
    for d in days:
        out, led = full(d, s, v, led)
        seen.append([x["announce_day"] for x in out["active_alerts"]])
    assert seen == [[2], [3], [4], [5], []], seen
    assert any("재안내 2/5" in l for l in R.render_lines(dict(full(days[0], s, v, led)[0]), STATS))
    assert "최근 신호 " + ss[-1].strftime("%Y-%m-%d") in out["report_lines"][-1]


def t_failure_after_success_keeps_alert():
    ss, s, v = with_signal()
    out, led = full(NOW, s, v, init())
    fo = F.build(kst(2026, 12, 4, 17, 5), led, STATS)
    assert fo["data_status"] == "ERROR" and len(fo["active_alerts"]) == 1 and fo["active_alerts"][0]["signal_date"] == ss[-1].strftime("%Y-%m-%d")
    assert any("🔔" in l for l in fo["report_lines"]) and any("수집 실패" in l for l in fo["report_lines"])
    fo2 = F.build(kst(2026, 12, 7, 16, 45), led, STATS)
    assert fo2["active_alerts"][0]["announce"] == "REMINDER"


def t_bootstrap_empty_ledger():
    ss, s, v = with_signal()
    out, led = full(NOW, s, v, {})
    assert led["initialized_at"] and led["signals"][0]["kind"] == "NEW" and len(out["active_alerts"]) == 1
    ss2, s2, v2 = with_signal(at=-30)
    out, led = full(NOW, s2, v2, {})
    assert led["signals"][0]["kind"] == "BOOTSTRAP" and out["active_alerts"] == []


def t_old_signal_before_init_is_bootstrap():
    ss, s, v = with_signal(at=-30)
    out, led = full(NOW, s, v, init(at="2026-12-04T00:00:00+09:00"))
    assert led["signals"][0]["kind"] == "BOOTSTRAP" and not led["signals"][0]["alert"] and out["active_alerts"] == []


def t_gap_indeterminate():
    ss, s, v = with_signal()
    s.pop(ss[-5])
    out, led = full(NOW, s, v, init())
    assert out["data_status"] == "INDETERMINATE" and led["signals"] == [] and out["active_alerts"] == []


def t_stale_latest():
    ss, s, v = flat()
    s.pop(ss[-1])
    out, _ = full(NOW, s, v, init())
    assert out["data_status"] == "STALE" and any("Nasdaq" in l for l in out["report_lines"])


def t_recovered_while_stale():
    ss, s, v = with_signal(at=-4)
    s.pop(ss[-1])
    out, led = full(NOW, s, v, init())
    a = out["active_alerts"]
    assert out["data_status"] == "STALE" and len(a) == 1 and a[0]["kind"] == "RECOVERED" and a[0]["delay_sessions"] == 3


def t_long_outage_recovery_and_far_entry():
    now = kst(2026, 12, 4)
    ss = M.closed_sessions(now, "2024-06-01")
    s = {d: 60.0 for d in ss}
    v = {d: 20.0 for d in ss}
    sig = ss[-460]
    v[sig] = 60.0 / 1.8
    known_s = {d: x for d, x in s.items() if d < ss[-470]}
    out, led = full(kst(2025, 2, 1), known_s, v, init(at="2024-07-01T00:00:00+09:00"))
    assert led["signals"] == []
    out, led = full(now, s, v, led)
    e = led["signals"][0]
    assert e["kind"] == "RECOVERED" and e["signal_date"] == sig.strftime("%Y-%m-%d") and e["delay_sessions"] >= 450
    assert pd.Timestamp(e["actual_entry_session"]) > ss[-2] and e["ideal_entry_session"] == ss[-459].strftime("%Y-%m-%d")


def t_conflict_and_tolerance():
    ss, s, v = flat()
    vf = dict(v)
    vf[ss[-1]] = 20.5
    res, _ = M.run(NOW, s, v, vf, init())
    assert res["data_status"] == "CONFLICT"
    v2, vf2 = dict(v), dict(v)
    v2[ss[-1]], vf2[ss[-1]] = 30.01, 29.995
    res, led = M.run(NOW, s, v2, vf2, init())
    assert res["data_status"] == "CONFLICT" and led["signals"] == []
    vf3 = {d: 20.01 for d in ss}
    res, _ = M.run(NOW, s, v, vf3, init())
    assert res["data_status"] == "OK"


def t_holiday_ignored():
    ss, s, v = flat()
    v[pd.Timestamp("2026-11-26")] = 99.0
    res, _ = M.run(NOW, s, v, {}, init())
    assert res["data_status"] == "OK"


def t_oos_tracking():
    now = kst(2026, 12, 4)
    ss = M.closed_sessions(now, "2026-01-01")
    s = {d: 60.0 for d in ss}
    v = {d: 20.0 for d in ss}
    sig = ss[-80]
    v[sig] = 60.0 / 1.8
    det = kst(sig.year, sig.month, sig.day) + timedelta(days=1)
    known = {d: x for d, x in s.items() if d <= sig}
    out, led = full(det, known, v, init())
    after = M.sessions_after(sig)
    spx = pd.DataFrame({"open": 100.0, "low": 95.0, "close": 110.0}, index=pd.DatetimeIndex(ss))
    out, led = full(now, s, v, led, spx)
    p = led["signals"][0]["perf"]["ideal"]
    assert p["entry_open"] == 100.0 and p["1M"] == 10.0 and p["MAE_low_1M"] == -5.0 and p["3M"] == 10.0
    assert p["6M"] is None and p["1Y"] is None
    spx2 = spx.drop(after[30])
    led2 = {"initialized": True, "initialized_at": "2026-01-01T00:00:00+09:00", "signals": [dict(led["signals"][0], perf={})]}
    out, led2 = full(now, s, v, led2, spx2)
    p2 = led2["signals"][0]["perf"]["ideal"]
    assert p2["1M"] == 10.0 and p2["3M"] is None
    out, led3 = full(now, s, v, {"initialized": True, "initialized_at": "2026-01-01T00:00:00+09:00", "signals": [dict(led["signals"][0], perf={})]}, None)
    assert led3["signals"][0]["perf"]["ideal"]["entry_open"] is None


def t_freshness_slot():
    assert R.report_slot(kst(2026, 12, 4, 16, 45)) == "SCHEDULED_WINDOW"
    assert R.report_slot(kst(2026, 12, 4, 17, 39)) == "SCHEDULED_WINDOW"
    assert R.report_slot(kst(2026, 12, 4, 9, 0)) == "OFF_WINDOW"
    ss, s, v = flat(kst(2026, 12, 4, 9, 0))
    out, _ = full(kst(2026, 12, 4, 9, 0), s, v, init())
    assert out["valid_for_report_date"] is None
    out, _ = full(NOW, *flat()[1:], init())
    assert out["valid_for_report_date"] == "2026-12-04"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("t_"):
            fn()
            print("ok", name)
