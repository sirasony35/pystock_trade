"""모의운용 웹 화면 (조회 전용).

python -m pystock_trade.web      http://127.0.0.1:8787

이 PC 안에서만 열린다. 휴대폰에서는 Tailscale 같은 개인용 연결을 통해 접속한다(README 참고).
기록 파일만 읽으며 API 키와 주문 기능을 쓰지 않는다.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List

from ..paper import longterm, overnight
from ..paper.market import KST
from ..paper.report import metrics

ROOT = Path(__file__).resolve().parents[2]
PAGE = Path(__file__).with_name("page.html")
STALE = 120   # 이 시간(초)보다 오래 소식이 없으면 멈춘 것으로 본다
HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src data:",
}


def state_of(status: Dict[str, Any], now: datetime) -> str:
    """waiting / trading / done / holiday / stopped(장중에 멈춤) / idle(오늘 아직 실행 전)"""
    if not status:
        return "idle"
    ts = datetime.fromisoformat(status["ts"])
    if status["phase"] in ("waiting", "trading"):
        return status["phase"] if (now - ts).total_seconds() < STALE else "stopped"
    return status["phase"] if ts.date() == now.date() else "idle"


class Reader:
    """기록 파일을 읽는다. 저장되는 순간과 겹쳐 실패하면 직전 내용을 쓴다."""

    def __init__(self, data: Path):
        self.data, self.last = data, {}

    def _json(self, path: Path) -> Any:
        try:
            self.last[path] = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.last.pop(path, None)
        except (OSError, ValueError):
            pass
        return self.last.get(path)

    def _log(self, lines: int = 15) -> List[str]:
        try:
            with open(self.data / "paper.log", "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 8000))
                return f.read().decode("utf-8", "replace").splitlines()[-lines:]
        except OSError:
            return []

    def summary(self, now: datetime) -> Dict[str, Any]:
        status = self._json(self.data / "status.json") or {}
        prices, books = status.get("prices", {}), []
        for path in sorted(self.data.glob("*.json")):
            s = self._json(path) if path.name != "status.json" else None
            if s:
                trades = [{k: t[k] for k in ("exit_rule", "reason", "qty", "buy_time", "buy_price", "sell_time", "sell_price", "profit", "return_pct")}
                          for t in s["trades"][-20:]]
                books.append(dict(metrics(s, prices.get(s["symbol"])), recent=trades[::-1]))
        view = (self._json(self.data.parent / "longterm.json") or {}).get("view")
        long = dict(longterm.metrics(view), recent=[dict(t, name=longterm.NAMES[t["symbol"]]) for t in view["trades"][-12:][::-1]]) if view else None
        night = (self._json(self.data.parent / "overnight.json") or {}).get("view")
        night = dict(overnight.metrics(night), recent=night["trades"][-12:][::-1]) if night else None
        return {"longterm": long, "overnight": night, "now": now.isoformat(), "state": state_of(status, now), "checked": status.get("ts"), "next": status.get("next"),
                "books": books, "log": self._log()}


def make_server(data: Path, port: int) -> ThreadingHTTPServer:
    reader = Reader(data)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            # 다른 사이트가 이 PC 의 화면을 몰래 읽지 못하게 접속 주소를 확인한다
            host = self.headers.get("Host", "").rsplit(":", 1)[0].lower()
            if host not in ("127.0.0.1", "localhost") and not host.endswith(".ts.net"):
                return self._send(403, "text/plain", b"forbidden")
            path = self.path.split("?")[0]
            if path == "/":
                return self._send(200, "text/html", PAGE.read_bytes())
            if path == "/api/summary":
                body = json.dumps(reader.summary(datetime.now(KST)), ensure_ascii=False)
                return self._send(200, "application/json", body.encode("utf-8"))
            return self._send(404, "text/plain", b"not found")

        def _send(self, code: int, kind: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for k, v in HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:
            pass

    class Server(ThreadingHTTPServer):
        allow_reuse_address = False   # Windows 에서 같은 포트로 두 번 켜지는 것을 막는다
        daemon_threads = True

        def handle_error(self, request: Any, client_address: Any) -> None:
            if not isinstance(sys.exc_info()[1], ConnectionError):   # 휴대폰이 연결을 끊은 것은 무시한다
                super().handle_error(request, client_address)

    return Server(("127.0.0.1", port), Handler)


def main() -> int:
    p = argparse.ArgumentParser(prog="python -m pystock_trade.web", description="모의운용 웹 화면 (조회 전용)")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--data", type=Path, default=ROOT / "data" / "paper", help="모의운용 기록 폴더 (장기·밤사이 기록은 그 위 폴더의 longterm.json, overnight.json)")
    a = p.parse_args()
    try:
        server = make_server(a.data, a.port)
    except OSError:
        print(f"[오류] {a.port} 포트를 쓸 수 없습니다. 웹 화면이 이미 켜져 있는지 확인하세요.")
        return 1
    print(f"모의운용 웹 화면: http://127.0.0.1:{a.port}  (끄려면 Ctrl+C)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
