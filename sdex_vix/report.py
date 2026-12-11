"""보고 문구·재안내 로직. 표준 라이브러리만 사용 (실패 안전 경로에서도 import 가능)."""
from datetime import datetime, date, timedelta, time as dtime
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
REANNOUNCE_WEEKDAYS = 5
WINDOW = (dtime(16, 30), dtime(17, 39))
NASDAQ_MANUAL = "https://indexes.nasdaq.com/Index/Overview/SDEX"
LIVE_KINDS = ("NEW", "RECOVERED", "LIVE_OBS_REGISTERED")


def report_slot(now):
    t = now.astimezone(KST).time()
    return "SCHEDULED_WINDOW" if WINDOW[0] <= t <= WINDOW[1] else "OFF_WINDOW"


def weekdays_between(d0, d1):
    n, d = 0, d0
    while d < d1:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n += 1
    return n


def build_alert_view(now, ledger_doc):
    today = now.astimezone(KST).date()
    active = []
    for e in ledger_doc.get("signals", []):
        if not e.get("alert") or not e.get("first_detected_at"):
            continue
        det = date.fromisoformat(e["first_detected_at"][:10])
        age = weekdays_between(det, today)
        if age < REANNOUNCE_WEEKDAYS:
            a = {k: e.get(k) for k in ("signal_date", "ratio", "first_detected_at", "delay_sessions", "kind", "ideal_entry_session", "actual_entry_session")}
            a["announce"] = "FIRST" if age == 0 else "REMINDER"
            a["announce_day"] = age + 1
            active.append(a)
    live = [e for e in ledger_doc.get("signals", []) if e.get("kind") in LIVE_KINDS]
    last = live[-1] if live else None
    return {"active_alerts": active, "last_signal": None if last is None else {k: last.get(k) for k in ("signal_date", "ratio", "kind", "first_detected_at", "delay_sessions", "perf")}}


def render_lines(out, stats):
    st, lt = out.get("data_status"), out.get("latest") or {}
    lines = []
    for a in out.get("active_alerts", []):
        tag = "" if a["announce"] == "FIRST" else f" [재안내 {a['announce_day']}/{REANNOUNCE_WEEKDAYS}]"
        if a["kind"] == "NEW":
            lines.append(f"🔔 SDEX/VIX {a['ratio']:.2f} — 투매 신호 발생{tag} (신호일 {a['signal_date']}, 20거래일 유지 조건 충족) | 과거 1개월 상승률 {stats.get('1M_up_pct')}% / 중앙값 {stats.get('1M_median_pct', 0):+.2f}% | 역사적 최악 추가 하락 {stats.get('worst_MAE_pct')}% | 관측 전용")
        else:
            lines.append(f"🔔 과거 투매 신호 복구 탐지{tag} — 신호일 {a['signal_date']} / 최초 탐지 {a['first_detected_at'][:10]} / 지연 {a['delay_sessions']}거래일 (비율 {a['ratio']:.2f}) | 관측 전용")
    ls = out.get("last_signal")
    tail = f" | 최근 신호 {ls['signal_date']}" if ls else ""
    if st == "OK":
        lines.append(f"🟢 SDEX/VIX {lt['ratio']:.2f} | 신규 투매 신호 없음{tail}" if not out.get("active_alerts") else f"🟢 SDEX/VIX 현재 {lt['ratio']:.2f}{tail}")
    elif st == "INDETERMINATE":
        ws = out.get("window_status") or {}
        bad = [f"{d} 결측" for d in ws.get("missing", [])] + [f"{d} 충돌" for d in ws.get("conflict", [])]
        lines.append(f"⚠️ SDEX/VIX {lt['ratio']:.2f} 판정 보류 — 최근 20거래일 결측·충돌로 판정 불가 ({', '.join(bad)}){tail}")
    elif st == "CONFLICT":
        lines.append(f"⚠️ SDEX/VIX 판정 보류 — 원천 데이터 충돌 ({lt.get('note')}){tail}")
    elif st == "ERROR":
        lines.append(f"⚠️ SDEX/VIX 수집 실패 (워크플로우 오류) — 오늘 판정 보류, 기존 탐지 신호는 위에 유지{tail}")
    else:
        lines.append(f"⚠️ SDEX/VIX 판정 보류 — 데이터 갱신 지연 ({out.get('expected_latest_session')} {lt.get('note') or '미수신'}) | Nasdaq 공식 SDEX 수동 확인: {NASDAQ_MANUAL} (수동 확인값은 자동 판정에 반영 안 함){tail}")
    return lines


def select_report_output(previous, candidate, stats):
    """Keep verified in-window OK data on a same-report-day degraded retry.

    The candidate remains separately auditable. A new in-window conflict or
    indeterminate result is not masked; neither is a failure on another day.
    Off-window runs cannot displace a valid same-day OK report.
    """
    if not isinstance(previous, dict):
        return candidate
    latest = previous.get("latest") or {}
    day = candidate.get("run_date_kst")
    session = previous.get("expected_latest_session")
    previous_ok = (
        previous.get("schema") == candidate.get("schema") == "sdex-vix/v2"
        and previous.get("data_status") == "OK"
        and previous.get("run_slot") == "SCHEDULED_WINDOW"
        and bool(day)
        and previous.get("run_date_kst") == previous.get("valid_for_report_date") == day
        and bool(session) and previous.get("latest_session") == session
        and isinstance(latest, dict) and isinstance(latest.get("ratio"), (int, float))
    )
    if not previous_ok:
        return candidate
    off_window = candidate.get("run_slot") == "OFF_WINDOW"
    same_window = (
        candidate.get("run_slot") == "SCHEDULED_WINDOW"
        and candidate.get("valid_for_report_date") == day
    )
    status = candidate.get("data_status")
    same_session_failure = same_window and (
        (status == "STALE" and candidate.get("expected_latest_session") == session)
        or (status == "ERROR" and candidate.get("expected_latest_session") in (None, session))
    )
    if not (off_window or same_session_failure):
        return candidate

    out = dict(previous)
    # In-window collection can still discover historical ledger signals or
    # update performance, even if the current observation is missing.
    if same_session_failure:
        for key in ("active_alerts", "last_signal"):
            if key in candidate:
                out[key] = candidate[key]
    out["latest_attempt"] = {
        key: candidate.get(key) for key in (
            "generated_at_kst", "run_id", "run_date_kst", "run_slot",
            "valid_for_report_date", "data_status", "expected_latest_session",
            "latest_session", "latest", "sources", "window_status",
        )
    }
    reason = "OFF_WINDOW" if off_window else "SAME_SESSION_DEGRADED_RETRY"
    out["latest_attempt"]["publication_reason"] = reason
    # Re-render instead of stacking warning lines on consecutive failures.
    out["report_lines"] = render_lines(out, out.get("history_stats") or stats)
    if off_window:
        out["report_lines"].append(
            f"⚠️ SDEX/VIX 후속 수집 {status} ({candidate.get('generated_at_kst')})"
            " — 보고 창 밖 실행, 같은 보고일 기존 정상 관측 유지"
        )
    else:
        out["report_lines"].append(
            f"⚠️ SDEX/VIX 재수집 {status} ({candidate.get('generated_at_kst')})"
            " — 같은 관측일 기존 정상 결과 유지 (재수집 자체는 실패/지연)"
        )
    return out


def publish_report(path, candidate, stats):
    """Shared atomic output publication for both normal and failsafe paths."""
    import json
    from pathlib import Path
    path = Path(path)
    try:
        previous = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}
    out = select_report_output(previous, candidate, stats)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)
    return out
