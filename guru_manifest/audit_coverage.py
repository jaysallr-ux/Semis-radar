# Macro Guru 11:00 report audit (read-only). Used by the 11:20 and 18:00 Claude audit tasks.
# usage: python3 -I audit_coverage.py --repo /tmp/sr --log log.json --snapshot snap.json \
#            [--meta meta.json --records recs.json] --mode 1120|1800 [--today YYYY-MM-DD]
# Input files hold the Sheets get_values result as returned ({"range":..,"values":[..]}) or a bare values list.
# Prints one JSON object: {"verdict": PASS|PASS_RECOVERED|PASS_WARN|FAIL|NO_RECORD|ERROR, "notify": bool, "message": "...", ...}
#
# logging_status (log column U) of today's last DAILY and last COVERAGE row:
#   OK / "" (old rows)   all steps done                                   -> PASS
#   RECOVERED_OK         missed report fully restored                     -> PASS_RECOVERED
#   RECOVERED_PARTIAL    ledger + save done, some outside checks not done -> PASS_WARN (always notifies)
#   PARTIAL              ledger or a required step not done              -> FAIL
#   FAIL                 run failed                                       -> FAIL
# A RECOVERED_* status is only accepted when every code check below also passes (full ledger, checkpoints at the
# ledger set's upper, DAILY = snapshot, snapshot saved today); this script reads the sheet back, so a pass also
# means the save was re-read. The status never overrides a failed check.
# Also: the last DAILY and COVERAGE must carry the same status; under RECOVERED_* a hold= in COVERAGE does not
# excuse a checkpoint; the snapshot's T1 counts (R..U) must match its four stance cells.
import argparse, json, re, sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
RID = re.compile(r"R\d{3}")
COL = {"ts": 0, "run_type": 1, "event_type": 3, "summary": 18, "logging_status": 20}
SNAP = {"run_time": 0, "report_type": 1, "x": 40, "yt": 42, "web": 44}
FAIL_REASON_KO = {"FAIL_LEDGER": "장부 확인 실패", "FAIL_RUN": "보고 실행 실패"}
T1 = {"Andy Constan": (4, 28, 5), "Cem Karsan": (7, 29, 8), "Warren Pies": (11, 30, 12), "Darius Dale": (14, 31, 15)}  # stance, last_known, confirmed (v2.8: E/AC/F columns moved from Newton to Constan)
STATE_EVENTS = ("STANCE_CHANGE", "RECONFIRMATION", "CORRECTION", "WINDOW_REVISION")
LS_PASS = ("OK", "")
LS_RECOVERED = ("RECOVERED_OK", "RECOVERED_PARTIAL")
LS_FAIL_KO = {"PARTIAL": "장부 또는 필수 처리 미완료", "FAIL": "실행 실패"}
RERUN = "ChatGPT에서 '11시 보고 지금 돌려'라고 하면 돼. 21:05 전에 돌리면 오늘 장부와 정확히 맞고, 넘기면 다음 날 보충 장부(C2)로 따라잡아."
RERUN_1800 = "21:05 전에 ChatGPT에서 '11시 보고 지금 돌려'라고 하면 오늘 장부와 정확히 맞아. 넘기면 다음 날 보충 장부(C2)로 따라잡아."


def rows(path):
    if not path or not Path(path).exists():
        return None
    v = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(v, dict):
        v = v.get("values", [])
    return [[("" if c is None else str(c)) for c in r] for r in (v or [])]


def cell(r, i):
    return r[i].strip() if i < len(r) else ""


def parse_summary(s):
    # key=value fields separated by " | "; tolerant of a missing "|" before a known key (e.g. "set=C2 cited=...")
    keys = r"(?:expected|set|cited|noise|hold|status|src|run|reason|stage|detail)"
    kv = {}
    for m in re.finditer(r"\b(" + keys + r")=(.*?)(?=\s*\|?\s*\b" + keys + r"=|$)", (s or "").strip(), re.I | re.S):
        kv[m.group(1).lower()] = m.group(2).strip().strip("|").strip()
    exp = kv.get("expected", "")
    st = kv.get("set", "main") or "main"
    status = kv.get("status", "").upper()
    legacy = not status
    if legacy:  # rows without status= (v2.7.1 format)
        status = "OK" if exp.isdigit() and st.lower() != "none" else "FAIL_LEDGER"
    return {"status": status, "legacy": legacy, "expected": exp, "set": st, "src": kv.get("src", "github"),
            "run": kv.get("run", "11AM" if legacy else ""), "reason": kv.get("reason", ""), "stage": kv.get("stage", ""),
            "detail": kv.get("detail", ""), "hold": [h for h in re.split(r"[\s,]+", kv.get("hold", "")) if h and h != "none"],
            "cited": RID.findall(kv.get("cited", "")), "noise": RID.findall(kv.get("noise", ""))}


def ledger(repo, set_id):
    main = json.loads((repo / "guru_manifest/data/manifest.json").read_text(encoding="utf-8"))
    cpath = repo / "guru_manifest/data/manifest_catchup.json"
    catch = json.loads(cpath.read_text(encoding="utf-8")) if cpath.exists() else {"sets": []}
    if set_id == "main":
        return main, catch, main
    for s in catch.get("sets", []):
        if s.get("set") == set_id:
            return main, catch, s
    return main, catch, None


def audit(repo, log, snap, meta, recs, mode, today):
    mmdd = today[5:7] + "/" + today[8:10]
    out = {"verdict": "FAIL", "notify": True, "items": []}
    items = out["items"]
    body = [r for r in (log or [])[1:] if cell(r, COL["ts"]).startswith(today)]
    daily = [r for r in body if cell(r, COL["run_type"]) == "DAILY"]
    cov = [r for r in body if "COVERAGE" in (cell(r, COL["run_type"]), cell(r, COL["event_type"]))]
    if not daily and not cov:
        out["verdict"] = "NO_RECORD"
        out["message"] = (f"Macro Guru 11시 보고 기록 없음 ({mmdd})\n" + RERUN if mode == "1120"
                          else f"Macro Guru 18시 감사: 오늘 보고 기록 아직 없음 ({mmdd})\n" + RERUN_1800)
        return out
    # logging_status of the latest DAILY / COVERAGE rows
    ls = {}
    for kind, rs in (("DAILY", daily), ("COVERAGE", cov)):
        if rs:
            ls[kind] = cell(rs[-1], COL["logging_status"]).upper()
    for kind, st in ls.items():
        if st in LS_FAIL_KO:
            items.append(f"상태: {kind} {st} ({LS_FAIL_KO[st]})")
        elif st not in LS_PASS + LS_RECOVERED:
            items.append(f"상태: {kind} 알 수 없는 logging_status '{st}'")
    if len(ls) == 2 and (ls["DAILY"] or "OK") != (ls["COVERAGE"] or "OK"):
        items.append(f"상태 불일치: DAILY {ls['DAILY'] or 'OK'} ≠ COVERAGE {ls['COVERAGE'] or 'OK'}")
    recovered_status = any(v in LS_RECOVERED for v in ls.values())
    last = parse_summary(cell(cov[-1], COL["summary"])) if cov else None
    earlier_bad = any(parse_summary(cell(r, COL["summary"]))["status"] != "OK" for r in cov[:-1])
    head = []
    ok_ledger = False
    if not cov:
        items.append("COVERAGE 행 없음")
    elif last["status"] != "OK":
        why = " · ".join(x for x in (last["stage"], last["reason"]) if x) or ("expected=NA / set=none" if last["legacy"] else "")
        items.append(f"상태: {FAIL_REASON_KO.get(last['status'], last['status'])}" + (f" ({why})" if why else "")
                     + (f" · {last['detail']}" if last["detail"] else ""))
    else:
        main, catch, L = ledger(repo, last["set"])
        if not main.get("built_at", "").startswith(today):
            items.append("장부 날짜 아님")
        if L is None:
            items.append(f"보충 장부 {last['set']} 없음")
        else:
            rids, exp = L.get("rids", []), L.get("expected_records")
            if len(rids) != exp:
                items.append(f"수집기 이상: 장부 rids {len(rids)}개 ≠ expected {exp}")
            if str(exp) != last["expected"]:
                items.append(f"expected 불일치 (장부 {exp}, 기록 {last['expected']})")
            cited, noise = last["cited"], last["noise"]
            both = cited + noise
            dup = sorted({r for r in both if both.count(r) > 1})
            person = {r["rid"]: r.get("person", "?") for r in L.get("records", [])}
            miss = [r for r in rids if r not in both]
            unknown = sorted({r for r in both if r not in rids})
            head.append(f"장부 {exp}건({last['set']}·{last['src']}) · 기록된 처리 cited {len(cited)} / noise {len(noise)}")
            if miss:
                items.append("누락: " + ", ".join(f"{r}({person.get(r, '?')})" for r in miss))
            if dup:
                items.append("중복: " + ", ".join(dup))
            if unknown:
                items.append("장부에 없는 번호: " + ", ".join(unknown))
            ok_ledger = not items
            # completion: DAILY + snapshot saved today + checkpoints advanced to the used set's upper
            good_daily = daily[-1:] if ls.get("DAILY", "") in LS_PASS + LS_RECOVERED else []
            if not daily:
                items.append("미완료: 오늘 DAILY 행 없음")
            elif not good_daily:
                pass  # status problem already listed above
            elif snap and len(snap) > 1:
                sv = snap[1]
                want = f"🟢{cell(sv, 17)} ⚪{cell(sv, 18)} 🔴{cell(sv, 19)} ❓{cell(sv, 20)}"
                got_d = " ".join(cell(good_daily[-1], 9).split())
                if cell(sv, 17) and got_d != want:
                    items.append(f"DAILY ≠ 스냅샷: 마지막 DAILY {got_d or '빈칸'}, 스냅샷 {want}")
            s = (snap or [[], []])
            s2 = s[1] if len(s) > 1 else []
            if not cell(s2, SNAP["run_time"]).startswith(today) or cell(s2, SNAP["report_type"]) != "11AM":
                items.append(f"미완료: 스냅샷 오늘 저장 안 됨 (run_time {cell(s2, SNAP['run_time']) or '없음'})")
            else:
                for f in ("x", "yt", "web"):
                    up = L["window"][f]["upper"]
                    got = cell(s2, SNAP[f])
                    # RECOVERED_*: hold= does not excuse a checkpoint; all three must equal the ledger upper
                    if got != up and (recovered_status or f not in last["hold"]):
                        items.append(f"미완료: 체크포인트 {f} 미전진 (스냅샷 {got or '빈칸'}, 장부 {up})")
    # snapshot must reflect today's logged stance events
    s2 = (snap[1] if snap and len(snap) > 1 else [])
    for name, (ci, lk, cf) in T1.items():
        ev = [r for r in body if cell(r, COL["event_type"]) in STATE_EVENTS and cell(r, 4) == name]
        if ev and s2:
            after, cur, src = cell(ev[-1], 7), cell(s2, ci), cell(ev[-1], 12)[:10]
            if after and not (cur == "❓" and cell(s2, lk) == after):
                if after != cur:
                    items.append(f"스냅샷 상태 ≠ 오늘 이벤트: {name} 기록 {after}, 스냅샷 {cur or '빈칸'}")
                elif src and cell(s2, cf)[:10] < src:
                    items.append(f"스냅샷 확인일 미반영: {name} 기록 {src}, 스냅샷 {cell(s2, cf) or '빈칸'}")
    # snapshot T1 counts must match the four stance cells
    if s2 and cell(s2, SNAP["run_time"]).startswith(today):
        stances = [cell(s2, ci) for ci, _, _ in T1.values()]
        cnt = [sum(1 for v in stances if v.startswith(e)) for e in ("🟢", "⚪", "🔴", "❓")]
        got_c = [cell(s2, i) for i in (17, 18, 19, 20)]
        if any(c == "" for c in got_c):
            items.append("스냅샷 T1 집계 빈칸: R2:U2 = " + " / ".join(c or "빈칸" for c in got_c))
        elif got_c != [str(c) for c in cnt]:
            items.append("스냅샷 T1 집계 ≠ 4인 스탠스: 집계 🟢{} ⚪{} 🔴{} ❓{}".format(*got_c)
                         + ", 스탠스 " + " ".join(stances) + " → 🟢{} ⚪{} 🔴{} ❓{}".format(*cnt))
    # sheet mirror (only once the collector writes it)
    if meta and len(meta) > 1:
        sys.path.insert(0, str(repo / "guru_manifest"))
        try:
            import sheet_mirror as sm
            main_j = json.loads((repo / "guru_manifest/data/manifest.json").read_text(encoding="utf-8"))
            cp = repo / "guru_manifest/data/manifest_catchup.json"
            catch_j = json.loads(cp.read_text(encoding="utf-8")) if cp.exists() else {"sets": []}
            v = sm.verify(main_j, catch_j, meta, recs)
            if not v["ok"]:
                items.append("시트 장부 ≠ GitHub 정본: " + "; ".join(v["problems"][:4]))
        except ImportError:
            out["mirror"] = "sheet_mirror.py 없음 (저장소 미반영)"
    else:
        out["mirror"] = "시트 장부 탭 없음 (미설정)"
    if not items:
        warn = "RECOVERED_PARTIAL" in ls.values()
        recovered = earlier_bad or (last and last["run"] not in ("", "11AM")) or any(v in LS_RECOVERED for v in ls.values())
        tag = f"{last['expected']}건 ({last['set']})"
        if warn:
            out["verdict"], out["notify"] = "PASS_WARN", True
            out["message"] = (f"Macro Guru 보고 통과·경고 ({mmdd}) · 장부 {tag} · RECOVERED_PARTIAL\n"
                              "장부 전수 처리·체크포인트·저장 재조회는 검증됨. 외부 검증 일부 미완료로 기록됨.")
            return out
        out["verdict"] = "PASS_RECOVERED" if recovered else "PASS"
        out["notify"] = bool(recovered) and mode == "1800"
        out["message"] = (f"Macro Guru 오늘 보고 복구 확인 ({mmdd}) · 장부 {tag} · run={last['run'] or '?'}"
                          if out["notify"] else f"PASS {mmdd} 장부 {tag}" + (" · 복구됨" if recovered else ""))
        return out
    if mode == "1120":
        out["message"] = "\n".join([f"Macro Guru 장부 감사 실패 ({mmdd})"] + head + items + [RERUN])
    else:
        out["message"] = "\n".join([f"Macro Guru 18시 감사: 오늘 보고 미완료 ({mmdd})"] + head + items + [RERUN_1800])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--meta")
    ap.add_argument("--records")
    ap.add_argument("--mode", choices=["1120", "1800"], required=True)
    ap.add_argument("--today", default=datetime.now(KST).strftime("%Y-%m-%d"))
    a = ap.parse_args()
    try:
        log = rows(a.log)
        if log is None:
            raise FileNotFoundError(a.log)
        res = audit(Path(a.repo), log, rows(a.snapshot), rows(a.meta), rows(a.records), a.mode, a.today)
    except Exception as e:  # noqa: BLE001
        res = {"verdict": "ERROR", "notify": True, "message": f"감사 실행 실패: {type(e).__name__}: {e}"}
    print(json.dumps(res, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
