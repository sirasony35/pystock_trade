"""밤사이 보유 모의운용 테스트. 가짜 일봉으로 네트워크 없이 확인한다."""
from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from pystock_trade.paper import overnight as on
from pystock_trade.paper.rules import COMMISSION, DayBar

START = date(2026, 12, 21)


def weekdays(first, n):
    out, d = [], first
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


DAYS = weekdays(date(2025, 12, 1), 300)


def bars(day_gain=0.0, night_gain=0.0, base=10000.0):
    """장중(시가→종가) day_gain, 밤사이(종가→다음 시가) night_gain 만큼 움직인다."""
    out, c = [], base
    for d in DAYS:
        o = c * (1 + night_gain)
        c = o * (1 + day_gain)
        out.append(DayBar(d, o, max(o, c), min(o, c), c))
    return out


class Market:
    def __init__(self, bars, today=None):
        self.bars, self.today = bars, today

    def daily_bars(self, symbol, since):
        assert symbol == on.SYMBOL
        return [b for b in self.bars if b.date >= since and (self.today is None or b.date <= self.today)]


def play(b, until, start=START):
    s = on.new_state(start)
    on.advance(s, b, until)
    return s


def at(b, d):
    return next(x for x in b if x.date == d)


def test_first_day_buys_at_close():
    b = bars(night_gain=.001)
    s = play(b, START)
    c = at(b, START).c
    acc = s["accounts"]["nightly"]
    assert acc["position"]["qty"] == int(1_000_000 / (c * (1 + COMMISSION)))
    assert acc["position"]["price"] == c and acc["position"]["date"] == "2026-12-21"
    tick = s["accounts"]["nightly_tick"]["position"]
    assert tick["price"] == c + 1 if c < 2000 else c + 5
    assert s["trades"] == [] and s["first_day"] == s["last_day"] == "2026-12-21"


def test_sells_at_next_open_and_counts_costs():
    b = bars(night_gain=.01)
    nxt = DAYS[DAYS.index(START) + 1]
    s = play(b, nxt)
    t = [t for t in s["trades"] if t["plan"] == "nightly"][0]
    buy, sell = at(b, START).c, at(b, nxt).o
    assert (t["buy_date"], t["sell_date"]) == ("2026-12-21", nxt.isoformat())
    assert t["buy_price"] == buy and t["sell_price"] == pytest.approx(sell)
    assert t["profit"] == pytest.approx(t["qty"] * (sell * (1 - COMMISSION) - buy * (1 + COMMISSION)))
    w = [t for t in s["trades"] if t["plan"] == "nightly_tick"][0]
    assert w["sell_price"] == pytest.approx(sell - 5) and w["return_pct"] < t["return_pct"]
    # 팔고 같은 날 종가에 다시 산다
    assert s["accounts"]["nightly"]["position"]["date"] == nxt.isoformat()


def test_only_overnight_moves_are_earned():
    """장중에만 오르는 시장에서는 밤사이 보유가 벌지 못하고, 밤에만 오르면 번다."""
    last = DAYS[DAYS.index(START) + 20]
    day_only, night_only = play(bars(day_gain=.005), last), play(bars(night_gain=.005), last)
    m1, m2 = on.metrics(day_only), on.metrics(night_only)
    get = lambda m, n: next(p for p in m["plans"] if p["name"] == n)
    assert get(m1, "nightly")["return_pct"] < 0 < m1["hold_pct"]
    assert get(m2, "nightly")["return_pct"] > 5


def test_trend_skips_below_200_day_average():
    falling = play(bars(night_gain=-.001), START)
    assert falling["accounts"]["trend"]["position"] is None and falling["accounts"]["trend"]["skipped"]
    assert falling["accounts"]["trend"]["above_ma"] is False
    assert falling["accounts"]["nightly"]["position"] is not None
    rising = play(bars(night_gain=.001), START)
    assert rising["accounts"]["trend"]["position"] is not None and rising["accounts"]["trend"]["above_ma"]


def test_too_little_history_for_trend():
    s = play(bars(night_gain=.001)[-30:], START)
    assert s["accounts"]["trend"]["above_ma"] is None and s["accounts"]["trend"]["position"] is None


def test_distribution_between_buy_and_sell_is_received():
    """산 뒤 분배금으로 과거 일봉이 내려가 수정돼도, 다음 날 시가에 분배금만큼 더 받은 것으로 친다."""
    b = bars()
    s = play(b, START)
    nxt = DAYS[DAYS.index(START) + 1]
    adjusted = [DayBar(x.date, x.o * .98, x.h * .98, x.l * .98, x.c * .98) if x.date <= START else x for x in b]
    on.advance(s, adjusted, nxt)
    t = [t for t in s["trades"] if t["plan"] == "nightly"][0]
    assert t["sell_price"] == pytest.approx(at(b, START).c / .98)


def test_update_commits_finished_days_only(tmp_path):
    b = bars(night_gain=.002)
    path = tmp_path / "overnight.json"
    on.update(path, Market(b, START), START)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["committed"]["last_day"] is None and saved["view"]["last_day"] == "2026-12-21"
    nxt = DAYS[DAYS.index(START) + 1]
    view = on.update(path, Market(b, nxt), nxt)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["committed"]["last_day"] == "2026-12-21" and saved["committed"]["trades"] == []
    assert len(view["trades"]) == 3 and view["last_day"] == nxt.isoformat()
    again = on.update(path, Market(b, nxt), nxt)
    assert again == view
    assert "밤사이" in on.summarize(view) and "3건" not in on.summarize(on.new_state(START))
