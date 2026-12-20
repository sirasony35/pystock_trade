"""모의운용에 필요한 시세 조회. 주문 기능은 일부러 두지 않았다."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

from .rules import HISTORY_DAYS, Bar, DayBar, Session, day_bar

KST = timezone(timedelta(hours=9))


class TossMarket:
    def __init__(self, client):
        if client.live_trading:
            raise ValueError("모의운용에는 live_trading=False 인 클라이언트만 쓸 수 있습니다.")
        self._client = client
        self._sessions: Dict[date, Optional[Session]] = {}
        self._days: Dict[Tuple[str, date], Optional[DayBar]] = {}

    def info(self, symbol: str) -> Tuple[str, bool]:
        x = self._client.get_stocks([symbol])[0]
        if x["currency"] != "KRW":
            raise ValueError(f"{symbol}: 모의운용은 국내 종목만 지원합니다.")
        return x["name"], x["securityType"] == "ETF"

    def session(self, d: date) -> Optional[Session]:
        """정규장 시간. 휴장일이면 None."""
        if d not in self._sessions:
            today = self._client.get_market_calendar("KR", d.isoformat())["today"]
            regular = (today.get("integrated") or {}).get("regularMarket")
            self._sessions[d] = Session(datetime.fromisoformat(regular["startTime"]),
                                        datetime.fromisoformat(regular["endTime"])) if regular else None
        return self._sessions[d]

    def next_trading_day(self, d: date) -> str:
        return self._client.get_market_calendar("KR", d.isoformat())["nextBusinessDay"]["date"]

    def trading_days(self, symbol: str, start: date, before: date) -> List[date]:
        """start 이상 before 미만의 거래일 (오래된 순)."""
        out, cursor = set(), None
        while True:
            r = self._client.get_candles(symbol, "1d", count=200, before=cursor)
            got = [date.fromisoformat(c["timestamp"][:10]) for c in r["candles"]]
            out.update(d for d in got if start <= d < before)
            cursor = r.get("nextBefore")
            if not got or not cursor or min(got) < start:
                return sorted(out)

    def daily_bars(self, symbol: str, since: date) -> List[DayBar]:
        """since 이후의 수정 일봉 (오래된 순, 분배금 반영). 장중이면 오늘 봉은 아직 끝나지 않은 값이다."""
        out, cursor = {}, None
        while True:
            r = self._client.get_candles(symbol, "1d", count=200, before=cursor, adjusted=True)
            for c in r["candles"]:
                d = date.fromisoformat(c["timestamp"][:10])
                out[d] = DayBar(d, *(float(c[k]) for k in ("openPrice", "highPrice", "lowPrice", "closePrice")))
            cursor = r.get("nextBefore")
            if not r["candles"] or not cursor or min(out) < since:
                return [out[d] for d in sorted(out) if d >= since]

    def minute_bars(self, symbol: str, session: Session, until: Optional[datetime] = None) -> List[Bar]:
        """정규장 1분봉 (마감 단일가 포함, 오래된 순). until 이후에 끝나는 봉은 뺀다."""
        end = min(session.close + timedelta(minutes=1), until) if until else session.close + timedelta(minutes=1)
        bars, cursor = {}, end.isoformat(timespec="seconds")
        while cursor:
            r = self._client.get_candles(symbol, "1m", count=200, before=cursor)
            for c in r["candles"]:
                ts = datetime.fromisoformat(c["timestamp"])
                if session.open < ts <= end:
                    bars[ts] = Bar(ts, *(float(c[k]) for k in ("openPrice", "highPrice", "lowPrice", "closePrice", "volume")))
            if not r["candles"] or datetime.fromisoformat(r["candles"][-1]["timestamp"]) <= session.open:
                break
            cursor = r.get("nextBefore")
        return [bars[t] for t in sorted(bars)]

    def history(self, symbol: str, d: date) -> List[DayBar]:
        """d 직전 10거래일의 정규장 일봉. 일봉 API 에는 장외 시간 체결이 섞일 수 있어 1분봉으로 만든다."""
        days = self.trading_days(symbol, d - timedelta(days=30), d)[-(HISTORY_DAYS + 3):]
        out = []
        for x in days:
            if (symbol, x) not in self._days:
                s = self.session(x)
                self._days[symbol, x] = day_bar(self.minute_bars(symbol, s)) if s else None
            if self._days[symbol, x]:
                out.append(self._days[symbol, x])
        return out[-HISTORY_DAYS:]

    def price(self, symbol: str) -> float:
        return float(self._client.get_prices([symbol])[0]["lastPrice"])

    def orderbook(self, symbol: str):
        """(매도호가, 매수호가) 각각 유리한 가격부터 [(가격, 잔량)]."""
        ob = self._client.get_orderbook(symbol)
        side = lambda k: [(float(x["price"]), float(x["volume"])) for x in ob[k] if float(x["volume"]) > 0]
        return sorted(side("asks")), sorted(side("bids"), reverse=True)
