import os
import re
import time
import json
import html
import tempfile
import threading
import requests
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


def clean_text(raw: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def find_media_in_text_blob(blob: str) -> tuple[str, str]:
    if not blob:
        return "", ""
    decoded = html.unescape(blob)

    # Önce doğrudan medya uzantılı URL'ler
    for u in re.findall(r'https?://[^\s"\'<>\\]+', decoded):
        low = u.lower()
        if ".mp4" in low or "video.twimg.com" in low:
            return "video", u
        if any(ext in low for ext in (".jpg", ".jpeg", ".png", ".webp")) or "pbs.twimg.com/media" in low:
            return "photo", u

    # Sonra img / video / source src değerleri
    for src in re.findall(r'<(?:img|video|source)[^>]+src=["\']([^"\']+)["\']', decoded, flags=re.I):
        u = src.strip()
        low = u.lower()
        if ".mp4" in low or "video" in low:
            return "video", u
        if u.startswith("http"):
            return "photo", u

    return "", ""


def extract_media_url(entry) -> tuple[str, str]:
    # 1. entry links / enclosures / media_content
    for link_obj in entry.get("links", []) or []:
        href = (link_obj.get("href") or "").strip()
        mime = (link_obj.get("type") or "").lower()
        if href:
            low = href.lower()
            if ".mp4" in low or "video" in mime:
                return "video", href
            if any(ext in low for ext in (".jpg", ".jpeg", ".png", ".webp")) or "image" in mime:
                return "photo", href

    for media_obj in entry.get("media_content", []) or []:
        url = (media_obj.get("url") or "").strip()
        mime = (media_obj.get("type") or "").lower()
        if url:
            if ".mp4" in url.lower() or "video" in mime:
                return "video", url
            return "photo", url

    # 2. entry summary / description / content
    blobs = [
        entry.get("summary", "") or "",
        entry.get("description", "") or "",
    ]
    for c in entry.get("content", []) or []:
        if isinstance(c, dict) and c.get("value"):
            blobs.append(c["value"])

    for blob in blobs:
        m_type, m_url = find_media_in_text_blob(blob)
        if m_type and m_url:
            return m_type, m_url

    # 3. entry linki bir RSSHub/proxy/web sayfasıysa sayfa kaynağında medya ara
    entry_link = (entry.get("link") or "").strip()
    if entry_link.startswith("http"):
        try:
            r = requests.get(entry_link, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and r.text:
                m_type, m_url = find_media_in_text_blob(r.text)
                if m_type and m_url:
                    return m_type, m_url
        except Exception as e:
            print("ENTRY PAGE FETCH ERR:", e)

    return "", ""


def send_media_or_text(target, text: str, entry):
    print("ENTRY LINK:", repr(entry.get("link", "")))
    print("ENTRY SUMMARY:", repr((entry.get("summary") or "")[:300]))

    media_type, media_url = extract_media_url(entry)
    print("EXTRACTED MEDIA:", media_type, media_url)

    if media_type and media_url:
        try:
            resp = requests.get(media_url, timeout=25, headers={"User-Agent": "Mozilla/5.0"})
            print("MEDIA STATUS:", resp.status_code, "BYTES:", len(resp.content))
            if resp.status_code == 200 and resp.content:
                suffix = ".mp4" if media_type == "video" else ".jpg"
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(resp.content)
                    tmp_path = tmp.name

                try:
                    with open(tmp_path, "rb") as f:
                        if media_type == "video":
                            bot.send_video(target, f, caption=text[:1024] if text else None)
                        else:
                            bot.send_photo(target, f, caption=text[:1024] if text else None)
                    return
                finally:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
        except Exception as e:
            print("MEDIA SEND ERR:", e)

    if text:
        bot.send_message(target, text[:4000], disable_web_page_preview=True)


def send_entry(entry):
    uid = (entry.get("id") or entry.get("link") or "").strip()
    if not uid:
        return

    with lock:
        if uid in seen_ids:
            return
        seen_ids.add(uid)

    text = clean_text(entry.get("title") or entry.get("summary") or "")
    target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
    send_media_or_text(target, text, entry)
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
        text = clean_text(entry.get("title") or entry.get("summary") or "")
        target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
        send_media_or_text(target, text, entry)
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
