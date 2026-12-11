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
    sig_v, vf4 = dict(v), dict(v)
    sig_v[ss[-1]] = 60.0 / 1.8
    vf4[ss[-6]] = 21.0
    vf4.pop(ss[-1])
    res, led = M.run(NOW, s, sig_v, vf4, init())
    out = M.assemble(NOW, res, led, STATS, {})
    assert res["data_status"] == "INDETERMINATE" and led["signals"] == [] and ss[-6].strftime("%Y-%m-%d") + " 충돌" in out["report_lines"][-1], out["report_lines"]


def t_holiday_ignored():
    ss, s, v = flat()
    v[pd.Timestamp("2026-11-26")] = 99.0
    res, _ = M.run(NOW, s, v, {}, init())
    assert res["data_status"] == "OK"


def _spx_lin(ss):
    import numpy as np
    x = np.arange(len(ss), dtype=float)
    return pd.DataFrame({"open": 100.0 + x, "low": 99.0 + x, "close": 100.5 + x}, index=pd.DatetimeIndex(ss))


def _entry(sig, ideal, actual, kind="RECOVERED"):
    return {"signal_date": sig.strftime("%Y-%m-%d"), "kind": kind, "ideal_entry_session": ideal.strftime("%Y-%m-%d"), "actual_entry_session": actual.strftime("%Y-%m-%d") if actual is not None else None}


def t_oos_own_entry_basis():
    now = kst(2026, 12, 4)
    ss = M.closed_sessions(now, "2025-01-01")
    spx = _spx_lin(ss)
    pos = {d: i for i, d in enumerate(ss)}
    sig = ss[-100]
    ideal, actual = ss[-99], ss[-70]
    e = M.track(_entry(sig, ideal, actual), spx, now)
    pi, pa = e["perf"]["ideal"], e["perf"]["actual"]
    ii, ia = pos[ideal], pos[actual]
    assert pi["entry_open"] == 100.0 + ii and pi["1M"] == round(((100.5 + ii + 20) / (100.0 + ii) - 1) * 100, 2) and pi["end_1M"] == ss[ii + 20].strftime("%Y-%m-%d")
    assert pa["entry_open"] == 100.0 + ia and pa["1M"] == round(((100.5 + ia + 20) / (100.0 + ia) - 1) * 100, 2) and pa["end_1M"] == ss[ia + 20].strftime("%Y-%m-%d")
    assert pa["MAE_low_1M"] == round((99.0 + ia) / (100.0 + ia) * 100 - 100, 2)
    assert pa["same_end_as_ideal"]["1M"] is None
    assert pa["same_end_as_ideal"]["3M"] == round(((100.5 + ii + 62) / (100.0 + ia) - 1) * 100, 2)
    assert pi["6M"] is None and pa["6M"] is None and pa["3M"] == round(((100.5 + ia + 62) / (100.0 + ia) - 1) * 100, 2)
    assert pa["basis"] == "LIVE_DETECTION" and pi["basis"] == "SIGNAL_NEXT_OPEN"


def t_oos_delay_over_252():
    now = kst(2026, 12, 4)
    ss = M.closed_sessions(now, "2024-06-01")
    spx = _spx_lin(ss)
    sig = ss[-400]
    e = M.track(_entry(sig, ss[-399], ss[-120]), spx, now)
    pi, pa = e["perf"]["ideal"], e["perf"]["actual"]
    assert pi["1Y"] is not None and pa["1Y"] is None and pa["3M"] is not None
    assert all(pa["same_end_as_ideal"][h] is None for h in ("1M", "3M", "6M", "1Y"))


def t_oos_unconfirmed_bar_and_missing():
    ss = M.closed_sessions(kst(2026, 12, 4), "2026-01-01")
    allss = ss + [pd.Timestamp("2026-12-04")]
    spx = _spx_lin(allss)
    ideal = ss[-20]
    mid_session = datetime(2026, 12, 5, 1, 0, tzinfo=KST)
    e = M.track(_entry(ss[-21], ideal, ideal), spx, mid_session)
    assert e["perf"]["ideal"]["1M"] is None
    e = M.track(_entry(ss[-21], ideal, ideal), spx, kst(2026, 12, 5, 16, 45))
    assert e["perf"]["ideal"]["1M"] is not None
    e = M.track(_entry(ss[-60], ss[-59], ss[-59]), spx.drop(ss[-50]), kst(2026, 12, 4))
    assert e["perf"]["ideal"]["1M"] is None and e["perf"]["ideal"]["entry_open"] is not None
    keep = M.track(dict(e), None, kst(2026, 12, 4))
    assert keep["perf"] == e["perf"]


def t_oos_research_basis():
    ss = M.closed_sessions(kst(2026, 12, 4), "2026-06-01")
    e = M.track(_entry(ss[-10], ss[-9], ss[-7], kind="LIVE_OBS_REGISTERED"), _spx_lin(ss), kst(2026, 12, 4))
    assert e["perf"]["actual"]["basis"] == "RESEARCH_REPLAY_APPROX"


def t_oos_via_run():
    now = kst(2026, 12, 4)
    ss = M.closed_sessions(now, "2026-01-01")
    s = {d: 60.0 for d in ss}
    v = {d: 20.0 for d in ss}
    sig = ss[-80]
    v[sig] = 60.0 / 1.8
    det = kst(sig.year, sig.month, sig.day) + timedelta(days=1)
    out, led = full(det, {d: x for d, x in s.items() if d <= sig}, v, init())
    spx = pd.DataFrame({"open": 100.0, "low": 95.0, "close": 110.0}, index=pd.DatetimeIndex(ss))
    out, led = full(now, s, v, led, spx)
    p = led["signals"][0]["perf"]["ideal"]
    assert p["entry_open"] == 100.0 and p["1M"] == 10.0 and p["MAE_low_1M"] == -5.0 and p["3M"] == 10.0 and p["6M"] is None


def t_freshness_slot():
    assert R.report_slot(kst(2026, 12, 4, 16, 45)) == "SCHEDULED_WINDOW"
    assert R.report_slot(kst(2026, 12, 4, 17, 39)) == "SCHEDULED_WINDOW"
    assert R.report_slot(kst(2026, 12, 4, 9, 0)) == "OFF_WINDOW"
    ss, s, v = flat(kst(2026, 12, 4, 9, 0))
    out, _ = full(kst(2026, 12, 4, 9, 0), s, v, init())
    assert out["valid_for_report_date"] is None
    out, _ = full(NOW, *flat()[1:], init())
    assert out["valid_for_report_date"] == "2026-12-04"



def _publication_cases():
    ss, s, v = flat()
    good, ledger = full(NOW, s, v, init())
    retry = kst(2026, 12, 4, 17, 5)
    stale, _ = full(retry, {d: x for d, x in s.items() if d != ss[-1]}, v, ledger)
    error = F.build(retry, ledger, STATS)
    assert good["data_status"] == "OK"
    assert stale["data_status"] == "STALE"
    assert error["data_status"] == "ERROR"
    return good, stale, error, ledger


def t_publication_same_session_stale_preserves_good():
    good, stale, _, _ = _publication_cases()
    out = R.select_report_output(good, stale, STATS)
    for key in ("data_status", "latest", "generated_at_kst", "valid_for_report_date", "run_id", "sources"):
        assert out[key] == good[key], key
    assert out["latest_attempt"]["data_status"] == "STALE"
    assert out["latest_attempt"]["generated_at_kst"] == stale["generated_at_kst"]
    assert "재수집 STALE" in out["report_lines"][-1]
    assert "latest_attempt" not in good


def t_publication_failsafe_and_consecutive_retry():
    good, stale, error, _ = _publication_cases()
    out = R.select_report_output(R.select_report_output(good, stale, STATS), error, STATS)
    assert out["data_status"] == "OK" and out["latest"] == good["latest"]
    assert out["latest_attempt"]["data_status"] == "ERROR"
    assert sum("재수집" in line for line in out["report_lines"]) == 1
    assert out["generated_at_kst"] == good["generated_at_kst"]


def t_publication_fresh_ok_replaces():
    good, stale, _, ledger = _publication_cases()
    preserved = R.select_report_output(good, stale, STATS)
    fresh, _ = full(kst(2026, 12, 4, 17, 15), *flat()[1:], ledger)
    assert fresh["data_status"] == "OK"
    out = R.select_report_output(preserved, fresh, STATS)
    assert out == fresh and "latest_attempt" not in out


def t_publication_other_day_or_session_does_not_carry_ok():
    good, stale, _, ledger = _publication_cases()
    next_day = F.build(kst(2026, 12, 7), ledger, STATS)
    assert R.select_report_output(good, next_day, STATS) == next_day
    different = dict(stale, expected_latest_session="2026-12-02")
    assert R.select_report_output(good, different, STATS) == different
    assert R.select_report_output({}, stale, STATS) == stale


def t_publication_conflict_and_indeterminate_not_masked():
    good, stale, _, _ = _publication_cases()
    for status in ("CONFLICT", "INDETERMINATE"):
        candidate = dict(stale, data_status=status)
        assert R.select_report_output(good, candidate, STATS) == candidate


def t_publication_off_window_cannot_replace_today():
    good, _, _, ledger = _publication_cases()
    late, _ = full(kst(2026, 12, 4, 18, 0), *flat()[1:], ledger)
    assert late["valid_for_report_date"] is None
    out = R.select_report_output(good, late, STATS)
    assert out["valid_for_report_date"] == good["valid_for_report_date"]
    assert out["generated_at_kst"] == good["generated_at_kst"]
    assert out["latest_attempt"]["publication_reason"] == "OFF_WINDOW"
    assert out["latest_attempt"]["run_slot"] == "OFF_WINDOW"


def t_publication_never_promotes_bad_previous():
    good, stale, _, _ = _publication_cases()
    for previous in (
        dict(good, data_status="STALE"),
        dict(good, valid_for_report_date=None),
        dict(good, latest={"ratio": None}),
        dict(good, latest_session="2026-12-02"),
    ):
        assert R.select_report_output(previous, stale, STATS) == stale


def t_publication_preserves_ledger_alert_view():
    good, stale, _, ledger = _publication_cases()
    _, s, v = with_signal()
    signal_out, signal_ledger = full(NOW, s, v, init())
    assert len(signal_out["active_alerts"]) == 1
    # A degraded attempt can still produce valid historical ledger observations.
    candidate = dict(stale, active_alerts=signal_out["active_alerts"],
                     last_signal=signal_out["last_signal"])
    out = R.select_report_output(good, candidate, STATS)
    assert out["active_alerts"] == signal_out["active_alerts"]
    assert out["last_signal"] == signal_out["last_signal"]
    assert any("🔔" in line for line in out["report_lines"])


def t_publication_real_file_normal_and_failsafe():
    import json
    import tempfile
    from pathlib import Path
    from unittest.mock import patch
    good, stale, error, ledger = _publication_cases()
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.json"
        ledger_path = Path(tmp) / "ledger.json"
        with patch.object(M, "OUT_JSON", str(path)), patch.object(M, "LEDGER", str(ledger_path)):
            assert M.write_out(good, ledger) == good
            out = M.write_out(stale, ledger)
            assert out["data_status"] == "OK"
            assert json.loads(ledger_path.read_text()) == ledger
        # Failsafe uses the same writer, with a real F.build ERROR candidate.
        out = R.publish_report(path, error, STATS)
        assert out["latest_attempt"]["data_status"] == "ERROR"
        assert json.loads(path.read_text()) == out
        assert not path.with_name(path.name + ".tmp").exists()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("t_"):
            fn()
            print("ok", name)
