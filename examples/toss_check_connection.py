"""토스증권 Open API 연결 확인 (조회만 하며 주문은 보내지 않음).

사용법 (pystock_trade 폴더에서):
    python examples/toss_check_connection.py
    python examples/toss_check_connection.py 005930 AAPL   # 시세 조회 종목 지정
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pystock_trade.brokers.toss import TossApiError, TossAuthError, TossClient  # noqa: E402


def show(title: str, data) -> None:
    print(f"\n=== {title} ===")
    print(json.dumps(data, ensure_ascii=False, indent=2)[:2000])


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    symbols = sys.argv[1:] or ["005930", "AAPL"]

    try:
        client = TossClient.from_env(
            env_file=ROOT / ".env",
            token_cache_path=ROOT / "secrets" / "toss_token.json",
        )
    except ValueError as exc:
        print(f"[설정 오류] {exc}\n.env.example 을 .env 로 복사한 뒤 키를 입력하세요.")
        return 1
    try:
        show("계좌 목록 (accountSeq 를 .env 의 TOSS_ACCOUNT_SEQ 에 넣으세요)", client.get_accounts())
        show(f"현재가 {symbols}", client.get_prices(symbols))
        show("국내 장 운영 정보", client.get_market_calendar("KR"))

        if client.account_seq is None:
            print("\nTOSS_ACCOUNT_SEQ 가 비어 있어 보유종목/매수가능금액 조회는 건너뜁니다.")
        else:
            show("보유 주식", client.get_holdings())
            show("매수 가능 금액 (KRW)", client.get_buying_power("KRW"))
            show("미체결 주문", client.get_orders("OPEN"))
    except TossAuthError as exc:
        print(f"\n[토큰 발급 실패] {exc}\n- invalid_client: client_id/secret 복사 오류(공백 등) 확인\n- access_denied: 허용 IP 미등록 가능성")
        return 1
    except TossApiError as exc:
        hint = " -> WTS 설정 > Open API > 허용 IP 관리에서 현재 IP 를 등록하세요." if exc.code == "ip-not-allowed" else ""
        print(f"\n[API 오류] {exc}{hint}")
        return 1

    print(f"\n주문 모드: {'실거래(LIVE)' if client.live_trading else 'DRY-RUN (주문 미전송)'}")
    print(f"최근 rate limit 헤더: {client.last_rate_limit}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
