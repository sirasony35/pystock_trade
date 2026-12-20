"""모의운용 성과 요약."""
from __future__ import annotations

from typing import Optional

from .book import PaperBook
from .rules import EXITS

MIN_TRADES = 30


def summarize(book: PaperBook, price: Optional[float] = None) -> str:
    s = book.state
    head = f"\n■ {s['name']} ({s['symbol']})  가상 자금 {s['capital']:,.0f}원, K={s['k']}"
    if not s["first_day"]:
        return head + "\n  아직 기록이 없습니다."
    lines = [head, f"  기록: {s['first_day']} ~ {s['last_day'] or '진행 중'}, {len(s['days'])}거래일"]
    for rule, exit_rule in EXITS.items():
        acc, ts = s["accounts"][rule], [t for t in s["trades"] if t["exit_rule"] == rule]
        held = acc["position"]
        equity = acc["cash"] + (held["qty"] * (price or held["price"]) if held else 0)
        line = f"  [{exit_rule.label}] 평가금액 {equity:,.0f}원 ({(equity / s['capital'] - 1) * 100:+.2f}%), 끝난 거래 {len(ts)}건"
        if ts:
            r, peak, worst = [t["return_pct"] for t in ts], s["capital"], 0.0
            for t in ts:
                peak = max(peak, t["equity"])
                worst = min(worst, t["equity"] / peak - 1)
            live = sum("live" in (t["buy_source"], t["sell_source"]) for t in ts)
            line += (f"\n      거래당 평균 {sum(r) / len(r):+.3f}%, 승률 {sum(x > 0 for x in r) / len(r) * 100:.0f}%,"
                     f" 최대낙폭 {worst * 100:.1f}%, 실시간 기록 포함 {live}건")
            if exit_rule.take or exit_rule.stop:
                n = {k: sum(t["reason"] == k for t in ts) for k in ("take", "stop", "time")}
                line += f"\n      익절 {n['take']}건, 손절 {n['stop']}건, 15:15 매도 {n['time']}건"
        if held:
            line += f"\n      보유 중: {held['qty']}주 @ {held['price']:,.0f}원"
        lines.append(line)
    if price and s["first_price"]:
        lines.append(f"  [비교: 첫날 시가에 사서 보유] {(price / s['first_price'] - 1) * 100:+.2f}%")
    if len([t for t in s["trades"] if t["exit_rule"] == "next_open"]) < MIN_TRADES:
        lines.append(f"  ※ 거래가 {MIN_TRADES}건보다 적어 아직 전략을 판단하기 이릅니다.")
    return "\n".join(lines)
