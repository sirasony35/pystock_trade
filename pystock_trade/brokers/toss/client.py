"""토스증권 Open API 클라이언트 (REST).

공식 문서: https://developers.tossinvest.com  (OpenAPI 스펙 v1.2.32 기준으로 작성)

안전장치
--------
토스증권 Open API 에는 모의투자 서버가 없다. 그래서 이 클라이언트는 기본적으로
**주문을 실제로 보내지 않는다(dry-run)**. 주문/정정/취소 메서드는 보낼 요청 내용만
돌려주고 로그로 남긴다. 실제 주문은 `live_trading=True`(또는 .env 의
`TOSS_LIVE_TRADING=true`)일 때만 나간다.

보호 종목(`TOSS_PROTECTED_SYMBOLS`)은 실거래 모드에서도 매수·매도·정정·취소·조건주문을
모두 막는다. 그 외 종목에는 주문 횟수 제한을 두지 않는다 (토스증권 자체 한도는 적용된다).
"""
from __future__ import annotations

import logging
import time
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Union

import requests

from ...config import env_bool, env_int, env_str, load_env
from .auth import TokenManager
from .errors import (
    TossApiError,
    TossOrderValidationError,
    TossProtectedSymbolError,
    TossRateLimitError,
)

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://openapi.tossinvest.com"
DEFAULT_TOKEN_CACHE = Path("secrets") / "toss_token.json"
ACCOUNT_HEADER = "X-Tossinvest-Account"

Number = Union[int, float, str, Decimal]

SIDES = ("BUY", "SELL")
ORDER_TYPES = ("LIMIT", "MARKET")
TIME_IN_FORCE = ("DAY", "CLS", "OPG")


def _decimal_str(value: Number, field: str) -> str:
    """수량/가격을 API 가 요구하는 decimal 문자열("10", "70000", "1.25")로 바꾼다."""
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise TossOrderValidationError(f"{field} 값이 숫자가 아닙니다: {value!r}")
    if not dec.is_finite() or dec <= 0:
        raise TossOrderValidationError(f"{field} 는 0보다 커야 합니다: {value!r}")
    text = format(dec.normalize(), "f")
    return text


def normalize_symbol(symbol: Any) -> str:
    return str(symbol or "").strip().upper()


def parse_symbols(text: Optional[str]) -> Optional[List[str]]:
    """"AAPL,005930" → ["AAPL", "005930"]. 종목이 없으면 None(미설정), "none" 이면 빈 목록."""
    if text is None:
        return None
    if text.strip().lower() == "none":
        return []
    return [s for s in (normalize_symbol(part) for part in text.split(",")) if s] or None


def new_client_order_id() -> str:
    """멱등성 키로 쓸 clientOrderId (32자, 영숫자)."""
    return uuid.uuid4().hex


class TossClient:
    """토스증권 Open API REST 클라이언트.

    >>> client = TossClient.from_env()          # .env 읽기
    >>> client.get_accounts()
    >>> client.get_prices(["005930", "AAPL"])
    >>> client.place_order("005930", "BUY", "LIMIT", quantity=1, price=70000)  # 기본은 dry-run
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        account_seq: Optional[int] = None,
        *,
        base_url: str = DEFAULT_BASE_URL,
        live_trading: bool = False,
        protected_symbols: Iterable[str] = (),
        token_cache_path: Optional[Union[str, Path]] = DEFAULT_TOKEN_CACHE,
        timeout: float = 10.0,
        max_retries: int = 3,
        session: Optional[requests.Session] = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.base_url = base_url.rstrip("/")
        self.account_seq = account_seq
        self.live_trading = live_trading
        if isinstance(protected_symbols, str):
            protected_symbols = parse_symbols(protected_symbols) or []
        self.protected_symbols = frozenset(normalize_symbol(s) for s in protected_symbols if normalize_symbol(s))
        # 이 클라이언트가 낸 주문의 종목. 정정/취소 때 종목 조회를 한 번 줄인다.
        self._order_symbols: Dict[str, str] = {}
        self.timeout = timeout
        self.max_retries = max_retries
        self.session = session or requests.Session()
        self._sleep = sleep
        self.last_rate_limit: Dict[str, str] = {}
        self.tokens = TokenManager(
            client_id,
            client_secret,
            self.base_url,
            self.session,
            cache_path=token_cache_path,
            timeout=timeout,
        )

    @classmethod
    def from_env(cls, env_file: Union[str, Path] = ".env", **kwargs: Any) -> "TossClient":
        """`.env` / 환경변수에서 설정을 읽어 만든다.

        TOSS_CLIENT_ID, TOSS_CLIENT_SECRET (필수)
        TOSS_ACCOUNT_SEQ   계좌 API 에 쓸 accountSeq (get_accounts() 로 확인)
        TOSS_LIVE_TRADING  true 일 때만 실제 주문 전송 (기본 false)
        TOSS_PROTECTED_SYMBOLS  API 주문을 막을 종목 (쉼표 구분). 실거래 모드에서는 필수이며,
                                막을 종목이 없으면 none 이라고 명시한다.
        TOSS_TOKEN_CACHE   토큰 캐시 파일 경로 (기본 secrets/toss_token.json)
        """
        load_env(env_file)
        params: Dict[str, Any] = dict(
            client_id=env_str("TOSS_CLIENT_ID", ""),
            client_secret=env_str("TOSS_CLIENT_SECRET", ""),
            account_seq=env_int("TOSS_ACCOUNT_SEQ"),
            live_trading=env_bool("TOSS_LIVE_TRADING", False),
            token_cache_path=env_str("TOSS_TOKEN_CACHE", str(DEFAULT_TOKEN_CACHE)),
        )
        params.update(kwargs)
        if "protected_symbols" not in kwargs:
            protected = parse_symbols(env_str("TOSS_PROTECTED_SYMBOLS"))
            if protected is None and params["live_trading"]:
                raise ValueError(
                    "실거래 모드에는 TOSS_PROTECTED_SYMBOLS 설정이 필요합니다. 막을 종목이 없으면 none 을 넣으세요."
                )
            params["protected_symbols"] = protected or ()
        return cls(**params)

    # ================================================================ 시세
    def get_prices(self, symbols: Iterable[str]) -> Any:
        """현재가 (최대 200종목). symbols 예: ["005930", "AAPL"]"""
        return self._get("/api/v1/prices", params={"symbols": self._join_symbols(symbols)})

    def get_orderbook(self, symbol: str) -> Any:
        """호가."""
        return self._get("/api/v1/orderbook", params={"symbol": symbol})

    def get_trades(self, symbol: str, count: Optional[int] = None) -> Any:
        """당일 최근 체결 (최대 50건)."""
        return self._get("/api/v1/trades", params={"symbol": symbol, "count": count})

    def get_price_limits(self, symbol: str) -> Any:
        """상/하한가."""
        return self._get("/api/v1/price-limits", params={"symbol": symbol})

    def get_candles(
        self,
        symbol: str,
        interval: str = "1d",
        count: Optional[int] = None,
        before: Optional[str] = None,
        adjusted: Optional[bool] = None,
    ) -> Any:
        """캔들(OHLCV). interval: "1m" | "1d", count 최대 200, 이전 페이지는 before 로."""
        if interval not in ("1m", "1d"):
            raise ValueError("interval 은 '1m' 또는 '1d' 만 지원합니다.")
        return self._get(
            "/api/v1/candles",
            params={"symbol": symbol, "interval": interval, "count": count, "before": before, "adjusted": adjusted},
        )

    # ============================================================ 종목/시장
    def get_stocks(self, symbols: Iterable[str]) -> Any:
        """종목 기본 정보 (최대 200종목)."""
        return self._get("/api/v1/stocks", params={"symbols": self._join_symbols(symbols)})

    def get_stock_warnings(self, symbol: str) -> Any:
        """매수 유의사항 / VI 상태."""
        return self._get(f"/api/v1/stocks/{symbol}/warnings")

    def get_market_calendar(self, country: str = "KR", date: Optional[str] = None) -> Any:
        """장 운영 정보. country: "KR" | "US", date: "YYYY-MM-DD"."""
        country = country.upper()
        if country not in ("KR", "US"):
            raise ValueError("country 는 'KR' 또는 'US' 입니다.")
        return self._get(f"/api/v1/market-calendar/{country}", params={"date": date})

    def get_exchange_rate(self, base_currency: str = "USD", quote_currency: str = "KRW") -> Any:
        """환율 (기준환율)."""
        return self._get(
            "/api/v1/exchange-rate",
            params={"baseCurrency": base_currency, "quoteCurrency": quote_currency},
        )

    # ================================================================ 계좌
    def get_accounts(self) -> Any:
        """계좌 목록. 여기서 나온 accountSeq 를 TOSS_ACCOUNT_SEQ 에 넣는다."""
        return self._get("/api/v1/accounts")

    def get_holdings(self, symbol: Optional[str] = None) -> Any:
        """보유 주식 (평단, 평가금액, 손익)."""
        return self._get("/api/v1/holdings", params={"symbol": symbol}, account=True)

    def get_buying_power(self, currency: str = "KRW") -> Any:
        """매수 가능 금액. currency: "KRW" | "USD"."""
        return self._get("/api/v1/buying-power", params={"currency": currency}, account=True)

    def get_sellable_quantity(self, symbol: str) -> Any:
        """매도 가능 수량."""
        return self._get("/api/v1/sellable-quantity", params={"symbol": symbol}, account=True)

    def get_commissions(self) -> Any:
        """매매 수수료율 (commissionRate: 0.00015 = 0.015%)."""
        return self._get("/api/v1/commissions", account=True)

    # ================================================================ 주문 조회
    def get_orders(
        self,
        status: str = "OPEN",
        symbol: Optional[str] = None,
        from_date: Optional[str] = None,
        to_date: Optional[str] = None,
        cursor: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> Any:
        """주문 목록. status: "OPEN"(미체결 전체) | "CLOSED"(종료, 페이지당 최대 100, nextCursor)."""
        if status not in ("OPEN", "CLOSED"):
            raise ValueError("status 는 'OPEN' 또는 'CLOSED' 입니다.")
        return self._get(
            "/api/v1/orders",
            params={"status": status, "symbol": symbol, "from": from_date, "to": to_date, "cursor": cursor, "limit": limit},
            account=True,
        )

    def get_order(self, order_id: str) -> Any:
        """주문 상세."""
        return self._get(f"/api/v1/orders/{order_id}", account=True)

    # ================================================================ 주문 (실거래)
    def place_order(
        self,
        symbol: str,
        side: str,
        order_type: str,
        *,
        quantity: Optional[Number] = None,
        price: Optional[Number] = None,
        order_amount: Optional[Number] = None,
        time_in_force: Optional[str] = None,
        client_order_id: Optional[str] = None,
        confirm_high_value: bool = False,
    ) -> Dict[str, Any]:
        """주문 생성.

        - 지정가: order_type="LIMIT", quantity, price 필수
        - 시장가: order_type="MARKET", quantity 필수, price 금지
        - 금액 주문(미국 시장가 전용): order_type="MARKET", order_amount (quantity 대신)
        - client_order_id 를 주지 않으면 자동 생성한다. 응답을 못 받은 경우 같은 값으로
          10분 안에 다시 보내면 중복 주문 없이 원래 결과를 받는다.
        - 1억원 이상 주문은 confirm_high_value=True 필요, 30억원 이상은 불가.

        live_trading=False 이면 실제로 보내지 않고 {"dryRun": True, ...} 를 돌려준다.
        """
        self._check_symbol(symbol, "주문")
        side, order_type = side.upper(), order_type.upper()
        if side not in SIDES:
            raise TossOrderValidationError(f"side 는 {SIDES} 중 하나여야 합니다: {side!r}")
        if order_type not in ORDER_TYPES:
            raise TossOrderValidationError(f"order_type 은 {ORDER_TYPES} 중 하나여야 합니다: {order_type!r}")
        if (quantity is None) == (order_amount is None):
            raise TossOrderValidationError("quantity 와 order_amount 중 하나만 지정해야 합니다.")
        if order_amount is not None and order_type != "MARKET":
            raise TossOrderValidationError("금액(order_amount) 주문은 MARKET 만 가능합니다 (미국 주식 전용).")
        if order_type == "LIMIT" and price is None:
            raise TossOrderValidationError("지정가(LIMIT) 주문에는 price 가 필요합니다.")
        if order_type == "MARKET" and price is not None:
            raise TossOrderValidationError("시장가(MARKET) 주문에는 price 를 보낼 수 없습니다.")
        if time_in_force is not None and time_in_force.upper() not in TIME_IN_FORCE:
            raise TossOrderValidationError(f"time_in_force 는 {TIME_IN_FORCE} 중 하나여야 합니다.")

        body: Dict[str, Any] = {
            "clientOrderId": client_order_id or new_client_order_id(),
            "symbol": symbol,
            "side": side,
            "orderType": order_type,
        }
        if quantity is not None:
            body["quantity"] = _decimal_str(quantity, "quantity")
        if order_amount is not None:
            body["orderAmount"] = _decimal_str(order_amount, "order_amount")
        if price is not None:
            body["price"] = _decimal_str(price, "price")
        if time_in_force is not None:
            body["timeInForce"] = time_in_force.upper()
        if confirm_high_value:
            body["confirmHighValueOrder"] = True
        res = self._order_request("POST", "/api/v1/orders", body)
        self._remember_order(res, symbol)
        return res

    def modify_order(
        self,
        order_id: str,
        order_type: str,
        *,
        quantity: Optional[Number] = None,
        price: Optional[Number] = None,
        confirm_high_value: bool = False,
    ) -> Dict[str, Any]:
        """미체결 주문 정정. 국내 주식은 quantity 필수, 미국 주식은 quantity 전달 불가.

        정정되면 새 orderId 가 발급된다(응답 result.orderId).
        """
        order_type = order_type.upper()
        if order_type not in ORDER_TYPES:
            raise TossOrderValidationError(f"order_type 은 {ORDER_TYPES} 중 하나여야 합니다.")
        if order_type == "LIMIT" and price is None:
            raise TossOrderValidationError("LIMIT 정정에는 price 가 필요합니다.")
        if order_type == "MARKET" and price is not None:
            raise TossOrderValidationError("MARKET 정정에는 price 를 보낼 수 없습니다.")
        body: Dict[str, Any] = {"orderType": order_type}
        if quantity is not None:
            body["quantity"] = _decimal_str(quantity, "quantity")
        if price is not None:
            body["price"] = _decimal_str(price, "price")
        if confirm_high_value:
            body["confirmHighValueOrder"] = True
        symbol = self._check_existing_order(order_id, "정정")
        res = self._order_request("POST", f"/api/v1/orders/{order_id}/modify", body)
        self._remember_order(res, symbol)
        return res

    def cancel_order(self, order_id: str) -> Dict[str, Any]:
        """미체결 주문 취소."""
        self._check_existing_order(order_id, "취소")
        return self._order_request("POST", f"/api/v1/orders/{order_id}/cancel", {})

    # ================================================================ 조건주문
    def get_conditional_orders(
        self, status: str = "OPEN", symbol: Optional[str] = None, cursor: Optional[str] = None, limit: Optional[int] = None
    ) -> Any:
        """조건주문 목록. status: "OPEN" | "CLOSED"."""
        return self._get(
            "/api/v1/conditional-orders",
            params={"status": status, "symbol": symbol, "cursor": cursor, "limit": limit},
            account=True,
        )

    def create_conditional_order(self, body: Dict[str, Any]) -> Dict[str, Any]:
        """조건주문 생성 (SINGLE / OCO / OTO). 본문은 공식 스펙의 조건주문 생성 요청을 그대로 전달한다."""
        self._check_symbol(body.get("symbol"), "조건주문")
        return self._order_request("POST", "/api/v1/conditional-orders", body)

    def cancel_conditional_order(self, conditional_order_id: str) -> Dict[str, Any]:
        """조건주문 취소."""
        if self.live_trading and self.protected_symbols:
            detail = self._get(f"/api/v1/conditional-orders/{conditional_order_id}", account=True)
            self._check_symbol((detail or {}).get("symbol"), "조건주문 취소")
        return self._order_request("DELETE", f"/api/v1/conditional-orders/{conditional_order_id}", None)

    # ================================================================ 보호 종목
    def _check_symbol(self, symbol: Any, action: str) -> None:
        """보호 종목이거나 종목을 확인할 수 없으면 예외를 낸다."""
        name = normalize_symbol(symbol)
        if not name:
            raise TossOrderValidationError(f"종목을 확인할 수 없어 {action} 요청을 보내지 않았습니다.")
        if name in self.protected_symbols:
            logger.error("[차단] 보호 종목 %s: %s 요청을 막았습니다.", name, action)
            raise TossProtectedSymbolError(name, action)

    def _check_existing_order(self, order_id: str, action: str) -> Optional[str]:
        """정정/취소 요청에는 종목이 없으므로 주문번호로 종목을 찾아 검사한다."""
        symbol = self._order_symbols.get(order_id)
        if symbol is None:
            if not (self.live_trading and self.protected_symbols):
                return None
            symbol = (self.get_order(order_id) or {}).get("symbol")
        self._check_symbol(symbol, action)
        return symbol

    def _remember_order(self, response: Dict[str, Any], symbol: Optional[str]) -> None:
        order_id = (response.get("result") or {}).get("orderId")
        if order_id and symbol:
            self._order_symbols[order_id] = symbol

    # ================================================================ 내부 구현
    @staticmethod
    def _join_symbols(symbols: Iterable[str]) -> str:
        items = [symbols] if isinstance(symbols, str) else list(symbols)
        if not items:
            raise ValueError("symbols 가 비어 있습니다.")
        if len(items) > 200:
            raise ValueError("symbols 는 한 번에 최대 200개입니다.")
        return ",".join(items)

    def _get(self, path: str, params: Optional[Dict[str, Any]] = None, account: bool = False) -> Any:
        return self._request("GET", path, params=params, account=account)

    def _order_request(self, method: str, path: str, body: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        """주문 계열 요청. live_trading 이 꺼져 있으면 보내지 않는다."""
        if not self.live_trading:
            logger.warning("[DRY-RUN] 실제 주문을 보내지 않았습니다: %s %s %s", method, path, body)
            return {"dryRun": True, "method": method, "path": path, "body": body}
        # clientOrderId 가 있으면 멱등하므로 네트워크 오류 시 재시도해도 중복 주문이 생기지 않는다.
        idempotent = method != "POST" or bool(body and body.get("clientOrderId"))
        result = self._request(method, path, json_body=body, account=True, retry_network=idempotent)
        return {"dryRun": False, "result": result}

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        account: bool = False,
        retry_network: bool = True,
    ) -> Any:
        headers = {"Accept": "application/json"}
        if account:
            if self.account_seq is None:
                raise ValueError("계좌 API 에는 account_seq 가 필요합니다. get_accounts() 로 확인 후 TOSS_ACCOUNT_SEQ 에 넣으세요.")
            headers[ACCOUNT_HEADER] = str(self.account_seq)
        clean_params = {k: self._param(v) for k, v in (params or {}).items() if v is not None}

        token = self.tokens.get_token()
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            headers["Authorization"] = f"Bearer {token}"
            try:
                resp = self.session.request(
                    method,
                    self.base_url + path,
                    params=clean_params or None,
                    json=json_body,
                    headers=headers,
                    timeout=self.timeout,
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                if not retry_network or attempt > self.max_retries:
                    raise
                wait = min(2 ** (attempt - 1), 8)
                logger.warning("네트워크 오류, %.1f초 후 재시도 (%d/%d): %s", wait, attempt, self.max_retries, exc)
                self._sleep(wait)
                continue

            self._remember_rate_limit(resp)

            if resp.status_code == 401 and not refreshed:
                refreshed = True
                logger.info("401 응답: 토큰 갱신 후 재시도")
                token = self.tokens.handle_unauthorized(token)
                continue

            if resp.status_code == 429 or self._error_code(resp) == "request-in-progress":
                if attempt > self.max_retries:
                    err = self._to_error(resp)
                    raise TossRateLimitError(err.status, err.code, err.message, err.request_id, err.data)
                wait = self._retry_after(resp, attempt)
                logger.warning("%d 응답, %.1f초 후 재시도 (%d/%d)", resp.status_code, wait, attempt, self.max_retries)
                self._sleep(wait)
                continue

            if 200 <= resp.status_code < 300:
                if not resp.content:
                    return None
                body = resp.json()
                return body.get("result", body) if isinstance(body, dict) else body

            raise self._to_error(resp)

    @staticmethod
    def _param(value: Any) -> Any:
        if isinstance(value, bool):
            return "true" if value else "false"
        return value

    def _remember_rate_limit(self, resp: requests.Response) -> None:
        info = {k: v for k, v in resp.headers.items() if k.lower().startswith("x-ratelimit-")}
        if info:
            self.last_rate_limit = info

    @staticmethod
    def _retry_after(resp: requests.Response, attempt: int) -> float:
        value = resp.headers.get("Retry-After")
        try:
            return max(float(value), 0.0) if value is not None else min(float(attempt), 5.0)
        except ValueError:
            return min(float(attempt), 5.0)

    @staticmethod
    def _error_code(resp: requests.Response) -> Optional[str]:
        if resp.status_code < 400:
            return None
        try:
            err = resp.json().get("error")
        except (ValueError, AttributeError):
            return None
        return err.get("code") if isinstance(err, dict) else None

    @staticmethod
    def _to_error(resp: requests.Response) -> TossApiError:
        try:
            err = resp.json().get("error") or {}
        except (ValueError, AttributeError):
            err = {}
        if not isinstance(err, dict):
            err = {"code": str(err)}
        return TossApiError(
            resp.status_code,
            err.get("code", "unknown-error"),
            err.get("message", resp.text[:200] if resp.text else ""),
            err.get("requestId") or resp.headers.get("X-Request-Id"),
            err.get("data"),
        )
