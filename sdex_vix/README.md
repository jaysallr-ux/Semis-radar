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
- ERROR: 워크플로우 실패 (신호 이벤트는 장부 기준으로 계속 보고)
- 신호 종류: NEW(지연 0) / RECOVERED(늦게 들어온 과거 신호, delay_sessions 기록) / BOOTSTRAP(배포 전 과거 신호, 알람 없음)

## 지연 복구
- 매 실행마다 FRED 전체 이력(2017-05~) 재판정. 기간 제한 없음 → 장기 장애 뒤에도 늦게 들어온 신호를 RECOVERED로 기록 (signal_date, first_detected_at, delay_sessions)
- 실제 진입일 탐색 제한 없음 (탐지 후 첫 NYSE 시가)
- 장부 초기화 시점(initialized_at) 7일 이전 신호는 BOOTSTRAP(알람 없음) → 배포 첫날 과거 신호가 알람으로 쏟아지지 않음

## 알람 누락 방지
- 데이터 수집 상태(data_status)와 신호 이벤트(장부·active_alerts)를 분리. active_alerts는 매번 장부에서 다시 계산
- 신호는 최초 탐지일 포함 5 평일 동안 매일 재안내 ([재안내 n/5]). GPT 예약이 며칠 실패해도 다음 보고에서 받음
- 평상시 줄에도 "최근 신호 YYYY-MM-DD"가 항상 붙음
- 수집 실패 시 failsafe.py가 장부만 읽어서 ERROR + 기존 활성 신호를 그대로 출력 (장부는 수정 안 함). 16:40 성공 후 17:05 실패해도 신호 유지

## OOS 성과 추적
- 대상: NEW, RECOVERED, LIVE_OBS_REGISTERED(2026-11-20)
- ideal(신호 다음 거래일 시가) / actual(탐지 후 첫 시가) 각각 진입가, 1M/3M/6M/1Y 수익률(21/63/126/252거래일 종가), 장중 저가 MAE
- SPX: yfinance ^GSPC → stooq 순. 기간 미도래·데이터 미수신은 null 유지

## 17:40 GPT 보고에 넣을 문구 (예약 프롬프트에 추가)
```
[SDEX/VIX 관측 — 관측 전용, 매매·사이즈 판단 금지, 반도체·PBR 판정과 섞지 말 것]
GitHub 커넥터 fetch_file로 jaysallr-ux/Semis-radar 저장소 main 브랜치의 output/sdex_vix.json 을 직접 조회한다.
- 파일을 못 읽었거나, valid_for_report_date가 오늘(KST)이 아니면
  "⚠️ SDEX/VIX 수집 미실행/지연 — 이전 데이터 사용 안 함" 한 줄만 출력.
- 그 외에는 report_lines를 순서대로 그대로 출력 (data_status가 ERROR여도 report_lines에 기존 신호가 있으면 그대로 출력). 숫자 재계산·해석 추가 금지.
```
valid_for_report_date는 실행 시각이 KST 16:30~17:39일 때만 그날 날짜가 들어감 → 같은 날 아침 수동 실행분이나 이전 파일을 최신 결과로 오인하지 않음.

## 참고: 연구 검증
연구 브랜치 `sdex-vix-research`의 research/sdex_vix 참고 (백테스트·원천 대조·근사 리플레이).
