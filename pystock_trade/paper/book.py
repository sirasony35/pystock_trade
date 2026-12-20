"""가상 계좌와 거래 기록. 파일 하나(JSON)에 저장해 중간에 꺼져도 이어서 쓴다."""
from __future__ import annotations

import csv
import json
import logging
import os
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .rules import COMMISSION, EXITS, STOCK_SELL_TAX, Bar, Session, take_price, tick_size

logger = logging.getLogger(__name__)

Levels = Sequence[Tuple[float, float]]   # [(가격, 잔량), ...] 유리한 가격부터


class PaperBook:
    """종목 하나의 모의 계좌. 같은 매수 신호로 매도 규칙(EXITS)별 계좌를 따로 굴린다."""

    def __init__(self, symbol: str, name: str, is_etf: bool, capital: float, k: float, path: Optional[Path] = None):
        self.path = path
        self.state: Dict[str, Any] = {
            "symbol": symbol, "name": name, "is_etf": is_etf, "capital": capital, "k": k,
            "first_day": None, "first_price": None, "last_day": None, "day": None,
            "accounts": {e: {"cash": float(capital), "position": None} for e in EXITS},
            "trades": [], "days": [],
        }

    @classmethod
    def open(cls, path: Path, symbol: str, name: str, is_etf: bool, capital: float, k: float) -> "PaperBook":
        book = cls(symbol, name, is_etf, capital, k, path)
        if path.is_file():
            saved = json.loads(path.read_text(encoding="utf-8"))
            if (saved["capital"], saved["k"]) != (capital, k):
                logger.warning("%s: 기존 기록의 설정(자금 %s, K %s)을 그대로 씁니다.", symbol, saved["capital"], saved["k"])
            book.state = saved
        return book

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    def export_csv(self) -> None:
        if not self.path or not self.trades:
            return
        try:
            with open(self.path.with_suffix(".csv"), "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=list(self.trades[0]))
                w.writeheader()
                w.writerows(self.trades)
        except PermissionError:
            logger.warning("CSV 파일이 엑셀 등에서 열려 있어 갱신하지 못했습니다. 기록은 JSON 에 저장됐습니다.")

    # ------------------------------------------------------------- 조회
    @property
    def symbol(self) -> str:
        return self.state["symbol"]

    @property
    def is_etf(self) -> bool:
        return self.state["is_etf"]

    @property
    def trades(self) -> List[Dict[str, Any]]:
        return self.state["trades"]

    @property
    def day(self) -> Optional[Dict[str, Any]]:
        return self.state["day"]

    @property
    def last_day(self) -> Optional[date]:
        return date.fromisoformat(self.state["last_day"]) if self.state["last_day"] else None

    def is_started(self, d: date) -> bool:
        return bool(self.day) and self.day["date"] == d.isoformat()

    def wants_entry(self, price: float) -> bool:
        return bool(self.day) and not self.day["entered"] and self.day["trigger"] is not None and price > self.day["trigger"]

    # ------------------------------------------------------------- 하루 진행
    def start_day(self, session: Session, open_price: float, trigger: Optional[float], source: str) -> None:
        if self.state["first_day"] is None:
            self.state["first_day"], self.state["first_price"] = session.date.isoformat(), open_price
        self.state["day"] = {"date": session.date.isoformat(), "open": open_price, "trigger": trigger,
                             "entered": False, "last_ts": session.open.isoformat()}
        # 전날 산 물량을 시가에 판다 (1호가 불리하게 계산)
        self.sell("next_open", session.open, self._worse(open_price, -1), source)
        logger.info("%s %s 시가 %s, 매수 기준가 %s", session.date, self.symbol, _won(open_price),
                    _won(trigger) if trigger else "없음(과거 자료 부족)")
        self.save()

    def finish_day(self) -> None:
        d = self.day
        self.state["days"].append({k: d[k] for k in ("date", "open", "trigger", "entered")})
        self.state["last_day"], self.state["day"] = d["date"], None
        self.save()
        self.export_csv()

    def feed_bars(self, bars: Sequence[Bar], session: Session, source: str = "replay") -> None:
        """1분봉으로 진행한다. 신호가 난 봉의 다음 봉 시가에 1호가 불리하게 체결된 것으로 본다."""
        last = datetime.fromisoformat(self.day["last_ts"])
        for i, b in enumerate(bars):
            if b.ts <= last:
                continue
            if b.ts > session.exit_at:
                self.close_intraday(session.exit_at, self._worse(b.o, -1), source)
                self.day["last_ts"] = bars[-1].ts.isoformat()
                break
            self._check_bar_exits(b, source)
            if (session.entry_start <= b.ts < session.exit_at and b.v > 0 and self.wants_entry(b.c)):
                if i + 1 >= len(bars):
                    break   # 아직 다음 봉이 없다. 실시간 조회가 이어서 판단한다.
                if bars[i + 1].v > 0:
                    self.buy(b.ts, self._worse(bars[i + 1].o, +1), source)
            self.day["last_ts"] = b.ts.isoformat()
        self.save()

    # ------------------------------------------------------------- 당일 익절·손절
    def _targets(self) -> List[Tuple[str, Dict[str, Any], float, float]]:
        """익절·손절을 지켜볼 (계좌, 보유, 익절가, 손절가). 없는 기준은 무한대/0 으로 둔다."""
        out = []
        for name, rule in EXITS.items():
            pos = self.state["accounts"][name]["position"]
            if pos and (rule.take or rule.stop):
                out.append((name, pos, take_price(pos["price"], rule.take, self.is_etf) if rule.take else float("inf"),
                            pos["price"] * (1 - rule.stop / 100) if rule.stop else 0.0))
        return out

    @property
    def watching(self) -> bool:
        return bool(self._targets())

    def _check_bar_exits(self, b: Bar, source: str) -> None:
        start = b.ts - timedelta(minutes=1)
        for name, pos, take, stop in self._targets():
            # 산 시각이 이 봉의 중간이면 사기 전 고가·저가가 섞여 있으므로 종가만 본다
            high, low = (b.h, b.l) if start >= datetime.fromisoformat(pos["time"]) else (b.c, b.c)
            if low <= stop:   # 한 봉에서 둘 다 닿으면 손절로 본다
                self.sell(name, b.ts, self._worse(min(stop, b.o), -1), source, "stop")
            elif high > take:
                self.sell(name, b.ts, [(take, 1e18)], source, "take")

    def check_live_exits(self, now: datetime, price: float, bids: Callable[[], Levels]) -> None:
        """익절은 걸어 둔 지정가가 체결된 것으로, 손절은 매수호가에 시장가로 판 것으로 본다."""
        for name, _, take, stop in self._targets():
            if price <= stop:
                self.sell(name, now, bids(), "live", "stop")
            elif price > take:
                self.sell(name, now, [(take, 1e18)], "live", "take")

    @property
    def has_intraday(self) -> bool:
        return any(self.state["accounts"][n]["position"] for n, r in EXITS.items() if not r.overnight)

    def close_intraday(self, ts: datetime, bids: Levels, source: str) -> None:
        for name, rule in EXITS.items():
            if not rule.overnight:
                self.sell(name, ts, bids, source)

    # ------------------------------------------------------------- 가상 체결
    def buy(self, ts: datetime, asks: Levels, source: str) -> bool:
        """비어 있는 모든 계좌에서 매도호가를 따라 현금만큼 산다."""
        filled = False
        for name, acc in self.state["accounts"].items():
            if acc["position"]:
                continue
            cash, qty, amount = acc["cash"], 0, 0.0
            for price, volume in asks:
                n = min(int(cash // (price * (1 + COMMISSION))), volume)
                if n <= 0:
                    break
                qty, amount, cash = qty + int(n), amount + n * price, cash - n * price * (1 + COMMISSION)
            if not qty:
                continue
            acc["cash"] = cash
            acc["position"] = {"qty": qty, "price": amount / qty, "cost": amount * (1 + COMMISSION),
                               "time": ts.isoformat(), "source": source}
            filled = True
            logger.info("[모의 매수] %s %s %d주 @ %s (%s)", self.symbol, name, qty, _won(amount / qty), source)
        if filled:
            self.day["entered"] = True
            self.save()
        return filled

    def sell(self, name: str, ts: datetime, bids: Levels, source: str, reason: str = "time") -> bool:
        acc = self.state["accounts"][name]
        pos = acc["position"]
        if not pos or not bids:
            return False
        left, amount = pos["qty"], 0.0
        for i, (price, volume) in enumerate(bids):
            n = left if i == len(bids) - 1 else min(left, int(volume))   # 잔량이 모자라면 마지막 호가로 처리
            amount, left = amount + n * price, left - n
            if not left:
                break
        proceeds = amount * (1 - COMMISSION - (0 if self.is_etf else STOCK_SELL_TAX))
        acc["cash"] += proceeds
        acc["position"] = None
        self.trades.append({
            "exit_rule": name, "reason": reason, "symbol": self.symbol, "qty": pos["qty"],
            "buy_time": pos["time"], "buy_price": round(pos["price"], 2),
            "sell_time": ts.isoformat(), "sell_price": round(amount / pos["qty"], 2),
            "profit": round(proceeds - pos["cost"]), "return_pct": round((proceeds / pos["cost"] - 1) * 100, 4),
            "equity": round(acc["cash"]), "buy_source": pos["source"], "sell_source": source,
        })
        logger.info("[모의 매도] %s %s(%s) %d주 @ %s, 손익 %+d원 (%+.2f%%) (%s)", self.symbol, name, reason, pos["qty"],
                    _won(amount / pos["qty"]), self.trades[-1]["profit"], self.trades[-1]["return_pct"], source)
        self.save()
        return True

    def _worse(self, price: float, direction: int) -> Levels:
        return [(price + direction * tick_size(price, self.is_etf), float("inf"))] if direction > 0 else \
               [(price - tick_size(price, self.is_etf), 1e18)]


def _won(x: float) -> str:
    return f"{x:,.0f}원"
