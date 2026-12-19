"""실주문 프로그램 테스트. 가짜 증권사가 부분 체결·응답 유실·거부를 흉내 낸다."""
from __future__ import annotations

import random
from datetime import timedelta

import pytest
import requests

from pystock_trade.brokers.toss import TossApiError
from pystock_trade.live.trader import LiveTrader, summarize
from pystock_trade.paper.rules import COMMISSION
from test_paper import D1, D2, UP, Clock, FakeMarket, at, bars_for


class FakeBroker:
    live_trading = True
    protected_symbols = frozenset({"AAPL"})

    def __init__(self, clock, market, cash=1_000_000, held=0):
        self.clock, self.market, self.cash, self.held = clock, market, cash, held
        self.orders, self.sent = {}, []
        self.fill = lambda side, qty: qty     # 주문이 들어온 즉시 체결되는 수량
        self.on_place = None                  # (접수 전 예외, 접수 후 예외)

    def place_order(self, symbol, side, order_type, *, quantity, price, client_order_id):
        self.sent.append((side, quantity, price))
        if not self.live_trading:
            return {"dryRun": True}
        before, after = self.on_place(side) if self.on_place else (None, None)
        if before:
            raise before
        n, px = min(self.fill(side, quantity), quantity), self.market.price(symbol)
        oid = f"o{len(self.orders)}"
        self.orders[oid] = {"orderId": oid, "symbol": symbol, "side": side, "quantity": str(quantity),
                            "price": None if price is None else str(price), "orderedAt": self.clock.now().isoformat(),
                            "status": "FILLED" if n == quantity else "PENDING",
                            "execution": {"filledQuantity": str(n), "filledAmount": str(n * px), "averageFilledPrice": str(px),
                                          "commission": None, "tax": None, "filledAt": self.clock.now().isoformat()}}
        self.held += n if side == "BUY" else -n
        self.cash += (-1 if side == "BUY" else 1) * n * px
        assert self.held >= 0 and self.cash >= 0
        if after:
            raise after
        return {"dryRun": False, "result": {"orderId": oid}}

    def get_order(self, oid):
        return self.orders[oid]

    def cancel_order(self, oid):
        self.orders[oid]["status"] = "CANCELED"

    def get_orders(self, status, symbol, from_date, limit):
        return {"orders": [o for o in self.orders.values() if (o["status"] == "PENDING") == (status == "OPEN")]}

    def get_buying_power(self, currency):
        return {"cashBuyingPower": str(self.cash)}

    def get_holdings(self, symbol):
        return {"items": [{"symbol": symbol, "quantity": str(self.held)}] if self.held else []}

    def get_sellable_quantity(self, symbol):
        return {"sellableQuantity": str(self.held)}


DAYS = {D1: bars_for(D1, UP), D2: bars_for(D2, {"09:01": 10500})}


class World:
    """같은 증권사·시계를 두고 프로그램만 여러 번 새로 실행한다."""

    def __init__(self, tmp_path, days=DAYS, **kw):
        self.clock = Clock(at(D1, "08:30"))
        self.market = FakeMarket(days, self.clock)
        self.broker = FakeBroker(self.clock, self.market, **kw)
        self.path = tmp_path / "live.json"

    def run(self, start, sleep=None, **kw):
        self.clock.t = start
        t = LiveTrader(self.market, self.broker, "069500", True, kw.pop("budget", 500_000), path=self.path,
                       now=self.clock.now, sleep=sleep or self.clock.sleep, **kw)
        t.run_today()
        return t


def test_buys_once_and_sells_next_open(tmp_path):
    w = World(tmp_path)
    t = w.run(at(D1, "08:50"))
    assert w.broker.sent == [("BUY", 48, 10215)]          # 매도호가 10,205원 + 2호가, 50만원 한도
    assert t.state["position"]["qty"] == 48 == w.broker.held
    t = w.run(at(D2, "08:50"))
    assert w.broker.sent[1] == ("SELL", 48, None) and w.broker.held == 0
    (trade,) = t.state["trades"]
    assert trade["sell_time"][11:16] == "09:00"
    assert trade["return_pct"] == pytest.approx((10500 * (1 - COMMISSION) / (10200 * (1 + COMMISSION)) - 1) * 100, abs=1e-3)
    assert "누적 손익" in summarize(t.state, 10000)


def test_day_close_exit(tmp_path):
    w = World(tmp_path)
    t = w.run(at(D1, "08:50"), exit_rule="day_close")
    assert [s[0] for s in w.broker.sent] == ["BUY", "SELL"] and t.state["trades"][0]["sell_time"][11:16] == "15:15"


def test_dry_run_sends_nothing_and_keeps_records(tmp_path):
    w = World(tmp_path)
    w.broker.live_trading = False
    t = w.run(at(D1, "08:50"))
    assert len(w.broker.sent) == 1 and w.broker.held == 0 and t.state["position"] is None and not w.path.exists()


def test_budget_and_cash_limit(tmp_path):
    w = World(tmp_path, cash=25_000)
    w.run(at(D1, "08:50"))
    assert w.broker.sent[0][1] == 2
    (tmp_path / "b").mkdir()
    w = World(tmp_path / "b", cash=10)
    w.run(at(D1, "08:50"))
    assert w.broker.sent == []


def test_partial_buy_cancels_the_rest(tmp_path):
    w = World(tmp_path)
    w.broker.fill = lambda side, qty: 10 if side == "BUY" else qty
    t = w.run(at(D1, "08:50"))
    assert t.state["position"]["qty"] == 10 == w.broker.held and len(w.broker.sent) == 1
    assert w.broker.orders["o0"]["status"] == "CANCELED"


def test_unfilled_buy_stops_after_three_tries(tmp_path):
    w = World(tmp_path)
    w.broker.fill = lambda side, qty: 0
    t = w.run(at(D1, "08:50"))
    assert len(w.broker.sent) == 3 and t.state["position"] is None and t.state["pending"] is None


@pytest.mark.parametrize("error", [requests.Timeout("t"), TossApiError(500, "internal-error", "x"), TossApiError(409, "request-in-progress", "x")])
def test_lost_response_after_acceptance_does_not_order_twice(tmp_path, error):
    w = World(tmp_path)
    w.broker.on_place = lambda side: (None, error)
    t = w.run(at(D1, "08:50"))
    assert len(w.broker.sent) == 1 and t.state["position"]["qty"] == 48 == w.broker.held
    t = w.run(at(D2, "08:50"))
    assert len(w.broker.sent) == 2 and w.broker.held == 0 and len(t.state["trades"]) == 1


def test_order_that_never_arrived_is_cleared(tmp_path):
    w = World(tmp_path)
    w.broker.on_place = lambda side: (requests.ConnectionError("x"), None)
    t = w.run(at(D1, "08:50"))
    assert len(w.broker.sent) == 1 and t.state["pending"] is None and t.state["position"] is None


def test_rejected_buy_is_not_repeated_but_sell_is(tmp_path):
    w = World(tmp_path)
    w.broker.on_place = lambda side: (TossApiError(422, "investor-exchange-not-integrated", "x"), None)
    w.run(at(D1, "08:50"))
    assert len(w.broker.sent) == 1
    (tmp_path / "b").mkdir()
    w = World(tmp_path / "b")
    w.run(at(D1, "08:50"))
    fails = [TossApiError(422, "stock-restricted", "x")] * 2
    w.broker.on_place = lambda side: (fails.pop() if fails else None, None)
    t = w.run(at(D2, "08:50"))
    assert [s[0] for s in w.broker.sent] == ["BUY", "SELL", "SELL", "SELL"] and w.broker.held == 0 and len(t.state["trades"]) == 1


def test_only_sells_what_it_bought(tmp_path):
    w = World(tmp_path, held=100)            # 직접 사 둔 100주
    w.run(at(D1, "08:50"))
    w.run(at(D2, "08:50"))
    assert w.broker.held == 100


def test_position_sold_by_hand_is_dropped(tmp_path):
    w = World(tmp_path)
    w.run(at(D1, "08:50"))
    w.broker.held = 0
    t = w.run(at(D2, "08:50"))
    assert len(w.broker.sent) == 1 and t.state["position"] is None and t.state["trades"] == []


def test_late_start_does_not_chase_an_old_signal(tmp_path):
    w = World(tmp_path)
    w.run(at(D1, "11:00"))
    assert w.broker.sent == []
    (tmp_path / "b").mkdir()
    w = World(tmp_path / "b")
    w.clock.jumps = {at(D1, "09:30"): at(D1, "11:00")}     # 절전으로 신호를 놓침
    w.run(at(D1, "08:50"))
    assert w.broker.sent == []


def test_late_start_still_sells_the_old_position(tmp_path):
    w = World(tmp_path)
    w.run(at(D1, "08:50"))
    w.run(at(D2, "15:25"))
    assert w.broker.held == 48               # 마감 단일가 시간에는 내지 않는다
    (tmp_path / "b").mkdir()
    w = World(tmp_path / "b")
    w.run(at(D1, "08:50"))
    w.run(at(D2, "13:00"))
    assert w.broker.held == 0


def test_protected_symbol_is_refused(tmp_path):
    w = World(tmp_path)
    with pytest.raises(ValueError):
        LiveTrader(w.market, w.broker, "AAPL", False, 1, path=w.path)


class Crash(BaseException):
    """강제 종료. 프로그램의 예외 처리로 잡히지 않는다."""


@pytest.mark.parametrize("seed", range(60))
def test_random_failures_never_lose_track_of_holdings(tmp_path, seed):
    """응답 유실, 부분 체결, 강제 종료를 무작위로 섞어도 실제 잔고와 기록이 일치해야 한다."""
    rnd = random.Random(seed)
    w = World(tmp_path, held=7)

    def on_place(side):
        x = rnd.random()
        if x < .15:
            return requests.Timeout("before"), None
        if x < .40:
            return None, requests.Timeout("after")
        if x < .50:
            return None, Crash()
        return None, None

    def sleep(sec):
        if rnd.random() < .003:
            raise Crash
        w.clock.sleep(sec)

    w.broker.on_place = on_place
    w.broker.fill = lambda side, qty: rnd.choice([qty, qty, rnd.randint(0, qty)]) if side == "BUY" else qty
    trader = None
    for d in (D1, D2):
        start = at(d, "08:50")
        for _ in range(40):
            try:
                trader = w.run(start, sleep=sleep)
                break
            except Crash:
                start = w.clock.t + timedelta(seconds=rnd.choice([1, 30, 600]))
    s = trader.state
    assert s["pending"] is None
    assert w.broker.held == 7 + (s["position"]["qty"] if s["position"] else 0)
    bought = sum(int(float(o["execution"]["filledQuantity"])) > 0 for o in w.broker.orders.values() if o["side"] == "BUY")
    assert bought <= 1                                   # 첫날만 신호가 있으니 체결된 매수는 한 번 이하
    assert sum(t["qty"] for t in s["trades"]) + (s["position"]["qty"] if s["position"] else 0) == \
        sum(int(float(o["execution"]["filledQuantity"])) for o in w.broker.orders.values() if o["side"] == "BUY")
