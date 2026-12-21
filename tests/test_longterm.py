"""장기 모의운용 테스트. 가짜 일봉으로 네트워크 없이 확인한다."""
from __future__ import annotations

import copy
import json
from datetime import date, timedelta

import pytest

from pystock_trade.paper import longterm as lt
from pystock_trade.paper.rules import COMMISSION, DayBar

START = date(2026, 12, 21)
SYMBOLS = list(lt.NAMES)


def weekdays(first, n):
    out, d = [], first
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = weekdays(date(2026, 5, 1), 440)


def flat(**growth):
    """모든 ETF 가 10,000원에서 시작해 하루 growth 만큼 변한다. 시가 = 전날 종가."""
    out = {}
    for s in SYMBOLS:
        g, c, bars = growth.get("s" + s, 0.0), 10000.0, []
        for d in DAYS:
            o, c = c, c * (1 + g)
            bars.append(DayBar(d, o, max(o, c), min(o, c), c))
        out[s] = bars
    return out


class Market:
    def __init__(self, bars, today=None):
        self.bars, self.today = bars, today

    def daily_bars(self, symbol, since):
        return [b for b in self.bars[symbol] if b.date >= since and (self.today is None or b.date <= self.today)]


def held(state, plan):
    return {s: p["qty"] for s, p in state["accounts"][plan]["positions"].items()}


def play(bars, until, capital=1_000_000):
    s = lt.new_state(START, capital)
    lt.advance(s, lt.Prices(bars), until)
    return s


def test_first_day_buys_at_open_one_tick_worse():
    s = play(flat(s132030=.001), START)
    assert s["first_day"] == s["last_day"] == "2026-12-21"
    assert set(held(s, "equal")) == set(lt.ASSETS) and list(held(s, "momentum")) == ["132030"] and list(held(s, "hold")) == [lt.KOREA]
    assert held(s, "hold")[lt.KOREA] == int(1_000_000 / (10005 * (1 + COMMISSION))) == 99
    (t,) = [t for t in s["trades"] if t["plan"] == "hold"]
    assert (t["side"], t["price"], t["date"]) == ("BUY", 10005, "2026-12-21")
    acc = s["accounts"]["hold"]
    assert acc["cash"] == pytest.approx(1_000_000 - 99 * 10005 * (1 + COMMISSION)) and acc["cash"] >= 0


def test_momentum_moves_to_bonds_when_everything_falls():
    s = play(flat(**{"s" + a: -.001 for a in lt.ASSETS}), START)
    assert list(held(s, "momentum")) == [lt.BOND]


def test_signal_never_sees_the_trading_day():
    """당일 봉을 크게 바꿔도 그날 고른 자산은 같아야 한다."""
    bars = flat(s132030=.001)
    changed = {s: [DayBar(b.date, b.o, b.o * 5, b.o, b.o * 5) if s == "143850" and b.date == START else b for b in x] for s, x in bars.items()}
    assert held(play(bars, START), "momentum") == held(play(changed, START), "momentum")


def test_rebalance_schedule():
    s = play(flat(), date(2027, 12, 31))
    days = {p: sorted({t["date"] for t in s["trades"] if t["plan"] == p}) for p in lt.PLANS}
    assert days["hold"] == ["2026-12-21"] and len(days["momentum"]) == 1       # 같은 자산이면 다시 사고팔지 않는다
    bars = flat(s143850=.002, s069500=-.001)
    s = play(bars, date(2028, 1, 4))
    assert sorted({t["date"] for t in s["trades"] if t["plan"] == "equal"}) == ["2026-12-21", "2027-01-01", "2028-01-03"]
    v = {k: p["value"] for k, p in s["accounts"]["equal"]["positions"].items()}
    assert max(v.values()) / min(v.values()) < 1.1                                 # 비중이 다시 맞춰졌다


def test_tax_only_on_gains_of_taxed_etfs():
    def switch(first):   # first 가 오르다가 2027년부터 떨어지고 다른 자산이 오른다
        bars = flat()
        for s, g1, g2 in ((first, .002, -.01), ("148070", 0, .003)):
            c, out = 10000.0, []
            for d in DAYS:
                o, c = c, c * (1 + (g1 if d < date(2027, 1, 1) else g2))
                out.append(DayBar(d, o, max(o, c), min(o, c), c))
            bars[s] = out
        return bars
    for first in (lt.KOREA, "132030"):
        s = play(switch(first), date(2027, 6, 30))
        sells = [t for t in s["trades"] if t["plan"] == "momentum" and t["side"] == "SELL" and t["symbol"] == first]
        assert len(sells) == 1 and all(a["cash"] >= 0 for a in s["accounts"].values())


def test_tax_amount():
    for symbol, taxed in ((lt.KOREA, False), ("132030", True)):
        s = lt.new_state(START)
        s["accounts"]["momentum"] = {"cash": 0.0, "positions": {symbol: {"qty": 10, "cost": 10000.0, "value": 120000.0}}}
        bars = {x: [DayBar(START, *([12000.0] * 4))] for x in SYMBOLS}
        lt._rebalance(s, "momentum", {lt.BOND: 1.0}, lt.Prices(bars), START)
        buy = s["trades"][1]
        got = s["accounts"]["momentum"]["cash"] + buy["qty"] * buy["price"] * (1 + COMMISSION)
        assert got == pytest.approx(10 * 11995 * (1 - COMMISSION) - (10 * 1995 * lt.TAX if taxed else 0))


def test_dividend_adjustment_counts_as_income():
    """분배락으로 과거 수정주가가 1% 낮아지면 그만큼 번 것으로 본다."""
    bars, ex = flat(), date(2027, 1, 14)
    adjusted = {s: [DayBar(b.date, *([9900.0] * 4)) if b.date < ex else b for b in x] for s, x in bars.items()}
    s = play(bars, date(2027, 1, 13))
    before = s["accounts"]["hold"]["positions"][lt.KOREA]["value"]
    lt.advance(s, lt.Prices(adjusted), date(2027, 1, 20))
    assert s["accounts"]["hold"]["positions"][lt.KOREA]["value"] == pytest.approx(before / .99)


def test_missed_days_give_the_same_result(tmp_path):
    bars = flat(s132030=.001, s143850=.0005)
    every, once = tmp_path / "a.json", tmp_path / "b.json"
    for p in (every, once):
        lt.update(p, Market(bars, START), START)
    for d in [d for d in DAYS if START < d <= date(2027, 3, 10)]:
        lt.update(every, Market(bars, d), d)
        lt.update(every, Market(bars, d), d)
    view = lt.update(once, Market(bars, date(2027, 3, 10)), date(2027, 3, 10))
    a = json.loads(every.read_text(encoding="utf-8"))["view"]
    assert a["trades"] == view["trades"] and len(a["history"]) == len(view["history"])
    for p in lt.PLANS:
        assert a["history"][-1][p] == pytest.approx(view["history"][-1][p], abs=2)


def test_today_is_not_final(tmp_path):
    bars, path = flat(), tmp_path / "a.json"
    spike = copy.deepcopy(bars)
    for s in SYMBOLS:
        spike[s] = [DayBar(b.date, b.o, b.o * 2, b.o, b.o * 2) if b.date == START else b for b in bars[s]]
    v = lt.update(path, Market(spike, START), START)
    assert v["history"][-1]["hold"] > 1_900_000
    v = lt.update(path, Market(bars, DAYS[DAYS.index(START) + 1]), DAYS[DAYS.index(START) + 1])
    assert v["history"][0]["hold"] < 1_001_000                                     # 다음 날 확정된 종가로 바로잡힌다


def test_before_the_open_and_holidays(tmp_path):
    v = lt.update(tmp_path / "a.json", Market(flat(), START - timedelta(days=3)), START)
    assert v["first_day"] is None and "첫 거래일" in lt.summarize(v)
    v = lt.update(tmp_path / "a.json", Market(flat(), START), START)
    assert "듀얼 모멘텀" in lt.summarize(v) and lt.metrics(v)["days"] == 1


def test_short_history_is_reported_not_guessed():
    with pytest.raises(ValueError):
        lt._targets("momentum", lt.Prices({s: x[:50] for s, x in flat().items()}), 40)


def test_longterm_failure_does_not_stop_day_trading(tmp_path, monkeypatch):
    """실행 프로그램에서 장기 갱신이 실패해도 단타 모의운용은 끝까지 진행된다."""
    import sys
    from pystock_trade.paper import __main__ as cli
    calls = []

    class FakeTossMarket:
        def __init__(self, client):
            pass

        def info(self, symbol):
            return "KODEX 200", True

        def price(self, symbol):
            return 10000.0

        def daily_bars(self, symbol, since):
            calls.append("longterm")
            raise RuntimeError("boom")

    class FakeRunner:
        def __init__(self, market, books, on_status):
            self.on_status = on_status

        def run_today(self):
            self.on_status({"phase": "trading", "ts": "x", "prices": {}})
            calls.append("ran")

    monkeypatch.setattr(cli, "TossMarket", FakeTossMarket)
    monkeypatch.setattr(cli, "Runner", FakeRunner)
    monkeypatch.setattr(cli.TossClient, "from_env", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(cli, "DATA", tmp_path / "paper")
    monkeypatch.setattr(cli, "LONGTERM", tmp_path / "longterm.json")
    monkeypatch.setattr(cli, "OVERNIGHT", tmp_path / "overnight.json")
    monkeypatch.setattr(sys, "argv", ["paper", "run"])
    assert cli.main() == 0
    # 장기와 밤사이가 각각 실패해도 단타는 돈다
    assert calls == ["longterm", "longterm", "ran", "longterm", "longterm"] and (tmp_path / "paper" / "status.json").is_file()
