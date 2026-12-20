"""모의운용 진행: 빠진 거래일 보충 → 오늘 놓친 시간 보충 → 장중 실시간 확인."""
from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

import requests

from ..brokers.toss.errors import TossError
from .book import PaperBook
from .market import KST
from .rules import Session, breakout_trigger, day_bar

logger = logging.getLogger(__name__)
GAP = timedelta(minutes=2)   # 이보다 오래 확인하지 못했으면 1분봉으로 메운다
TRANSIENT = (TossError, requests.RequestException)


class Runner:
    def __init__(self, market, books: List[PaperBook], *, poll: float = 5.0,
                 now: Callable[[], datetime] = lambda: datetime.now(KST), sleep: Callable[[float], None] = time.sleep,
                 on_status: Callable[[Dict[str, Any]], None] = lambda status: None):
        self.prices: Dict[str, float] = {}
        self.on_status = on_status
        self.market, self.books, self.poll, self.now, self.sleep = market, books, poll, now, sleep

    # --------------------------------------------------------- 지난 거래일
    def replay_day(self, book: PaperBook, session: Session) -> None:
        bars = self.market.minute_bars(book.symbol, session)
        summary = day_bar(bars)
        if summary is None:
            logger.warning("%s %s: 체결이 없는 날이라 건너뜁니다.", session.date, book.symbol)
            return
        if not book.is_started(session.date):
            self._start(book, session, summary.o, "replay")
        book.feed_bars(bars, session)
        book.finish_day()

    def catch_up(self, book: PaperBook, today: date, since: Optional[date] = None) -> None:
        """마지막 기록 다음 날부터 어제까지 채운다. 첫 실행이면 since 가 있을 때만 채운다."""
        if book.day and book.day["date"] < today.isoformat():   # 장중에 꺼진 날부터 마무리
            since = date.fromisoformat(book.day["date"])
        elif book.last_day:
            since = book.last_day + timedelta(days=1)
        if since is None or since >= today:
            return
        for d in self.market.trading_days(book.symbol, since, today):
            session = self.market.session(d)
            if session:
                self.replay_day(book, session)

    def _start(self, book: PaperBook, session: Session, open_price: float, source: str) -> None:
        trigger = breakout_trigger(self.market.history(book.symbol, session.date), open_price, book.state["k"])
        book.start_day(session, open_price, trigger, source)

    # --------------------------------------------------------- 오늘
    def run_today(self) -> bool:
        """오늘 장을 끝까지 진행한다. 휴장일이면 False."""
        today = self.now().date()
        for book in self.books:
            self._retry(lambda b=book: self.catch_up(b, today))
        session = self._retry(lambda: self.market.session(today))
        if session is None:
            following = self._retry(lambda: self.market.next_trading_day(today))
            logger.info("오늘(%s)은 휴장일입니다. 다음 거래일: %s", today, following)
            self._report("holiday", next=str(following))
            return False
        todo = [b for b in self.books if b.last_day != today]
        if not todo:
            logger.info("오늘 모의운용은 이미 끝났습니다.")
            self._report("done")
            return True
        if self.now() < session.open:
            logger.info("장 시작(%s)을 기다립니다.", session.open.strftime("%H:%M"))
        self._wait_until(session.open + timedelta(seconds=65))   # 첫 1분봉이 만들어질 때까지

        checked = {}
        while todo:
            for book in list(todo):
                try:
                    if self._step(book, session, checked):
                        todo.remove(book)
                except TRANSIENT as exc:
                    logger.warning("%s 조회 실패, 다시 시도합니다: %s", book.symbol, exc)
            self._report("trading" if todo else "done")
            if todo:
                self.sleep(self.poll)
        return True

    def _step(self, book: PaperBook, session: Session, checked) -> bool:
        """한 종목을 한 번 확인한다. 오늘 할 일이 끝나면 True."""
        now = self.now()
        last = checked.get(book.symbol)
        if not book.is_started(session.date) or last is None or now - last > GAP:
            bars = self.market.minute_bars(book.symbol, session, until=now)
            if not book.is_started(session.date):
                summary = day_bar(bars)
                if summary is None:
                    if now > session.close:
                        logger.warning("%s: 오늘 체결이 없어 건너뜁니다.", book.symbol)
                        return True
                    return False   # 거래정지·VI 등으로 아직 시가가 없다
                self._start(book, session, summary.o, "live" if last is None and now - session.open < GAP else "replay")
            book.feed_bars(bars, session)
            if bars:
                self.prices[book.symbol] = bars[-1].c
            checked[book.symbol] = now
            if now - session.exit_at > GAP:   # 매도 시각이 지난 뒤 실행한 경우는 위에서 이미 처리됐다
                book.finish_day()
                return True
            return False
        if now >= session.exit_at:
            if book.has_intraday:
                _, bids = self.market.orderbook(book.symbol)
                if not bids:
                    return False
                book.close_intraday(now, bids, "live")
            book.finish_day()
            return True
        price = self.prices[book.symbol] = self.market.price(book.symbol)
        if now >= session.entry_start and not book.day["entered"]:
            if book.wants_entry(price):
                asks, _ = self.market.orderbook(book.symbol)
                book.buy(now, asks, "live")
        elif book.watching:
            book.check_live_exits(now, price, lambda: self.market.orderbook(book.symbol)[1])
        book.day["last_ts"] = now.isoformat()
        checked[book.symbol] = now
        return False

    # --------------------------------------------------------- 보조
    def _report(self, phase: str, **extra: Any) -> None:
        """웹 화면이 읽을 현재 상태를 알린다. 실패해도 모의운용은 계속한다."""
        try:
            self.on_status(dict(extra, ts=self.now().isoformat(), phase=phase, prices=self.prices))
        except OSError as exc:
            logger.warning("상태 파일을 저장하지 못했습니다: %s", exc)

    def _wait_until(self, target: datetime) -> None:
        while self.now() < target:
            self._report("waiting")
            self.sleep(min(30.0, max(0.5, (target - self.now()).total_seconds())))

    def _retry(self, fn, tries: int = 5):
        for i in range(tries):
            try:
                return fn()
            except TRANSIENT as exc:
                if i == tries - 1:
                    raise
                logger.warning("조회 실패, 잠시 후 다시 시도합니다: %s", exc)
                self.sleep(10.0 * (i + 1))
