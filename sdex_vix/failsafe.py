"""수집 실패 시 출력. 표준 라이브러리만 사용. 장부는 읽기만 하고 절대 수정하지 않음."""
import json, os
from datetime import datetime, timezone
from report import build_alert_view, render_lines, report_slot, KST

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_JSON = os.path.join(ROOT, "output", "sdex_vix.json")
LEDGER = os.path.join(ROOT, "sdex_vix", "state", "ledger.json")
STATS = os.path.join(ROOT, "sdex_vix", "history_stats.json")


def load(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return {}


def build(now, ledger_doc, stats):
    out = {"schema": "sdex-vix/v2", "mode": "OBSERVATION_ONLY", "action": "NO_ACTION_SIGNAL", "generated_at_kst": now.astimezone(KST).isoformat(timespec="seconds"), "run_date_kst": now.astimezone(KST).date().isoformat(), "run_slot": report_slot(now), "valid_for_report_date": now.astimezone(KST).date().isoformat() if report_slot(now) != "OFF_WINDOW" else None, "run_id": os.environ.get("GITHUB_RUN_ID"), "data_status": "ERROR", "latest": None, **build_alert_view(now, ledger_doc)}
    out["report_lines"] = render_lines(out, stats)
    return out


if __name__ == "__main__":
    out = build(datetime.now(timezone.utc), load(LEDGER), load(STATS))
    os.makedirs(os.path.dirname(OUT_JSON), exist_ok=True)
    with open(OUT_JSON, "w") as f:
        json.dump(out, f, indent=1, ensure_ascii=False)
    print("\n".join(out["report_lines"]))
