# Polymarket whale alerts

Sends a Telegram message when a **new wallet** spends **$5,000 or more** buying at **0.1¢ to 15¢** on any Polymarket market. A Streamlit page shows the same trades. No Polymarket account or key is needed.

## 1. Create the Telegram bot

1. In Telegram, message **@BotFather**, send `/newbot`, and copy the token it gives you.
2. Open your new bot and send it any message. It can't write to you until you do.
3. Open `https://api.telegram.org/bot<TOKEN>/getUpdates` in your browser, with your token in place of `<TOKEN>`. Your chat ID is the number after `"chat":{"id":`.

Anyone with the token can control the bot, so never put it in GitHub.

## 2. Try it on your computer (optional)

    pip install -r requirements.txt

Copy `.streamlit/secrets.toml.example` to `.streamlit/secrets.toml`, fill it in, then run:

    streamlit run streamlit_app.py

## 3. Put it on Streamlit

1. Upload this folder to a GitHub repository. Leave out `.streamlit/secrets.toml`.
2. On https://share.streamlit.io choose **Create app**, pick the repository, and set the file to `streamlit_app.py`.
3. In **Advanced settings**, paste your filled-in secrets into **Secrets**, then deploy.
4. Open the app. Telegram should send "Whale watcher started" after the first check.

## Keeping alerts running

Streamlit's free hosting puts an app to sleep after about 12 hours without a visitor. **No alerts are sent while it sleeps.** Open the page morning and evening to keep it awake.

If it does sleep, opening it sends one summary of matching buys from the last 24 hours. Older ones are not recovered. The same summary is sent after any restart, so it may repeat some alerts.

## What counts

- **New wallet:** has traded 10 markets or fewer, even if the account itself is old. If Polymarket can't confirm the history after 10 tries, the alert is sent and says so.
- **Buy size:** each trade is judged alone. A wallet that splits $5,000 into smaller buys is not caught.
- **Timing:** trades are checked every 30 seconds.

Change the limits in Secrets, or in the page's sidebar with your `ADMIN_PASSWORD`. Sidebar changes reset when the app restarts.

A new wallet making a big buy is not proof that it knows something. Most outcomes priced this low lose.

## Tests

    pip install pytest
    python -m pytest
