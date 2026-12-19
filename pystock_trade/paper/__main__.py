"""단타 모의운용 (실제 주문 없음).

python -m pystock_trade.paper run                        오늘 장 모의운용
python -m pystock_trade.paper report                     지금까지의 성과
python -m pystock_trade.paper replay --since 2026-06-01  과거 구간 재생 (기록에 남기지 않음)
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime
from pathlib import Path

from ..brokers.toss import TossClient, TossError
from .book import PaperBook
from .market import KST, TossMarket
from .report import summarize
from .runner import Runner

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "paper"


def lock(path: Path):
    """두 개를 동시에 실행해 기록이 꼬이는 것을 막는다. 프로세스가 끝나면 자동으로 풀린다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    try:
        f.seek(0)
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        raise SystemExit("모의운용이 이미 실행 중입니다.")
    return f


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m pystock_trade.paper", description="단타 모의운용 (실제 주문 없음)")
    p.add_argument("command", choices=("run", "report", "replay"))
    p.add_argument("--symbols", nargs="+", default=["069500"], help="국내 종목코드 (기본: KODEX 200)")
    p.add_argument("--capital", type=float, default=240_000, help="종목별 가상 자금 (첫 실행 때만 적용)")
    p.add_argument("--k", type=float, default=0.5, help="변동성 돌파 계수 (첫 실행 때만 적용)")
    p.add_argument("--since", type=date.fromisoformat, help="replay 시작일 YYYY-MM-DD")
    a = p.parse_args()
    if a.command == "replay" and not a.since:
        p.error("replay 에는 --since 가 필요합니다.")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    DATA.mkdir(parents=True, exist_ok=True)
    handlers = [logging.StreamHandler(sys.stdout)]
    if a.command == "run":
        handlers.append(logging.FileHandler(DATA / "paper.log", encoding="utf-8"))
    logging.basicConfig(level=logging.INFO if a.command == "run" else logging.WARNING,
                        format="%(asctime)s %(message)s", datefmt="%m-%d %H:%M:%S", handlers=handlers)
    guard = lock(DATA / ".lock") if a.command == "run" else None

    # .env 의 TOSS_LIVE_TRADING 값과 관계없이 항상 주문이 꺼진 클라이언트를 쓴다.
    try:
        market = TossMarket(TossClient.from_env(ROOT / ".env", live_trading=False,
                                                token_cache_path=ROOT / "secrets" / "toss_token.json"))
        books = []
        for sym in a.symbols:
            name, is_etf = market.info(sym)
            books.append(PaperBook(sym, name, is_etf, a.capital, a.k) if a.command == "replay"
                         else PaperBook.open(DATA / f"{sym}.json", sym, name, is_etf, a.capital, a.k))
        runner = Runner(market, books)
        if a.command == "replay":
            for b in books:
                runner.catch_up(b, datetime.now(KST).date(), since=a.since)
        elif a.command == "run":
            runner.run_today()
        for b in books:
            print(summarize(b, market.price(b.symbol)))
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
