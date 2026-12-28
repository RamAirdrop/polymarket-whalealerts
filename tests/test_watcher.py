import sys
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).parents[1]))
from whale_watcher import *  # noqa: F403
from whale_watcher import ApiError, Polymarket, Settings, Telegram, Watcher

NOW = 1_798_461_000


def trade(tx="a", price=0.05, usd=6000, ts=NOW - 60, wallet="0xnew", **kw):
    return {"transaction_hash": tx, "proxy_wallet": wallet, "token_id": "1", "price": price,
            "size": usd / price, "timestamp": ts, "title": "A <b> & C?", "outcome": "Yes",
            "event_slug": "ev", "slug": "mk", "name": "", "pseudonym": "Nick", **kw}


class Api:
    def __init__(self):
        self.rows, self.info, self.fail, self.since = [], {}, False, []

    def buys_since(self, since, min_usd):
        self.since.append(since)
        return [r for r in self.rows if r["timestamp"] >= since], True

    def wallet(self, a):
        if self.fail:
            raise ApiError("down")
        return self.info.get(a, (2, NOW - 86400))


class Tg:
    configured = True

    def __init__(self):
        self.out, self.problem = [], None

    def send(self, text):
        if self.problem:
            return self.problem
        self.out.append(text)


def make(api=None):
    w = Watcher(Settings(), api=api or Api(), telegram=Tg(), clock=lambda: NOW)
    w.stop_event.set()  # no pauses between sends
    return w


def started(api):
    w = make(api); w.poll(); w.flush(); w.telegram.out.clear()
    return w


def test_filters_and_no_duplicates():
    api = Api(); w = started(api)
    api.info["0xold"] = (500, 1)
    api.rows = [trade("lo", .001), trade("hi", .15), trade("under", .0009), trade("over", .151),
                trade("small", usd=4999), trade("old", wallet="0xold")]
    w.poll(); w.poll(); w.flush()
    assert len(w.telegram.out) == 2
    assert len(w.snapshot()) == 3
    assert "A &lt;b&gt; &amp; C?" in w.telegram.out[0]


def test_catch_up_is_one_message():
    api = Api(); api.rows = [trade(str(i), ts=NOW - 100 * i) for i in range(30)]
    w = make(api); w.poll(); w.flush()
    assert len(w.telegram.out) == 1 and "30 matching" in w.telegram.out[0]
    assert len(w.telegram.out[0]) < 9000
    w.poll(); w.flush()
    assert len(w.telegram.out) == 1


def test_wallet_failure_is_retried_then_flagged():
    api = Api(); w = started(api)
    api.rows = [trade()]; api.fail = True
    w.poll(); w.flush(); assert not w.telegram.out
    for _ in range(9): w.poll()
    w.flush()
    assert "could not be checked" in w.telegram.out[0]


def test_telegram_failure_keeps_message():
    api = Api(); w = started(api)
    api.rows = [trade()]; w.telegram.problem = "down"
    w.poll(); w.flush(); assert len(w.outbox) == 1
    w.telegram.problem = None; w.flush()
    assert len(w.telegram.out) == 1 and w.telegram_error is None


def test_failed_read_does_not_move_forward():
    api = Api(); w = started(api); before = w.last_ts
    good, api.buys_since = api.buys_since, lambda *a: (_ for _ in ()).throw(ApiError("x"))
    try: w.poll()
    except ApiError: pass
    assert w.last_ts == before
    api.buys_since = good; api.rows = [trade()]
    w.poll(); assert len(w.outbox) == 1


class Resp:
    def __init__(self, code, body): self.status_code, self.body = code, body
    def json(self): return self.body


def test_pagination_and_retry():
    calls = []
    replies = [Resp(503, {}), Resp(200, {"data": [trade("1", ts=100)], "pagination": {"next_cursor": "c"}}),
               Resp(200, {"data": [trade("2", ts=60), trade("3", ts=40)], "pagination": {"next_cursor": "d"}})]

    class S:
        def get(self, url, params, timeout):
            calls.append(params); return replies.pop(0)
    rows, ok = Polymarket(S(), sleep=lambda s: None).buys_since(50, 5000)
    assert ok and [r["transaction_hash"] for r in rows] == ["1", "2"] and calls[-1]["cursor"] == "c"


def test_unknown_wallet_is_new():
    class S:
        def get(self, *a, **k): return Resp(200, {"data": None})
    assert Polymarket(S()).wallet("0x1") == (0, None)


def test_token_never_leaks():
    class S:
        def post(self, url, **k): raise requests.ConnectionError(url)
    assert "SECRET" not in Telegram("SECRET", "1", S()).send("x")


def test_second_start_stops_the_first():
    a = Watcher(Settings(), api=Api(), telegram=Tg()).start()
    b = Watcher(Settings(), api=Api(), telegram=Tg()).start()
    assert a.stop_event.is_set() and not b.stop_event.is_set()
    b.stop_event.set()
