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


@pytest.mark.parametrize("fail_first,visible_after,code,sent", [
    (0, 0, 0, 1),   # normal
    (0, 3, 0, 1),   # GitHub lists the run late: no second dispatch
    (1, 0, 0, 2),   # first dispatch fails, second works
    (9, 0, 1, 3),   # GitHub down: gives up after three
])
def test_start_step(tmp_path, fail_first, visible_after, code, sent):
    gh = tmp_path / "gh"
    gh.write_text(f"""#!/bin/bash
cd {tmp_path}
if [ "$1" = workflow ]; then
  echo x >> sent
  [ $(wc -l < sent) -gt {fail_first} ] && touch ok && exit 0
  exit 1
fi
echo x >> polls
if [ -f ok ] && [ $(wc -l < polls) -gt {visible_after} ]; then echo 1; else echo 0; fi
""")
    gh.chmod(0o755)
    (tmp_path / "sleep").write_text("#!/bin/bash\n")
    (tmp_path / "sleep").chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GH_REPO": "o/r"}
    r = subprocess.run(["bash", "-e", "-c", JOB["steps"][0]["run"]], env=env, capture_output=True, text=True)
    assert r.returncode == code, r.stdout + r.stderr
    assert len((tmp_path / "sent").read_text().split()) == sent
