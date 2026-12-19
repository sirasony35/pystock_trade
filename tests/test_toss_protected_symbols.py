"""보호 종목 차단 테스트. 실제 네트워크를 쓰지 않는다."""
from __future__ import annotations

import pytest

from pystock_trade.brokers.toss import TossClient, TossOrderValidationError, TossProtectedSymbolError
from test_toss_client import FakeResponse, FakeSession, make_client, ok


def guarded(session, **kwargs):
    params = dict(live_trading=True, protected_symbols=["AAPL", "0220W0"])
    params.update(kwargs)
    return make_client(session, **params)


def sent_orders(session):
    return [c for c in session.api_calls() if c["method"] != "GET"]


@pytest.mark.parametrize("symbol", ["AAPL", "aapl", " AAPL ", "0220W0", "0220w0"])
@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("live", [True, False])
def test_protected_symbol_is_blocked(symbol, side, live):
    s = FakeSession()
    with pytest.raises(TossProtectedSymbolError):
        guarded(s, live_trading=live).place_order(symbol, side, "MARKET", quantity=1)
    assert s.calls == []


def test_other_symbols_have_no_order_count_limit():
    s = FakeSession()
    s.responses = [ok({"orderId": f"o{i}"}) for i in range(300)]
    c = guarded(s)
    for i in range(300):
        c.place_order("MSFT", "BUY" if i % 2 == 0 else "SELL", "MARKET", quantity=1)
    assert len(sent_orders(s)) == 300


@pytest.mark.parametrize("call", [lambda c: c.modify_order("x", "LIMIT", price=1), lambda c: c.cancel_order("x")])
def test_modify_and_cancel_of_protected_order_are_blocked(call):
    s = FakeSession()
    s.responses = [ok({"orderId": "x", "symbol": "AAPL"})]
    with pytest.raises(TossProtectedSymbolError):
        call(guarded(s))
    assert sent_orders(s) == []


def test_order_with_unknown_symbol_is_not_sent():
    s = FakeSession()
    s.responses = [ok({"orderId": "x"})]
    with pytest.raises(TossOrderValidationError):
        guarded(s).cancel_order("x")
    assert sent_orders(s) == []


def test_own_orders_are_modified_and_cancelled_without_lookup():
    s = FakeSession()
    s.responses = [ok({"orderId": "a"}), ok({"orderId": "b"}), ok({"orderId": "c"})]
    c = guarded(s)
    c.place_order("MSFT", "BUY", "LIMIT", quantity=1, price=400)
    c.modify_order("a", "LIMIT", price=401)
    c.cancel_order("b")  # 정정으로 새로 발급된 주문번호
    assert [x["method"] for x in s.api_calls()] == ["POST"] * 3


def test_conditional_orders_are_guarded():
    s = FakeSession()
    c = guarded(s)
    with pytest.raises(TossProtectedSymbolError):
        c.create_conditional_order({"symbol": "aapl"})
    with pytest.raises(TossOrderValidationError):
        c.create_conditional_order({"type": "SINGLE"})
    s.responses = [ok({"conditionalOrderId": "k", "symbol": "AAPL"})]
    with pytest.raises(TossProtectedSymbolError):
        c.cancel_conditional_order("k")
    assert sent_orders(s) == []
    s.responses = [ok({"conditionalOrderId": "k", "symbol": "MSFT"}), FakeResponse(200)]
    c.cancel_conditional_order("k")
    assert len(sent_orders(s)) == 1


def _env(monkeypatch, tmp_path, protected, live="true"):
    for k in ("TOSS_PROTECTED_SYMBOLS", "TOSS_ACCOUNT_SEQ", "TOSS_TOKEN_CACHE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TOSS_CLIENT_ID", "id")
    monkeypatch.setenv("TOSS_CLIENT_SECRET", "secret")
    monkeypatch.setenv("TOSS_LIVE_TRADING", live)
    if protected is not None:
        monkeypatch.setenv("TOSS_PROTECTED_SYMBOLS", protected)
    return TossClient.from_env(env_file=tmp_path / "missing.env")


def test_live_mode_requires_protected_symbols_setting(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        _env(monkeypatch, tmp_path, None)
    with pytest.raises(ValueError):
        _env(monkeypatch, tmp_path, "")
    with pytest.raises(ValueError):
        _env(monkeypatch, tmp_path, " , ")
    assert _env(monkeypatch, tmp_path, "none").protected_symbols == frozenset()
    assert _env(monkeypatch, tmp_path, "aapl, 0220W0,").protected_symbols == {"AAPL", "0220W0"}
    assert _env(monkeypatch, tmp_path, None, live="false").protected_symbols == frozenset()
