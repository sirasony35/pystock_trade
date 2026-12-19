"""실제 주문을 내는 매매 프로그램.

안전 원칙
- 주문을 보내기 전에 의도(pending)를 파일에 먼저 적는다. 응답을 못 받거나 프로그램이 꺼져도
  다음 확인 때 증권사 주문 목록에서 그 주문을 찾아 이어간다. 결과를 모르면 새 주문을 내지 않는다.
- 기록은 요청 수량이 아니라 증권사가 알려준 체결 수량·금액으로만 바꾼다.
- 이 프로그램이 산 수량만 판다. 같은 종목을 직접 사 둔 것은 건드리지 않는다.
- 매수는 한 번에 budget 을 넘지 않고, 이미 지나간 매수 신호는 뒤늦게 따라가지 않는다.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Optional

import requests

from ..brokers.toss.client import new_client_order_id
from ..brokers.toss.errors import TossApiError, TossError
from ..paper.market import KST
from ..paper.rules import COMMISSION, STOCK_SELL_TAX, Session, breakout_trigger, day_bar, tick_size

logger = logging.getLogger(__name__)

EXITS = ("next_open", "day_close")
DONE = {"FILLED", "CANCELED", "REJECTED", "REPLACED"}
GAP = timedelta(minutes=2)
BUY_WAIT = timedelta(seconds=10)      # 매수 지정가를 기다리는 시간. 지나면 남은 수량을 취소한다.
LOOKUP_WAIT = timedelta(seconds=20)   # 응답을 못 받은 주문을 목록에서 찾아보는 시간
SELL_RETRY = timedelta(seconds=30)
MAX_BUY_TRIES = 3                     # 하루 한 번의 매수가 체결되지 않았을 때 다시 내는 횟수


class LiveTrader:
    def __init__(self, market, broker, symbol: str, is_etf: bool, budget: float, *, exit_rule: str = "next_open",
                 k: float = 0.5, path: Optional[Path] = None, poll: float = 5.0,
                 now: Callable[[], datetime] = lambda: datetime.now(KST), sleep: Callable[[float], None] = time.sleep):
        if exit_rule not in EXITS:
            raise ValueError(f"exit_rule 은 {EXITS} 중 하나여야 합니다.")
        if symbol.upper() in broker.protected_symbols:
            raise ValueError(f"{symbol} 은 보호 종목이라 매매할 수 없습니다 (TOSS_PROTECTED_SYMBOLS).")
        self.market, self.broker, self.symbol, self.is_etf = market, broker, symbol, is_etf
        self.budget, self.exit_rule, self.k, self.path = budget, exit_rule, k, path
        self.poll, self.now, self.sleep = poll, now, sleep
        self.live = bool(broker.live_trading)
        self.state: Dict[str, Any] = {"symbol": symbol, "position": None, "pending": None, "day": None, "trades": []}
        if path and path.is_file():
            self.state = json.loads(path.read_text(encoding="utf-8"))
        self._checked: Optional[datetime] = None
        self._sell_after: Optional[datetime] = None

    def save(self) -> None:
        if not (self.path and self.live):   # DRY-RUN 은 실제 기록을 건드리지 않는다
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, ensure_ascii=False, indent=1)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    # ================================================================ 하루 진행
    def run_today(self) -> bool:
        """오늘 장을 진행한다. 휴장일이면 False."""
        today = self.now().date()
        session = self._retry(lambda: self.market.session(today))
        if session is None:
            logger.info("오늘(%s)은 휴장일입니다. 다음 거래일: %s", today, self._retry(lambda: self.market.next_trading_day(today)))
            return False
        if not self.live and (self.state["position"] or self.state["pending"]):
            logger.warning("실주문이 꺼져 있어 보유 중인 %s 을(를) 팔지 않습니다.", self.symbol)
            self.state["position"] = self.state["pending"] = None
        if self.now() < session.open:
            logger.info("장 시작(%s)을 기다립니다.", session.open.strftime("%H:%M"))
        start = session.open + timedelta(seconds=3)
        while self.now() < start:
            self.sleep(min(30.0, max(0.5, (start - self.now()).total_seconds())))
        while self.now() < session.close:
            try:
                if self._step(session):
                    break
            except (TossError, requests.RequestException) as exc:
                logger.warning("요청 실패, 다시 시도합니다: %s", exc)
            self.sleep(1.0 if self.state["pending"] else self.poll)
        if self.state["pending"]:
            logger.warning("결과를 확인하지 못한 주문이 있습니다. 토스 앱에서 확인하세요. 다음 실행 때 이어서 확인합니다.")
        return True

    def _step(self, session: Session) -> bool:
        """한 번 확인한다. 오늘 할 일이 끝나면 True."""
        now = self.now()
        if self.state["pending"]:
            self._settle(now)
            return False

        pos = self.state["position"]
        if pos:
            old = pos["date"] < session.date.isoformat()
            if old or (self.exit_rule == "day_close" and now >= session.exit_at):
                if now >= session.close - timedelta(minutes=11):   # 마감 단일가 시간에는 새 주문을 내지 않는다
                    logger.warning("장 마감이 가까워 매도하지 못했습니다. 다음 거래일에 팝니다.")
                    return True
                if self._sell_after is None or now >= self._sell_after:
                    self._sell(now, pos)
                return False
        if now >= session.exit_at:
            return True
        if pos:
            return self.exit_rule == "next_open"   # 다음 거래일에 팔 물량이라 오늘은 할 일이 없다

        if not self._prepare_day(session, now):
            return False
        day = self.state["day"]
        if day["done"]:
            return True
        if now < session.entry_start:
            self._checked = now
            return False
        if self._checked is None or now - self._checked > GAP:
            bars = self.market.minute_bars(self.symbol, session, until=now)
            if any(b.v > 0 and b.ts >= session.entry_start and b.c > day["trigger"] for b in bars):
                logger.info("확인하지 못한 시간에 이미 매수 신호가 지나가서 오늘은 사지 않습니다.")
                return self._finish_buying()
        self._checked = now
        if self.market.price(self.symbol) > day["trigger"]:
            self._buy(now)
        return False

    def _prepare_day(self, session: Session, now: datetime) -> bool:
        day = self.state["day"]
        if day and day["date"] == session.date.isoformat():
            return True
        first = day_bar(self.market.minute_bars(self.symbol, session, until=now))
        if first is None:
            return False   # 첫 1분봉이 아직 없다
        trigger = breakout_trigger(self.market.history(self.symbol, session.date), first.o, self.k)
        self.state["day"] = {"date": session.date.isoformat(), "open": first.o, "trigger": trigger, "tries": 0, "done": trigger is None}
        logger.info("%s 시가 %s, 매수 기준가 %s", self.symbol, f"{first.o:,.0f}", f"{trigger:,.1f}" if trigger else "없음")
        self.save()
        return True

    def _finish_buying(self) -> bool:
        self.state["day"]["done"] = True
        self.save()
        return True

    # ================================================================ 주문
    def _buy(self, now: datetime) -> None:
        asks, _ = self.market.orderbook(self.symbol)
        if not asks:
            return
        best = asks[0][0]
        limit = best + 2 * tick_size(best, self.is_etf)   # 2호가 위까지만 허용하는 지정가
        money = self.budget
        if self.live:
            money = min(money, float(self.broker.get_buying_power("KRW")["cashBuyingPower"]))
        qty = int(money // (limit * (1 + COMMISSION)))
        if qty < 1:
            logger.warning("매수 신호가 났지만 %s원으로는 1주(%s원)도 살 수 없습니다.", f"{money:,.0f}", f"{limit:,.0f}")
            self._finish_buying()
            return
        self.state["day"]["tries"] += 1
        self._send(now, "BUY", qty, limit)

    def _sell(self, now: datetime, pos: Dict[str, Any]) -> None:
        self._sell_after = now + SELL_RETRY
        items = self.broker.get_holdings(self.symbol)["items"]
        held = sum(int(float(x["quantity"])) for x in items if x["symbol"] == self.symbol)
        if held <= 0:
            logger.warning("%s 보유 수량이 없습니다. 앱에서 직접 파신 것으로 보고 기록에서 뺍니다.", self.symbol)
            self.state["position"] = None
            self.save()
            return
        sellable = int(float(self.broker.get_sellable_quantity(self.symbol)["sellableQuantity"]))
        qty = min(pos["qty"], held, sellable)
        if qty < 1:
            logger.warning("%s 매도 가능 수량이 없습니다. 앱에 걸어 둔 매도 주문이 있는지 확인하세요.", self.symbol)
            return
        self._send(now, "SELL", qty, None)

    def _send(self, now: datetime, side: str, qty: int, limit: Optional[float]) -> None:
        p = {"client_id": new_client_order_id(), "order_id": None, "side": side, "qty": qty, "limit": limit,
             "created": now.isoformat(), "cancelled": None}
        self.state["pending"] = p
        self.save()   # 보내기 전에 먼저 기록한다
        text = f"{self.symbol} {'매수' if side == 'BUY' else '매도'} {qty}주 " + (f"지정가 {limit:,.0f}원" if limit else "시장가")
        try:
            r = self.broker.place_order(self.symbol, side, "LIMIT" if limit else "MARKET", quantity=qty, price=limit,
                                        client_order_id=p["client_id"])
        except TossApiError as exc:
            if exc.status >= 500 or exc.code == "request-in-progress":
                logger.warning("주문 결과를 알 수 없어 주문 목록에서 확인합니다: %s", exc)
                return
            logger.error("[주문 거부] %s: %s", text, exc)
            self._clear_rejected(side)
            return
        except requests.RequestException as exc:
            logger.warning("주문 응답을 받지 못해 주문 목록에서 확인합니다: %s", exc)
            return
        except TossError:
            self._clear_rejected(side)   # 클라이언트가 보내기 전에 막은 주문
            raise
        if r["dryRun"]:
            logger.info("[DRY-RUN] 보내지 않은 주문: %s", text)
            self._clear_rejected(side)
            return
        p["order_id"] = r["result"]["orderId"]
        self.save()
        logger.info("[주문 접수] %s", text)

    def _clear_rejected(self, side: str) -> None:
        self.state["pending"] = None
        if side == "BUY":
            self.state["day"]["done"] = True   # 거부된 매수를 되풀이하지 않는다
        self.save()

    # ================================================================ 체결 확인
    def _settle(self, now: datetime) -> None:
        p = self.state["pending"]
        age = now - datetime.fromisoformat(p["created"])
        if not p["order_id"]:
            p["order_id"] = self._find_order(p)
            if not p["order_id"]:
                if age > LOOKUP_WAIT:
                    logger.warning("주문이 접수되지 않은 것으로 확인했습니다.")
                    self._clear_rejected(p["side"])
                return
            self.save()
        order = self.broker.get_order(p["order_id"])
        if order["status"] in DONE:
            self._apply(p, order)
        elif p["side"] == "BUY" and age > BUY_WAIT:
            last = p["cancelled"] and datetime.fromisoformat(p["cancelled"])
            if not last or now - last > BUY_WAIT:
                p["cancelled"] = now.isoformat()
                self.save()
                logger.info("체결되지 않은 매수 수량을 취소합니다.")
                self.broker.cancel_order(p["order_id"])

    def _find_order(self, p: Dict[str, Any]) -> Optional[str]:
        """응답을 못 받은 주문을 증권사 주문 목록에서 찾는다."""
        created = datetime.fromisoformat(p["created"])
        found = []
        for status in ("OPEN", "CLOSED"):
            for o in self.broker.get_orders(status, symbol=self.symbol, from_date=created.date().isoformat(), limit=100)["orders"]:
                at = datetime.fromisoformat(o["orderedAt"])
                if (o["side"] == p["side"] and float(o["quantity"]) == p["qty"] and at >= created - timedelta(seconds=5)
                        and (o.get("price") is None) == (p["limit"] is None)
                        and (p["limit"] is None or float(o["price"]) == p["limit"])):
                    found.append((at, o["orderId"]))
        return min(found)[1] if found else None

    def _apply(self, p: Dict[str, Any], order: Dict[str, Any]) -> None:
        """끝난 주문의 실제 체결 결과를 기록에 반영한다."""
        ex = order["execution"]
        qty = int(float(ex["filledQuantity"] or 0))
        amount = float(ex.get("filledAmount") or 0) or qty * float(ex.get("averageFilledPrice") or 0)
        tax_rate = 0 if self.is_etf or p["side"] == "BUY" else STOCK_SELL_TAX
        # 수수료·세금이 아직 확정되지 않았으면 요율로 계산해 둔다
        fee = float(ex["commission"]) if ex.get("commission") is not None else amount * COMMISSION
        tax = float(ex["tax"]) if ex.get("tax") is not None else amount * tax_rate
        at = ex.get("filledAt") or p["created"]
        self.state["pending"] = None
        if p["side"] == "BUY":
            day = self.state["day"]
            if qty:
                self.state["position"] = {"qty": qty, "price": amount / qty, "cost": amount + fee, "time": at,
                                          "date": p["created"][:10], "order_id": p["order_id"]}
                logger.info("[매수 체결] %s %d주 @ %s원", self.symbol, qty, f"{amount / qty:,.0f}")
            if day and day["date"] == p["created"][:10]:
                day["done"] = bool(qty) or order["status"] != "CANCELED" or day["tries"] >= MAX_BUY_TRIES
        elif qty:
            pos = self.state["position"]
            cost, left = pos["cost"] * qty / pos["qty"], pos["qty"] - qty
            profit = amount - fee - tax - cost
            self.state["trades"].append({
                "symbol": self.symbol, "qty": qty, "buy_time": pos["time"], "buy_price": round(pos["price"], 2), "sell_time": at,
                "sell_price": round(amount / qty, 2), "profit": round(profit), "return_pct": round(profit / cost * 100, 4),
                "exit_rule": self.exit_rule, "buy_order": pos["order_id"], "sell_order": p["order_id"]})
            self.state["position"] = dict(pos, qty=left, cost=pos["cost"] - cost) if left else None
            logger.info("[매도 체결] %s %d주 @ %s원, 손익 %+d원 (%+.2f%%)", self.symbol, qty, f"{amount / qty:,.0f}",
                        profit, profit / cost * 100)
        else:
            logger.warning("매도 주문이 체결되지 않았습니다 (%s). 다시 시도합니다.", order["status"])
        self.save()

    def _retry(self, fn, tries: int = 5):
        for i in range(tries):
            try:
                return fn()
            except (TossError, requests.RequestException) as exc:
                if i == tries - 1:
                    raise
                logger.warning("조회 실패, 잠시 후 다시 시도합니다: %s", exc)
                self.sleep(10.0 * (i + 1))


def summarize(state: Dict[str, Any], price: Optional[float] = None) -> str:
    pos, p, ts = state["position"], state["pending"], state["trades"]
    lines = [f"\n■ 실거래 기록 ({state['symbol']})"]
    if pos:
        now = f", 현재 {(price / pos['price'] - 1) * 100:+.2f}%" if price else ""
        lines.append(f"  보유 중: {pos['qty']}주 @ {pos['price']:,.0f}원 ({pos['date']} 매수{now})")
    if p:
        lines.append(f"  확인 중인 주문: {p['side']} {p['qty']}주 ({p['created'][:19]})")
    if ts:
        r = [t["return_pct"] for t in ts]
        lines.append(f"  끝난 거래 {len(ts)}건, 누적 손익 {sum(t['profit'] for t in ts):+,}원, 평균 {sum(r) / len(r):+.3f}%,"
                     f" 승률 {sum(x > 0 for x in r) / len(r) * 100:.0f}%")
    if len(lines) == 1:
        lines.append("  아직 거래가 없습니다.")
    return "\n".join(lines)
