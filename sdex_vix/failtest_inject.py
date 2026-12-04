# FAILTEST 전용 (운영 PR에 넣지 않음): 최신 거래일 CBOE VIX를 35로 덮어써서 실제 실행 경로로 NEW 신호를 만든다.
import sdex_vix as M
_orig = M.fetch_cboe
FAKE_DAY = [None]


def fake(start=M.HIST_START):
    s, meta = _orig(start)
    days = sorted(s)
    last = days[-1]
    for d in days[-25:-1]:
        s[d] = min(s[d], 25.0)
    s[last] = 35.0
    FAKE_DAY[0] = last
    meta["FAILTEST_OVERRIDE"] = f"직전 24일 VIX<=25 캡, {last.date()} VIX=35.0"
    return s, meta


_orig_fred = M.fetch_fred


def fake_fred(sid, start=M.HIST_START):
    s, meta = _orig_fred(sid, start)
    if sid == "VIXCLS":
        days = sorted(s)
        for d in days[-25:]:
            s[d] = min(s[d], 25.0)
        if days[-1] == FAKE_DAY[0]:
            s[days[-1]] = 35.0
        meta["FAILTEST_OVERRIDE"] = "직전 25일 VIX<=25 캡"
    return s, meta


M.fetch_cboe = fake
M.fetch_fred = fake_fred
M.main()
