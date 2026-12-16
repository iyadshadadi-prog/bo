#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""بوت مراقبة رسائل Telegram للعمل على Termux.

في أول تشغيل يطلب البرنامج API_ID وAPI_HASH ورقم الهاتف، ثم يحفظ الإعدادات
محلياً داخل ملف خاص بصلاحيات مقيدة. لا تضع هذه القيم في رسائل عامة.
"""

import asyncio
import getpass
import html
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

from telethon import TelegramClient, events
from telethon.tl.types import Channel, Chat, User


BASE_DIR = Path.home() / "telegram_bot"
BASE_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = BASE_DIR / "config.json"
SESSION_FILE = BASE_DIR / "telegram_session"
DB_FILE = BASE_DIR / "telegram_monitor.db"
LOG_FILE = BASE_DIR / "telegram_monitor.log"
TARGET_CHANNEL = "@yTareq1Bot"
RECONNECT_DELAY = 5

KEYWORDS = [
    "واجب",
    "بحث",
    "برزنتيشن",
    "مساعدة",
    "عرض بوربوينت",
    "بروجكت",
    "اسايمنت",
    "احد يعرف",
    "يفهم",
    "ميد",
    "خارطة مفاهيم",
    "خارطة ذهنية",
    "يسوي",
    "وورد",
    "تقرير",
    "تكليف",
]

EXCLUDED_NAMES = {
    "@ytareq1bot",
    "@tareq1bot",
    "◂ 𝖱𝗂𝗋𝗂 ✿˚ воронин",
}

logging.basicConfig(
    level=logging.INFO,
    format="[%(asctime)s] %(levelname)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("telegram-monitor")


def normalize(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def load_or_create_config() -> dict[str, Any]:
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if data.get("api_id") and data.get("api_hash") and data.get("phone"):
                return data
        except Exception as exc:
            logger.warning("تعذر قراءة ملف الإعدادات: %s", exc)

    print("\n=== إعداد الدخول إلى Telegram لأول مرة ===")
    print("أدخل API_ID وAPI_HASH الخاصين بتطبيق Telegram API.")
    print("لا ترسل هذه القيم أو رمز الدخول إلى أي شخص.\n")

    api_id_text = os.environ.get("TELEGRAM_API_ID") or input("API_ID: ").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH") or getpass.getpass("API_HASH: ").strip()
    phone = os.environ.get("TELEGRAM_PHONE") or input("رقم الهاتف مع رمز الدولة: ").strip()

    try:
        api_id = int(api_id_text)
    except ValueError as exc:
        raise SystemExit("API_ID يجب أن يكون رقماً صحيحاً.") from exc

    data = {"api_id": api_id, "api_hash": api_hash, "phone": phone}
    CONFIG_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        CONFIG_FILE.chmod(0o600)
    except OSError:
        pass
    logger.info("تم حفظ إعدادات الدخول محلياً في %s", CONFIG_FILE)
    return data


def init_db() -> None:
    with sqlite3.connect(DB_FILE, timeout=30) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS forwarded_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                sender_id INTEGER,
                sender_name TEXT,
                chat_name TEXT,
                message_text TEXT,
                keyword TEXT,
                forwarded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(message_id, chat_id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS bot_stats (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                total_messages INTEGER DEFAULT 0,
                forwarded_count INTEGER DEFAULT 0,
                last_update TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO bot_stats (id, total_messages, forwarded_count) VALUES (1, 0, 0)"
        )
        conn.commit()


def already_forwarded(message_id: int, chat_id: int) -> bool:
    with sqlite3.connect(DB_FILE, timeout=30) as conn:
        row = conn.execute(
            "SELECT 1 FROM forwarded_messages WHERE message_id = ? AND chat_id = ? LIMIT 1",
            (message_id, chat_id),
        ).fetchone()
    return row is not None


def save_forwarded(
    message_id: int,
    chat_id: int,
    sender_id: int,
    sender_name: str,
    chat_name: str,
    message_text: str,
    keyword: str,
) -> None:
    with sqlite3.connect(DB_FILE, timeout=30) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO forwarded_messages
            (message_id, chat_id, sender_id, sender_name, chat_name, message_text, keyword)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (message_id, chat_id, sender_id, sender_name, chat_name, message_text, keyword),
        )
        conn.execute(
            "UPDATE bot_stats SET forwarded_count = forwarded_count + 1, last_update = CURRENT_TIMESTAMP WHERE id = 1"
        )
        conn.commit()


def display_name(entity: Any) -> str:
    if entity is None:
        return "غير معروف"
    username = getattr(entity, "username", None)
    if username:
        return f"@{username}"
    title = getattr(entity, "title", None)
    if title:
        return str(title)
    first = getattr(entity, "first_name", "") or ""
    last = getattr(entity, "last_name", "") or ""
    return " ".join(part for part in (first, last) if part).strip() or str(getattr(entity, "id", "غير معروف"))


def build_sender_link(
    entity: Any,
    entity_id: int,
    chat_id: int,
    message_id: int,
) -> tuple[str | None, str]:
    """بناء رابط صحيح حسب نوع المرسل، مع توضيح الحالات غير القابلة للرابط العام."""
    username = getattr(entity, "username", None)
    if username:
        return f"https://t.me/{username}", "صفحة المرسل"
    if isinstance(entity, User) and entity_id:
        return f"tg://user?id={entity_id}", "صفحة المرسل"
    if isinstance(entity, Channel) and chat_id and message_id:
        return (
            f"tg://privatepost?channel={chat_id}&post={message_id}",
            "فتح الرسالة الأصلية",
        )
    if isinstance(entity, Chat):
        return None, "لا يتوفر رابط عام مباشر لهذه المجموعة"
    return None, "لا يتوفر رابط مباشر لهذا المرسل"


def is_excluded(entity: Any, own_id: int | None = None) -> bool:
    if entity is None:
        return False
    if own_id is not None and getattr(entity, "id", None) == own_id:
        return True
    username = getattr(entity, "username", None)
    candidates = {normalize(display_name(entity))}
    if username:
        candidates.add(normalize(f"@{username}"))
        candidates.add(normalize(username))
    title = getattr(entity, "title", None)
    if title:
        candidates.add(normalize(title))
    return any(candidate in EXCLUDED_NAMES for candidate in candidates)


async def run_monitor() -> None:
    config = load_or_create_config()
    init_db()

    client = TelegramClient(
        str(SESSION_FILE),
        int(config["api_id"]),
        str(config["api_hash"]),
        connection_retries=None,
        retry_delay=RECONNECT_DELAY,
        auto_reconnect=True,
    )
    own_id: int | None = None
    target_entity: Any = None

    @client.on(events.NewMessage)
    async def handle_message(event: events.NewMessage.Event) -> None:
        nonlocal own_id, target_entity
        if event.is_private:
            return

        try:
            sender = await event.get_sender()
            chat = await event.get_chat()
            if is_excluded(sender, own_id) or is_excluded(chat, own_id):
                logger.info("تم تجاهل رسالة من كيان مستثنى قبل فحص الكلمات")
                return

            text = event.raw_text or ""
            matched_keyword = next((keyword for keyword in KEYWORDS if keyword in text), None)
            if not matched_keyword:
                return

            chat_id = int(event.chat_id or getattr(chat, "id", 0))
            message_id = int(event.message.id)
            if already_forwarded(message_id, chat_id):
                logger.info("تم تجاهل رسالة مكررة: %s/%s", chat_id, message_id)
                return

            sender_id = int(getattr(sender, "id", 0) or 0)
            sender_name = display_name(sender)
            chat_name = display_name(chat)
            safe_sender = html.escape(sender_name)
            safe_chat = html.escape(chat_name)
            safe_text = html.escape(text)
            sender_link, sender_link_label = build_sender_link(
                sender,
                sender_id,
                chat_id,
                message_id,
            )
            if sender_link:
                safe_sender_link = html.escape(sender_link, quote=True)
                sender_markup = (
                    f'<a href="{safe_sender_link}">{safe_sender}</a>'
                    f' <i>({html.escape(sender_link_label)})</i>'
                )
            else:
                sender_markup = (
                    f"<b>{safe_sender}</b> "
                    f"<i>({html.escape(sender_link_label)})</i>"
                )
            # معالجة الرسائل المنسوبة أو المعاد توجيهها بشكل صريح
            attribution_markup = ""
            post_author = getattr(event.message, "post_author", None)
            fwd_from = getattr(event.message, "fwd_from", None)
            attributed_entity = None
            if fwd_from is not None and getattr(fwd_from, "from_id", None) is not None:
                try:
                    attributed_entity = await client.get_entity(fwd_from.from_id)
                except Exception:
                    attributed_entity = None

            attributed_name = post_author or getattr(fwd_from, "from_name", None)
            if attributed_entity is not None:
                attributed_id = int(getattr(attributed_entity, "id", 0) or 0)
                attributed_link, attributed_link_label = build_sender_link(
                    attributed_entity,
                    attributed_id,
                    chat_id,
                    message_id,
                )
                attributed_display = html.escape(display_name(attributed_entity))
                if attributed_link:
                    attribution_markup = (
                        f'\n📝 <b>المرسل المنسوب:</b> '
                        f'<a href="{html.escape(attributed_link, quote=True)}">'
                        f'{attributed_display}</a> '
                        f'<i>({html.escape(attributed_link_label)})</i>\n'
                    )
                else:
                    attribution_markup = (
                        f"\n📝 <b>المرسل المنسوب:</b> {attributed_display} "
                        f"<i>({html.escape(attributed_link_label)})</i>\n"
                    )
            elif attributed_name:
                attribution_markup = (
                    f"\n📝 <b>المرسل المنسوب:</b> "
                    f"{html.escape(str(attributed_name))} "
                    f"<i>(لا يتوفر معرّف Telegram مباشر)</i>\n"
                )

            username = getattr(chat, "username", None)
            if username:
                message_link = f"https://t.me/{username}/{message_id}"
            elif chat_id and message_id:
                message_link = f"tg://privatepost?channel={chat_id}&post={message_id}"
            else:
                message_link = None

            if message_link:
                chat_markup = (
                    f'📍 <a href="{html.escape(message_link, quote=True)}">{safe_chat}</a>\n'
                )
            else:
                chat_markup = f"📍 {safe_chat}\n"

            forwarded_text = (
                f"👤 {sender_markup}\n"
                f"{attribution_markup}\n"
                f"{safe_text}\n\n"
                f"{chat_markup}"
                f"🔎 الكلمة: {html.escape(matched_keyword)}"
            )

            if target_entity is None:
                target_entity = await client.get_entity(TARGET_CHANNEL)
            await client.send_message(target_entity, forwarded_text, parse_mode="html")
            save_forwarded(message_id, chat_id, sender_id, sender_name, chat_name, text, matched_keyword)
            logger.info("تم تحويل رسالة تحتوي على: %s من %s", matched_keyword, chat_name)
        except Exception:
            logger.exception("حدث خطأ أثناء معالجة رسالة مطابقة")

    logger.info("بوت المراقبة جاهز. الكلمات المراقبة: %s", ", ".join(KEYWORDS))

    while True:
        try:
            await client.start(phone=str(config["phone"]))
            me = await client.get_me()
            own_id = int(me.id)
            logger.info("تم تسجيل الدخول باسم: %s (ID: %s)", display_name(me), own_id)
            target_entity = await client.get_entity(TARGET_CHANNEL)
            logger.info("تم الوصول إلى الوجهة: %s", TARGET_CHANNEL)
            logger.info("جاري الاستماع للرسائل...")
            await client.run_until_disconnected()
        except KeyboardInterrupt:
            logger.info("تم إيقاف البوت يدوياً")
            break
        except Exception:
            logger.exception("انقطع الاتصال أو حدث خطأ. ستتم إعادة المحاولة بعد %s ثوانٍ", RECONNECT_DELAY)
        finally:
            if client.is_connected():
                await client.disconnect()
        await asyncio.sleep(RECONNECT_DELAY)


def main() -> None:
    try:
        asyncio.run(run_monitor())
    except KeyboardInterrupt:
        print("\nتم إيقاف البوت.")


if __name__ == "__main__":
    main()
