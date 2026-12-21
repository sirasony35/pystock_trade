"""단타 모의운용 (실제 주문 없음).

python -m pystock_trade.paper run                        오늘 장 모의운용 (장기·밤사이 포함)
python -m pystock_trade.paper report                     지금까지의 성과
python -m pystock_trade.paper daily [--date 2026-12-21]  하루 매매 결과 보고서를 data/reports 에 저장 (run 이 장 마감 뒤 자동으로 저장)
python -m pystock_trade.paper replay --since 2026-06-01  과거 구간 재생 (기록에 남기지 않음)
"""
from __future__ import annotations

import argparse
import logging
import sys
import time as _time
from datetime import date, datetime, time, timedelta
from pathlib import Path

from ..brokers.toss import TossClient, TossError
from ..lock import lock
from ..storage import save_json
from . import daily, longterm, overnight
from .book import PaperBook
from .market import KST, TossMarket
from .report import summarize
from .runner import Runner

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "paper"
LONGTERM = ROOT / "data" / "longterm.json"
OVERNIGHT = ROOT / "data" / "overnight.json"
REPORTS = ROOT / "data" / "reports"
CLOSED = time(15, 35)   # 마감 단일가가 일봉에 반영된 뒤


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m pystock_trade.paper", description="단타 모의운용 (실제 주문 없음)")
    p.add_argument("command", choices=("run", "report", "replay", "daily"))
    p.add_argument("--symbols", nargs="+", default=["069500"], help="국내 종목코드 (기본: KODEX 200)")
    p.add_argument("--capital", type=float, default=240_000, help="종목별 가상 자금 (첫 실행 때만 적용)")
    p.add_argument("--k", type=float, default=0.5, help="변동성 돌파 계수 (첫 실행 때만 적용)")
    p.add_argument("--since", type=date.fromisoformat, help="replay 시작일 YYYY-MM-DD")
    p.add_argument("--date", type=date.fromisoformat, help="daily 보고서 날짜 YYYY-MM-DD (기본: 오늘)")
    a = p.parse_args()
    if a.command == "replay" and not a.since:
        p.error("replay 에는 --since 가 필요합니다.")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    DATA.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout)]
    if a.command == "run":
        handlers.append(logging.FileHandler(DATA / "paper.log", encoding="utf-8"))
    logging.basicConfig(level=logging.INFO if a.command in ("run", "daily") else logging.WARNING,
                        format="%(asctime)s %(message)s", datefmt="%m-%d %H:%M:%S", handlers=handlers)
    guard = lock(DATA / ".lock", "모의운용") if a.command == "run" else None

    # .env 의 TOSS_LIVE_TRADING 값과 관계없이 항상 주문이 꺼진 클라이언트를 쓴다.
    try:
        market = TossMarket(TossClient.from_env(ROOT / ".env", live_trading=False,
                                                token_cache_path=ROOT / "secrets" / "toss_token.json"))
        books = []
        for sym in a.symbols:
            name, is_etf = market.info(sym)
            books.append(PaperBook(sym, name, is_etf, a.capital, a.k) if a.command == "replay"
                         else PaperBook.open(DATA / f"{sym}.json", sym, name, is_etf, a.capital, a.k))
        refreshed = [None]

        def refresh_longterm() -> None:
            """일봉으로 도는 장기·밤사이 모의운용을 갱신한다. 실패해도 단타 모의운용은 계속한다."""
            refreshed[0] = datetime.now(KST)
            for label, module, path in (("장기", longterm, LONGTERM), ("밤사이", overnight, OVERNIGHT)):
                try:
                    module.update(path, market, refreshed[0].date())
                except Exception as exc:
                    logging.warning("%s 모의운용을 갱신하지 못했습니다. 다음에 다시 시도합니다: %s", label, exc)

        def on_status(status) -> None:
            save_json(DATA / "status.json", status)
            if status["phase"] == "trading" and datetime.now(KST) - refreshed[0] > timedelta(minutes=30):
                refresh_longterm()

        def wait_for_close() -> None:
            """밤사이 모의운용이 오늘 종가로 사도록 마감 단일가가 끝날 때까지 기다린다."""
            close = datetime.combine(datetime.now(KST).date(), CLOSED, KST)
            if datetime.now(KST) < close:
                logging.info("밤사이 모의운용의 종가 매수를 위해 %s 까지 기다립니다.", CLOSED.strftime("%H:%M"))
                while datetime.now(KST) < close:
                    _time.sleep(min(30.0, (close - datetime.now(KST)).total_seconds() + 0.5))

        def save_daily(d: date) -> None:
            """하루 매매 결과 보고서를 저장한다. 실패해도 모의운용 기록에는 영향이 없다."""
            try:
                bars = {}
                for b in books:
                    got = [x for x in market.daily_bars(b.symbol, d) if x.date == d]
                    bars[b.symbol] = got[0] if got else None
                text = daily.build(d, [b.state for b in books], bars, overnight.load_view(OVERNIGHT), longterm.load_view(LONGTERM))
                logging.info("하루 매매 결과를 저장했습니다: %s", daily.save(REPORTS, d, text))
            except Exception as exc:
                logging.warning("하루 매매 결과 보고서를 저장하지 못했습니다: %s", exc)

        runner = Runner(market, books, on_status=on_status if a.command == "run" else lambda s: None)
        if a.command == "replay":
            for b in books:
                runner.catch_up(b, datetime.now(KST).date(), since=a.since)
        elif a.command == "run":
            refresh_longterm()
            traded = runner.run_today()
            if traded:
                wait_for_close()
            refresh_longterm()
            if traded:
                save_daily(datetime.now(KST).date())
        elif a.command == "daily":
            save_daily(a.date or datetime.now(KST).date())
        for b in books:
            print(summarize(b, market.price(b.symbol)))
        view = longterm.load_view(LONGTERM) if a.command != "replay" else None
        if view:
            print(longterm.summarize(view))
        night = overnight.load_view(OVERNIGHT) if a.command != "replay" else None
        if night:
            print(overnight.summarize(night))
    except KeyboardInterrupt:
        print("\n중단했습니다. 다시 실행하면 빠진 시간을 1분봉으로 채워 이어갑니다.")
    except (TossError, ValueError) as exc:
        print(f"[오류] {exc}")
        return 1
    finally:
        if guard:
            guard.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
