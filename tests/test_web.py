"""웹 화면 테스트. 127.0.0.1 의 빈 포트로 실제 서버를 띄워 확인한다."""
from __future__ import annotations

import json
import os
import threading
from datetime import timedelta

import pytest
import requests

from pystock_trade import storage
from pystock_trade.paper.book import PaperBook
from pystock_trade.paper.runner import Runner
from pystock_trade.web.__main__ import Reader, make_server, state_of
from test_paper import D1, D2, UP, Clock, FakeMarket, at, bars_for


@pytest.fixture
def server(tmp_path):
    folder = tmp_path / "paper"
    folder.mkdir()
    s = make_server(folder, 0)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}", folder, s
    s.shutdown()
    s.server_close()


def play(tmp_path, start=at(D1, "08:30"), days=None):
    """하루를 진행하며 상태 알림을 모은다."""
    clock, seen = Clock(start), []
    book = PaperBook.open(tmp_path / "069500.json", "069500", "KODEX 200", True, 240_000, 0.5)
    Runner(FakeMarket(days or {D1: bars_for(D1, UP)}, clock), [book], now=clock.now, sleep=clock.sleep,
           on_status=lambda s: seen.append(json.loads(json.dumps(s)))).run_today()
    return seen


def test_status_follows_the_day(tmp_path):
    seen = play(tmp_path)
    phases = [s["phase"] for s in seen]
    assert phases[0] == "waiting" and phases[-1] == "done" and phases == sorted(phases, key=["waiting", "trading", "done"].index)
    assert seen[-1]["prices"] == {"069500": 10300}
    assert play(tmp_path, days={D2: []})[-1]["next"] == "2026-12-22"


def test_status_write_failure_does_not_stop_trading(tmp_path):
    clock = Clock(at(D1, "08:30"))
    book = PaperBook("069500", "x", True, 240_000, 0.5)

    def broken(status):
        raise PermissionError("locked")

    Runner(FakeMarket({D1: bars_for(D1, UP)}, clock), [book], now=clock.now, sleep=clock.sleep, on_status=broken).run_today()
    assert book.last_day == D1


def test_state():
    now = at(D1, "10:00")
    s = {"ts": now.isoformat(), "phase": "trading"}
    assert state_of({}, now) == "idle" and state_of(s, now) == "trading"
    assert state_of(s, now + timedelta(minutes=3)) == "stopped"
    s["phase"] = "done"
    assert state_of(s, now + timedelta(hours=3)) == "done" and state_of(s, now + timedelta(days=1)) == "idle"


def test_summary_and_empty_folder(server):
    url, folder, _ = server
    d = requests.get(url + "/api/summary").json()
    assert d["books"] == [] and d["state"] == "idle"
    storage.save_json(folder / "status.json", play(folder)[-1])
    (b,) = requests.get(url + "/api/summary").json()["books"]
    assert b["price"] == 10300 and [r["name"] for r in b["rules"]] == ["next_open", "day_close", "stop", "take_stop"]
    assert b["rules"][0]["position"]["qty"] > 0 and len(b["recent"]) == 3


def test_only_two_pages_and_known_hosts(server):
    url, _, s = server
    assert s.server_address[0] == "127.0.0.1"
    assert "모의운용" in requests.get(url).content.decode("utf-8")
    for path in ("/.env", "/../.env", "/%2e%2e/.env", "/status.json", "/069500.json"):
        assert requests.get(url + path).status_code == 404
    assert requests.get(url, headers={"Host": "evil.example"}).status_code == 403
    assert requests.get(url, headers={"Host": "evilts.net"}).status_code == 403
    assert requests.get(url, headers={"Host": "home.tail1234.ts.net"}).status_code == 200
    assert requests.post(url).status_code == 501


def test_reader_keeps_the_last_good_copy(tmp_path):
    play(tmp_path)
    r, now = Reader(tmp_path), at(D1, "16:00")
    assert len(r.summary(now)["books"]) == 1
    (tmp_path / "069500.json").write_text("{", encoding="utf-8")
    assert len(r.summary(now)["books"]) == 1


def test_saving_waits_while_another_program_reads(tmp_path, monkeypatch):
    real, fails = os.replace, [PermissionError()] * 3

    def replace(a, b):
        if fails:
            raise fails.pop()
        real(a, b)

    monkeypatch.setattr(storage.os, "replace", replace)
    storage.save_json(tmp_path / "a.json", {"x": 1})
    assert json.loads((tmp_path / "a.json").read_text()) == {"x": 1}


def test_saving_survives_constant_reading(tmp_path):
    path, stop = tmp_path / "a.json", threading.Event()
    storage.save_json(path, {"n": -1})

    def read():
        while not stop.is_set():
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except PermissionError:
                pass
            stop.wait(.001)

    ts = [threading.Thread(target=read) for _ in range(2)]
    [t.start() for t in ts]
    try:
        for n in range(150):
            storage.save_json(path, {"n": n})
    finally:
        stop.set()
        [t.join() for t in ts]
    assert json.loads(path.read_text())["n"] == 149


def test_longterm_section(server):
    from test_longterm import START, Market, flat
    from pystock_trade.paper import longterm
    url, folder, _ = server
    assert requests.get(url + "/api/summary").json()["longterm"] is None
    longterm.update(folder.parent / "longterm.json", Market(flat(), START), START)
    d = requests.get(url + "/api/summary").json()["longterm"]
    assert [p["name"] for p in d["plans"]] == ["equal", "momentum", "hold"] and d["recent"][0]["name"] and d["days"] == 1


def test_overnight_section(server):
    from test_overnight import DAYS, START, Market, bars
    from pystock_trade.paper import overnight
    url, folder, _ = server
    assert requests.get(url + "/api/summary").json()["overnight"] is None
    nxt = DAYS[DAYS.index(START) + 1]
    overnight.update(folder.parent / "overnight.json", Market(bars(night_gain=.001), START), START)
    overnight.update(folder.parent / "overnight.json", Market(bars(night_gain=.001), nxt), nxt)
    d = requests.get(url + "/api/summary").json()["overnight"]
    assert [p["name"] for p in d["plans"]] == list(overnight.PLANS) and d["days"] == 2
    assert d["recent"][0]["sell_date"] == nxt.isoformat() and d["plans"][0]["position"]["date"] == nxt.isoformat()
