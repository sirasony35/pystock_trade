"""하루 매매 결과 보고서 테스트."""
from __future__ import annotations

from datetime import date

from pystock_trade.paper import daily, longterm, overnight
from pystock_trade.paper.rules import DayBar
from test_longterm import Market as LongMarket, flat
from test_overnight import DAYS, START, Market, bars

D = date(2026, 12, 21)


def book(trades=(), position=None):
    acc = {n: {"cash": 240000.0, "position": None} for n in ("next_open", "day_close", "stop", "take_stop")}
    if position:
        acc["next_open"]["position"] = position
    return {"symbol": "069500", "name": "KODEX 200", "capital": 240000, "k": 0.5, "first_day": "2026-12-21",
            "first_price": 81245.0, "last_day": "2026-12-21", "day": None, "accounts": acc, "trades": list(trades),
            "days": [{"date": "2026-12-21", "open": 81245.0, "trigger": 82310.0, "entered": bool(trades)}]}


TRADE = {"exit_rule": "take_stop", "reason": "take", "symbol": "069500", "qty": 2, "buy_time": "2026-12-21T13:57:44+09:00",
         "buy_price": 82320.0, "sell_time": "2026-12-21T14:26:31+09:00", "sell_price": 82735.0, "profit": 780,
         "return_pct": 0.474, "equity": 240780, "buy_source": "live", "sell_source": "live"}


def test_report_lists_the_days_trades(tmp_path):
    pos = {"qty": 2, "price": 82320.0, "cost": 164664.7, "time": "2026-12-21T13:57:44+09:00", "source": "live"}
    ov = overnight.update(tmp_path / "o.json", Market(bars(night_gain=.001), START), START)
    lt = longterm.update(tmp_path / "l.json", LongMarket(flat(), START), START)
    text = daily.build(D, [book([TRADE], pos)], {"069500": DayBar(D, 81245, 82845, 80175, 82410)}, ov, lt)
    assert "# 2026-12-21 (월)" in text and "매수 기준가 82,310원" in text and "13:57:44, 82,320원에 2주" in text
    assert "14:26:31 익절 | 82,735원 | +780원 | +0.47%" in text
    assert "보유 중 (2026-12-21 매수 2주)" in text and "+1.43%" in text
    assert "## 밤사이" in text and "## 장기" in text and "1호가 불리" in text
    path = daily.save(tmp_path / "reports", D, text)
    assert path.name == "2026-12-21_매매결과.md" and path.read_text(encoding="utf-8") == text


def test_report_without_entry_or_other_records():
    text = daily.build(D, [book()], {"069500": None}, None, None)
    assert "매수 기준가를 넘지 못했습니다" in text and text.count("아직 기록이 없습니다") == 2


def test_overnight_sale_shows_on_next_day(tmp_path):
    nxt = DAYS[DAYS.index(START) + 1]
    overnight.update(tmp_path / "o.json", Market(bars(night_gain=.01), START), START)
    ov = overnight.update(tmp_path / "o.json", Market(bars(night_gain=.01), nxt), nxt)
    text = daily.build(nxt, [], {}, ov, None)
    assert text.count("시가") >= 3 and "매도 +" in text and "종가" in text
