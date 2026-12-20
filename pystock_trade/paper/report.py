"""모의운용 성과 요약. 터미널 보고서와 웹 화면이 같은 계산을 쓴다."""
from __future__ import annotations

from typing import Any, Dict, Optional

from .book import PaperBook
from .rules import EXITS

MIN_TRADES = 30


def metrics(s: Dict[str, Any], price: Optional[float] = None) -> Dict[str, Any]:
    """장부(PaperBook.state)에서 매도 방식별 성과를 계산한다."""
    rules = []
    for name, rule in EXITS.items():
        acc, ts = s["accounts"][name], [t for t in s["trades"] if t["exit_rule"] == name]
        held, r = acc["position"], [t["return_pct"] for t in ts]
        equity = acc["cash"] + (held["qty"] * (price or held["price"]) if held else 0)
        peak, worst = s["capital"], 0.0
        for t in ts:
            peak = max(peak, t["equity"])
            worst = min(worst, t["equity"] / peak - 1)
        rules.append({
            "name": name, "label": rule.label, "targets": bool(rule.take or rule.stop),
            "equity": equity, "return_pct": (equity / s["capital"] - 1) * 100,
            "trades": len(ts), "avg_pct": sum(r) / len(r) if r else None,
            "win_pct": sum(x > 0 for x in r) / len(r) * 100 if r else None, "drawdown_pct": worst * 100,
            "live": sum("live" in (t["buy_source"], t["sell_source"]) for t in ts),
            "reasons": {k: sum(t["reason"] == k for t in ts) for k in ("take", "stop", "time")},
            "position": {"qty": held["qty"], "price": held["price"], "time": held["time"]} if held else None})
    hold = (price / s["first_price"] - 1) * 100 if price and s["first_price"] else None
    return {"symbol": s["symbol"], "name": s["name"], "capital": s["capital"], "k": s["k"], "price": price,
            "first_day": s["first_day"], "last_day": s["last_day"], "days": len(s["days"]), "day": s["day"],
            "min_trades": MIN_TRADES, "hold_pct": hold, "rules": rules}


def summarize(book: PaperBook, price: Optional[float] = None) -> str:
    m = metrics(book.state, price)
    head = f"\n■ {m['name']} ({m['symbol']})  가상 자금 {m['capital']:,.0f}원, K={m['k']}"
    if not m["first_day"]:
        return head + "\n  아직 기록이 없습니다."
    lines = [head, f"  기록: {m['first_day']} ~ {m['last_day'] or '진행 중'}, {m['days']}거래일"]
    for r in m["rules"]:
        line = f"  [{r['label']}] 평가금액 {r['equity']:,.0f}원 ({r['return_pct']:+.2f}%), 끝난 거래 {r['trades']}건"
        if r["trades"]:
            line += (f"\n      거래당 평균 {r['avg_pct']:+.3f}%, 승률 {r['win_pct']:.0f}%,"
                     f" 최대낙폭 {r['drawdown_pct']:.1f}%, 실시간 기록 포함 {r['live']}건")
            if r["targets"]:
                n = r["reasons"]
                line += f"\n      익절 {n['take']}건, 손절 {n['stop']}건, 15:15 매도 {n['time']}건"
        if r["position"]:
            line += f"\n      보유 중: {r['position']['qty']}주 @ {r['position']['price']:,.0f}원"
        lines.append(line)
    if m["hold_pct"] is not None:
        lines.append(f"  [비교: 첫날 시가에 사서 보유] {m['hold_pct']:+.2f}%")
    if m["rules"][0]["trades"] < MIN_TRADES:
        lines.append(f"  ※ 거래가 {MIN_TRADES}건보다 적어 아직 전략을 판단하기 이릅니다.")
    return "\n".join(lines)
