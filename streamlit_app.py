import hmac
import time

import pandas as pd
import streamlit as st

from whale_watcher import Settings, Telegram, Watcher, age_text, cents

st.set_page_config(page_title="Polymarket whale alerts", page_icon="🐋", layout="wide")


def secret(name, default=""):
    try:
        return st.secrets.get(name, default)
    except Exception:       # no secrets file yet
        return default


@st.cache_resource(show_spinner="Starting the watcher…")
def get_watcher() -> Watcher:
    d = Settings()
    settings = Settings(
        min_usd=float(secret("MIN_USD", d.min_usd)),
        min_price=float(secret("MIN_PRICE_CENTS", d.min_price * 100)) / 100,
        max_price=float(secret("MAX_PRICE_CENTS", d.max_price * 100)) / 100,
        max_markets=int(secret("NEW_WALLET_MAX_MARKETS", d.max_markets)),
        timezone=str(secret("TIMEZONE", d.timezone)),
    )
    telegram = Telegram(str(secret("TELEGRAM_BOT_TOKEN")), str(secret("TELEGRAM_CHAT_ID")))
    return Watcher(settings, telegram=telegram).start()


watcher = get_watcher()


def ago(ts):
    if not ts:
        return "not yet"
    s = int(time.time() - ts)
    return f"{s}s ago" if s < 90 else f"{s // 60} min ago"


def table(whales):
    tz = watcher.settings.timezone
    df = pd.DataFrame([{
        "Time": pd.Timestamp(w.timestamp, unit="s", tz="UTC").tz_convert(tz),
        "Wallet": w.profile_url,
        "Market": w.title,
        "Side": w.outcome,
        "Price": cents(w.price),
        "Spent": w.usd,
        "Pays if it wins": w.shares,
        "Markets traded": w.markets_traded,
        "Account": age_text(w),
        "Link": w.market_url,
    } for w in whales])
    st.dataframe(
        df, hide_index=True, width="stretch",
        column_config={
            "Time": st.column_config.DatetimeColumn(format="DD MMM, HH:mm"),
            "Market": st.column_config.TextColumn(width="medium"),
            "Spent": st.column_config.NumberColumn(format="$%,.0f"),
            "Pays if it wins": st.column_config.NumberColumn(format="$%,.0f"),
            "Wallet": st.column_config.LinkColumn(display_text="Open wallet"),
            "Link": st.column_config.LinkColumn(display_text="Open market"),
        },
    )


@st.fragment(run_every=15)
def live():
    s = watcher.settings
    st.caption(
        f"Buys of ${s.min_usd:,.0f} or more at {cents(s.min_price)} to {cents(s.max_price)}, "
        f"by wallets that have traded {s.max_markets} markets or fewer. All markets."
    )
    whales = watcher.snapshot()
    new = [w for w in whales if w.is_new]
    a, b, c = st.columns(3)
    a.metric("New-wallet whales", len(new))
    b.metric("Last check", ago(watcher.last_ok))
    c.metric("Telegram messages sent", watcher.sent)

    if not watcher.telegram.configured:
        st.warning("Telegram is not connected. Add TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in the app's Secrets.")
    elif watcher.telegram_error:
        st.error(f"{watcher.telegram_error}. {len(watcher.outbox)} message(s) waiting; retrying.")
    if watcher.error:
        st.error(f"{watcher.error}. Retrying; no trades are skipped.")
    if watcher.gap_warning:
        st.warning(watcher.gap_warning)

    t1, t2 = st.tabs(["New wallets (alerted)", "All cheap whale buys"])
    with t1:
        if new:
            table(new)
        elif watcher.last_ok:
            st.info(f"No matching buys since {s.lookback_hours:g} hours before the app started. Still watching.")
        else:
            st.info("Reading recent trades. The first check can take a minute.")
    with t2:
        st.caption("Same size and price range, any wallet. Only new wallets go to Telegram.")
        if whales:
            table(whales)
        else:
            st.info("Nothing yet.")


st.title("🐋 Polymarket whale alerts")
live()

with st.sidebar:
    st.header("Settings")
    password = str(secret("ADMIN_PASSWORD"))
    if not password:
        st.info("Add ADMIN_PASSWORD in Secrets to change settings here.")
    else:
        entered = st.text_input("Admin password", type="password")
        if entered and not hmac.compare_digest(entered.encode(), password.encode()):
            st.error("Wrong password.")
        elif entered:
            s = watcher.settings
            with st.form("settings"):
                usd = st.number_input("Smallest buy ($)", 100.0, value=max(100.0, s.min_usd), step=500.0)
                low = st.number_input("Lowest price (¢)", 0.1, 99.9, round(s.min_price * 100, 2), 0.1)
                high = st.number_input("Highest price (¢)", 0.1, 99.9, round(s.max_price * 100, 2), 0.5)
                markets = st.number_input("New wallet = at most this many markets", 0, value=s.max_markets)
                if st.form_submit_button("Save"):
                    if low > high:
                        st.error("Lowest price must be below highest price.")
                    else:
                        watcher.update(min_usd=usd, min_price=low / 100, max_price=high / 100,
                                       max_markets=int(markets))
                        st.success("Saved for new trades. Resets when the app restarts; put lasting values in Secrets.")
            if st.button("Send a Telegram test"):
                problem = watcher.telegram.send("✅ Test message from your Polymarket whale alerts.")
                if problem:
                    st.error(problem)
                else:
                    st.success("Sent. Check Telegram.")
