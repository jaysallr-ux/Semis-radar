"""How guru_web.yml starts guru_pod.yml. The shell step runs here for real against a fake gh."""
import os
import subprocess
from pathlib import Path

import pytest
import yaml

WF = Path(__file__).resolve().parents[1] / ".github" / "workflows"
WEB = yaml.safe_load((WF / "guru_web.yml").read_text(encoding="utf-8"))
POD = yaml.safe_load((WF / "guru_pod.yml").read_text(encoding="utf-8"))
JOB = WEB["jobs"]["start_audio"]


def test_only_one_way_to_start():
    assert list(POD[True]) == ["workflow_dispatch"]  # yaml reads the key "on" as True


def test_web_schedule_unchanged():
    assert [s["cron"] for s in WEB[True]["schedule"]] == ["5 1 * * *", "5 12 * * *"]


def test_skips_after_failure_or_guard_and_never_fails_the_web_run():
    assert JOB["needs"] == "collect"
    assert "always()" not in JOB["if"] and "failure()" not in JOB["if"]  # so a failed collect skips it
    assert "needs.collect.outputs.collected == 'true'" in JOB["if"]
    assert WEB["jobs"]["collect"]["outputs"]["collected"] == "${{ steps.guard.outputs.run }}"
    assert JOB["continue-on-error"] is True


def test_token_rights_are_separate():
    assert JOB["permissions"] == {"actions": "write"}
    assert WEB["permissions"] == {"contents": "write"}


def test_title_carries_the_web_run():
    assert "web_run" in POD[True]["workflow_dispatch"]["inputs"]
    assert "format(' (web {0})', inputs.web_run)" in POD["run-name"]
    assert JOB["steps"][0]["env"]["WEB_RUN"] == "${{ github.run_id }}-${{ github.run_attempt }}"


FAKE_GH = """#!/bin/bash
cd "$FAKE_DIR"
now=$(cat clock)
if [ "$1" = workflow ]; then
  echo x >> sent
  n=$(wc -l < sent)
  arg="${!#}"
  if [ "$n" -gt "$REJECT" ]; then echo "$now guru-pod-feed (web ${arg#web_run=})" >> runs; exit 0; fi
  [ "$LOST" = 1 ] && echo "$now guru-pod-feed (web ${arg#web_run=})" >> runs
  exit 1
fi
[ "$LIST_DOWN" = 1 ] && exit 1
[ -n "$OTHER" ] && echo "$OTHER"
while read -r at title; do [ $((now - at)) -ge "$DELAY" ] && echo "$title"; done < runs
exit 0
"""


def start(tmp_path, reject=0, lost=0, delay=0, list_down=0, other=""):
    """Runs the real step. sleep only moves a fake clock."""
    for name, body in {"gh": FAKE_GH, "sleep": '#!/bin/bash\necho $(( $(cat "$FAKE_DIR/clock") + $1 )) > "$FAKE_DIR/clock"\n'}.items():
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    (tmp_path / "clock").write_text("0")
    (tmp_path / "runs").write_text("")
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GH_REPO": "o/r", "WEB_RUN": "777-1",
           "FAKE_DIR": str(tmp_path), "REJECT": str(reject), "LOST": str(lost), "DELAY": str(delay),
           "LIST_DOWN": str(list_down), "OTHER": other}
    r = subprocess.run(["bash", "-e", "-c", JOB["steps"][0]["run"]], env=env, capture_output=True, text=True)
    return r.returncode, len((tmp_path / "sent").read_text().split()), int((tmp_path / "clock").read_text())


def test_normal(tmp_path):
    assert start(tmp_path)[:2] == (0, 1)


@pytest.mark.parametrize("delay", [50, 120])
def test_accepted_but_listed_late_is_not_requested_again(tmp_path, delay):
    assert start(tmp_path, delay=delay)[:2] == (0, 1)


def test_accepted_but_list_keeps_failing_is_not_requested_again(tmp_path):
    code, sent, seconds = start(tmp_path, list_down=1)
    assert (code, sent) == (1, 1) and seconds <= 180


@pytest.mark.parametrize("other", ["guru-pod-feed", "guru-pod-feed (web 776-1)", "guru-pod-feed (web 777-2)", "guru-pod-feed (web 777-11)"])
def test_other_runs_do_not_count(tmp_path, other):
    assert start(tmp_path, reject=9, other=other)[:2] == (1, 3)


def test_rejected_once_then_accepted(tmp_path):
    assert start(tmp_path, reject=1)[:2] == (0, 2)


def test_error_answer_but_run_exists(tmp_path):
    assert start(tmp_path, reject=9, lost=1)[:2] == (0, 1)


def test_worst_case_fits_the_job_time(tmp_path):
    _, _, seconds = start(tmp_path, reject=2, list_down=1)
    assert seconds <= 210 < JOB["timeout-minutes"] * 60
