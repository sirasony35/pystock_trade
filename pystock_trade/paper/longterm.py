"""장기 모의운용. 세 방식을 각각의 가상 계좌에서 일봉으로 비교한다.

- equal: 한국 주식·미국 주식·금·국고채 ETF 를 똑같이 나눠 사고, 매년 1월 첫 거래일에 비중을 다시 맞춘다.
- momentum: 매달 첫 거래일에 최근 6개월(126거래일) 수익률이 가장 높은 자산 하나만 보유한다(듀얼 모멘텀).
  모두 마이너스면 단기채권 ETF 로 옮긴다.
- hold: 비교 기준. KODEX 200 을 사서 계속 보유한다.

전날 종가까지만 보고 정한 뒤 그날 시가에 1호가 불리하게 체결된 것으로 본다. 일봉만 쓰므로 PC 가 꺼져 있던
날도 다음 실행 때 똑같이 채워진다. 끝난 날은 committed 에 확정하고, 오늘은 종가가 바뀔 수 있어 view 로만 보여준다.
"""
from __future__ import annotations

import copy
import json
import logging
from bisect import bisect_right
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..storage import save_json
from .rules import COMMISSION, DayBar, tick_size

logger = logging.getLogger(__name__)

CAPITAL = 1_000_000
LOOKBACK = 126
TAX = 0.154   # 국내 주식형이 아닌 ETF 의 매매차익과 모든 분배금에 붙는 배당소득세
KOREA, BOND = "069500", "153130"
ASSETS = {KOREA: "한국 주식", "143850": "미국 주식", "132030": "금", "148070": "국고채 10년"}
NAMES = dict(ASSETS, **{BOND: "단기채권"})
PLANS = {"equal": "네 자산에 똑같이, 연 1회 조정", "momentum": "듀얼 모멘텀, 월 1회 확인", "hold": "KODEX 200 계속 보유"}


class Prices:
    """수정 일봉 모음. 쉬어 간 날은 직전 종가를 쓴다."""

    def __init__(self, bars: Dict[str, List[DayBar]]):
        self.bars = {s: [b for b in x if b.o > 0] for s, x in bars.items()}
        self.dates = {s: [b.date for b in x] for s, x in self.bars.items()}
        self.calendar = self.dates[KOREA]

    def _at(self, symbol: str, d: date) -> DayBar:
        i = bisect_right(self.dates[symbol], d) - 1
        if i < 0:
            raise ValueError(f"{symbol}: {d} 이전 일봉이 없습니다.")
        return self.bars[symbol][i]

    def close(self, symbol: str, d: date) -> float:
        return self._at(symbol, d).c

    def open(self, symbol: str, d: date) -> float:
        b = self._at(symbol, d)
        return b.o if b.date == d else b.c


def _targets(plan: str, px: Prices, i: int) -> Dict[str, float]:
    """거래일 i 의 시가에 맞출 비중. 전날 종가까지만 본다."""
    if plan == "hold":
        return {KOREA: 1.0}
    if plan == "equal":
        return {s: 1 / len(ASSETS) for s in ASSETS}
    if i - 1 - LOOKBACK < 0:
        raise ValueError("모멘텀을 계산할 일봉이 부족합니다.")
    last, past = px.calendar[i - 1], px.calendar[i - 1 - LOOKBACK]
    momentum = {s: px.close(s, last) / px.close(s, past) - 1 for s in ASSETS}
    best = max(momentum, key=lambda s: momentum[s])
    return {best: 1.0} if momentum[best] > 0 else {BOND: 1.0}


def _is_due(plan: str, before: date, d: date) -> bool:
    if plan == "momentum":
        return before.month != d.month
    return plan == "equal" and before.year != d.year


def _rebalance(state: Dict[str, Any], plan: str, target: Dict[str, float], px: Prices, d: date) -> None:
    """모든 보유분을 시가로 평가한 상태에서 목표 비중에 맞춰 사고판다."""
    acc = state["accounts"][plan]
    pos = acc["positions"]
    if list(target.values()) == [1.0] and set(pos) == set(target):
        return   # 이미 그 자산만 들고 있다
    price = {s: px.open(s, d) for s in set(pos) | set(target)}
    for s, p in pos.items():   # 수정주가로 늘어난 만큼은 그동안 받은 분배금이다
        paid = p["value"] - p["qty"] * price[s]
        acc["cash"] += paid * (1 - TAX) if paid > 0 else 0.0
        p["value"] = p["qty"] * price[s]
    total = acc["cash"] + sum(p["value"] for p in pos.values())
    ask = {s: x + tick_size(x, True) for s, x in price.items()}
    want = {s: int(total * w / (ask[s] * (1 + COMMISSION))) for s, w in target.items()}

    def record(side: str, s: str, qty: int, at: float) -> None:
        state["trades"].append({"date": d.isoformat(), "plan": plan, "side": side, "symbol": s, "qty": qty, "price": at})

    for s in list(pos):
        p, qty = pos[s], pos[s]["qty"] - want.get(s, 0)
        if qty <= 0:
            continue
        bid = price[s] - tick_size(price[s], True)
        tax = max(0.0, (bid - p["cost"]) * qty) * TAX if s != KOREA else 0.0
        acc["cash"] += qty * bid * (1 - COMMISSION) - tax
        p["qty"] -= qty
        p["value"] = p["qty"] * price[s]
        if not p["qty"]:
            del pos[s]
        record("SELL", s, qty, bid)
    for s, n in want.items():
        held = pos.get(s, {"qty": 0, "cost": 0.0})
        qty = min(n - held["qty"], int(acc["cash"] / (ask[s] * (1 + COMMISSION))))
        if qty <= 0:
            continue
        acc["cash"] -= qty * ask[s] * (1 + COMMISSION)
        both = held["qty"] + qty
        pos[s] = {"qty": both, "cost": (held["cost"] * held["qty"] + ask[s] * qty) / both, "value": both * price[s]}
        record("BUY", s, qty, ask[s])


def advance(state: Dict[str, Any], px: Prices, until: date) -> None:
    """state 를 until 까지의 거래일로 진행한다. value 는 언제나 last_day 종가 기준이다."""
    start = date.fromisoformat(state["last_day"] or state["start"])
    for i, d in enumerate(px.calendar):
        if d > until or d < start or (state["last_day"] and d == start):
            continue
        before = px.calendar[i - 1] if i else d
        for plan in PLANS:
            acc = state["accounts"][plan]
            due = not state["last_day"] or _is_due(plan, before, d)
            if due:
                target = _targets(plan, px, i)
                for s, p in acc["positions"].items():
                    p["value"] *= px.open(s, d) / px.close(s, before)
                _rebalance(state, plan, target, px, d)
            for s, p in acc["positions"].items():
                p["value"] *= px.close(s, d) / (px.open(s, d) if due else px.close(s, before))
        state["last_day"] = d.isoformat()
        state["first_day"] = state["first_day"] or state["last_day"]
        state["history"].append(dict({"date": state["last_day"]}, **{
            plan: round(a["cash"] + sum(p["value"] for p in a["positions"].values())) for plan, a in state["accounts"].items()}))


def new_state(start: date, capital: float = CAPITAL) -> Dict[str, Any]:
    return {"capital": capital, "start": start.isoformat(), "first_day": None, "last_day": None, "trades": [], "history": [],
            "accounts": {plan: {"cash": float(capital), "positions": {}} for plan in PLANS}}


def update(path: Path, market, today: date) -> Dict[str, Any]:
    """어제까지 확정하고, 오늘 일봉이 있으면 오늘 모습까지 계산해 저장한다."""
    saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"committed": new_state(today)}
    done = saved["committed"]
    since = date.fromisoformat(done["last_day"] or done["start"]) - timedelta(days=LOOKBACK * 2)
    px = Prices({s: market.daily_bars(s, since) for s in NAMES})
    n = len(done["trades"])
    advance(done, px, today - timedelta(days=1))
    for t in done["trades"][n:]:
        logger.info("[장기 모의] %s %s %s %s %d주 @ %s원", t["date"], PLANS[t["plan"]], "매수" if t["side"] == "BUY" else "매도",
                    NAMES[t["symbol"]], t["qty"], f"{t['price']:,.0f}")
    view = copy.deepcopy(done)
    advance(view, px, today)
    save_json(path, {"committed": done, "view": view})
    return view


def metrics(state: Dict[str, Any]) -> Dict[str, Any]:
    plans = []
    for plan, label in PLANS.items():
        acc, peak, worst = state["accounts"][plan], state["capital"], 0.0
        for h in state["history"]:
            peak = max(peak, h[plan])
            worst = min(worst, h[plan] / peak - 1)
        equity = acc["cash"] + sum(p["value"] for p in acc["positions"].values())
        plans.append({"name": plan, "label": label, "equity": equity, "return_pct": (equity / state["capital"] - 1) * 100,
                      "drawdown_pct": worst * 100, "trades": sum(t["plan"] == plan for t in state["trades"]),
                      "positions": [{"name": NAMES[s], "qty": p["qty"], "value": p["value"]} for s, p in acc["positions"].items()]})
    return {"capital": state["capital"], "start": state["start"], "first_day": state["first_day"], "last_day": state["last_day"],
            "days": len(state["history"]), "plans": plans}


def load_view(path: Path) -> Optional[Dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8")).get("view") if path.is_file() else None


def summarize(state: Dict[str, Any]) -> str:
    m = metrics(state)
    lines = [f"\n■ 장기 모의운용  방식별 가상 자금 {m['capital']:,.0f}원"]
    if not m["first_day"]:
        return lines[0] + "\n  첫 거래일에 시작합니다."
    lines.append(f"  기록: {m['first_day']} ~ {m['last_day']}, {m['days']}거래일")
    for p in m["plans"]:
        held = ", ".join(f"{x['name']} {x['qty']}주" for x in p["positions"]) or "없음"
        lines.append(f"  [{p['label']}] {p['equity']:,.0f}원 ({p['return_pct']:+.2f}%), 최대낙폭 {p['drawdown_pct']:.1f}%\n      보유: {held}")
    return "\n".join(lines)
