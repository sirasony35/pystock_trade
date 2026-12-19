"""변동성 돌파 자동매매.

python -m pystock_trade.live run --budget 240000   오늘 장 자동매매
python -m pystock_trade.live status                보유·손익 기록

.env 의 TOSS_LIVE_TRADING=true 일 때만 실제 주문이 나간다. false 면 보낼 주문을 보여주기만 한다.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from ..brokers.toss import TossClient, TossError
from ..lock import lock
from ..paper.market import TossMarket
from .trader import EXITS, LiveTrader, summarize

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "live"


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m pystock_trade.live", description="변동성 돌파 자동매매 (실제 주문)")
    p.add_argument("command", choices=("run", "status"))
    p.add_argument("--budget", type=float, help="한 번에 살 최대 금액(원). run 에 필수")
    p.add_argument("--symbol", default="069500", help="국내 종목코드 (기본: KODEX 200)")
    p.add_argument("--exit", choices=EXITS, default="next_open", help="next_open=다음 거래일 장 시작 직후, day_close=당일 15:15")
    p.add_argument("--k", type=float, default=0.5, help="변동성 돌파 계수")
    a = p.parse_args()
    if a.command == "run" and not (a.budget and a.budget > 0):
        p.error("run 에는 --budget 이 필요합니다. 예: --budget 240000")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%m-%d %H:%M:%S",
                        handlers=[logging.StreamHandler(sys.stdout), logging.FileHandler(DATA / "live.log", encoding="utf-8")])
    guard = lock(DATA / ".lock", "자동매매") if a.command == "run" else None
    opts = dict(env_file=ROOT / ".env", token_cache_path=ROOT / "secrets" / "toss_token.json")
    try:
        market = TossMarket(TossClient.from_env(live_trading=False, **opts))   # 시세 조회 전용
        broker = TossClient.from_env(**opts)
        name, is_etf = market.info(a.symbol)
        trader = LiveTrader(market, broker, a.symbol, is_etf, a.budget or 0, exit_rule=a.exit, k=a.k, path=DATA / f"{a.symbol}.json")
        if a.command == "run":
            left = [f.stem for f in DATA.glob("*.json") if f.stem != a.symbol and json.loads(f.read_text(encoding="utf-8"))["position"]]
            if left:
                raise ValueError(f"다른 종목({', '.join(left)})을 아직 보유 중입니다. --symbol {left[0]} 로 실행해 먼저 정리하세요.")
            logging.info("%s %s, 1회 최대 %s원, 매도 규칙 %s", "[실주문 켜짐]" if trader.live else "[DRY-RUN: 주문 안 나감]",
                         name, f"{a.budget:,.0f}", a.exit)
            trader.run_today()
        print(summarize(trader.state, market.price(a.symbol)))
    except KeyboardInterrupt:
        print("\n중단했습니다. 산 물량은 그대로 남아 있습니다. 다시 실행하면 기록을 이어갑니다.")
    except (TossError, ValueError) as exc:
        print(f"[오류] {exc}")
        return 1
    finally:
        if guard:
            guard.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
