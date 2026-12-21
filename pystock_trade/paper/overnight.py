"""밤사이 보유 모의운용. KODEX 200 을 장 마감에 사서 다음 거래일 장 시작에 판다.

근거: 2002~2026년 KODEX 200 수익은 거의 모두 밤사이(종가→다음날 시가)에 났고 장중(시가→종가)은 0 근처였다
(Lou·Polk·Skouras 2019 와 같은 결과). 세 방식을 각각의 가상 계좌에서 비교한다.

- nightly: 매일 종가 단일가로 사서 다음 거래일 시가 단일가로 판다.
- trend: nightly 와 같지만 그날 종가가 200일 평균(그날 포함) 위일 때만 산다.
- nightly_tick: nightly 와 같지만 살 때 1호가 비싸게, 팔 때 1호가 싸게 체결된 것으로 본다.
  단일가 주문(CLS/OPG)을 못 쓰고 호가창에서 사고팔 때를 가늠하기 위한 것이다.

수정 일봉(분배금 포함)을 쓴다. 판 가격은 산 날 종가 대비 다음날 시가의 비율로 계산해서, 사이에 분배금이 있어도
받은 것으로 친다. 일봉만 쓰므로 PC 가 꺼져 있던 날도 다음 실행 때 똑같이 채워진다. 끝난 날은 committed 에
확정하고, 오늘은 종가가 아직 정해지지 않아 view 로만 보여준다(장중이면 현재가에 살 예정으로 본다).
"""
from __future__ import annotations

import copy
import json
import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..storage import save_json
from .rules import COMMISSION, DayBar, tick_size

logger = logging.getLogger(__name__)

SYMBOL, NAME = "069500", "KODEX 200"
CAPITAL = 1_000_000
MA = 200
PLANS = {"nightly": "매일 밤사이 보유", "trend": "200일선 위일 때만 밤사이 보유", "nightly_tick": "매일 밤사이 보유, 1호가 불리 체결"}


def _ma_above(bars: List[DayBar], i: int) -> Optional[bool]:
    if i + 1 < MA:
        return None
    return bars[i].c > sum(b.c for b in bars[i + 1 - MA:i + 1]) / MA


def advance(state: Dict[str, Any], bars: List[DayBar], until: date) -> None:
    """state 를 until 까지의 거래일로 진행한다. 거래일마다 시가에 팔고 종가에 산다."""
    bars = [b for b in bars if b.o > 0]
    index = {b.date: i for i, b in enumerate(bars)}
    start = date.fromisoformat(state["last_day"] or state["start"])
    for i, b in enumerate(bars):
        if b.date > until or b.date < start or (state["last_day"] and b.date == start):
            continue
        tick = tick_size(b.c, True)
        for plan in PLANS:
            acc, worse = state["accounts"][plan], plan == "nightly_tick"
            pos = acc["position"]
            if pos:
                j = index.get(date.fromisoformat(pos["date"]))
                if j is None:
                    raise ValueError(f"{SYMBOL}: 산 날({pos['date']})의 일봉을 찾지 못했습니다.")
                bought = bars[j]
                ref = pos["ref"] * b.o / bought.c   # 분배금으로 수정된 만큼 시가가 올라간 것으로 본다
                sell = ref - tick_size(ref, True) if worse else ref
                acc["cash"] += pos["qty"] * sell * (1 - COMMISSION)
                profit = pos["qty"] * (sell * (1 - COMMISSION) - pos["price"] * (1 + COMMISSION))
                state["trades"].append({"plan": plan, "qty": pos["qty"], "buy_date": pos["date"], "buy_price": pos["price"],
                                        "sell_date": b.date.isoformat(), "sell_price": sell, "profit": profit,
                                        "return_pct": (sell * (1 - COMMISSION) / (pos["price"] * (1 + COMMISSION)) - 1) * 100})
                acc["position"] = None
            above = _ma_above(bars, i)
            acc["skipped"] = plan == "trend" and not above
            if not acc["skipped"]:
                price = b.c + tick if worse else b.c
                qty = int(acc["cash"] / (price * (1 + COMMISSION)))
                if qty > 0:
                    acc["cash"] -= qty * price * (1 + COMMISSION)
                    acc["position"] = {"date": b.date.isoformat(), "qty": qty, "price": price, "ref": b.c}
            acc["above_ma"] = above
        prev = bars[i - 1].c if i and state["last_day"] else b.c
        state["hold"] *= b.c / prev
        state["last_day"] = b.date.isoformat()
        state["last_close"] = b.c
        state["first_day"] = state["first_day"] or state["last_day"]
        state["history"].append(dict({"date": state["last_day"], "hold": round(state["hold"])},
                                     **{plan: round(_equity(a, b.c)) for plan, a in state["accounts"].items()}))


def _equity(acc: Dict[str, Any], close: float) -> float:
    pos = acc["position"]
    return acc["cash"] + (pos["qty"] * close if pos else 0.0)


def new_state(start: date, capital: float = CAPITAL) -> Dict[str, Any]:
    return {"capital": capital, "start": start.isoformat(), "first_day": None, "last_day": None, "last_close": None,
            "hold": float(capital), "trades": [], "history": [],
            "accounts": {plan: {"cash": float(capital), "position": None, "skipped": False, "above_ma": None} for plan in PLANS}}


def update(path: Path, market, today: date) -> Dict[str, Any]:
    """어제까지 확정하고, 오늘 일봉이 있으면 오늘 모습까지 계산해 저장한다."""
    saved = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"committed": new_state(today)}
    done = saved["committed"]
    since = date.fromisoformat(done["last_day"] or done["start"]) - timedelta(days=MA * 2)
    bars = market.daily_bars(SYMBOL, since)
    n = len(done["trades"])
    advance(done, bars, today - timedelta(days=1))
    for t in done["trades"][n:]:
        logger.info("[밤사이 모의] %s %d주 %s %s원 → %s %s원 (%+.2f%%)", PLANS[t["plan"]], t["qty"], t["buy_date"],
                    f"{t['buy_price']:,.0f}", t["sell_date"], f"{t['sell_price']:,.0f}", t["return_pct"])
    view = copy.deepcopy(done)
    advance(view, bars, today)
    save_json(path, {"committed": done, "view": view})
    return view


def metrics(state: Dict[str, Any]) -> Dict[str, Any]:
    plans, cap = [], state["capital"]
    for plan, label in PLANS.items():
        acc, peak, worst = state["accounts"][plan], cap, 0.0
        for h in state["history"]:
            peak = max(peak, h[plan])
            worst = min(worst, h[plan] / peak - 1)
        done = [t for t in state["trades"] if t["plan"] == plan]
        equity = _equity(acc, state["last_close"]) if state["last_close"] else acc["cash"]
        pos = acc["position"]
        plans.append({"name": plan, "label": label, "equity": equity, "return_pct": (equity / cap - 1) * 100, "drawdown_pct": worst * 100,
                      "trades": len(done), "win_pct": sum(t["profit"] > 0 for t in done) / len(done) * 100 if done else 0.0,
                      "avg_pct": sum(t["return_pct"] for t in done) / len(done) if done else 0.0,
                      "position": {k: pos[k] for k in ("date", "qty", "price")} if pos else None,
                      "skipped": acc["skipped"], "above_ma": acc["above_ma"]})
    return {"capital": cap, "symbol": SYMBOL, "name": NAME, "start": state["start"], "first_day": state["first_day"],
            "last_day": state["last_day"], "last_close": state["last_close"], "days": len(state["history"]), "plans": plans,
            "hold_pct": (state["hold"] / cap - 1) * 100 if state["first_day"] else None}


def load_view(path: Path) -> Optional[Dict[str, Any]]:
    return json.loads(path.read_text(encoding="utf-8")).get("view") if path.is_file() else None


def summarize(state: Dict[str, Any]) -> str:
    m = metrics(state)
    lines = [f"\n■ 밤사이 보유 모의운용  {m['name']}, 방식별 가상 자금 {m['capital']:,.0f}원"]
    if not m["first_day"]:
        return lines[0] + "\n  첫 거래일 종가에 시작합니다."
    lines.append(f"  기록: {m['first_day']} ~ {m['last_day']}, {m['days']}거래일. 비교(첫날 종가에 사서 보유): {m['hold_pct']:+.2f}%")
    for p in m["plans"]:
        held = f"{p['position']['qty']}주 ({p['position']['date']} 종가 매수)" if p["position"] else "없음"
        lines.append(f"  [{p['label']}] {p['equity']:,.0f}원 ({p['return_pct']:+.2f}%), {p['trades']}건, 평균 {p['avg_pct']:+.3f}%,"
                     f" 최대낙폭 {p['drawdown_pct']:.1f}%\n      보유: {held}")
    return "\n".join(lines)
