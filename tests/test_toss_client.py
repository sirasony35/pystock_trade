"""토스증권 클라이언트 단위 테스트. 실제 네트워크를 쓰지 않는다."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import pytest
import requests

from pystock_trade.brokers.toss import (
    TossApiError,
    TossAuthError,
    TossClient,
    TossOrderValidationError,
    TossRateLimitError,
)

BASE = "https://openapi.tossinvest.com"


class FakeResponse:
    def __init__(self, status: int, body: Any = None, headers: Optional[Dict[str, str]] = None):
        self.status_code = status
        self._body = body
        self.headers = requests.structures.CaseInsensitiveDict(headers or {})
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeSession:
    """호출 기록을 남기고, 등록된 응답을 순서대로 돌려준다."""

    def __init__(self):
        self.calls: List[Dict[str, Any]] = []
        self.token_responses: List[Any] = []
        self.responses: List[Any] = []
        self.token_counter = 0

    def post(self, url, data=None, headers=None, timeout=None):
        self.calls.append({"kind": "token", "url": url, "data": data})
        if self.token_responses:
            return self.token_responses.pop(0)
        self.token_counter += 1
        return FakeResponse(200, {"access_token": f"tok{self.token_counter}", "token_type": "Bearer", "expires_in": 86400})

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append({"kind": "api", "method": method, "url": url, "params": params, "json": json, "headers": dict(headers or {})})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def api_calls(self):
        return [c for c in self.calls if c["kind"] == "api"]

    def token_calls(self):
        return [c for c in self.calls if c["kind"] == "token"]


def make_client(session: FakeSession, tmp_path=None, **kwargs) -> TossClient:
    params = dict(
        client_id="tsck_test",
        client_secret="s_test",
        account_seq=1,
        session=session,
        token_cache_path=(tmp_path / "token.json") if tmp_path else None,
        sleep=lambda s: None,
    )
    params.update(kwargs)
    return TossClient(**params)


def ok(result):
    return FakeResponse(200, {"result": result})


# ------------------------------------------------------------------ 토큰
def test_token_is_issued_with_form_body_and_reused():
    s = FakeSession()
    s.responses = [ok([{"accountSeq": 1}]), ok([{"symbol": "005930"}])]
    c = make_client(s)
    assert c.get_accounts() == [{"accountSeq": 1}]
    c.get_prices(["005930"])
    assert len(s.token_calls()) == 1
    assert s.token_calls()[0]["data"] == {"grant_type": "client_credentials", "client_id": "tsck_test", "client_secret": "s_test"}
    assert s.api_calls()[0]["headers"]["Authorization"] == "Bearer tok1"


def test_token_cache_file_is_shared_between_clients(tmp_path):
    s1 = FakeSession()
    s1.responses = [ok([])]
    make_client(s1, tmp_path).get_accounts()
    s2 = FakeSession()
    s2.responses = [ok([])]
    make_client(s2, tmp_path).get_accounts()
    assert len(s2.token_calls()) == 0  # 두 번째 프로세스는 캐시된 토큰을 쓴다
    assert s2.api_calls()[0]["headers"]["Authorization"] == "Bearer tok1"


def test_401_refreshes_token_once_and_retries():
    s = FakeSession()
    s.responses = [FakeResponse(401, {"error": {"requestId": "r", "code": "token-revoked", "message": "revoked"}}), ok([])]
    c = make_client(s)
    assert c.get_accounts() == []
    assert len(s.token_calls()) == 2
    assert s.api_calls()[1]["headers"]["Authorization"] == "Bearer tok2"


def test_401_prefers_token_refreshed_by_another_process(tmp_path):
    s1 = FakeSession()
    s1.responses = [ok([])]
    c1 = make_client(s1, tmp_path)
    c1.get_accounts()  # tok1 을 캐시에 기록
    # 다른 프로세스가 재발급해 캐시를 덮어쓴 상황
    (tmp_path / "token.json").write_text(json.dumps({"client_id": "tsck_test", "access_token": "other", "expires_at": 9e12}))
    s1.responses = [FakeResponse(401, {"error": {"requestId": "r", "code": "token-revoked", "message": "x"}}), ok([])]
    c1.get_accounts()
    assert len(s1.token_calls()) == 1  # 새로 발급하지 않았다
    assert s1.api_calls()[-1]["headers"]["Authorization"] == "Bearer other"


def test_token_failure_raises_auth_error():
    s = FakeSession()
    s.token_responses = [FakeResponse(401, {"error": "invalid_client", "error_description": "bad"})]
    with pytest.raises(TossAuthError) as exc:
        make_client(s).get_accounts()
    assert exc.value.error == "invalid_client"


# ------------------------------------------------------------------ 요청/에러
def test_account_header_and_params():
    s = FakeSession()
    s.responses = [ok({"items": []})]
    make_client(s, account_seq=42).get_holdings()
    call = s.api_calls()[0]
    assert call["headers"]["X-Tossinvest-Account"] == "42"
    assert call["params"] is None  # None 파라미터는 빠진다


def test_account_api_without_account_seq_raises():
    s = FakeSession()
    with pytest.raises(ValueError):
        make_client(s, account_seq=None).get_holdings()


def test_api_error_is_parsed():
    s = FakeSession()
    s.responses = [FakeResponse(403, {"error": {"requestId": "req-1", "code": "ip-not-allowed", "message": "IP blocked"}})]
    with pytest.raises(TossApiError) as exc:
        make_client(s).get_accounts()
    assert exc.value.status == 403
    assert exc.value.code == "ip-not-allowed"
    assert exc.value.request_id == "req-1"


def test_429_waits_retry_after_then_succeeds():
    s = FakeSession()
    waits = []
    s.responses = [FakeResponse(429, {"error": {"requestId": "r", "code": "too-many-requests", "message": "slow"}}, {"Retry-After": "2"}), ok([])]
    c = make_client(s, sleep=waits.append)
    assert c.get_accounts() == []
    assert waits == [2.0]


def test_429_gives_up_after_max_retries():
    s = FakeSession()
    s.responses = [FakeResponse(429, {"error": {"requestId": "r", "code": "too-many-requests", "message": "slow"}})] * 3
    with pytest.raises(TossRateLimitError):
        make_client(s, max_retries=2).get_accounts()


# ------------------------------------------------------------------ 주문
def test_place_order_is_dry_run_by_default():
    s = FakeSession()
    c = make_client(s)
    res = c.place_order("005930", "buy", "limit", quantity=1, price=70000)
    assert res["dryRun"] is True
    assert res["body"]["side"] == "BUY" and res["body"]["orderType"] == "LIMIT"
    assert res["body"]["quantity"] == "1" and res["body"]["price"] == "70000"
    assert len(res["body"]["clientOrderId"]) == 32
    assert s.calls == []  # 토큰 발급조차 하지 않는다


def test_live_order_sends_json_body():
    s = FakeSession()
    s.responses = [ok({"orderId": "o1", "clientOrderId": "my-1"})]
    c = make_client(s, live_trading=True)
    res = c.place_order("AAPL", "SELL", "LIMIT", quantity="2", price=Decimal_("187.50"), client_order_id="my-1")
    assert res == {"dryRun": False, "result": {"orderId": "o1", "clientOrderId": "my-1"}}
    call = s.api_calls()[0]
    assert call["method"] == "POST" and call["url"] == BASE + "/api/v1/orders"
    assert call["json"] == {"clientOrderId": "my-1", "symbol": "AAPL", "side": "SELL", "orderType": "LIMIT", "quantity": "2", "price": "187.5"}
    assert call["headers"]["X-Tossinvest-Account"] == "1"


def test_live_order_retries_network_error_with_same_client_order_id():
    s = FakeSession()
    s.responses = [requests.Timeout("timeout"), ok({"orderId": "o1"})]
    c = make_client(s, live_trading=True)
    c.place_order("005930", "BUY", "MARKET", quantity=1)
    calls = s.api_calls()
    assert len(calls) == 2
    assert calls[0]["json"]["clientOrderId"] == calls[1]["json"]["clientOrderId"]


def test_us_amount_order():
    c = make_client(FakeSession())
    body = c.place_order("AAPL", "BUY", "MARKET", order_amount=100.5)["body"]
    assert body["orderAmount"] == "100.5" and "quantity" not in body


@pytest.mark.parametrize(
    "kwargs",
    [
        dict(order_type="LIMIT", quantity=1),                    # 지정가인데 가격 없음
        dict(order_type="MARKET", quantity=1, price=70000),      # 시장가인데 가격 있음
        dict(order_type="MARKET"),                               # 수량/금액 없음
        dict(order_type="MARKET", quantity=1, order_amount=10),  # 둘 다 있음
        dict(order_type="LIMIT", order_amount=10, price=1),      # 금액 주문은 MARKET 만
        dict(order_type="LIMIT", quantity=0, price=70000),       # 0 수량
        dict(order_type="LIMIT", quantity=-1, price=70000),      # 음수 수량
        dict(order_type="STOP", quantity=1),                     # 없는 주문유형
    ],
)
def test_invalid_orders_are_rejected_locally(kwargs):
    c = make_client(FakeSession(), live_trading=True)
    with pytest.raises(TossOrderValidationError):
        c.place_order("005930", "BUY", **kwargs)


def test_modify_and_cancel_paths():
    s = FakeSession()
    s.responses = [ok({"orderId": "new"}), ok({"orderId": "o1"})]
    c = make_client(s, live_trading=True)
    c.modify_order("o1", "LIMIT", quantity=1, price=71000)
    c.cancel_order("o1")
    m, x = s.api_calls()
    assert m["url"].endswith("/api/v1/orders/o1/modify") and m["json"] == {"orderType": "LIMIT", "quantity": "1", "price": "71000"}
    assert x["url"].endswith("/api/v1/orders/o1/cancel") and x["json"] == {}


def Decimal_(text):
    from decimal import Decimal
    return Decimal(text)
