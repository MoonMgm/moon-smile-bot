import os
import re
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
import telebot

BOT_USERNAME = "@vvvvip_bot"

# နမူနာ စာသားတွေ ထည့်ပေးထားတာပါ — ကိုယ့် token / key အစစ်နဲ့ ပြန်အစားထိုးပါ
TELEGRAM_TOKEN = "".strip()
OPENROUTER_API_KEY = "".strip()
TARGET_CHAT_ID = "-1002029073669".strip()
LIVE_2D_URL = "https://www.set.or.th/en/market/index/set/overview".strip()

if not TELEGRAM_TOKEN or not OPENROUTER_API_KEY:
    raise RuntimeError(
        "Missing TELEGRAM_TOKEN or OPENROUTER_API_KEY. Set env vars or fill them before running."
    )

bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode=None)

TZ = ZoneInfo("Asia/Yangon")
SCHEDULE_SLOTS = {"12:01": "morning", "16:30": "evening"}
LOCKED_RESULTS: dict = {"day": "", "slots": {}}
LAST_SNAPSHOT = {"live_2d": "", "modern": "", "internet": "", "updated_at": "--:--"}

DELETE_2D_HOUR = 17
DELETE_2D_MINUTE = 0
AUTO_CHAT_TTL = 10

GREETING_INTERVAL = 600
GREETING_TEXT = "အားလုံးကျန်းမာပျော်ရွင်ပါစေ"

ENABLE_AUTO_TALK = False
AUTO_TALK_INTERVAL = 180
AUTO_TALK_PROMPT = (
    "၃ မိနစ်တစ်ခါ ဂရုထဲမှာ မြန်မာလို တိုတိုနဲ့ ဖော်ဖော်ရွေရွေ "
    "စကားစမြည်ပြောပါ၊ ဒါမှမဟုတ် ဂဏန်းကိစ္စ (2D/3D) အကြောင်း "
    "အကြံပြုချက်တစ်ခုခု ပြောပါ။"
)

ENABLE_DATE_STATUS_LOOP = False
DATE_STATUS_INTERVAL = 3600

MYANMAR_MONTHS = {
    1: "ဇန်နဝါရီ", 2: "ဖေဖော်ဝါရီ", 3: "မတ်", 4: "ဧပြီ",
    5: "မေ", 6: "ဇွန်", 7: "ဇူလိုင်", 8: "သြဂုတ်",
    9: "စက်တင်ဘာ", 10: "အောက်တိုဘာ", 11: "နိုဝင်ဘာ", 12: "ဒီဇင်ဘာ",
}
MYANMAR_DIGITS = str.maketrans("0123456789", "၀၁၂၃၄၅၆၇၈၉")

MODEL_NAME = "openai/gpt-4o-mini"
SYSTEM_PROMPT = (
    "You are Moon Smile, a fast, friendly assistant in a Telegram group. "
    "Match the user's language strictly: if the user writes in Burmese, reply in natural Burmese; "
    "if the user writes in English, reply in English. Keep replies short and clear. "
    "Never treat changing modern/internet numbers as final 12:01 or 16:30 results."
)

HEADERS = {
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type": "application/json",
}

KNOWN_CHATS = set()
CHATS_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()

SENT_2D_MESSAGES = []
TEMP_MESSAGES = []


def to_myanmar_digits(text: str) -> str:
    return text.translate(MYANMAR_DIGITS)


def build_status_message(now: datetime | None = None) -> str:
    current = now or datetime.now(TZ)
    mm_date = (
        to_myanmar_digits(current.strftime("%Y"))
        + f" {MYANMAR_MONTHS[current.month]} "
        + to_myanmar_digits(str(current.day))
        + " ရက်"
    )
    en_date = current.strftime("%Y-%m-%d")
    return (
        "👇👇👇👇👐👐\n"
        f"{mm_date}\n"
        f"{en_date}\n"
        "အားလုံးကျန်းမာပါစေ\n\n"
        "👆👆👆👆👆"
    )


def record_chat(chat_id: int) -> None:
    with CHATS_LOCK:
        KNOWN_CHATS.add(chat_id)


def get_target_chats() -> list[int]:
    if TARGET_CHAT_ID:
        try:
            return [int(TARGET_CHAT_ID)]
        except ValueError:
            pass
    with CHATS_LOCK:
        return list(KNOWN_CHATS)


def register_2d_message(chat_id: int, message_id: int, day_key: str) -> None:
    with STATE_LOCK:
        SENT_2D_MESSAGES.append((chat_id, message_id, day_key))


def register_temp_message(chat_id: int, message_id: int, ttl_seconds: int = AUTO_CHAT_TTL) -> None:
    delete_at = time.time() + ttl_seconds
    with STATE_LOCK:
        TEMP_MESSAGES.append((chat_id, message_id, delete_at))


def safe_delete_message(chat_id: int, message_id: int) -> bool:
    try:
        bot.delete_message(chat_id, message_id)
        return True
    except Exception as e:
        print(f"[{BOT_USERNAME}] Delete error ({chat_id}/{message_id}): {e}")
        return False


def cleanup_loop() -> None:
    last_2d_purge_day = ""
    while True:
        now = datetime.now(TZ)
        day_key = now.strftime("%Y-%m-%d")
        now_ts = time.time()

        due_temp = []
        with STATE_LOCK:
            remaining_temp = []
            for item in TEMP_MESSAGES:
                _, _, delete_at = item
                if now_ts >= delete_at:
                    due_temp.append(item)
                else:
                    remaining_temp.append(item)
            TEMP_MESSAGES[:] = remaining_temp

        for chat_id, msg_id, _ in due_temp:
            safe_delete_message(chat_id, msg_id)

        if (now.hour, now.minute) >= (DELETE_2D_HOUR, DELETE_2D_MINUTE) and last_2d_purge_day != day_key:
            with STATE_LOCK:
                to_delete = [m for m in SENT_2D_MESSAGES if m[2] == day_key]
                SENT_2D_MESSAGES[:] = [m for m in SENT_2D_MESSAGES if m[2] != day_key]

            for chat_id, msg_id, _ in to_delete:
                safe_delete_message(chat_id, msg_id)

            last_2d_purge_day = day_key

        time.sleep(2)


def extract_two_digit(value) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return ""
    m = re.search(r"\b(\d{2})\b", str(value))
    return m.group(1) if m else ""


def parse_2d_snapshot(payload, raw_text: str = "") -> dict[str, str]:
    live_2d = ""
    modern = ""
    internet = ""

    def walk(obj):
        nonlocal live_2d, modern, internet
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                if any(t in kl for t in ("modern", "model")) and not modern:
                    modern = extract_two_digit(v)
                elif "internet" in kl and not internet:
                    internet = extract_two_digit(v)
                elif any(t in kl for t in ("2d", "twod", "result", "live", "set_2d")) and not live_2d:
                    live_2d = extract_two_digit(v)
                walk(v)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    if isinstance(payload, (dict, list)):
        walk(payload)

    if raw_text:
        if not modern:
            m = re.search(r"(?:modern|model)[^0-9]{0,20}(\d{2})\b", raw_text, flags=re.IGNORECASE)
            if m:
                modern = m.group(1)
        if not internet:
            m = re.search(r"internet[^0-9]{0,20}(\d{2})\b", raw_text, flags=re.IGNORECASE)
        if m:
            internet = m.group(1)
print(f"{BOT_USERNAME} (Moon Smile Bot) running...", flush=True)
try:
    bot.infinity_polling(
        skip_pending=True,
        timeout=25,
        long_polling_timeout=20,
    )
except Exception as e:
    print("POLLING CRASHED:", repr(e), flush=True)            




