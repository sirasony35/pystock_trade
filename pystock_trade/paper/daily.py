"""하루 매매 결과 보고서 (마크다운). paper run 이 장 마감 뒤 data/reports/YYYY-MM-DD_매매결과.md 로 저장한다.

그날 일어난 매매는 기록에서 날짜로 골라 보여주고, 평가금액과 보유는 보고서를 만드는 시점의 값이다.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import longterm, overnight
from .report import MIN_TRADES, metrics
from .rules import EXITS, DayBar

WEEKDAY = "월화수목금토일"
REASON = {"take": "익절", "stop": "손절", "time": "시간 매도"}


def _won(x: float) -> str:
    return f"{x:,.0f}원"


def _pct(x: float, digits: int = 2) -> str:
    return f"{x:+.{digits}f}%"


def _table(head: List[str], rows: List[List[str]]) -> List[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)] + ["| " + " | ".join(r) + " |" for r in rows]


def _day_trading(s: Dict[str, Any], d: date, bar: Optional[DayBar]) -> List[str]:
    day = d.isoformat()
    m = metrics(s, bar.c if bar else None)
    out = [f"## 단타: {s['name']} ({s['symbol']}), 방식별 가상 자금 {_won(s['capital'])}", ""]
    info = next((x for x in s["days"] if x["date"] == day), None)
    if info is None:
        return out + ["이날 기록이 없습니다.", ""]
    out.append(f"- 시가 {_won(info['open'])}, 매수 기준가 " + (_won(info["trigger"]) if info["trigger"] else "없음(과거 자료 부족)"))
    bought = [t for t in s["trades"] if t["buy_time"][:10] == day]
    held = [(n, a["position"]) for n, a in s["accounts"].items() if a["position"] and a["position"]["time"][:10] == day]
    first = (bought or [dict(p, buy_time=p["time"], buy_price=p["price"]) for _, p in held] or [None])[0]
    if first:
        out.append(f"- 매수: {first['buy_time'][11:19]}, {_won(first['buy_price'])}에 {first['qty']}주. 파는 방식들이 같은 매수를 씁니다.")
    elif info["trigger"]:
        out.append("- 매수 없음: 매수 기준가를 넘지 못했습니다.")
    out.append("")
    sold = [t for t in s["trades"] if t["sell_time"][:10] == day]
    rows = []
    for name, rule in EXITS.items():
        r = next(x for x in m["rules"] if x["name"] == name)
        for t in [t for t in sold if t["exit_rule"] == name]:
            rows.append([rule.label, f"{t['sell_time'][11:19]} {REASON.get(t['reason'], '')}".strip(), _won(t["sell_price"]),
                         f"{t['profit']:+,.0f}원", _pct(t["return_pct"]), _won(r["equity"])])
        pos = s["accounts"][name]["position"]
        if pos and pos["time"][:10] <= day:
            rows.append([rule.label, f"보유 중 ({pos['time'][:10]} 매수 {pos['qty']}주)", "-", "-", "-", _won(r["equity"])])
    if rows:
        out += _table(["파는 방식", "매도", "매도가", "손익", "수익률", "평가금액"], rows)
        out.append("")
    out.append("- 손익·수익률은 수수료(매수·매도 각 0.015%)와 세금을 뺀 값입니다. 보유 중인 평가금액은 종가 기준입니다.")
    if bar:
        out.append(f"- 비교: 이날 시가에 사서 종가까지 보유했다면 {_pct((bar.c / bar.o - 1) * 100)}.")
    lead = max(r["trades"] for r in m["rules"])
    total = ", ".join(f"{r['label']} {_pct(r['return_pct'])}" for r in m["rules"])
    out.append(f"- 누적 ({m['first_day']}부터 {m['days']}거래일): {total}")
    if lead < MIN_TRADES:
        out.append(f"- 끝난 거래가 {lead}건이라 아직 판단하기 이릅니다. {MIN_TRADES}건 정도 쌓인 뒤 판단합니다.")
    return out + [""]


def _overnight(v: Optional[Dict[str, Any]], d: date) -> List[str]:
    out = ["## 밤사이 보유: KODEX 200 종가 매수 → 다음 거래일 시가 매도", ""]
    if not v or not v["first_day"]:
        return out + ["아직 기록이 없습니다.", ""]
    day, m = d.isoformat(), overnight.metrics(v)
    rows = []
    for p in m["plans"]:
        sold = [t for t in v["trades"] if t["plan"] == p["name"] and t["sell_date"] == day]
        acts = [f"시가 {_won(t['sell_price'])}에 {t['qty']}주 매도 {t['profit']:+,.0f}원 ({_pct(t['return_pct'])})" for t in sold]
        pos = p["position"]
        if pos and pos["date"] == day:
            acts.append(f"종가 {_won(pos['price'])}에 {pos['qty']}주 매수")
        elif p["skipped"] and v["last_day"] == day:
            acts.append("매수 안 함 (200일선 아래)" if p["above_ma"] is False else "매수 안 함 (200일선 자료 부족)")
        rows.append([p["label"], ", ".join(acts) or "-", f"{_won(p['equity'])} ({_pct(p['return_pct'])})"])
    out += _table(["방식", "이날 매매", "평가금액 (누적)"], rows)
    return out + ["", f"- 방식별 가상 자금 {_won(m['capital'])}, {m['first_day']}부터 {m['days']}거래일."
                  f" 비교(첫날 종가에 사서 보유): {_pct(m['hold_pct'])}", ""]


def _longterm(v: Optional[Dict[str, Any]], d: date) -> List[str]:
    out = ["## 장기: 네 자산 균등 / 듀얼 모멘텀 / KODEX 200 보유", ""]
    if not v or not v["first_day"]:
        return out + ["아직 기록이 없습니다.", ""]
    day, m = d.isoformat(), longterm.metrics(v)
    rows = []
    for p in m["plans"]:
        acts = [f"{longterm.NAMES[t['symbol']]} {t['qty']}주 {'매수' if t['side'] == 'BUY' else '매도'} @ {_won(t['price'])}"
                for t in v["trades"] if t["plan"] == p["name"] and t["date"] == day]
        held = ", ".join(f"{x['name']} {x['qty']}주" for x in p["positions"]) or "없음"
        rows.append([p["label"], ", ".join(acts) or "-", held, f"{_won(p['equity'])} ({_pct(p['return_pct'])})"])
    out += _table(["방식", "이날 매매", "보유", "평가금액 (누적)"], rows)
    return out + ["", f"- 방식별 가상 자금 {_won(m['capital'])}, {m['first_day']}부터 {m['days']}거래일. 시가에 1호가 불리하게 산 것으로 봅니다.", ""]


def build(d: date, books: List[Dict[str, Any]], bars: Dict[str, Optional[DayBar]],
          overnight_view: Optional[Dict[str, Any]], longterm_view: Optional[Dict[str, Any]]) -> str:
    """bars: 종목별 그날 일봉."""
    lines = [f"# {d.isoformat()} ({WEEKDAY[d.weekday()]}) 모의운용 매매 결과", "",
             "가상 자금으로 한 모의운용이며 실제 주문은 나가지 않았습니다.", ""]
    for sym, b in bars.items():
        if b:
            lines.append(f"- {sym}: 시가 {_won(b.o)} → 종가 {_won(b.c)} ({_pct((b.c / b.o - 1) * 100)}), 고가 {_won(b.h)}, 저가 {_won(b.l)}")
    lines.append("")
    for s in books:
        lines += _day_trading(s, d, bars.get(s["symbol"]))
    lines += _overnight(overnight_view, d) + _longterm(longterm_view, d)
    return "\n".join(lines).rstrip() + "\n"


def save(folder: Path, d: date, text: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{d.isoformat()}_매매결과.md"
    path.write_text(text, encoding="utf-8")
    return path
