import os
import re
import time
import json
import html
import uuid
import hashlib
import tempfile
import threading
from datetime import datetime, timezone, timedelta
import requests
import feedparser
import telebot
from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
from flask import Flask

BOT_TOKEN = os.environ["BOT_TOKEN"].strip()
CHANNEL_ID = os.environ.get("CHANNEL_ID", "").strip()
DEFAULT_ADMINS = {"8169536869", "6792318501"}
OWNER_ID = os.environ.get("ADMIN_ID", "8169536869").strip()
POLL_INTERVAL = int(os.environ.get("POLL_INTERVAL", "120"))
RSSHUB_BASE = os.environ.get("RSSHUB_BASE", "https://rsshub-fb-qiyr.onrender.com").strip().rstrip("/")

DEFAULT_RSS_URLS = [
    f"{RSSHUB_BASE}/twitter/user/Fenerbahce",
    f"{RSSHUB_BASE}/twitter/user/FenerAjansOrg",
]
RSS_URLS = list(DEFAULT_RSS_URLS)
CHANNELS = []
CHANNEL_SOURCES = {}

bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")
app = Flask(__name__)

SEEN_FILE = "seen_ids.json"
HISTORY_FILE = "sent_history.json"
ADMINS_FILE = "admins.json"
SOURCES_FILE = "rss_urls.json"
CHANNELS_FILE = "channels.json"
CHANNEL_SOURCES_FILE = "channel_sources.json"

seen_ids = set()
recent_text_hashes = []
sent_history = []
admin_ids = set()
pending_actions = {}
news_cache = {}
lock = threading.Lock()
TR_TZ = timezone(timedelta(hours=3))


def is_admin(user_id) -> bool:
    if not user_id:
        return False
    uid = str(user_id).strip()
    with lock:
        return uid in DEFAULT_ADMINS or uid == OWNER_ID or uid in admin_ids


def parse_target_id(raw_id: str):
    s = (raw_id or "").strip()
    if not s:
        return None
    if s.lstrip("-").isdigit():
        return int(s)
    return s


def source_label(url: str) -> str:
    clean = (url or "").strip().rstrip("/")
    m = re.search(r"/twitter/user/([^/?#]+)", clean, flags=re.I)
    if m:
        return f"@{m.group(1)}"
    return clean.split("/")[-1] or clean


def normalize_source_url(raw_input: str) -> str:
    cleaned = (raw_input or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("http://") or cleaned.startswith("https://"):
        return cleaned.rstrip("/")
    if cleaned.startswith("/"):
        return f"{RSSHUB_BASE}{cleaned}".rstrip("/")
    handle = cleaned.lstrip("@").strip().strip("/")
    if not handle:
        return ""
    return f"{RSSHUB_BASE}/twitter/user/{handle}"


def normalize_channel_id(raw_input: str) -> str:
    s = (raw_input or "").strip()
    if not s:
        return ""
    if s.startswith("https://t.me/"):
        slug = s.split("https://t.me/", 1)[1].split("/", 1)[0].strip()
        return f"@{slug}" if slug else ""
    if s.lstrip("-").isdigit():
        return s
    if not s.startswith("@"):
        s = "@" + s
    return s
def build_main_menu() -> InlineKeyboardMarkup:
    kb = InlineKeyboardMarkup(row_width=2)
    kb.add(
        InlineKeyboardButton("🔄 Şimdi Tara (/tara)", callback_data="act_tara"),
        InlineKeyboardButton("📰 Son Haberler (/liste)", callback_data="act_liste"),
    )
    kb.add(
        InlineKeyboardButton("📋 Son X Haberleri (/x_son)", callback_data="act_x_son"),
        InlineKeyboardButton("🧪 Test Gönder (/test)", callback_data="act_test"),
    )
    kb.add(
        InlineKeyboardButton("📊 Durum (/durum)", callback_data="act_durum"),
        InlineKeyboardButton("📡 Kaynaklar (/kaynaklar)", callback_data="act_kaynaklar"),
    )
    kb.add(
        InlineKeyboardButton("➕ Kaynak Ekle", callback_data="help_kaynak_ekle"),
        InlineKeyboardButton("➖ Kaynak Sil", callback_data="help_kaynak_sil"),
    )
    kb.add(
        InlineKeyboardButton("📺 Kanallar (/kanallar)", callback_data="act_kanallar"),
        InlineKeyboardButton("➕ Kanal Ekle", callback_data="help_kanal_ekle"),
    )
    kb.add(
        InlineKeyboardButton("➖ Kanal Sil", callback_data="help_kanal_sil"),
        InlineKeyboardButton("👥 Adminler (/adminler)", callback_data="act_adminler"),
    )
    kb.add(
        InlineKeyboardButton("➕ Admin Ekle", callback_data="help_admin_ekle"),
        InlineKeyboardButton("➖ Admin Sil", callback_data="help_admin_sil"),
    )
    kb.add(
        InlineKeyboardButton("🗑️ Geçmişi Sil", callback_data="act_gecmis_sil"),
        InlineKeyboardButton("📢 Duyuru (/duyuru)", callback_data="help_duyuru"),
    )
    return kb


def sync_channel_sources_locked():
    global CHANNEL_SOURCES
    updated = {}
    for idx, ch in enumerate(CHANNELS):
        existing = CHANNEL_SOURCES.get(ch)
        if isinstance(existing, list):
            cleaned = []
            for u in existing:
                nu = normalize_source_url(str(u))
                if nu and nu not in cleaned:
                    cleaned.append(nu)
            updated[ch] = cleaned
        else:
            updated[ch] = list(RSS_URLS) if idx == 0 else []
    CHANNEL_SOURCES = updated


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
        sync_channel_sources_locked()


def save_sources():
    try:
        with lock:
            items = list(RSS_URLS)
        with open(SOURCES_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception as e:
        print("SAVE SOURCES ERR:", e)


def save_channel_sources():
    try:
        with lock:
            mapping = {k: list(v) for k, v in CHANNEL_SOURCES.items()}
        with open(CHANNEL_SOURCES_FILE, "w", encoding="utf-8") as f:
            json.dump(mapping, f, ensure_ascii=False)
    except Exception as e:
        print("SAVE CHANNEL SOURCES ERR:", e)


def load_channels():
    global CHANNELS, CHANNEL_SOURCES
    merged = []
    if CHANNEL_ID:
        c0 = normalize_channel_id(CHANNEL_ID)
        if c0:
            merged.append(c0)
    if os.path.exists(CHANNELS_FILE):
        try:
            with open(CHANNELS_FILE, "r", encoding="utf-8") as f:
                cdata = json.load(f)
                if isinstance(cdata, list):
                    for item in cdata:
                        nc = normalize_channel_id(str(item))
                        if nc and nc not in merged:
                            merged.append(nc)
        except Exception as e:
            print("LOAD CHANNELS ERR:", e)

    loaded_map = {}
    if os.path.exists(CHANNEL_SOURCES_FILE):
        try:
            with open(CHANNEL_SOURCES_FILE, "r", encoding="utf-8") as f:
                mdata = json.load(f)
                if isinstance(mdata, dict):
                    for k, v in mdata.items():
                        nk = normalize_channel_id(str(k))
                        if nk and isinstance(v, list):
                            loaded_map[nk] = [
                                normalize_source_url(str(u))
                                for u in v
                                if normalize_source_url(str(u))
                            ]
        except Exception as e:
            print("LOAD CHANNEL SOURCES ERR:", e)

    with lock:
        CHANNELS = merged
        CHANNEL_SOURCES = loaded_map
        sync_channel_sources_locked()


def load_state():
    global seen_ids, sent_history, admin_ids

    with lock:
        admin_ids = set(DEFAULT_ADMINS)
        if OWNER_ID:
            admin_ids.add(OWNER_ID)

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
    load_channels()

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
            merged = sorted(admin_ids | DEFAULT_ADMINS)
        with open(ADMINS_FILE, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False)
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


def record_history(text: str, link: str = "", channel: str = ""):
    now_str = datetime.now(TR_TZ).strftime("%H:%M")
    clean_preview = " ".join((text or "").split())[:90]
    with lock:
        sent_history.append({
            "time": now_str,
            "title": clean_preview or "(Medya / Başlıksız)",
            "link": (link or "").strip(),
            "channel": (channel or "").strip(),
        })
        if len(sent_history) > 50:
            del sent_history[:-50]
def is_retweet_entry(entry) -> bool:
    if not entry:
        return False
    title = (entry.get("title") or "").strip()
    desc = (entry.get("description") or entry.get("summary") or "").strip()
    if re.match(r"^(?:RT\s+@|Retweeted\b|Yeniden gönderdi\b)", title, flags=re.I):
        return True
    if re.match(r"^(?:RT\s+@|Retweeted\b|Yeniden gönderdi\b)", desc, flags=re.I):
        return True
    if "retweet" in desc.lower() and ("rsshub-quote" in desc.lower() or "rt @" in desc.lower()):
        return True
    return False


def strip_quote_blocks_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    cleaned = str(raw_html)
    # RSSHub alıntı/yanıt kutularını çıkar
    cleaned = re.sub(
        r'<(?:div|blockquote)[^>]*class=["\'][^"\']*(?:quote|reply|retweet)[^"\']*["\'][^>]*>.*?</(?:div|blockquote)>',
        "",
        cleaned,
        flags=re.I | re.S,
    )
    cleaned = re.sub(r"<blockquote[^>]*>.*?</blockquote>", "", cleaned, flags=re.I | re.S)
    return cleaned


def strip_metadata_and_links(text: str) -> str:
    if not text:
        return ""
    lines = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            lines.append("")
            continue
        if re.match(r"^(?:link|kaynak|url|alıntı|quote)\s*:\s*", s, flags=re.I):
            continue
        s = re.sub(r"^(?:@[\w_]+|[^:\n]{2,40}?)\s*[:：]\s*(?=https?://)", "", s)
        s = re.sub(r"\s*https?://\S+", "", s)
        s = re.sub(r"(?<!\w)@[\w_]{1,20}", "", s)
        s = re.sub(r"[ \t]{2,}", " ", s).strip()
        if s:
            lines.append(s)

    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def clean_text(raw: str) -> str:
    if not raw:
        return ""
    text = strip_quote_blocks_html(raw)
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</(?:p|div|li|tr|h[1-6])>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"\r\n?", "\n", text)

    # Eğer mesajda alıntılanan eski metin satır/blok halinde kalmışsa son kısmı önceliklendir
    parts = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    if len(parts) >= 2 and len(parts[-1]) >= 25:
        first_norm = re.sub(r"\W+", "", parts[0].lower())
        last_norm = re.sub(r"\W+", "", parts[-1].lower())
        if first_norm and first_norm in last_norm:
            text = parts[-1]

    text = strip_metadata_and_links(text)
    return text.strip()


def text_fingerprint(text: str) -> str:
    norm = re.sub(r"[^\w\s]", "", (text or "").lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def is_duplicate_content(text: str, channel: str) -> bool:
    fp = text_fingerprint(text)
    if not fp:
        return False
    key = f"{channel}:{fp}"
    with lock:
        if key in recent_text_hashes:
            return True
        recent_text_hashes.append(key)
        if len(recent_text_hashes) > 250:
            del recent_text_hashes[:-250]
    return False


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

    return fallback_photo


def send_media_or_text(target, text: str, entry, track_history: bool = True, channel_label: str = ""):
    media_type, media_url = extract_media_url(entry)
    caption_html = format_bold_html(text, 1024) if text else None
    msg_html = format_bold_html(text, 4000) if text else ""

    sent = False
    if media_type and media_url:
        try:
            resp = requests.get(media_url, timeout=25, headers={"User-Agent": "Mozilla/5.0"})
            content_type = (resp.headers.get("Content-Type") or "").lower()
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
        record_history(text, "", channel_label)


def send_entry_for_source_channels(entry, source_url: str):
    if is_retweet_entry(entry):
        return False

    uid = (entry.get("id") or entry.get("link") or "").strip()
    if not uid:
        return False

    with lock:
        seen_key = f"{source_url}::{uid}"
        if seen_key in seen_ids:
            return False
        target_channels = [
            ch for ch in CHANNELS
            if source_url in CHANNEL_SOURCES.get(ch, [])
        ]

    if not target_channels:
        return False

    text = get_entry_text(entry)
    if not text:
        return False

    any_sent = False
    for ch in target_channels:
        if is_duplicate_content(text, ch):
            continue
        target = parse_target_id(ch)
        if target is None:
            continue
        try:
            send_media_or_text(target, text, entry, track_history=True, channel_label=ch)
            any_sent = True
        except Exception as e:
            print("SEND ENTRY ERR:", ch, uid, e)

    if any_sent:
        with lock:
            seen_ids.add(seen_key)
        save_state()
    return any_sent


def poll_once():
    new_count = 0
    with lock:
        source_to_channels = {}
        for ch in CHANNELS:
            for u in CHANNEL_SOURCES.get(ch, []):
                source_to_channels.setdefault(u, []).append(ch)
        current_urls = list(source_to_channels.keys())

    for url in current_urls:
        try:
            feed = feedparser.parse(url)
            entries = [e for e in (feed.entries or [])[:8] if not is_retweet_entry(e)]
            for entry in reversed(entries[:5]):
                if send_entry_for_source_channels(entry, url):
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
                            seen_ids.add(f"{url}::{uid}")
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
        a_count = len(admin_ids | DEFAULT_ADMINS)
        s_count = len(seen_ids)
        k_count = len(RSS_URLS)
        c_count = len(CHANNELS)
        last_item = sent_history[-1] if sent_history else None
    last_str = f"[{last_item['time']}] {last_item['title']}" if last_item else "Henüz yok"
    return (
        "<b>Bot Durumu:</b>\n"
        f"• Tarama Aralığı: <code>{POLL_INTERVAL}s</code>\n"
        f"• Kaynak Sayısı: <code>{k_count}</code>\n"
        f"• Kanal Sayısı: <code>{c_count}</code>\n"
        f"• Admin Sayısı: <code>{a_count}</code>\n"
        f"• Görülen Kayıt: <code>{s_count}</code>\n"
        f"• Son Haber: {html.escape(last_str)}"
    )


def format_sources_text() -> str:
    with lock:
        items = list(RSS_URLS)
        ch_map = {k: list(v) for k, v in CHANNEL_SOURCES.items()}
    if not items:
        return "Kayıtlı kaynak bulunmuyor."
    lines = ["<b>Aktif Kaynaklar ve Bağlı Kanallar:</b>"]
    for idx, src in enumerate(items, start=1):
        linked_chs = [ch for ch, srcs in ch_map.items() if src in srcs]
        ch_info = ", ".join(linked_chs) if linked_chs else "Bağlı kanal yok"
        lines.append(f"{idx}. <b>{html.escape(source_label(src))}</b> → <code>{html.escape(ch_info)}</code>")
    return "\n".join(lines)[:4000]


def format_channels_text() -> str:
    with lock:
        items = list(CHANNELS)
        ch_map = {k: list(v) for k, v in CHANNEL_SOURCES.items()}
    if not items:
        return "Kayıtlı hedef kanal bulunmuyor. <code>/kanal_ekle @kanaladi</code> ile ekleyebilirsin."
    lines = ["<b>Kanallar ve Ayrı Kaynakları:</b>"]
    for idx, ch in enumerate(items, start=1):
        role_tag = " [Ana Kanal]" if idx == 1 else f" [{idx}. Kanal]"
        s_list = [source_label(u) for u in ch_map.get(ch, [])]
        s_txt = ", ".join(s_list) if s_list else "Kaynak atanmamış"
        lines.append(f"{idx}. <code>{html.escape(ch)}</code>{role_tag}\n   Kaynaklar: <b>{html.escape(s_txt)}</b>")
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
        ch = html.escape(item.get("channel", ""))
        ch_tag = f" [{ch}]" if ch else ""
        lines.append(f"{idx}. [{t}]{ch_tag} {title}")
    return "\n\n".join(lines)[:4000]


def format_admins_text() -> str:
    with lock:
        items = sorted(admin_ids | DEFAULT_ADMINS)
    lines = ["<b>Kayıtlı Adminler:</b>"]
    for idx, aid in enumerate(items, start=1):
        tag = " (Sabit)" if aid in DEFAULT_ADMINS else (" (Ana)" if aid == OWNER_ID else "")
        lines.append(f"{idx}. <code>{html.escape(aid)}</code>{tag}")
    return "\n".join(lines)


def fetch_latest_entries_for_source(src_url: str):
    feed = feedparser.parse(src_url)
    filtered = []
    for entry in (feed.entries or []):
        if is_retweet_entry(entry):
            continue
        txt = get_entry_text(entry)
        if not txt:
            continue
        filtered.append((entry, txt))
    return filtered


def send_source_selector(chat_id: int, mode: str):
    with lock:
        urls = list(RSS_URLS)
    if not urls:
        bot.send_message(chat_id, "Kayıtlı kaynak bulunmuyor.", reply_markup=build_main_menu())
        return
    kb = InlineKeyboardMarkup(row_width=1)
    for idx, u in enumerate(urls):
        kb.add(InlineKeyboardButton(f"📡 {source_label(u)}", callback_data=f"srcpick:{mode}:{idx}"))
    title = "Hangi kaynaktan haberleri listelemek istersin?" if mode == "list" else "Test için hangi kaynağı seçmek istersin?"
    bot.send_message(chat_id, f"<b>{title}</b>", reply_markup=kb)


def send_news_list_for_source(chat_id: int, src_idx: int):
    with lock:
        urls = list(RSS_URLS)
    if src_idx < 0 or src_idx >= len(urls):
        bot.send_message(chat_id, "Kaynak bulunamadı.", reply_markup=build_main_menu())
        return

    src_url = urls[src_idx]
    lbl = source_label(src_url)
    items = fetch_latest_entries_for_source(src_url)
    if not items:
        bot.send_message(chat_id, f"<b>{html.escape(lbl)}</b> kaynağından gönderilebilir haber bulunamadı.", reply_markup=build_main_menu())
        return

    bot.send_message(chat_id, f"<b>{html.escape(lbl)} — Son Haberler ({len(items)} adet):</b>")
    for idx, (entry, txt) in enumerate(items, start=1):
        item_key = uuid.uuid4().hex[:10]
        with lock:
            news_cache[item_key] = {"entry": entry, "text": txt, "source_url": src_url, "source": lbl}
            if len(news_cache) > 200:
                oldest_keys = list(news_cache.keys())[:-120]
                for k in oldest_keys:
                    news_cache.pop(k, None)

        preview = " ".join(txt.split())[:260]
        kb = InlineKeyboardMarkup()
        kb.add(InlineKeyboardButton("📤 Gönder", callback_data=f"sendpick:{item_key}"))
        bot.send_message(
            chat_id,
            f"<b>{idx}.</b> {html.escape(preview)}",
            disable_web_page_preview=True,
            reply_markup=kb,
        )


def send_channel_selector_for_item(chat_id: int, item_key: str, is_test: bool = False):
    with lock:
        cached = news_cache.get(item_key)
        channels_snapshot = list(CHANNELS)

    if not cached:
        bot.send_message(chat_id, "Haber kaydı zaman aşımına uğradı, listeyi yeniden aç.", reply_markup=build_main_menu())
        return

    if not channels_snapshot:
        bot.send_message(chat_id, "Kayıtlı kanal yok. Önce <code>/kanal_ekle @kanaladi</code> ile kanal ekle.", reply_markup=build_main_menu())
        return

    kb = InlineKeyboardMarkup(row_width=1)
    for c_idx, ch in enumerate(channels_snapshot):
        kb.add(InlineKeyboardButton(f"📺 {ch}", callback_data=f"chsend:{item_key}:{c_idx}"))

    header = "Test mesajı hangi kanala gönderilsin?" if is_test else "Bu haber hangi kanala gönderilsin?"
    bot.send_message(chat_id, f"<b>{header}</b>", reply_markup=kb)


def start_test_flow(chat_id: int):
    send_source_selector(chat_id, mode="test")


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
    chat_id = call.message.chat.id
    try:
        if data == "act_tara":
            added = poll_once()
            bot.answer_callback_query(call.id, "Tarama bitti.")
            bot.send_message(chat_id, f"Tarama tamamlandı. Yeni gönderilen haber: <b>{added}</b>", reply_markup=build_main_menu())

        elif data == "act_liste":
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, format_history_text(), disable_web_page_preview=True, reply_markup=build_main_menu())

        elif data == "act_x_son":
            bot.answer_callback_query(call.id)
            send_source_selector(chat_id, mode="list")

        elif data == "act_durum":
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, format_status_text(), reply_markup=build_main_menu())

        elif data == "act_test":
            bot.answer_callback_query(call.id)
            start_test_flow(chat_id)

        elif data == "act_kaynaklar":
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, format_sources_text(), disable_web_page_preview=True, reply_markup=build_main_menu())

        elif data == "act_kanallar":
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, format_channels_text(), reply_markup=build_main_menu())

        elif data == "help_kaynak_ekle":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "add_source"
            bot.send_message(chat_id, "Yeni X kullanıcı adını ve kanalını yaz (örnek: <code>Fenerbahce @kanal2</code>):")

        elif data == "help_kaynak_sil":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "del_source"
            bot.send_message(chat_id, "Silinecek X kullanıcı adını ve kanalını yaz (örnek: <code>Fenerbahce @kanal2</code>):")

        elif data == "help_kanal_ekle":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "add_channel"
            bot.send_message(chat_id, "Eklenecek kanalın <code>@kullaniciadi</code> veya sayısal ID değerini yaz (örnek: <code>-1001234567890</code>):")

        elif data == "help_kanal_sil":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "del_channel"
            bot.send_message(chat_id, "Silinecek kanalın <code>@kullaniciadi</code> veya sayısal ID değerini yaz:")

        elif data == "act_adminler":
            bot.answer_callback_query(call.id)
            bot.send_message(chat_id, format_admins_text(), reply_markup=build_main_menu())

        elif data == "act_gecmis_sil":
            with lock:
                sent_history.clear()
                recent_text_hashes.clear()
            save_state()
            bot.answer_callback_query(call.id, "Geçmiş silindi.")
            bot.send_message(chat_id, "Gönderilen haber geçmişi temizlendi.", reply_markup=build_main_menu())

        elif data == "help_admin_ekle":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "add_admin"
            bot.send_message(chat_id, "Eklenecek adminin sayısal Telegram ID'sini yaz:")

        elif data == "help_admin_sil":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "del_admin"
            bot.send_message(chat_id, "Silinecek adminin sayısal Telegram ID'sini yaz:")

        elif data == "help_duyuru":
            bot.answer_callback_query(call.id)
            with lock:
                pending_actions[str(call.from_user.id)] = "announce"
            bot.send_message(chat_id, "Tüm kanallara gönderilecek duyuru metnini yaz:")

        elif data.startswith("srcpick:"):
            bot.answer_callback_query(call.id)
            _, mode, idx_str = data.split(":", 2)
            idx = int(idx_str)
            if mode == "list":
                send_news_list_for_source(chat_id, idx)
            elif mode == "test":
                with lock:
                    urls = list(RSS_URLS)
                if idx < 0 or idx >= len(urls):
                    bot.send_message(chat_id, "Kaynak bulunamadı.", reply_markup=build_main_menu())
                    return
                items = fetch_latest_entries_for_source(urls[idx])
                if not items:
                    bot.send_message(chat_id, "Bu kaynaktan test edilecek haber bulunamadı.", reply_markup=build_main_menu())
                    return
                entry, txt = items[0]
                item_key = uuid.uuid4().hex[:10]
                with lock:
                    news_cache[item_key] = {"entry": entry, "text": txt, "source_url": urls[idx], "source": source_label(urls[idx])}
                send_channel_selector_for_item(chat_id, item_key, is_test=True)

        elif data.startswith("sendpick:"):
            bot.answer_callback_query(call.id)
            _, item_key = data.split(":", 1)
            send_channel_selector_for_item(chat_id, item_key, is_test=False)

        elif data.startswith("chsend:"):
            _, item_key, ch_idx_str = data.split(":", 2)
            ch_idx = int(ch_idx_str)
            with lock:
                cached = news_cache.get(item_key)
                channels_snapshot = list(CHANNELS)

            if not cached:
                bot.answer_callback_query(call.id, "Haber bulunamadı.")
                bot.send_message(chat_id, "Haber kaydı bulunamadı, listeyi yeniden aç.", reply_markup=build_main_menu())
                return
            if ch_idx < 0 or ch_idx >= len(channels_snapshot):
                bot.answer_callback_query(call.id, "Kanal bulunamadı.")
                return

            ch_str = channels_snapshot[ch_idx]
            target = parse_target_id(ch_str)
            send_media_or_text(target, cached["text"], cached["entry"], track_history=True, channel_label=ch_str)
            save_state()
            bot.answer_callback_query(call.id, "Gönderildi.")
            bot.send_message(chat_id, f"Haber <code>{html.escape(ch_str)}</code> kanalına gönderildi.", reply_markup=build_main_menu())

        else:
            bot.answer_callback_query(call.id)
    except Exception as e:
        bot.answer_callback_query(call.id, "Hata oluştu.")
        bot.send_message(chat_id, f"Hata: {html.escape(str(e))}")
def apply_add_source(raw_text: str) -> str:
    parts = raw_text.strip().split()
    if not parts:
        return "Geçerli bir kaynak girilmedi."
    src_url = normalize_source_url(parts[0])
    if not src_url:
        return "Geçerli bir kullanıcı adı veya bağlantı gir."

    specific_ch = normalize_channel_id(parts[1]) if len(parts) > 1 else ""
    with lock:
        if src_url not in RSS_URLS:
            RSS_URLS.append(src_url)
        sync_channel_sources_locked()
        if specific_ch:
            if specific_ch not in CHANNELS:
                CHANNELS.append(specific_ch)
                sync_channel_sources_locked()
                CHANNEL_SOURCES[specific_ch] = []
            if src_url not in CHANNEL_SOURCES[specific_ch]:
                CHANNEL_SOURCES[specific_ch].append(src_url)
            msg = f"Kaynak yalnızca <code>{html.escape(specific_ch)}</code> kanalına eklendi:\n<code>{html.escape(src_url)}</code>"
        else:
            if CHANNELS:
                first_ch = CHANNELS[0]
                if src_url not in CHANNEL_SOURCES.get(first_ch, []):
                    CHANNEL_SOURCES.setdefault(first_ch, []).append(src_url)
                msg = f"Kaynak ana kanal (<code>{html.escape(first_ch)}</code>) listesine eklendi:\n<code>{html.escape(src_url)}</code>"
            else:
                msg = f"Kaynak havuza eklendi:\n<code>{html.escape(src_url)}</code>"
    save_sources()
    save_channel_sources()
    return msg


def apply_del_source(raw_text: str) -> str:
    parts = raw_text.strip().split()
    if not parts:
        return "Geçerli bir kaynak girilmedi."
    target_url = normalize_source_url(parts[0])
    raw_query = parts[0].strip().lstrip("@").lower()
    specific_ch = normalize_channel_id(parts[1]) if len(parts) > 1 else ""

    removed_url = None
    with lock:
        for u in list(RSS_URLS):
            if u == target_url or u.lower().endswith(f"/{raw_query}"):
                removed_url = u
                break
        if not removed_url:
            return "Eşleşen kaynak bulunamadı."

        if specific_ch:
            for ch, s_list in list(CHANNEL_SOURCES.items()):
                if ch.lower() == specific_ch.lower() and removed_url in s_list:
                    s_list.remove(removed_url)
            msg = f"Kaynak <code>{html.escape(specific_ch)}</code> kanalından kaldırıldı:\n<code>{html.escape(removed_url)}</code>"
        else:
            RSS_URLS.remove(removed_url)
            for s_list in CHANNEL_SOURCES.values():
                if removed_url in s_list:
                    s_list.remove(removed_url)
            msg = f"Kaynak silindi:\n<code>{html.escape(removed_url)}</code>"

    save_sources()
    save_channel_sources()
    return msg


@bot.message_handler(commands=["x_son"])
def handle_x_son(message):
    if not is_admin(message.from_user.id):
        return
    send_source_selector(message.chat.id, mode="list")


@bot.message_handler(commands=["kanal_ekle"])
def handle_kanal_ekle(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/kanal_ekle @kanaladi</code> veya <code>/kanal_ekle -1001234567890</code>")
        return
    ch = normalize_channel_id(parts[1])
    if not ch:
        bot.reply_to(message, "Geçerli bir kanal adı veya ID gir.")
        return
    with lock:
        if ch in CHANNELS:
            bot.reply_to(message, "Bu kanal zaten listede ekli.", reply_markup=build_main_menu())
            return
        CHANNELS.append(ch)
        CHANNEL_SOURCES[ch] = []
    save_channels()
    bot.reply_to(message, f"Kanal eklendi: <code>{html.escape(ch)}</code>\nKendi kaynağını eklemek için: <code>/kaynak_ekle KullaniciAdi {html.escape(ch)}</code>", reply_markup=build_main_menu())


@bot.message_handler(commands=["kanal_sil"])
def handle_kanal_sil(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/kanal_sil @kanaladi</code> veya <code>/kanal_sil -1001234567890</code>")
        return
    target = normalize_channel_id(parts[1]).lower()
    raw_q = parts[1].strip().lstrip("@").lower()
    removed = None
    with lock:
        for c in list(CHANNELS):
            if c.lower() == target or c.lstrip("@").lower() == raw_q:
                CHANNELS.remove(c)
                CHANNEL_SOURCES.pop(c, None)
                removed = c
                break
    if removed:
        save_channels()
        bot.reply_to(message, f"Kanal silindi: <code>{html.escape(removed)}</code>", reply_markup=build_main_menu())
    else:
        bot.reply_to(message, "Eşleşen kanal bulunamadı.", reply_markup=build_main_menu())


@bot.message_handler(commands=["kanallar"])
def handle_kanallar(message):
    if not is_admin(message.from_user.id):
        return
    bot.reply_to(message, format_channels_text(), reply_markup=build_main_menu())


@bot.message_handler(commands=["kaynak_ekle"])
def handle_kaynak_ekle(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/kaynak_ekle KullaniciAdi [@kanal]</code>")
        return
    msg = apply_add_source(parts[1])
    bot.reply_to(message, msg, reply_markup=build_main_menu())


@bot.message_handler(commands=["kaynak_sil"])
def handle_kaynak_sil(message):
    if not is_admin(message.from_user.id):
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        bot.reply_to(message, "Kullanım: <code>/kaynak_sil KullaniciAdi [@kanal]</code>")
        return
    msg = apply_del_source(parts[1])
    bot.reply_to(message, msg, reply_markup=build_main_menu())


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
        admin_ids.update(DEFAULT_ADMINS)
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
    if target_id in DEFAULT_ADMINS:
        bot.reply_to(message, "Bu sabit adminler silinemez.")
        return
    with lock:
        admin_ids.discard(target_id)
        admin_ids.update(DEFAULT_ADMINS)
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
    duyuru_text = strip_metadata_and_links(parts[1].strip())
    with lock:
        channels_snapshot = list(CHANNELS)
    for ch in channels_snapshot:
        target = parse_target_id(ch)
        if target is not None:
            bot.send_message(target, format_bold_html(duyuru_text, 4000), disable_web_page_preview=True)
            record_history(duyuru_text, "", ch)
    save_state()
    bot.reply_to(message, "Duyuru kanallara gönderildi.", reply_markup=build_main_menu())


@bot.message_handler(commands=["gecmis_sil"])
def handle_gecmis_sil(message):
    if not is_admin(message.from_user.id):
        return
    with lock:
        sent_history.clear()
        recent_text_hashes.clear()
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
    start_test_flow(message.chat.id)


@bot.message_handler(func=lambda m: True, content_types=["text"])
def handle_pending_text(message):
    if not is_admin(message.from_user.id):
        return
    uid = str(message.from_user.id)
    with lock:
        action = pending_actions.pop(uid, None)
    if not action:
        return

    val = (message.text or "").strip()
    if action == "add_source":
        bot.reply_to(message, apply_add_source(val), reply_markup=build_main_menu())

    elif action == "del_source":
        bot.reply_to(message, apply_del_source(val), reply_markup=build_main_menu())

    elif action == "add_channel":
        ch = normalize_channel_id(val)
        if not ch:
            bot.reply_to(message, "Geçerli bir kanal girilmedi.", reply_markup=build_main_menu())
            return
        with lock:
            if ch not in CHANNELS:
                CHANNELS.append(ch)
                CHANNEL_SOURCES[ch] = []
        save_channels()
        bot.reply_to(message, f"Kanal eklendi: <code>{html.escape(ch)}</code>\nKendi kaynağını eklemek için: <code>/kaynak_ekle KullaniciAdi {html.escape(ch)}</code>", reply_markup=build_main_menu())

    elif action == "del_channel":
        target = normalize_channel_id(val).lower()
        raw_q = val.lstrip("@").lower()
        removed = None
        with lock:
            for c in list(CHANNELS):
                if c.lower() == target or c.lstrip("@").lower() == raw_q:
                    CHANNELS.remove(c)
                    CHANNEL_SOURCES.pop(c, None)
                    removed = c
                    break
        if removed:
            save_channels()
            bot.reply_to(message, f"Kanal silindi: <code>{html.escape(removed)}</code>", reply_markup=build_main_menu())
        else:
            bot.reply_to(message, "Eşleşen kanal bulunamadı.", reply_markup=build_main_menu())

    elif action == "add_admin":
        if not val.isdigit():
            bot.reply_to(message, "Sayısal Telegram ID gir.", reply_markup=build_main_menu())
            return
        with lock:
            admin_ids.add(val)
            admin_ids.update(DEFAULT_ADMINS)
        save_admins()
        bot.reply_to(message, f"Admin eklendi: <code>{val}</code>", reply_markup=build_main_menu())

    elif action == "del_admin":
        if val in DEFAULT_ADMINS:
            bot.reply_to(message, "Bu sabit adminler silinemez.", reply_markup=build_main_menu())
            return
        with lock:
            admin_ids.discard(val)
            admin_ids.update(DEFAULT_ADMINS)
        save_admins()
        bot.reply_to(message, f"Admin silindi: <code>{val}</code>", reply_markup=build_main_menu())

    elif action == "announce":
        cleaned = strip_metadata_and_links(val)
        with lock:
            channels_snapshot = list(CHANNELS)
        for ch in channels_snapshot:
            target = parse_target_id(ch)
            if target is not None:
                bot.send_message(target, format_bold_html(cleaned, 4000), disable_web_page_preview=True)
                record_history(cleaned, "", ch)
        save_state()
        bot.reply_to(message, "Duyuru kanallara gönderildi.", reply_markup=build_main_menu())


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
