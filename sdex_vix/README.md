# SDEX/VIX 투매 바닥 관측 레인

**OBSERVATION_ONLY / NO_ACTION_SIGNAL.** 기존 RSM·ACKKS·반도체 레이더·PBR 판정과 독립. 매매·포지션 판단에 쓰지 않음.

## 룰 (동결)
- SDEX/VIX 일봉 종가 < 2.0, 직전 20 NYSE 거래일 모두 유효하고 2.0 이상 → 신호
- 종가 확정만 인정. 성과 추적은 다음 거래일 시가 기준
- 결측일을 건너뛰어 20일 조건을 채우지 않음 (결측이 끼면 INDETERMINATE)

## 데이터
| 지표 | 1순위 | 2순위 |
|---|---|---|
| SDEX | FRED API `NASDAQSDEX` | 없음 (Nasdaq 약관상 자동 수집 불가 → STALE 시 수동 확인 링크만 안내, 수동값은 판정에 반영 안 함) |
| VIX | CBOE 공식 CSV | FRED API `VIXCLS` (다음날 갱신) |

- 날짜는 NYSE 캘린더로 정렬 (CBOE·FRED VIX의 휴장일 값은 무시)
- 원천 허용 오차: VIX 0.02, SDEX 0.01. 오차 초과 또는 오차 이내라도 2.0 위/아래 판정이 갈리면 CONFLICT
- 수집: 평일 16:40, 17:05 KST (FRED SDEX 갱신 ≈ 13:45 KST, CBOE ≈ 11:00 KST 확인)

## 상태
- OK: 최신 거래일 정상 판정
- STALE: 최신 거래일 데이터 미수신 (신호 없음이 아님)
- INDETERMINATE: 최신일 비율 < 2.0인데 직전 20일에 결측 → 판정 불가
- CONFLICT: 원천 충돌
- ERROR: 워크플로우 실패
- 신호 종류: NEW(지연 0) / RECOVERED(늦게 들어온 과거 신호, delay_sessions 기록) / BOOTSTRAP(배포 전 과거 신호, 알람 없음)

## 지연 복구
매 실행마다 최근 400일 전체를 재판정 → 장부(state/ledger.json)에 없는 신호는 signal_date, first_detected_at, delay_sessions, ideal_entry_session, actual_entry_session과 함께 기록. 알람은 탐지 당일(KST)에만 alerts_today로 나감 → 중복 없음. 장부 파일이 없으면 BOOTSTRAP 모드로 알람 없이 등록.

## 17:40 GPT 보고에 넣을 문구 (예약 프롬프트에 추가)
```
[SDEX/VIX 관측 — 관측 전용, 매매·사이즈 판단 금지, 반도체·PBR 판정과 섞지 말 것]
https://raw.githubusercontent.com/jaysallr-ux/Semis-radar/main/output/sdex_vix.json 을 읽는다.
- 파일이 없거나, run_date_kst가 오늘(KST)이 아니거나, data_status가 ERROR면
  "⚠️ SDEX/VIX 수집 실패/미실행 — 이전 데이터 사용 안 함" 한 줄만 출력.
- 그 외에는 report_lines를 순서대로 그대로 출력. 숫자 재계산·해석 추가 금지.
```

## 참고: 연구 검증
연구 브랜치 `sdex-vix-research`의 research/sdex_vix 참고 (백테스트·원천 대조·근사 리플레이).
