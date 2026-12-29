"""Is each free X source still working, and tell the owner when one is not.

check()      every run: asks each source for something it must be able to answer, remembers since when it fails.
main()       workflow step: keeps one GitHub issue open while something is broken, mentioning the owner so GitHub
             mails him (checked 2026-12-29). Says when it changes, reminds every 3 days, closes the issue by itself when all is well again.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import requests

ROOT = Path(__file__).resolve().parent
FEED = ROOT / "data" / "feed.json"
TITLE = "[자동] X 수집 통로 막힘"
MARK = "<!-- guru-x-health:"
REMIND = timedelta(days=3)
STALE_LIST, STALE_INBOX = timedelta(hours=48), timedelta(hours=36)
NAMES = {"list": "X 공개 리스트", "oembed": "X oEmbed", "fx": "FxTwitter", "inbox": "Pickle 글 번호 수집", "run": "수집기 실행"}
EFFECT = {
    "list": "새 글의 사진, 영상, 인용 글을 못 받음. 글 번호는 Pickle로, 글자는 oEmbed로 계속 받음",
    "oembed": "리스트에 없는 글과 답글을 못 받음. 리스트에 있는 글은 계속 받음",
    "fx": "280자 넘는 글의 뒷부분과 답글 맥락을 못 받음. 앞부분은 계속 받음",
    "inbox": "답글과 리스트에 안 뜨는 글을 놓칠 수 있음. 리스트에 있는 글은 계속 받음",
    "run": "X 피드가 갱신되지 않음",
}
NEED = {"fx": 2}  # a volunteer server has short outages: speak up on the second failed run in a row


def _ts(s) -> datetime | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def check(stats: dict, selftest: str | None, fx_ok: bool | None, inbox: dict, prev: dict | None, now: datetime) -> dict:
    """{source: {ok, detail, fails, since, alert}}. since/fails carry over from the previous feed."""
    lst, newest = str(stats.get("list") or "미설정"), _ts(stats.get("list_newest"))
    found: dict[str, str | None] = {"list": None, "oembed": None, "inbox": None}
    if not lst.startswith("ok"):
        found["list"] = f"응답 {lst}"
    elif stats.get("list_posts", 0) >= 15 and not stats.get("list_with_media_or_quote"):
        found["list"] = "형식이 바뀜: 사진, 영상, 인용 글이 하나도 안 읽힘"
    elif newest and now - newest > STALE_LIST:
        found["list"] = f"멈춰 있음: 가장 새 글이 {newest:%m/%d %H:%M} UTC"
    if selftest is not None and "oembed ok" not in selftest:
        found["oembed"] = str(selftest)[-80:]
    if fx_ok is not None:
        found["fx"] = None if fx_ok else "확인용 글을 돌려주지 않음"
    at = _ts(inbox.get("latest_collected_at"))
    if not at or now - at > STALE_INBOX:
        found["inbox"] = f"마지막 수집 {at:%m/%d %H:%M}" if at else "최근 파일 없음"
    out = {}
    for k, bad in found.items():
        p = (prev or {}).get(k) or {}
        fails = (p.get("fails") or 0) + 1 if bad else 0
        out[k] = {"ok": not bad, "detail": bad, "fails": fails,
                  "since": (p.get("since") if p.get("fails") else now.isoformat(timespec="seconds")) if bad else None,
                  "alert": bool(bad) and fails >= NEED.get(k, 1)}
    return out


def warnings(health: dict) -> list[dict]:
    return [{"code": f"{k}_down", "alert": h["alert"], "text": f"{NAMES[k]} 막힘 ({h['detail']}). {EFFECT[k]}"}
            for k, h in health.items() if not h["ok"]]


def body(broken: dict, health: dict, owner: str) -> str:
    lines = [f"@{owner} X 글을 가져오는 통로에 문제가 생겼습니다.", ""]
    for k, h in broken.items():
        lines += [f"### {NAMES[k]}", f"- 상태: {h['detail']}", f"- 시작: {h['since']}", f"- 영향: {EFFECT[k]}", ""]
    good = [NAMES[k] for k, h in health.items() if h["ok"]]
    lines += [f"정상인 통로: {', '.join(good) if good else '없음'}", "",
              "이 글을 Claude에게 그대로 붙여넣으면 원인을 확인하고 다른 방법을 찾을 수 있습니다. 전부 복구되면 이 글은 자동으로 닫힙니다."]
    return "\n".join(lines)


class GitHub:
    def __init__(self, repo: str, token: str):
        self.base, self.h = f"https://api.github.com/repos/{repo}", {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def __call__(self, method: str, path: str, **data):
        r = requests.request(method, self.base + path, headers=self.h, timeout=30, **({"params": data} if method == "GET" else {"json": data}))
        r.raise_for_status()
        return r.json()


def sync(health: dict, api: Callable, owner: str, now: datetime) -> str:
    """Bring the one issue in line with the current state. Returns what was done."""
    broken = {k: h for k, h in health.items() if h.get("alert")}
    mine = [i for i in api("GET", "/issues", state="open", per_page=100)
            if i.get("title") == TITLE and MARK in (i.get("body") or "") and (i.get("user") or {}).get("type") == "Bot"]
    cur = mine[0] if mine else None
    for extra in mine[1:]:  # GitHub's list can lag a few seconds, so two runs close together may both open one
        api("PATCH", f"/issues/{extra['number']}", state="closed")
    if not broken:
        # a source that failed once but is still below its threshold is not a recovery
        if not cur or any(not h["ok"] for h in health.values()):
            return "nothing to report"
        api("POST", f"/issues/{cur['number']}/comments", body="전부 복구됐습니다. 자동으로 닫습니다.")
        api("PATCH", f"/issues/{cur['number']}", state="closed")
        return "closed"
    key = ",".join(sorted(broken))
    text = body(broken, health, owner) + f"\n\n{MARK}{key}|{now.isoformat(timespec='seconds')} -->"
    if not cur:
        api("POST", "/issues", title=TITLE, body=text)  # the @mention in the text is what mails him
        return f"opened: {key}"
    was, _, at = cur["body"].split(MARK, 1)[1].split(" -->")[0].partition("|")
    if was == key and _ts(at) and now - _ts(at) < REMIND:
        return "already reported"
    note = "아직 막혀 있습니다." if was == key else "막힌 통로가 바뀌었습니다."
    api("PATCH", f"/issues/{cur['number']}", body=text)
    api("POST", f"/issues/{cur['number']}/comments", body=f"@{owner} {note} 현재: {', '.join(NAMES[k] for k in sorted(broken))}")
    return f"updated: {key}"


def main() -> int:
    now = datetime.now(timezone.utc)
    repo = os.environ["GITHUB_REPOSITORY"]
    if "--crashed" in sys.argv:
        health = {"run": {"ok": False, "alert": True, "detail": f"실행 실패, 기록: {os.environ.get('RUN_URL', '')}", "since": now.isoformat(timespec="seconds")}}
    else:
        health = json.loads(FEED.read_text(encoding="utf-8")).get("source_health") or {}
    try:
        print("health issue:", sync(health, GitHub(repo, os.environ["GITHUB_TOKEN"]), repo.split("/")[0], now))
    except Exception as e:  # the feed is already saved; a failed notice must not hide that
        print(f"::error::알림 등록 실패: {str(e)[:120]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
