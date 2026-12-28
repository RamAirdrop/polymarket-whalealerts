"""Finds large, cheap Polymarket buys made by new wallets and alerts Telegram.

Pure Python, no Streamlit imports, so it can be tested or moved to another host.
"""
from __future__ import annotations

import html
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, replace
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

DATA_API = "https://data-api.polymarket.com/v2"
PAGE_SIZE = 100
MAX_PAGES = 80
OVERLAP_SECONDS = 600       # re-read the last 10 minutes to catch late-indexed trades
WALLET_CACHE_SECONDS = 300
MAX_WALLET_ATTEMPTS = 10    # then alert anyway, marked as unverified


@dataclass(frozen=True)
class Settings:
    min_usd: float = 5000.0
    min_price: float = 0.001    # 0.1 cents
    max_price: float = 0.15     # 15 cents
    max_markets: int = 10       # a wallet is "new" at or below this many markets
    poll_seconds: int = 30
    lookback_hours: float = 24.0
    timezone: str = "Asia/Kolkata"


@dataclass(frozen=True)
class Whale:
    key: tuple
    timestamp: int
    wallet: str
    name: str
    title: str
    outcome: str
    price: float
    shares: float
    market_url: str
    markets_traded: int | None = None   # None = could not be checked
    joined: int | None = None
    is_new: bool = False
    catch_up: bool = False              # happened before the app (re)started

    @property
    def usd(self) -> float:
        return self.price * self.shares

    @property
    def profile_url(self) -> str:
        return f"https://polymarket.com/profile/{quote(self.wallet)}"


def parse_trade(t: dict) -> Whale:
    event, slug = quote(t.get("event_slug") or ""), quote(t.get("slug") or "")
    url = "https://polymarket.com"
    if event:
        url += f"/event/{event}" + (f"/{slug}" if slug else "")
    wallet = t["proxy_wallet"]
    price, shares = float(t["price"]), float(t["size"])
    return Whale(
        key=(t["transaction_hash"], wallet, t["token_id"], price, shares),
        timestamp=int(t["timestamp"]),
        wallet=wallet,
        name=t.get("name") or t.get("pseudonym") or wallet,
        title=t.get("title") or "(untitled market)",
        outcome=t.get("outcome") or "?",
        price=price,
        shares=shares,
        market_url=url,
    )


def matches(w: Whale, s: Settings) -> bool:
    eps = 1e-9
    return w.usd >= s.min_usd - 1e-6 and s.min_price - eps <= w.price <= s.max_price + eps


def cents(price: float) -> str:
    return f"{price * 100:.2f}".rstrip("0").rstrip(".") + "¢"


def age_text(w: Whale) -> str:
    if not w.joined:
        return "unknown age"
    days = max(0, (w.timestamp - w.joined) // 86400)
    return "joined the same day" if days == 0 else f"joined {days} day{'s' * (days != 1)} earlier"


def wallet_text(w: Whale) -> str:
    if w.markets_traded is None:
        return "history could not be checked"
    n = w.markets_traded
    return f"{n} market{'s' * (n != 1)} traded, {age_text(w)}"


def format_alert(w: Whale, tz: str) -> str:
    when = datetime.fromtimestamp(w.timestamp, ZoneInfo(tz)).strftime("%d %b %Y, %H:%M %Z")
    e = html.escape
    return (
        f"🐋 <b>New wallet bought ${w.usd:,.0f} at {cents(w.price)}</b>\n\n"
        f"<b>{e(w.title)}</b>\n"
        f"Side: <b>{e(w.outcome)}</b>\n"
        f"Shares: {w.shares:,.0f} (pays ${w.shares:,.0f} if it wins)\n"
        f"Wallet: <a href=\"{e(w.profile_url)}\">{e(w.name[:42])}</a>, {e(wallet_text(w))}\n"
        f"Time: {when}\n\n"
        f"<a href=\"{e(w.market_url)}\">Open market</a>"
    )


def format_catch_up(whales: list[Whale], s: Settings) -> str:
    shown = sorted(whales, key=lambda w: w.usd, reverse=True)[:10]
    lines = [
        f"✅ <b>Whale watcher started.</b> {len(whales)} matching "
        f"buy{'s' * (len(whales) != 1)} in the last {s.lookback_hours:g} hours."
    ]
    if whales:
        lines.append("Some may repeat alerts you already received.")
    for w in shown:
        when = datetime.fromtimestamp(w.timestamp, ZoneInfo(s.timezone)).strftime("%d %b %H:%M")
        lines.append(
            f"\n• ${w.usd:,.0f} at {cents(w.price)} on <b>{html.escape(w.outcome[:40])}</b>\n"
            f"<a href=\"{html.escape(w.market_url)}\">{html.escape(w.title[:120])}</a>\n"
            f"<a href=\"{html.escape(w.profile_url)}\">Wallet</a>: {wallet_text(w)}, {when}"
        )
    if len(whales) > len(shown):
        lines.append(f"\n…and {len(whales) - len(shown)} more on the dashboard.")
    return "\n".join(lines)


class ApiError(Exception):
    pass


class Polymarket:
    def __init__(self, session=None, sleep=time.sleep):
        self.http = session or requests.Session()
        self.sleep = sleep

    def _get(self, path: str, params: dict) -> dict:
        problem = "no response"
        for attempt in range(4):
            if attempt:
                self.sleep(2 ** attempt)
            try:
                r = self.http.get(f"{DATA_API}{path}", params=params, timeout=30)
            except requests.RequestException as exc:
                problem = type(exc).__name__
                continue
            if r.status_code == 200:
                try:
                    body = r.json()
                except ValueError:
                    body = None
                if isinstance(body, dict) and "data" in body:
                    return body
                problem = "unexpected reply"
                continue
            problem = f"HTTP {r.status_code}"
            if r.status_code != 429 and r.status_code < 500:
                break
        raise ApiError(f"Polymarket {path}: {problem}")

    def buys_since(self, since: int, min_usd: float) -> tuple[list[dict], bool]:
        """Newest-first buys back to `since`. The flag is False if history was cut short."""
        rows: list[dict] = []
        params = {
            "side": "BUY", "filter_type": "CASH", "filter_amount": min_usd,
            "taker_only": "false", "limit": PAGE_SIZE,   # false = include limit orders
        }
        for _ in range(MAX_PAGES):
            body = self._get("/trades", params)
            page = body["data"] or []
            rows += [t for t in page if int(t["timestamp"]) >= since]
            cursor = (body.get("pagination") or {}).get("next_cursor")
            if not page or not cursor or int(page[-1]["timestamp"]) < since:
                return rows, True
            params = {**params, "cursor": cursor}
        return rows, False

    def wallet(self, address: str) -> tuple[int, int | None]:
        """(markets traded, join time). An address Polymarket has no record of counts as 0."""
        data = self._get("/user-stats", {"user": address})["data"]
        if data is None:
            return 0, None
        return int(data.get("trades") or 0), data.get("join_date")


class Telegram:
    def __init__(self, token: str = "", chat_id: str = "", session=None):
        self.token, self.chat_id = token.strip(), str(chat_id).strip()
        self.http = session or requests.Session()
        self.retry_at = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.token and self.chat_id)

    def send(self, text: str) -> str | None:
        """Returns None on success, otherwise a reason. Never includes the token."""
        if not self.configured:
            return "Telegram is not set up"
        if time.time() < self.retry_at:
            return "Telegram asked us to slow down; retrying shortly"
        try:
            r = self.http.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text, "parse_mode": "HTML",
                      "link_preview_options": {"is_disabled": True}},
                timeout=20,
            )
            body = r.json()
        except (requests.RequestException, ValueError) as exc:
            return f"Telegram could not be reached ({type(exc).__name__})"
        if r.status_code == 200 and body.get("ok"):
            return None
        if r.status_code == 429:
            self.retry_at = time.time() + (body.get("parameters") or {}).get("retry_after", 30)
        return f"Telegram refused the message: {body.get('description', r.status_code)}"


class Watcher:
    def __init__(self, settings: Settings, api=None, telegram=None, clock=time.time):
        self.settings = settings
        self.api = api or Polymarket()
        self.telegram = telegram or Telegram()
        self.clock = clock
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.whales: deque[Whale] = deque(maxlen=500)
        self.seen: OrderedDict[tuple, None] = OrderedDict()
        self.pending: dict[tuple, list] = {}        # key -> [whale, failed wallet checks]
        self.outbox: deque[str] = deque()
        self.wallets: dict[str, tuple[float, tuple]] = {}
        self.last_ts: int | None = None
        self.started = clock()
        self.last_ok: float | None = None
        self.error: str | None = None
        self.telegram_error: str | None = None
        self.gap_warning: str | None = None
        self.sent = 0

    def start(self) -> "Watcher":
        # A cleared Streamlit cache would otherwise leave two watchers sending alerts.
        for t in threading.enumerate():
            old = getattr(t, "whale_stop", None)
            if old:
                old.set()
        thread = threading.Thread(target=self._run, name="whale-watcher", daemon=True)
        thread.whale_stop = self.stop_event
        thread.start()
        return self

    def _run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self.poll()
                self.error = None
            except ApiError as exc:
                self.error = str(exc)
            except Exception as exc:  # keep watching whatever happens
                self.error = f"Unexpected problem: {type(exc).__name__}"
            if not self.stop_event.is_set():
                self.flush()
            self.stop_event.wait(self.settings.poll_seconds)

    def update(self, **changes) -> None:
        self.settings = replace(self.settings, **changes)

    def snapshot(self) -> list[Whale]:
        with self.lock:
            return sorted(self.whales, key=lambda w: w.timestamp, reverse=True)

    def _wallet(self, address: str) -> tuple[int, int | None]:
        cached = self.wallets.get(address)
        if cached and self.clock() - cached[0] < WALLET_CACHE_SECONDS:
            return cached[1]
        info = self.api.wallet(address)
        if len(self.wallets) > 2000:
            self.wallets.clear()
        self.wallets[address] = (self.clock(), info)
        return info

    def poll(self) -> None:
        s = self.settings
        first = self.last_ts is None
        now = int(self.clock())
        since = int(now - s.lookback_hours * 3600) if first else self.last_ts - OVERLAP_SECONDS
        rows, complete = self.api.buys_since(since, s.min_usd)
        self.gap_warning = None if complete else "Too many trades to read in one go; some older ones were skipped."

        for row in rows:
            w = parse_trade(row)
            if w.key in self.seen or w.key in self.pending or not matches(w, s):
                continue
            self.pending[w.key] = [replace(w, catch_up=first), 0]
        # Only move forward once the whole read succeeded, so an outage leaves no gap.
        self.last_ts = max([int(r["timestamp"]) for r in rows] + [self.last_ts or since])

        for key, item in sorted(self.pending.items(), key=lambda kv: kv[1][0].timestamp):
            w = item[0]
            try:
                markets, joined = self._wallet(w.wallet)
                w = replace(w, markets_traded=markets, joined=joined, is_new=markets <= s.max_markets)
            except ApiError:
                item[1] += 1
                if item[1] < MAX_WALLET_ATTEMPTS:
                    continue
                w = replace(w, is_new=True)
            del self.pending[key]
            self.seen[key] = None
            with self.lock:
                self.whales.append(w)
            if w.is_new and not w.catch_up:
                self.outbox.append(format_alert(w, s.timezone))
        while len(self.seen) > 20000:
            self.seen.popitem(last=False)

        if first:
            old = [w for w in self.snapshot() if w.is_new and w.catch_up]
            self.outbox.appendleft(format_catch_up(old, s))
        self.last_ok = self.clock()

    def flush(self) -> None:
        """Send queued alerts in order. A failed one stays queued for the next round."""
        if not self.telegram.configured:
            self.outbox.clear()
            return
        while self.outbox:
            problem = self.telegram.send(self.outbox[0])
            self.telegram_error = problem
            if problem:
                return
            self.outbox.popleft()
            self.sent += 1
            self.stop_event.wait(1)     # Telegram allows about one message a second per chat
