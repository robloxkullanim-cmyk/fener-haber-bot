import os
import re
import time
import json
import html
import tempfile
import threading
from datetime import datetime, timezone, timedelta
import requests
import feedparser
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from flask import Flask

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHANNEL_ID = os.environ["CHANNEL_ID"].strip()
OWNER_ID = os.environ.get("ADMIN_ID", "8169536869").strip()
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "120"))

RSS_URLS = [
    "https://rsshub-fb-qiyr.onrender.com/twitter/user/Fenerbahce",
    "https://rsshub-fb-qiyr.onrender.com/twitter/user/FenerAjansOrg",
]

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

SEEN_FILE = "seen_ids.json"
HISTORY_FILE = "sent_history.json"
ADMINS_FILE = "admins.json"

seen_ids = set()
sent_history = []
admin_ids = set()
lock = threading.Lock()
TR_TZ = timezone(timedelta(hours=3))

BOLD_SANS_MAP = {}
for i, ch in enumerate("ABCDEFGHIJKLMNOPQRSTUVWXYZ"):
    BOLD_SANS_MAP[ch] = chr(0x1D5D4 + i)
for i, ch in enumerate("abcdefghijklmnopqrstuvwxyz"):
    BOLD_SANS_MAP[ch] = chr(0x1D5EE + i)
for i, ch in enumerate("0123456789"):
    BOLD_SANS_MAP[ch] = chr(0x1D7EC + i)


def to_styled_font(text: str) -> str:
    return "".join(BOLD_SANS_MAP.get(c, c) for c in (text or ""))


def is_admin(user_id) -> bool:
    uid = str(user_id).strip()
    with lock:
        return uid == OWNER_ID or uid in admin_ids


def build_main_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("🔄 Şimdi Tara (/tara)", callback_data="act_tara"),
        InlineKeyboardButton("📰 Son Haberler (/liste)", callback_data="act_liste"),
    )
    kb.add(
        InlineKeyboardButton("📊 Durum (/durum)", callback_data="act_durum"),
        InlineKeyboardButton("🧪 Test Gönder (/test)", callback_data="act_test"),
    )
    kb.add(
        InlineKeyboardButton("👥 Adminler (/adminler)", callback_data="act_adminler"),
        InlineKeyboardButton("🗑️ Geçmişi Sil (/gecmis_sil)", callback_data="act_gecmis_sil"),
    )
    kb.add(
        InlineKeyboardButton("➕ Admin Ekle (/admin_ekle)", callback_data="help_admin_ekle"),
        InlineKeyboardButton("➖ Admin Sil (/admin_sil)", callback_data="help_admin_sil"),
    )
    kb.add(
        InlineKeyboardButton("📢 Duyuru Gönder (/duyuru)", callback_data="help_duyuru"),
    )
    return kb


def load_state():
    global seen_ids, sent_history, admin_ids

    with lock:
        admin_ids = {OWNER_ID} if OWNER_ID else set()

    if os.path.exists(ADMINS_FILE):
        try:
            with open(ADMINS_FILE, "r", encoding="utf-8") as f:
                adata = json.load(f)
                if isinstance(adata, list):
                    with lock:
                        for item in adata:
                            s = str(item).strip()
                            if s.isdigit():
                                admin_ids.add(s)
        except Exception as e:
            print("LOAD ADMINS ERR:", e)

    if os.path.exists(SEEN_FILE):
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    with lock:
                        seen_ids = set(data[-500:])
        except Exception as e:
            print("LOAD SEEN ERR:", e)

    if os.path.exists(HISTORY_FILE):
        try:
            with open(HISTORY_FILE, "r", encoding="utf-8") as f:
                hdata = json.load(f)
                if isinstance(hdata, list):
                    with lock:
                        sent_history = hdata[-50:]
        except Exception as e:
            print("LOAD HISTORY ERR:", e)


def save_admins():
    try:
        with lock:
            items = sorted(admin_ids)
        with open(ADMINS_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception as e:
        print("SAVE ADMINS ERR:", e)


def save_state():
    try:
        with lock:
            trimmed_seen = list(seen_ids)[-500:]
            trimmed_hist = list(sent_history)[-50:]
        with open(SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(trimmed_seen, f, ensure_ascii=False)
        with open(HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(trimmed_hist, f, ensure_ascii=False)
    except Exception as e:
        print("SAVE STATE ERR:", e)
def record_history(text: str, link: str):
    now_str = datetime.now(TR_TZ).strftime("%H:%M")
    clean_preview = " ".join((text or "").split())[:90]
    with lock:
        sent_history.append({
            "time": now_str,
            "title": clean_preview or "(Medya / Başlıksız)",
            "link": (link or "").strip(),
        })
        if len(sent_history) > 50:
            del sent_history[:-50]


def clean_text(raw: str) -> str:
    text = re.sub(r"<br\s*/?>", "\n", raw or "", flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"https?://\S+", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def format_news_html(text: str, max_len: int) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    overhead = len("<b></b>")
    styled = to_styled_font(cleaned)
    escaped = html.escape(styled)
    while len(escaped) + overhead > max_len and len(cleaned) > 1:
        cleaned = cleaned[:-1].rstrip()
        styled = to_styled_font(cleaned)
        escaped = html.escape(styled)
    return f"<b>{escaped}</b>"


def find_media_in_text_blob(blob: str) -> tuple[str, str]:
    if not blob:
        return "", ""
    decoded = html.unescape(blob).replace("\\/", "/")
    urls = re.findall(r'https?://[^\s"\'<>\\]+', decoded)

    for u in urls:
        clean_u = u.rstrip(").,;")
        low = clean_u.lower()
        if ".mp4" in low:
            return "video", clean_u

    for src in re.findall(r'<(?:video|source)[^>]+src=["\']([^"\']+)["\']', decoded, flags=re.I):
        u = src.strip()
        if ".mp4" in u.lower():
            return "video", u

    for u in urls:
        clean_u = u.rstrip(").,;")
        if ".m3u8" in clean_u.lower():
            print("FOUND HLS STREAM (NOT DIRECT MP4):", clean_u)

    for u in urls:
        clean_u = u.rstrip(").,;")
        low = clean_u.lower()
        if any(ext in low for ext in (".jpg", ".jpeg", ".png", ".webp")) or "pbs.twimg.com/media" in low:
            return "photo", clean_u

    for src in re.findall(r'<img[^>]+src=["\']([^"\']+)["\']', decoded, flags=re.I):
        u = src.strip()
        if u.startswith("http"):
            return "photo", u

    return "", ""


def extract_media_url(entry) -> tuple[str, str]:
    fallback_photo = ("", "")

    for link_obj in entry.get("links", []) or []:
        href = (link_obj.get("href") or "").strip()
        mime = (link_obj.get("type") or "").lower()
        if href:
            low = href.lower()
            if ".mp4" in low or "video/mp4" in mime:
                return "video", href
            if not fallback_photo[1] and (any(ext in low for ext in (".jpg", ".jpeg", ".png", ".webp")) or "image" in mime):
                fallback_photo = ("photo", href)

    for media_obj in entry.get("media_content", []) or []:
        url = (media_obj.get("url") or "").strip()
        mime = (media_obj.get("type") or "").lower()
        if url:
            if ".mp4" in url.lower() or "video/mp4" in mime:
                return "video", url
            if not fallback_photo[1]:
                fallback_photo = ("photo", url)

    blobs = [
        entry.get("summary", "") or "",
        entry.get("description", "") or "",
    ]
    for c in entry.get("content", []) or []:
        if isinstance(c, dict) and c.get("value"):
            blobs.append(c["value"])

    for blob in blobs:
        m_type, m_url = find_media_in_text_blob(blob)
        if m_type == "video":
            return m_type, m_url
        if m_type == "photo" and not fallback_photo[1]:
            fallback_photo = (m_type, m_url)

    entry_link = (entry.get("link") or "").strip()
    if entry_link.startswith("http"):
        try:
            r = requests.get(entry_link, timeout=12, headers={"User-Agent": "Mozilla/5.0"})
            if r.status_code == 200 and r.text:
                m_type, m_url = find_media_in_text_blob(r.text)
                if m_type == "video":
                    return m_type, m_url
                if m_type == "photo" and not fallback_photo[1]:
                    fallback_photo = (m_type, m_url)
        except Exception as e:
            print("ENTRY PAGE FETCH ERR:", e)

    return fallback_photo


def send_media_or_text(target, text: str, entry, track_history: bool = True):
    media_type, media_url = extract_media_url(entry)
    print("EXTRACTED MEDIA:", media_type, media_url)

    caption_html = format_news_html(text, 1024) if text else None
    msg_html = format_news_html(text, 4000) if text else ""

    sent = False
    if media_type and media_url:
        try:
            resp = requests.get(media_url, timeout=25, headers={"User-Agent": "Mozilla/5.0"})
            content_type = (resp.headers.get("Content-Type") or "").lower()
            print("MEDIA STATUS:", resp.status_code, "CT:", content_type, "BYTES:", len(resp.content))
            if resp.status_code == 200 and resp.content:
                is_vid = media_type == "video" and ("video" in content_type or media_url.lower().endswith(".mp4"))
                suffix = ".mp4" if is_vid else ".jpg"
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                    tmp.write(resp.content)
                    tmp_path = tmp.name

                try:
                    with open(tmp_path, "rb") as f:
                        if is_vid:
                            bot.send_video(target, f, caption=caption_html)
                        else:
                            bot.send_photo(target, f, caption=caption_html)
                    sent = True
                finally:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
        except Exception as e:
            print("MEDIA SEND ERR:", e)

    if not sent and msg_html:
        bot.send_message(target, msg_html, disable_web_page_preview=True)
        sent = True

    if sent and track_history:
        record_history(text, entry.get("link", ""))


def send_entry(entry):
    uid = (entry.get("id") or entry.get("link") or "").strip()
    if not uid:
        return False

    with lock:
        if uid in seen_ids:
            return False
        seen_ids.add(uid)

    text = clean_text(entry.get("title") or entry.get("summary") or "")
    target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
    send_media_or_text(target, text, entry, track_history=True)
    save_state()
    return True


def poll_once():
    new_count = 0
    for url in RSS_URLS:
        try:
            feed = feedparser.parse(url)
            entries = list(reversed(feed.entries[:5]))
            for entry in entries:
                if send_entry(entry):
                    new_count += 1
        except Exception as e:
            print("POLL ERR:", url, e)
    return new_count


def poll_loop(bootstrap_only_if_empty=True):
    load_state()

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
        save_state()

    while True:
        time.sleep(POLL_INTERVAL)
        poll_once()
def format_status_text() -> str:
    with lock:
        a_count = len(admin_ids)
        s_count = len(seen_ids)
        last_item = sent_history[-1] if sent_history else None
    last_str = f"[{last_item['time']}] {last_item['title']}" if last_item else "Henüz yok"
    return (
        "<b>Bot Durumu:</b>\n"
        f"• Tarama Aralığı: <code>{POLL_INTERVAL}s</code>\n"
        f"• Kaynak Sayısı: <code>{len(RSS_URLS)}</code>\n"
        f"• Admin Sayısı: <code>{a_count}</code>\n"
        f"• Görülen Kayıt: <code>{s_count}</code>\n"
        f"• Son Haber: {html.escape(last_str)}"
    )


def format_history_text() -> str:
    with lock:
        items = list(sent_history[-15:])
    if not items:
        return "Henüz kayıtlı gönderilmiş haber yok."
    lines = ["<b>Son Gönderilen Haberler:</b>"]
    for idx, item in enumerate(reversed(items), start=1):
        t = html.escape(item.get("time", ""))
        title = html.escape(item.get("title", ""))
        link = (item.get("link") or "").strip()
        if link.startswith("http"):
            lines.append(f"{idx}. [{t}] {title}\n{html.escape(link)}")
        else:
            lines.append(f"{idx}. [{t}] {title}")
    return "\n\n".join(lines)[:4000]


def format_admins_text() -> str:
    with lock:
        items = sorted(admin_ids)
    lines = ["<b>Kayıtlı Adminler:</b>"]
    for idx, aid in enumerate(items, start=1):
        tag = " (Ana)" if aid == OWNER_ID else ""
        lines.append(f"{idx}. <code>{html.escape(aid)}</code>{tag}")
    return "\n".join(lines)


def run_test_send() -> str:
    feed = feedparser.parse(RSS_URLS[0])
    if not feed.entries:
        return "Feed boş döndü."
    entry = feed.entries[0]
    text = clean_text(entry.get("title") or entry.get("summary") or "")
    target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
    send_media_or_text(target, text, entry, track_history=True)
    save_state()
    return "Test mesajı kanala gönderildi."


@app.route("/")
@app.route("/health")
def health():
    return "ok", 200


@bot.message_handler(commands=["start", "menu"])
def handle_menu(message):
    if not is_admin(message.from_user.id):
        return
    bot.reply_to(message, "<b>Komut Menüsü:</b>", reply_markup=build_main_menu())


@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id)
        return

    data = call.data or ""
    try:
        if data == "act_tara":
            added = poll_once()
            bot.answer_callback_query(call.id, "Tarama bitti.")
            bot.send_message(call.message.chat.id, f"Tarama tamamlandı. Yeni gönderilen haber: <b>{added}</b>", reply_markup=build_main_menu())
        elif data == "act_liste":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_history_text(), disable_web_page_preview=True, reply_markup=build_main_menu())
        elif data == "act_durum":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_status_text(), reply_markup=build_main_menu())
        elif data == "act_test":
            res = run_test_send()
            bot.answer_callback_query(call.id, "Test tamamlandı.")
            bot.send_message(call.message.chat.id, html.escape(res), reply_markup=build_main_menu())
        elif data == "act_adminler":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_admins_text(), reply_markup=build_main_menu())
        elif data == "act_gecmis_sil":
            with lock:
                sent_history.clear()
            save_state()
            bot.answer_callback_query(call.id, "Geçmiş silindi.")
            bot.send_message(call.message.chat.id, "Gönderilen haber geçmişi temizlendi.", reply_markup=build_main_menu())
        elif data == "help_admin_ekle":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, "Yeni admin eklemek için yaz:\n<code>/admin_ekle 123456789</code>")
        elif data == "help_admin_sil":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, "Admin silmek için yaz:\n<code>/admin_sil 123456789</code>")
        elif data == "help_duyuru":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, "Duyuru göndermek için yaz:\n<code>/duyuru Kanal duyuru metni</code>")
        else:
            bot.answer_callback_query(call.id)
    except Exception as e:
        bot.answer_callback_query(call.id, "Hata oluştu.")
        bot.send_message(call.message.chat.id, f"Hata: {html.escape(str(e))}")


@bot.message_handler(commands=["admin_ekle"])
def handle_admin_ekle(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        bot.reply_to(message, "Kullanım: <code>/admin_ekle 123456789</code>")
        return
    new_id = parts[1].strip()
    with lock:
        admin_ids.add(new_id)
    save_admins()
    bot.reply_to(message, f"Admin eklendi: <code>{new_id}</code>", reply_markup=build_main_menu())


@bot.message_handler(commands=["admin_sil"])
def handle_admin_sil(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        bot.reply_to(message, "Kullanım: <code>/admin_sil 123456789</code>")
        return
    target_id = parts[1].strip()
    if target_id == OWNER_ID:
        bot.reply_to(message, "Ana admin silinemez.")
        return
    with lock:
        admin_ids.discard(target_id)
    save_admins()
    bot.reply_to(message, f"Admin silindi: <code>{target_id}</code>", reply_markup=build_main_menu())


@bot.message_handler(commands=["adminler"])
def handle_adminler(message):
    if not is_admin(message.from_user.id):
        return
    bot.reply_to(message, format_admins_text(), reply_markup=build_main_menu())


@bot.message_handler(commands=["durum"])
def handle_durum(message):
    if not is_admin(message.from_user.id):
        return
    bot.reply_to(message, format_status_text(), reply_markup=build_main_menu())


@bot.message_handler(commands=["tara"])
def handle_tara(message):
    if not is_admin(message.from_user.id):
        return
    try:
        added = poll_once()
        bot.reply_to(message, f"Tarama tamamlandı. Yeni gönderilen haber: <b>{added}</b>", reply_markup=build_main_menu())
    except Exception as e:
        bot.reply_to(message, f"Tarama hatası: {e}")


@bot.message_handler(commands=["duyuru"])
def handle_duyuru(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/duyuru Kanal duyuru metni</code>")
        return
    duyuru_text = parts[1].strip()
    target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
    bot.send_message(target, format_news_html(duyuru_text, 4000), disable_web_page_preview=True)
    record_history(duyuru_text, "")
    save_state()
    bot.reply_to(message, "Duyuru kanala gönderildi.", reply_markup=build_main_menu())


@bot.message_handler(commands=["gecmis_sil"])
def handle_gecmis_sil(message):
    if not is_admin(message.from_user.id):
        return
    with lock:
        sent_history.clear()
    save_state()
    bot.reply_to(message, "Gönderilen haber geçmişi temizlendi.", reply_markup=build_main_menu())


@bot.message_handler(commands=["liste"])
def handle_liste(message):
    if not is_admin(message.from_user.id):
        return
    bot.reply_to(message, format_history_text(), disable_web_page_preview=True, reply_markup=build_main_menu())


@bot.message_handler(commands=["test"])
def handle_test(message):
    if not is_admin(message.from_user.id):
        return
    try:
        res = run_test_send()
        bot.reply_to(message, html.escape(res), reply_markup=build_main_menu())
    except Exception as e:
        bot.reply_to(message, f"Hata: {html.escape(str(e))}")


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
