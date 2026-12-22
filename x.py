import os
import re
import time
import json
import threading
import feedparser
import telebot
from flask import Flask

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHANNEL_ID = os.environ["CHANNEL_ID"].strip()
ADMIN_ID = os.environ.get("ADMIN_ID", "8169536869").strip()
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "240"))

RSS_URLS = [
    "https://rsshub-fb-qiyr.onrender.com/twitter/user/Fenerbahce",
    "https://rsshub-fb-qiyr.onrender.com/twitter/user/FenerAjansOrg",
]

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

SEEN_FILE = "seen_ids.json"
seen_ids = set()
lock = threading.Lock()


def load_seen():
    global seen_ids
    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    seen_ids = set(data[-500:])
        except Exception as e:
            print("LOAD SEEN ERR:", e)


def save_seen():
    try:
        with lock:
            trimmed = list(seen_ids)[-500:]
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, ensure_ascii=False)
    except Exception as e:
        print("SAVE SEEN ERR:", e)


def clean_html(text: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", text or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def fix_link(url: str) -> str:
    if not url:
        return ""
    return (
        url.replace("https://x.com/", "https://fixupx.com/")
        .replace("http://x.com/", "https://fixupx.com/")
        .replace("https://twitter.com/", "https://fixupx.com/")
        .replace("http://twitter.com/", "https://fixupx.com/")
    )


def send_entry(entry):
    uid = (entry.get("id") or entry.get("link") or "").strip()
    if not uid:
        return

    with lock:
        if uid in seen_ids:
            return
        seen_ids.add(uid)

    title = clean_html(entry.get("title", ""))
    creator = clean_html(entry.get("author", ""))
    link = fix_link(entry.get("link", ""))

    header = f"<b>{creator}</b>\n" if creator else ""
    body = f"{header}{title}".strip()
    msg = f"{body}\n\n{link}".strip() if link else body

    target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
    bot.send_message(target, msg[:4000], disable_web_page_preview=False)
    save_seen()


def poll_loop(bootstrap_only_if_empty=True):
    load_seen()

    if bootstrap_only_if_empty and not seen_ids:
        for url in RSS_URLS:
            try:
                feed = feedparser.parse(url)
                for entry in feed.entries[:10]:
                    uid = (entry.get("id") or entry.get("link") or "").strip()
                    if uid:
                        with lock:
                            seen_ids.add(uid)
            except Exception as e:
                print("BOOTSTRAP ERR:", url, e)
        save_seen()

    while True:
        time.sleep(POLL_INTERVAL)
        for url in RSS_URLS:
            try:
                feed = feedparser.parse(url)
                entries = list(reversed(feed.entries[:5]))
                for entry in entries:
                    send_entry(entry)
            except Exception as e:
                print("POLL ERR:", url, e)


@app.route("/")
@app.route("/health")
def health():
    return "ok", 200


@bot.message_handler(commands=["test"])
def handle_test(message):
    if ADMIN_ID and str(message.from_user.id) != ADMIN_ID:
        return
    try:
        feed = feedparser.parse(RSS_URLS[0])
        if not feed.entries:
            bot.reply_to(message, "Feed boş döndü.")
            return
        entry = feed.entries[0]
        title = clean_html(entry.get("title", ""))
        link = fix_link(entry.get("link", ""))
        target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
        bot.send_message(
            target,
            f"<b>[TEST]</b> {title}\n\n{link}".strip(),
            disable_web_page_preview=False,
        )
        bot.reply_to(message, "Test mesajı kanala gönderildi.")
    except Exception as e:
        bot.reply_to(message, f"Hata: {e}")


def run_bot_polling():
    while True:
        try:
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=30)
        except Exception as e:
            print("BOT POLLING ERR:", e)
            time.sleep(5)


if __name__ == "__main__":
    threading.Thread(target=poll_loop, daemon=True).start()
    threading.Thread(target=run_bot_polling, daemon=True).start()
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
