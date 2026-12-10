"""Tests for audit_coverage.py logging_status handling. Run: python -m pytest guru_manifest/test_audit_coverage.py -q"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit_coverage as ac  # noqa: E402

TODAY = "2026-12-10"
UP = {"x": "2026-12-10T10:16:20+09:00", "yt": "2026-12-10T10:10:39+09:00", "web": "2026-12-10T10:05:39+09:00"}
OLD = {"x": "2026-12-08T10:15:49+09:00", "yt": "2026-12-08T10:10:41+09:00", "web": "2026-12-08T10:05:35+09:00"}
RIDS = ["R001", "R002", "R003"]


@pytest.fixture
def repo(tmp_path):
    d = tmp_path / "guru_manifest" / "data"
    d.mkdir(parents=True)
    win = {f: {"lower_exclusive": OLD[f], "upper": UP[f]} for f in UP}
    main = {"built_at": f"{TODAY}T10:40:41+09:00", "window": win, "expected_records": 3, "rids": RIDS,
            "records": [{"rid": r, "person": "P"} for r in RIDS]}
    catch = {"sets": [dict(main, set="C2")]}
    (d / "manifest.json").write_text(json.dumps(main), encoding="utf-8")
    (d / "manifest_catchup.json").write_text(json.dumps(catch), encoding="utf-8")
    return tmp_path


def log(daily_status, cov_status, cited="R001 R002", noise="R003", hold=""):
    daily = [""] * 21
    daily[0], daily[1], daily[3], daily[9], daily[20] = f"{TODAY}T18:20:30+09:00", "DAILY", "DAILY", "🟢0 ⚪1 🔴1 ❓2", daily_status
    cov = [""] * 21
    cov[0], cov[1], cov[3], cov[20] = f"{TODAY}T18:20:30+09:00", "COVERAGE", "COVERAGE", cov_status
    cov[18] = f"expected=3 | set=C2 | cited={cited} | noise={noise}" + (f" | hold={hold}" if hold else "")
    return [["header"] * 21, daily, cov]


def snap(points=UP, counts=("0", "1", "1", "2")):
    r = [""] * 46
    r[0], r[1] = f"{TODAY}T18:20:30+09:00", "11AM"
    r[4], r[7], r[11], r[14] = "❓", "⚪", "❓", "🔴"
    r[17], r[18], r[19], r[20] = counts
    r[40], r[42], r[44] = points["x"], points["yt"], points["web"]
    return [["h"] * 46, r]


def run(repo, lg, sn, mode="1800"):
    return ac.audit(repo, lg, sn, None, None, mode, TODAY)


def test_ok_passes_quietly(repo):
    r = run(repo, log("OK", "OK"), snap(), mode="1120")
    assert r["verdict"] == "PASS" and not r["notify"]


def test_recovered_ok_passes(repo):
    r = run(repo, log("RECOVERED_OK", "RECOVERED_OK"), snap())
    assert r["verdict"] == "PASS_RECOVERED" and r["notify"]


def test_recovered_partial_passes_with_warning(repo):
    for mode in ("1120", "1800"):
        r = run(repo, log("RECOVERED_PARTIAL", "RECOVERED_PARTIAL"), snap(), mode)
        assert r["verdict"] == "PASS_WARN" and r["notify"]


def test_recovered_partial_still_needs_checkpoints(repo):
    r = run(repo, log("RECOVERED_PARTIAL", "RECOVERED_PARTIAL"), snap(OLD))
    assert r["verdict"] == "FAIL"
    assert any("체크포인트" in i for i in r["items"])


def test_recovered_partial_still_needs_full_ledger(repo):
    r = run(repo, log("RECOVERED_PARTIAL", "RECOVERED_PARTIAL", cited="R001", noise="R003"), snap())
    assert r["verdict"] == "FAIL"
    assert any(i.startswith("누락") for i in r["items"])


@pytest.mark.parametrize("st", ["PARTIAL", "FAIL", "WHATEVER"])
def test_bad_status_fails(repo, st):
    r = run(repo, log(st, "OK"), snap())
    assert r["verdict"] == "FAIL"
    assert any(i.startswith("상태: DAILY") for i in r["items"])
    r = run(repo, log("OK", st), snap())
    assert r["verdict"] == "FAIL"
    assert any(i.startswith("상태: COVERAGE") for i in r["items"])


def test_hold_does_not_excuse_checkpoints_when_recovered(repo):
    r = run(repo, log("RECOVERED_PARTIAL", "RECOVERED_PARTIAL", hold="x,yt,web"), snap(OLD))
    assert r["verdict"] == "FAIL"
    assert sum("체크포인트" in i for i in r["items"]) == 3


def test_hold_still_works_for_normal_runs(repo):
    # existing rule for OK runs is unchanged: a held feed may keep its old checkpoint
    r = run(repo, log("OK", "OK", hold="x,yt,web"), snap(OLD), mode="1120")
    assert r["verdict"] == "PASS"


@pytest.mark.parametrize("d,c", [("RECOVERED_PARTIAL", "RECOVERED_OK"), ("OK", "RECOVERED_PARTIAL"), ("RECOVERED_OK", "")])
def test_daily_coverage_status_must_match(repo, d, c):
    r = run(repo, log(d, c), snap())
    assert r["verdict"] == "FAIL"
    assert any(i.startswith("상태 불일치") for i in r["items"])


def test_blank_and_ok_count_as_same_status(repo):
    r = run(repo, log("", "OK"), snap(), mode="1120")
    assert r["verdict"] == "PASS"


def test_t1_counts_must_match_stances(repo):
    # DAILY says 0/1/1/2 and so do the counts, but the four stance cells give 0/1/1/2 only if counts are right
    lg = log("RECOVERED_PARTIAL", "RECOVERED_PARTIAL")
    lg[1][9] = "🟢1 ⚪1 🔴1 ❓1"
    r = run(repo, lg, snap(counts=("1", "1", "1", "1")))
    assert r["verdict"] == "FAIL"
    assert any(i.startswith("스냅샷 T1 집계") for i in r["items"])


@pytest.mark.parametrize("blank", [0, 1, 2, 3])
def test_t1_count_blank_fails(repo, blank):
    counts = ["0", "1", "1", "2"]
    counts[blank] = ""
    r = run(repo, log("OK", "OK"), snap(counts=tuple(counts)), mode="1120")
    assert r["verdict"] == "FAIL"
    assert any(i.startswith("스냅샷 T1 집계 빈칸") for i in r["items"])
