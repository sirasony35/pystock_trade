# pystock_trade

파이썬 기반 증권 매매 자동화 시스템 개인 프로젝트.

## 구성

```
pystock_trade/
├─ pystock_trade/
│  ├─ config.py                 # .env / 환경변수 로딩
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
