# SDEX/VIX 연구 (관측 전용, main 반영 금지)

- 룰 동결: SDEX/VIX 종가 < 2.0, 직전 20거래일 연속 2.0 이상 → 신호. 종가 확정만 인정, 성과는 다음 거래일 시가 기준.
- tv_data/: TradingView 일봉(NASDAQ:SDEX, CBOE:VIX, SP:SPX), 2026-12-04 KST 수집. 미완성 봉 제외.
- backtest_v2.py / same_event.py: 백테스트·동일 사건 비교 (로컬 실행본 기록용, tv_data 경로 기준 아님).
- compare_fred.py: FRED(NASDAQSDEX, VIXCLS) vs TradingView 전체 기간 대조 + FRED 갱신 시각 기록.
- 재실행: run.trigger 파일 내용을 바꿔 push → Actions가 output/에 결과 커밋.
- same_event 매칭 기준(사후 설정, 사전등록 아님): VIX>30 첫 돌파일 기준 -10~+60거래일 내 첫 SDEX 신호. 보수적 창(-5~+20)도 함께 보고.
