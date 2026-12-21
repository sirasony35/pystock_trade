# pystock_trade

파이썬 기반 증권 매매 자동화 시스템 개인 프로젝트.

## 구성

```
pystock_trade/
├─ pystock_trade/
│  ├─ config.py                 # .env / 환경변수 로딩
│  ├─ paper/                    # 단타 모의운용 (가상 자금, 주문 기능 없음)
│  ├─ web/                      # 모의운용 웹 화면 (조회 전용)
│  ├─ live/                     # 자동매매 (TOSS_LIVE_TRADING=true 면 실제 주문)
│  └─ brokers/toss/             # 토스증권 Open API 클라이언트
│     ├─ auth.py                # OAuth2 토큰 발급·캐시 (프로세스 간 공유)
│     ├─ client.py              # 시세·계좌·주문 REST 클라이언트
│     └─ errors.py
├─ examples/toss_check_connection.py   # 연결 확인 (조회만)
└─ tests/                              # 단위 테스트 (네트워크 없이 실행)
```

## 시작하기

```powershell
pip install -r requirements-dev.txt
Copy-Item .env.example .env      # 값 채우기
python examples/toss_check_connection.py
python -m pytest
```

1. 토스증권 PC 웹(WTS) > 설정 > Open API 에서 `client_id` / `client_secret` 발급
2. 같은 메뉴의 **허용 IP 관리**에 이 PC(또는 서버)의 고정 IP 등록
3. `.env` 에 키 입력 → 연결 확인 스크립트 실행 → 출력된 `accountSeq` 를 `TOSS_ACCOUNT_SEQ` 에 입력

## 사용 예

```python
from pystock_trade.brokers.toss import TossClient

client = TossClient.from_env()
client.get_prices(["005930", "AAPL"])
client.get_candles("005930", interval="1d", count=100)
client.get_holdings()

# 기본은 DRY-RUN: 실제로 보내지 않고 요청 내용만 돌려줌
client.place_order("005930", "BUY", "LIMIT", quantity=1, price=70000)
```

## 단타 모의운용

실제 시세로 가상 자금만 굴립니다. `TOSS_LIVE_TRADING` 값과 관계없이 주문을 보내지 않습니다.

```powershell
python -m pystock_trade.paper run                        # 거래일 09:00 전에 실행, 15:15 에 자동 종료
python -m pystock_trade.paper report                     # 지금까지의 성과
python -m pystock_trade.paper replay --since 2026-12-01  # 과거 구간 재생 (기록에 남기지 않음)
```

- 대상: KODEX 200(069500). `--symbols` 로 다른 국내 종목도 지정할 수 있습니다.
- 매수: 09:05~15:15 에 현재가가 `시가 + 전일 고저폭 x 0.5`, 5일선, 10일선보다 모두 높으면 하루 한 번
- 매도: 같은 매수 신호로 네 방식을 별도 가상 계좌(기본 각 24만원)에서 동시에 비교
  1. 다음날 시가 매도
  2. 당일 15:15 매도
  3. 당일 -0.5% 손절, 아니면 15:15 매도
  4. 당일 +0.5% 익절 또는 -1% 손절, 아니면 15:15 매도
- 익절·손절 기준은 `pystock_trade/paper/rules.py` 의 `EXITS` 에 있습니다. 실시간은 5초마다, 빠진 시간은 1분봉으로 확인합니다.
- 체결가: 실시간은 호가창의 매도/매수호가, 1분봉으로 채운 구간은 1호가 불리한 가격. 수수료·거래세 반영
- 프로그램이 꺼져 있던 시간과 거래일은 다음 실행 때 1분봉으로 채웁니다. 기록은 `data/paper/` 에 남습니다(커밋 제외).

> 이 전략은 수익이 검증된 것이 아닙니다. 2025년 3월 이후는 이익이었지만 2018년~2025년 2월은 손실이었습니다.

## 장기 모의운용

`paper run` 이 단타와 함께 자동으로 진행합니다. 방식별 가상 자금은 100만원이고 기록은 `data/longterm.json` 에 남습니다.

1. 한국 주식(069500)·미국 주식(143850)·금(132030)·국고채 10년(148070) ETF 를 똑같이 나눠 사고 매년 1월 첫 거래일에 비중 조정
2. 듀얼 모멘텀: 매달 첫 거래일에 6개월 수익률이 가장 높은 자산 하나만 보유, 모두 마이너스면 단기채권(153130)
3. 비교 기준: KODEX 200 계속 보유

- 전날 종가까지 보고 정한 뒤 시가에 1호가 불리하게 체결된 것으로 봅니다. 수수료, 매매차익 세금(15.4%), 분배금을 반영합니다.
- 일봉만 쓰므로 PC 가 꺼져 있던 날도 다음 실행 때 똑같이 채워집니다.

## 밤사이 보유 모의운용

`paper run` 이 단타와 함께 자동으로 진행합니다. KODEX 200 을 장 마감 종가에 사서 다음 거래일 시가에 팝니다.
2002~2026년 KODEX 200 수익은 거의 모두 밤사이(종가→다음날 시가)에 났고 장중은 0 근처였다는 검증 결과를 따릅니다.
방식별 가상 자금은 100만원이고 기록은 `data/overnight.json` 에 남습니다.

1. 매일 밤사이 보유: 종가 단일가로 사서 시가 단일가로 판다고 봅니다(수수료만 반영).
2. 200일선 위일 때만: 그날 종가가 200일 평균보다 높을 때만 삽니다.
3. 매일 밤사이 보유, 1호가 불리 체결: 단일가 주문을 못 쓰고 호가창에서 사고팔 때를 가늠합니다.

- 수정 일봉을 써서 분배금도 받은 것으로 칩니다. PC 가 꺼져 있던 날도 다음 실행 때 채워집니다.
- `paper run` 은 단타가 끝난 뒤 15:35 까지 기다렸다가 오늘 종가 매수를 기록합니다.
- 실주문 프로그램에는 아직 이 방식이 없습니다. 토스 API 의 종가(CLS)·시가(OPG) 단일가 주문이 국내 주식에서 되는지 먼저 확인해야 합니다.

## 하루 매매 결과 보고서

`paper run` 이 장 마감 뒤(15:35 이후) 그날의 단타·밤사이·장기 매매 결과를 `data/reports/YYYY-MM-DD_매매결과.md` 로 저장합니다.
다시 만들려면 `python -X utf8 -m pystock_trade.paper daily --date 2026-12-21` 을 실행합니다. 평가금액과 보유는 만드는 시점의 값입니다.

## 휴대폰에서 보기

```powershell
python -m pystock_trade.web      # http://127.0.0.1:8787
```

- 기록 파일만 읽는 조회 전용 화면입니다. API 키와 주문 기능을 쓰지 않고, 이 PC 안에서만 열립니다.
- 휴대폰에서는 [Tailscale](https://tailscale.com/download)로 접속합니다. PC와 휴대폰에 설치해 같은 계정으로 로그인한 뒤
  PC에서 `tailscale serve --bg 8787` 을 한 번 실행하면 본인 기기에서만 열리는 `https://….ts.net` 주소가 나옵니다.
- 시세가 보이는 화면이므로 `tailscale funnel` 이나 공유기 포트 열기로 인터넷에 공개하지 않습니다.

## 자동매매 (실제 주문)

모의운용과 같은 매수 규칙으로 실제 주문을 냅니다. `TOSS_LIVE_TRADING=false` 면 보낼 주문을 보여주기만 합니다(DRY-RUN).

```powershell
python -m pystock_trade.live run --budget 240000   # 거래일 09:00 전에 실행. --budget = 한 번에 살 최대 금액
python -m pystock_trade.live status                # 보유·손익 기록
```

- 매수: 매도호가보다 2호가 높은 지정가. 10초 안에 체결되지 않은 수량은 취소하고 하루 최대 3번 시도
- 매도: 시장가. 기본은 다음 거래일 장 시작 직후, `--exit day_close` 면 당일 15:15
- 이 프로그램이 산 수량만 팔고, 직접 사 둔 주식은 건드리지 않습니다.
- 주문 응답을 받지 못하면 주문 목록에서 먼저 확인하고, 결과를 모르는 동안 새 주문을 내지 않습니다.
- 늦게 실행했거나 절전으로 놓친 매수 신호는 따라 사지 않습니다.
- **산 다음 거래일에도 프로그램을 실행해야 팔립니다.** 손절 기능은 없습니다.
- 기록은 `data/live/` 에 남습니다(커밋 제외). 보유 중에 이 폴더를 지우면 프로그램이 산 물량을 잊습니다.

## 안전장치

- **토스증권은 모의투자 서버가 없습니다.** 그래서 주문/정정/취소는 기본적으로 DRY-RUN 이며,
  `.env` 의 `TOSS_LIVE_TRADING=true` 일 때만 실제로 전송됩니다.
- **보호 종목**: `.env` 의 `TOSS_PROTECTED_SYMBOLS` 에 적은 종목은 매수·매도·정정·취소·조건주문을 모두 막습니다.
  실거래 모드에서 이 설정이 비어 있으면 클라이언트가 시작되지 않습니다(막을 종목이 없으면 `none`).
  종목 코드가 바뀌면(티커 변경, 분할 등) 목록도 직접 고쳐야 합니다.
- 보호 종목이 아니면 주문 횟수 제한은 없습니다. 단, 토스증권의 호출 한도와 어뷰징 제한은 그대로 적용됩니다.
- 모든 주문에 `clientOrderId`(멱등성 키)를 자동으로 붙입니다. 네트워크 오류로 재시도해도 중복 주문이 생기지 않습니다(10분 유효).
- 토큰은 client 당 1개만 유효하므로 `secrets/toss_token.json` 에 캐시해 여러 프로그램이 공유합니다.
- 429(호출 한도 초과)는 `Retry-After` 만큼 기다렸다가 재시도합니다. 주문은 초당 10회, 계좌 조회는 초당 1회로 제한됩니다.

## 보안 주의
- 증권사 API 키, 계좌번호, 접근 토큰은 `.env` 또는 `secrets/`에만 보관하고 커밋하지 않습니다 (`.gitignore` 처리됨).
- 공유용 설정 예시는 `.env.example` 처럼 값 없이 작성합니다.
- 토스증권 데이터는 본인 매매 용도로만 사용할 수 있고, 재배포와 상업적 이용은 금지됩니다.
