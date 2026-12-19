"""변동성 돌파 규칙과 거래비용.

매수: 개장 5분 뒤부터 장 마감 15분 전까지, 현재가가 아래 세 값보다 모두 높아지면 하루 한 번 매수
      (1) 당일 시가 + 전일 고저폭 x K   (2) 5일 이동평균   (3) 10일 이동평균
매도: next_open = 다음 거래일 시가 / day_close = 당일 장 마감 15분 전 (책의 원래 규칙)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import List, Optional, Sequence

COMMISSION = 0.00015   # 토스증권 국내 수수료 (매수/매도 각각)
STOCK_SELL_TAX = 0.0020  # 2026년 코스피(농특세 포함)·코스닥 매도 세율. ETF 는 거래세가 없다.
HISTORY_DAYS = 10


@dataclass(frozen=True)
class Bar:
    """1분봉. ts 는 봉이 끝나는 시각 (토스 API 기준)."""
    ts: datetime
    o: float
    h: float
    l: float
    c: float
    v: float


@dataclass(frozen=True)
class DayBar:
    date: date
    o: float
    h: float
    l: float
    c: float


@dataclass(frozen=True)
class Session:
    """정규장 시간. 수능일처럼 개장이 늦은 날도 캘린더 값을 그대로 따른다."""
    open: datetime
    close: datetime

    @property
    def date(self) -> date:
        return self.open.date()

    @property
    def entry_start(self) -> datetime:
        return self.open + timedelta(minutes=5)

    @property
    def exit_at(self) -> datetime:
        return self.close - timedelta(minutes=15)


def tick_size(price: float, is_etf: bool) -> int:
    if is_etf:
        return 1 if price < 2000 else 5
    for limit, tick in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < limit:
            return tick
    return 1000


def day_bar(bars: Sequence[Bar]) -> Optional[DayBar]:
    """정규장 1분봉을 하루 봉으로 합친다. 체결이 없으면 None."""
    traded = [b for b in bars if b.v > 0]
    if not traded:
        return None
    return DayBar(traded[0].ts.date(), traded[0].o, max(b.h for b in traded), min(b.l for b in traded), traded[-1].c)


def breakout_trigger(history: List[DayBar], today_open: float, k: float) -> Optional[float]:
    """오늘의 매수 기준가. 과거 10거래일이 부족하거나 전일 변동이 없으면 None."""
    if len(history) < HISTORY_DAYS:
        return None
    prev = history[-1]
    if prev.h <= prev.l:
        return None
    closes = [d.c for d in history]
    return max(today_open + (prev.h - prev.l) * k, sum(closes[-5:]) / 5, sum(closes[-10:]) / 10)
