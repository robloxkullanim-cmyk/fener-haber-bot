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
RSSHUB_BASE = os.environ.get("RSSHUB_BASE", "https://rsshub-fb-qiyr.onrender.com").strip().rstrip("/")

DEFAULT_RSS_URLS = [
    f"{RSSHUB_BASE}/twitter/user/Fenerbahce",
    f"{RSSHUB_BASE}/twitter/user/FenerAjansOrg",
]
RSS_URLS = list(DEFAULT_RSS_URLS)

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

SEEN_FILE = "seen_ids.json"
HISTORY_FILE = "sent_history.json"
ADMINS_FILE = "admins.json"
SOURCES_FILE = "rss_urls.json"

seen_ids = set()
sent_history = []
admin_ids = set()
lock = threading.Lock()
TR_TZ = timezone(timedelta(hours=3))


def is_admin(user_id) -> bool:
    if not user_id:
        return False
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
        InlineKeyboardButton("📋 Son 10 X (/x_son)", callback_data="act_x_son"),
        InlineKeyboardButton("🧪 Test Gönder (/test)", callback_data="act_test"),
    )
    kb.add(
        InlineKeyboardButton("📊 Durum (/durum)", callback_data="act_durum"),
        InlineKeyboardButton("📡 Kaynaklar (/kaynaklar)", callback_data="act_kaynaklar"),
    )
    kb.add(
        InlineKeyboardButton("➕ Kaynak Ekle (/kaynak_ekle)", callback_data="help_kaynak_ekle"),
        InlineKeyboardButton("➖ Kaynak Sil (/kaynak_sil)", callback_data="help_kaynak_sil"),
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
        InlineKeyboardButton("📢 Duyuru (/duyuru)", callback_data="help_duyuru"),
    )
    return kb


def normalize_source_url(raw_input: str) -> str:
    cleaned = (raw_input or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("http://") or cleaned.startswith("https://"):
        return cleaned
    handle = cleaned.lstrip("@").strip().strip("/")
    if not handle:
        return ""
    return f"{RSSHUB_BASE}/twitter/user/{handle}"


def load_sources():
    global RSS_URLS
    merged = list(DEFAULT_RSS_URLS)
    if os.path.exists(SOURCES_FILE):
        try:
            with open(SOURCES_FILE, "r", encoding="utf-8") as f:
                sdata = json.load(f)
                if isinstance(sdata, list):
                    for item in sdata:
                        norm = normalize_source_url(str(item))
                        if norm and norm not in merged:
                            merged.append(norm)
        except Exception as e:
            print("LOAD SOURCES ERR:", e)
    with lock:
        RSS_URLS = merged


def save_sources():
    try:
        with lock:
            items = list(RSS_URLS)
        with open(SOURCES_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception as e:
        print("SAVE SOURCES ERR:", e)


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

    load_sources()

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
    if not raw:
        return ""
    text = str(raw)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(?:p|div|li|tr|h[1-6])>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def get_entry_text(entry) -> str:
    if not entry:
        return ""
    for field in ("description", "summary", "title"):
        val = (entry.get(field) or "").strip()
        if val:
            cleaned = clean_text(val)
            if cleaned:
                return cleaned
    return ""


def format_bold_html(text: str, max_len: int) -> str:
    cleaned = (text or "").strip()
    if not cleaned or max_len <= len("<b></b>"):
        return ""
    allowed = max_len - len("<b></b>")
    escaped = html.escape(cleaned)
    while len(escaped) > allowed and len(cleaned) > 1:
        step = max(1, (len(escaped) - allowed) // 2)
        cleaned = cleaned[:-step].rstrip()
        escaped = html.escape(cleaned)
    if not cleaned:
        return ""
    return f"<b>{html.escape(cleaned)}</b>"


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

    caption_html = format_bold_html(text, 1024) if text else None
    msg_html = format_bold_html(text, 4000) if text else ""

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

    try:
        text = get_entry_text(entry)
        target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
        send_media_or_text(target, text, entry, track_history=True)
        save_state()
        return True
    except Exception as e:
        print("SEND ENTRY ERR:", uid, e)
        return False


def poll_once():
    new_count = 0
    with lock:
        current_urls = list(RSS_URLS)
    for url in current_urls:
        try:
            feed = feedparser.parse(url)
            entries = list(reversed((feed.entries or [])[:5]))
            for entry in entries:
                if send_entry(entry):
                    new_count += 1
        except Exception as e:
            print("POLL ERR:", url, e)
    return new_count


def poll_loop(bootstrap_only_if_empty=True):
    load_state()

    with lock:
        current_urls = list(RSS_URLS)

    if bootstrap_only_if_empty and not seen_ids:
        for url in current_urls:
            try:
                feed = feedparser.parse(url)
                for entry in (feed.entries or [])[:10]:
                    uid = (entry.get("id") or entry.get("link") or "").strip()
                    if uid:
                        with lock:
                            seen_ids.add(uid)
            except Exception as e:
                print("BOOTSTRAP ERR:", url, e)
        save_state()

    while True:
        try:
            time.sleep(POLL_INTERVAL)
            poll_once()
        except Exception as e:
            print("POLL LOOP ERR:", e)
            time.sleep(5)
def format_status_text() -> str:
    with lock:
        a_count = len(admin_ids)
        s_count = len(seen_ids)
        k_count = len(RSS_URLS)
        last_item = sent_history[-1] if sent_history else None
    last_str = f"[{last_item['time']}] {last_item['title']}" if last_item else "Henüz yok"
    return (
        "<b>Bot Durumu:</b>\n"
        f"• Tarama Aralığı: <code>{POLL_INTERVAL}s</code>\n"
        f"• Kaynak Sayısı: <code>{k_count}</code>\n"
        f"• Admin Sayısı: <code>{a_count}</code>\n"
        f"• Görülen Kayıt: <code>{s_count}</code>\n"
        f"• Son Haber: {html.escape(last_str)}"
    )


def format_sources_text() -> str:
    with lock:
        items = list(RSS_URLS)
    if not items:
        return "Kayıtlı kaynak bulunmuyor."
    lines = ["<b>Aktif Kaynaklar:</b>"]
    for idx, src in enumerate(items, start=1):
        lines.append(f"{idx}. <code>{html.escape(src)}</code>")
    return "\n".join(lines)[:4000]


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


def fetch_latest_x_entries(limit: int = 10):
    with lock:
        src_url = RSS_URLS[0] if RSS_URLS else DEFAULT_RSS_URLS[0]
    feed = feedparser.parse(src_url)
    return list((feed.entries or [])[:limit])


def format_latest_x_text(limit: int = 10) -> str:
    entries = fetch_latest_x_entries(limit)
    if not entries:
        return "X kaynağından kayıt alınamadı."
    lines = [f"<b>Son {len(entries)} X Haberi (Test İçin):</b>"]
    for idx, entry in enumerate(entries, start=1):
        raw_title = get_entry_text(entry)
        preview = " ".join(raw_title.split())[:85] or "(Medya / Başlıksız)"
        lines.append(f"<b>{idx}.</b> {html.escape(preview)}\nGönder: <code>/x_at {idx}</code>")
    return "\n\n".join(lines)[:4000]


def run_test_send() -> str:
    entries = fetch_latest_x_entries(1)
    if not entries:
        return "Feed boş döndü."
    entry = entries[0]
    text = get_entry_text(entry)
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
        elif data == "act_x_son":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_latest_x_text(10), disable_web_page_preview=True, reply_markup=build_main_menu())
        elif data == "act_durum":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_status_text(), reply_markup=build_main_menu())
        elif data == "act_test":
            res = run_test_send()
            bot.answer_callback_query(call.id, "Test tamamlandı.")
            bot.send_message(call.message.chat.id, html.escape(res), reply_markup=build_main_menu())
        elif data == "act_kaynaklar":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, format_sources_text(), disable_web_page_preview=True, reply_markup=build_main_menu())
        elif data == "help_kaynak_ekle":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, "Yeni X kaynağı eklemek için yaz:\n<code>/kaynak_ekle KullaniciAdi</code>")
        elif data == "help_kaynak_sil":
            bot.answer_callback_query(call.id)
            bot.send_message(call.message.chat.id, "Kaynak silmek için yaz:\n<code>/kaynak_sil KullaniciAdi</code>")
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


@bot.message_handler(commands=["x_son"])
def handle_x_son(message):
    if not is_admin(message.from_user.id):
        return
    try:
        bot.reply_to(
            message,
            format_latest_x_text(10),
            disable_web_page_preview=True,
            reply_markup=build_main_menu(),
        )
    except Exception as e:
        bot.reply_to(message, f"Liste hatası: {html.escape(str(e))}")


@bot.message_handler(commands=["x_at"])
def handle_x_at(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip().isdigit():
        bot.reply_to(message, "Kullanım: <code>/x_at 1</code> (1-10 arası numara gir)")
        return
    num = int(parts[1].strip())
    entries = fetch_latest_x_entries(10)
    if not entries or num < 1 or num > len(entries):
        bot.reply_to(message, f"1 ile {max(1, len(entries))} arasında bir numara gir.")
        return
    try:
        entry = entries[num - 1]
        text = get_entry_text(entry)
        target = int(CHANNEL_ID) if CHANNEL_ID.lstrip("-").isdigit() else CHANNEL_ID
        send_media_or_text(target, text, entry, track_history=False)
        bot.reply_to(message, f"<b>{num}.</b> haber test olarak kanala gönderildi.", reply_markup=build_main_menu())
    except Exception as e:
        bot.reply_to(message, f"Gönderim hatası: {html.escape(str(e))}")


@bot.message_handler(commands=["kaynak_ekle"])
def handle_kaynak_ekle(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/kaynak_ekle KullaniciAdi</code>")
        return
    new_url = normalize_source_url(parts[1])
    if not new_url:
        bot.reply_to(message, "Geçerli bir kullanıcı adı veya bağlantı gir.")
        return
    with lock:
        if new_url in RSS_URLS:
            bot.reply_to(message, "Bu kaynak zaten listede ekli.", reply_markup=build_main_menu())
            return
        RSS_URLS.append(new_url)
    save_sources()
    bot.reply_to(message, f"Kaynak eklendi:\n<code>{html.escape(new_url)}</code>", reply_markup=build_main_menu())


@bot.message_handler(commands=["kaynak_sil"])
def handle_kaynak_sil(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/kaynak_sil KullaniciAdi</code>")
        return
    target_url = normalize_source_url(parts[1])
    raw_query = parts[1].strip().lstrip("@").lower()
    removed = None
    with lock:
        for u in list(RSS_URLS):
            if u == target_url or u.lower().endswith(f"/{raw_query}"):
                RSS_URLS.remove(u)
                removed = u
                break
    if removed:
        save_sources()
        bot.reply_to(message, f"Kaynak silindi:\n<code>{html.escape(removed)}</code>", reply_markup=build_main_menu())
    else:
        bot.reply_to(message, "Eşleşen kaynak bulunamadı.", reply_markup=build_main_menu())


@bot.message_handler(commands=["kaynaklar"])
def handle_kaynaklar(message):
    if not is_admin(message.from_user.id):
        return
    bot.reply_to(message, format_sources_text(), disable_web_page_preview=True, reply_markup=build_main_menu())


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
    bot.send_message(target, format_bold_html(duyuru_text, 4000), disable_web_page_preview=True)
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
