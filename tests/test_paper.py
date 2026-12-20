"""모의운용 테스트. 가짜 시세와 가짜 시계를 써서 네트워크 없이 하루를 진행한다."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest
import requests

from pystock_trade.paper.book import PaperBook
from pystock_trade.paper.market import KST, TossMarket
from pystock_trade.paper.report import summarize
from pystock_trade.paper.rules import Bar, DayBar, Session, breakout_trigger, day_bar, take_price, tick_size
from pystock_trade.paper.runner import Runner

D1, D2 = date(2026, 12, 21), date(2026, 12, 22)


def session(d):
    return Session(datetime(d.year, d.month, d.day, 9, 0, tzinfo=KST), datetime(d.year, d.month, d.day, 15, 30, tzinfo=KST))


def at(d, hm, sec=0):
    h, m = map(int, hm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, sec, tzinfo=KST)


def bars_for(d, steps):
    """steps: {"09:01": 10000, ...} 그 시각부터의 가격. 마감 단일가 봉(15:30)까지 만든다."""
    out, price = [], None
    t = at(d, "09:01")
    while t <= at(d, "15:30"):
        price = steps.get(t.strftime("%H:%M"), price)
        out.append(Bar(t, price, price, price, price, 100))
        t += timedelta(minutes=1)
    return out


class FakeMarket:
    """시계에 맞춰 1분봉과 현재가를 돌려준다. 전일 고저폭은 200원, 이동평균은 9,900원."""

    def __init__(self, days, clock=None):
        self.days, self.clock, self.fail = days, clock, 0
        self.asks = self.bids = None
        self.calls = []

    def session(self, d):
        return session(d) if d in self.days else None

    def next_trading_day(self, d):
        return min(x for x in self.days if x > d).isoformat()

    def trading_days(self, symbol, start, before):
        return sorted(d for d in self.days if start <= d < before)

    def minute_bars(self, symbol, s, until=None):
        self.calls.append("bars")
        return [b for b in self.days[s.date] if until is None or b.ts <= until]

    def history(self, symbol, d):
        return [DayBar(d - timedelta(days=20 - i), 9900, 10000, 9800, 9900) for i in range(10)]

    def price(self, symbol):
        if self.fail:
            self.fail -= 1
            raise requests.Timeout("timeout")
        now = self.clock.now()
        bars = self.days[now.date()]
        return bars[min(int((now - bars[0].ts).total_seconds() // 60) + 1, len(bars) - 1)].c

    def orderbook(self, symbol):
        p = self.price(symbol)
        return self.asks or [(p + 5, 1000)], self.bids or [(p - 5, 1000)]


class Clock:
    def __init__(self, start):
        self.t = start
        self.jumps = {}

    def now(self):
        return self.t

    def sleep(self, sec):
        self.t += timedelta(seconds=max(sec, 1))
        for k, v in list(self.jumps.items()):
            if self.t >= k:
                self.t = v
                del self.jumps[k]


def run(start, days, book=None, jumps=None, setup=None, **kw):
    clock = Clock(start)
    clock.jumps = jumps or {}
    m = FakeMarket(days, clock)
    if setup:
        setup(m)
    book = book or PaperBook("069500", "KODEX 200", True, 1_000_000, 0.5, **kw)
    Runner(m, [book], poll=5, now=clock.now, sleep=clock.sleep).run_today()
    return book, m


def of(book, rule):
    return [t for t in book.trades if t["exit_rule"] == rule]


# 시가 10,000 + 200 x 0.5 = 10,100원이 매수 기준
UP = {"09:01": 10000, "10:00": 10200, "13:00": 10300}


def test_trigger_is_highest_of_target_and_averages():
    h = [DayBar(D1, 0, 100, 90, c) for c in (200,) * 5 + (100,) * 5]
    assert breakout_trigger(h, 100, 0.5) == 150          # 10일 평균이 가장 높다
    assert breakout_trigger(h, 300, 0.5) == 305
    assert breakout_trigger(h[1:], 100, 0.5) is None     # 10일이 안 되면 매매하지 않는다
    assert (tick_size(1999, True), tick_size(80000, True), tick_size(177700, False)) == (1, 5, 100)


def test_live_day_buys_at_ask_and_sells_at_bid():
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, UP)})
    (t,) = of(book, "day_close")
    assert (t["buy_price"], t["sell_price"]) == (10205, 10295)
    assert t["buy_time"][11:16] in ("09:59", "10:00") and t["sell_time"][11:16] == "15:15"
    assert (t["buy_source"], t["sell_source"]) == ("live", "live")
    assert t["return_pct"] == pytest.approx((10295 * (1 - .00015) / (10205 * (1 + .00015)) - 1) * 100, abs=1e-3)
    assert book.state["accounts"]["next_open"]["position"]["qty"] == 97   # 하루에 한 번만 산다
    assert book.last_day == D1


def test_position_is_sold_at_next_open_even_if_the_program_was_off():
    days = {D1: bars_for(D1, UP), D2: bars_for(D2, {"09:01": 10500})}
    book, _ = run(at(D1, "08:30"), days)
    book, _ = run(at(D2, "17:00"), days, book=book)
    t = of(book, "next_open")[0]
    assert t["sell_price"] == 10495 and t["sell_source"] == "replay" and t["sell_time"][:16] == "2026-12-22T09:00"
    assert book.last_day == D2


def test_missed_days_are_filled():
    days = {D1 - timedelta(days=3): bars_for(D1 - timedelta(days=3), {"09:01": 10000}), D1: bars_for(D1, UP), D2: bars_for(D2, {"09:01": 10500})}
    book, _ = run(at(D1 - timedelta(days=3), "17:00"), days)
    run(at(D2, "17:00"), days, book=book)
    assert [d["date"] for d in book.state["days"]] == ["2026-12-18", "2026-12-21", "2026-12-22"]
    assert [len(of(book, r)) for r in ("next_open", "day_close", "stop", "take_stop")] == [1, 1, 1, 1]


def test_sleeping_computer_gap_is_filled_from_minute_bars():
    days = {D1: bars_for(D1, {"09:01": 10000, "10:00": 10200, "10:10": 10000})}   # 자는 동안만 돌파
    book, _ = run(at(D1, "08:30"), days, jumps={at(D1, "09:30"): at(D1, "11:00")})
    assert book.trades[0]["buy_source"] == "replay" and book.trades[0]["buy_time"][11:16] == "10:00"


def test_restart_does_not_buy_twice(tmp_path):
    path, days = tmp_path / "b.json", {D1: bars_for(D1, UP)}

    class Stop(Exception):
        pass

    clock = Clock(at(D1, "08:30"))

    def sleep(sec):
        clock.sleep(sec)
        if clock.t > at(D1, "11:00"):
            raise Stop

    first = PaperBook.open(path, "069500", "x", True, 1_000_000, 0.5)
    with pytest.raises(Stop):
        Runner(FakeMarket(days, clock), [first], now=clock.now, sleep=sleep).run_today()
    again = PaperBook.open(path, "069500", "x", True, 1_000_000, 0.5)
    assert again.day["entered"]
    run(at(D1, "11:30"), days, book=again)
    assert len(of(again, "day_close")) == 1 and of(again, "day_close")[0]["buy_price"] == 10205
    assert path.with_suffix(".csv").is_file()
    run(at(D1, "16:00"), days, book=again)      # 같은 날 다시 실행해도 그대로
    assert len(of(again, "day_close")) == 1 and len(again.state["days"]) == 1


def test_no_breakout_no_trade_and_holiday():
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, {"09:01": 10000, "15:16": 11000})})   # 15:15 이후 상승은 무시
    assert book.trades == [] and not book.state["days"][0]["entered"]
    book, m = run(at(D1, "08:30"), {D2: bars_for(D2, UP)})
    assert book.state["days"] == [] and m.calls == []


def test_network_errors_are_retried():
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, UP)}, setup=lambda m: setattr(m, "fail", 3))
    assert len(of(book, "day_close")) == 1


def test_large_order_walks_the_book_and_stock_tax_is_charged():
    b = PaperBook("005930", "삼성전자", False, 1_000_000, 0.5)
    b.start_day(session(D1), 10000, 10100, "live")
    b.buy(at(D1, "10:00"), [(10000, 50), (10100, 1000)], "live")
    pos = b.state["accounts"]["day_close"]["position"]
    assert pos["qty"] == 99 and pos["price"] == pytest.approx((50 * 10000 + 49 * 10100) / 99)
    assert b.state["accounts"]["day_close"]["cash"] >= 0
    b.sell("day_close", at(D1, "15:15"), [(pos["price"], 1e9)], "live")
    assert b.trades[0]["return_pct"] == pytest.approx(-0.23, abs=0.001)


def test_too_little_money_does_not_buy():
    b = PaperBook("069500", "x", True, 5000, 0.5)
    b.start_day(session(D1), 10000, 10100, "live")
    assert b.buy(at(D1, "10:00"), [(10000, 50)], "live") is False


def test_live_trading_client_is_refused():
    class Live:
        live_trading = True
    with pytest.raises(ValueError):
        TossMarket(Live())


def test_report():
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, UP)})
    text = summarize(book, 10300)
    assert "당일 15:15 매도" in text and "보유 중: 97주" in text and "판단하기 이릅니다" in text
    assert day_bar([]) is None


def test_take_profit_live_fills_at_the_limit_price():
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, UP)})          # 10,205원 매수, 13:00 에 10,300원
    (t,) = of(book, "take_stop")
    assert (t["reason"], t["sell_price"], t["sell_source"]) == ("take", 10260, "live")   # 10,256.0원을 5원 단위로 올림
    assert t["sell_time"][11:16] in ("12:59", "13:00")
    assert of(book, "stop")[0]["reason"] == "time" and of(book, "stop")[0]["sell_time"][11:16] == "15:15"


def test_stop_loss_live_sells_at_the_bid():
    # 10,205원 매수. -0.5% = 10,154원, -1% = 10,103원
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, {"09:01": 10000, "10:00": 10200, "11:00": 10150, "12:00": 10050})})
    (a,), (b,) = of(book, "stop"), of(book, "take_stop")
    assert (a["reason"], a["sell_price"], a["sell_time"][11:13]) == ("stop", 10145, "10")   # 10:59 에 시작하는 봉
    assert (b["reason"], b["sell_price"], b["sell_time"][11:13]) == ("stop", 10045, "11")
    assert of(book, "day_close")[0]["sell_price"] == 10045 and len(book.trades) == 3


def feed(bars, buy_at=None, source="replay"):
    book = PaperBook("069500", "x", True, 1_000_000, 0.5)
    book.start_day(session(D1), 10000, 10100, source)
    if buy_at:
        book.buy(buy_at, [(10205, 1000)], "live")
        book.day["last_ts"] = buy_at.isoformat()
    book.feed_bars(bars, session(D1))
    return book


def bar(hm, o, h, l, c):
    return Bar(at(D1, hm), o, h, l, c, 100)


def test_bars_treat_a_bar_touching_both_as_a_loss():
    book = feed([bar("10:00", 10200, 10200, 10200, 10200), bar("10:01", 10200, 10300, 10000, 10200)])
    assert [(t["exit_rule"], t["reason"]) for t in book.trades] == [("stop", "stop"), ("take_stop", "stop")]
    assert of(book, "take_stop")[0]["sell_price"] == pytest.approx(10205 * .99 - 5)


def test_gap_down_bar_sells_at_its_open_not_at_the_stop():
    book = feed([bar("10:00", 10200, 10200, 10200, 10200), bar("10:01", 10200, 10210, 10200, 10200), bar("10:02", 9900, 9950, 9900, 9950)])
    assert {t["sell_price"] for t in book.trades} == {9895}


def test_prices_before_the_purchase_inside_the_same_bar_are_ignored():
    book = feed([bar("10:01", 10000, 10205, 9990, 10200)], buy_at=at(D1, "10:00", 30))
    assert book.trades == []
    book = feed([bar("10:01", 10000, 10205, 9990, 10200), bar("10:02", 10200, 10200, 10100, 10200)], buy_at=at(D1, "10:00", 30))
    assert [t["exit_rule"] for t in book.trades] == ["stop", "take_stop"]


def test_take_price_is_an_orderable_price():
    assert take_price(80000, .5, True) == 80400 and take_price(80005, .5, True) == 80410 and take_price(1000, .5, True) == 1005


def test_report_shows_every_rule():
    book, _ = run(at(D1, "08:30"), {D1: bars_for(D1, UP)})
    text = summarize(book, 10300)
    assert "당일 -0.5% 손절" in text and "당일 +0.5% 익절, -1% 손절" in text and "익절 1건, 손절 0건" in text
