import json
import os
import re
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo
import requests
import telebot

BOT_USERNAME = "@moon_smile_334_bot"

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
TARGET_CHAT_ID = os.getenv("TARGET_CHAT_ID", "").strip()
LIVE_2D_URL = os.getenv("LIVE_2D_URL", "").strip()

if not TELEGRAM_TOKEN or not OPENROUTER_API_KEY:
    raise RuntimeError(
        "Missing TELEGRAM_TOKEN or OPENROUTER_API_KEY. Set env vars before running."
    )

bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode=None)

TZ = ZoneInfo("Asia/Yangon")
SCHEDULE_SLOTS = {"12:01": "morning", "16:30": "evening"}
LOCKED_RESULTS: dict = {"day": "", "slots": {}}
LAST_SNAPSHOT = {"live_2d": "", "modern": "", "internet": "", "updated_at": "--:--"}

DELETE_2D_HOUR = 17
DELETE_2D_MINUTE = 0
AUTO_CHAT_TTL = 10

MYANMAR_MONTHS = {
    1: "ဇန်နဝါရီ", 2: "ဖေဖော်ဝါရီ", 3: "မတ်", 4: "ဧပြီ",
    5: "မေ", 6: "ဇွန်", 7: "ဇူလိုင်", 8: "သြဂုတ်",
    9: "စက်တင်ဘာ", 10: "အောက်တိုဘာ", 11: "နိုဝင်ဘာ", 12: "ဒီဇင်ဘာ",
}
MYANMAR_DIGITS = str.maketrans("0123456789", "၀၁၂၃၄၅၆၇၈၉")

MODEL_NAME = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini").strip()
FALLBACK_MODELS = [
    m.strip()
    for m in os.getenv(
        "OPENROUTER_FALLBACK_MODELS",
        "openrouter/free,meta-llama/llama-3.3-70b-instruct:free",
    ).split(",")
    if m.strip()
]
MODEL_COOLDOWNS: dict[str, float] = {}

SYSTEM_PROMPT = (
    "You are Moon Smile, a fast, friendly assistant in a Telegram group. "
    "Match the user's language strictly: if the user writes in Burmese, reply in natural Burmese; "
    "if the user writes in English, reply in English. Keep replies short and clear. "
    "Never treat changing modern/internet numbers as final 12:01 or 16:30 results. "
    "အသုံးပြုသူ မေးထားတဲ့ အကြောင်းအရာကိုသာ တိုက်ရိုက်၊ တိုတိုနဲ့ ဖြေပါ။ "
    "မေးခွန်းနဲ့ မဆိုင်တဲ့ အချက်အလက်၊ နိဒါန်း၊ အပိုစကားများ မထည့်ပါနှင့်။ "
    "မသေချာရင် မခန့်မှန်းဘဲ မသိကြောင်း တိုတိုပြောပါ။"
)

HEADERS = {
    "Authorization": f"Bearer {OPENROUTER_API_KEY}",
    "Content-Type": "application/json",
}

KNOWN_CHATS = set()
CHATS_LOCK = threading.Lock()
STATE_LOCK = threading.Lock()
COOL_LOCK = threading.Lock()
COOLDOWN_UNTIL = 0.0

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
        print(f"[{BOT_USERNAME}] Delete error ({chat_id}/{message_id}): {e}", flush=True)
        return False


def send_temp_reply(message, text: str, ttl_seconds: int = AUTO_CHAT_TTL):
    sent = bot.reply_to(message, text)
    register_temp_message(sent.chat.id, sent.message_id, ttl_seconds)
    return sent


def send_2d_post(chat_id: int, text: str, now: datetime | None = None):
    current = now or datetime.now(TZ)
    day_key = current.strftime("%Y-%m-%d")
    sent = bot.send_message(chat_id, text)
    register_2d_message(sent.chat.id, sent.message_id, day_key)
    return sent


def cleanup_loop() -> None:
    last_2d_purge_day = ""
    while True:
        now = datetime.now(TZ)
        day_key = now.strftime("%Y-%m-%d")
        now_ts = time.time()

        with STATE_LOCK:
            due_temp = [item for item in TEMP_MESSAGES if now_ts >= item[2]]
            TEMP_MESSAGES[:] = [item for item in TEMP_MESSAGES if now_ts < item[2]]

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
    if value is None or isinstance(value, (dict, list)):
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
        if not live_2d:
            m = re.search(r"(?:2d|live)[^0-9]{0,20}(\d{2})\b", raw_text, flags=re.IGNORECASE)
            if m:
                live_2d = m.group(1)

    return {"live_2d": live_2d, "modern": modern, "internet": internet}


def fetch_2d_snapshot() -> dict[str, str] | None:
    if not LIVE_2D_URL:
        return None
    try:
        resp = requests.get(LIVE_2D_URL, timeout=15)
        resp.raise_for_status()
        raw_text = resp.text
        try:
            payload = resp.json()
        except Exception:
            payload = None
        parsed = parse_2d_snapshot(payload, raw_text)
        now_str = datetime.now(TZ).strftime("%H:%M")
        with STATE_LOCK:
            LAST_SNAPSHOT.update({
                "live_2d": parsed["live_2d"],
                "modern": parsed["modern"],
                "internet": parsed["internet"],
                "updated_at": now_str,
            })
        return dict(LAST_SNAPSHOT)
    except Exception as e:
        print(f"[{BOT_USERNAME}] 2D fetch error: {e}", flush=True)
        return None


def schedule_2d_loop() -> None:
    sent_keys: set[str] = set()
    while True:
        now = datetime.now(TZ)
        day_key = now.strftime("%Y-%m-%d")
        hm = now.strftime("%H:%M")

        with STATE_LOCK:
            if LOCKED_RESULTS.get("day") != day_key:
                LOCKED_RESULTS["day"] = day_key
                LOCKED_RESULTS["slots"] = {}

        slot_name = SCHEDULE_SLOTS.get(hm)
        run_key = f"{day_key}:{hm}"
        if slot_name and run_key not in sent_keys:
            snap = fetch_2d_snapshot()
            result_val = (snap or {}).get("live_2d") or "--"
            with STATE_LOCK:
                LOCKED_RESULTS["slots"][slot_name] = result_val
            msg = (
                f"2D ({day_key}) - {hm} ({slot_name})\n"
                f"Result: {result_val}"
            )
            for chat_id in get_target_chats():
                try:
                    send_2d_post(chat_id, msg, now=now)
                except Exception as e:
                    print(f"[{BOT_USERNAME}] 2D post error ({chat_id}): {e}", flush=True)
            sent_keys.add(run_key)

        time.sleep(15)


def _retry_after_sec(resp: requests.Response, attempt: int) -> float:
    h = resp.headers.get("Retry-After", "").strip()
    if h:
        try:
            return max(1.0, min(float(h), 120.0))
        except ValueError:
            pass
    return min(3.0 * (2 ** attempt), 30.0)


def ask_ai(prompt: str) -> str:
    global COOLDOWN_UNTIL
    now_ts = time.time()
    with COOL_LOCK:
        if now_ts < COOLDOWN_UNTIL:
            left = int(COOLDOWN_UNTIL - now_ts)
            return f"⏳ AI rate limit (429) ပြည့်နေလို့ {left}s စောင့်ပါ။"

    models = [MODEL_NAME] + [m for m in FALLBACK_MODELS if m != MODEL_NAME]
    for model in models:
        with COOL_LOCK:
            if MODEL_COOLDOWNS.get(model, 0.0) > time.time():
                continue
        for attempt in range(2):
            try:
                resp = requests.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers=HEADERS,
                    json={
                        "model": model,
                        "messages": [
                            {"role": "system", "content": SYSTEM_PROMPT},
                            {"role": "user", "content": prompt},
                        ],
                    },
                    timeout=25,
                )
                if resp.status_code == 429:
                    wait_s = _retry_after_sec(resp, attempt)
                    with COOL_LOCK:
                        MODEL_COOLDOWNS[model] = time.time() + max(wait_s, 20.0)
                    time.sleep(min(wait_s, 5.0))
                    continue
                if resp.status_code in (402, 408, 500, 502, 503, 504):
                    with COOL_LOCK:
                        MODEL_COOLDOWNS[model] = time.time() + 30.0
                    break
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"].strip()
                return content or "အဖြေမရပါ။"
            except Exception as e:
                print(f"[{BOT_USERNAME}] AI error ({model}): {e}", flush=True)
                time.sleep(2)

    with COOL_LOCK:
        COOLDOWN_UNTIL = time.time() + 30
    return "⏳ AI rate limit (429) ပြည့်သွားလို့ ၃၀ စက္ကန့် နားလိုက်မယ်။"


@bot.message_handler(commands=["start", "status"])
def handle_status(message):
    record_chat(message.chat.id)
    send_temp_reply(message, build_status_message(), ttl_seconds=AUTO_CHAT_TTL)


@bot.message_handler(func=lambda m: bool(m.text))
def handle_text(message):
    record_chat(message.chat.id)
    reply = ask_ai(message.text)
    bot.reply_to(message, reply)


def start_health_server() -> None:
    port = int(os.getenv("PORT", "10000"))

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"OK")

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[{BOT_USERNAME}] Health server listening on port {port}", flush=True)


def run_bot_watchdog() -> None:
    threading.Thread(target=cleanup_loop, daemon=True).start()
    threading.Thread(target=schedule_2d_loop, daemon=True).start()
    start_health_server()
    try:
        bot.remove_webhook()
    except Exception:
        pass
    print(f"{BOT_USERNAME} (Moon Smile Bot) running...", flush=True)

    backoff = 3
    while True:
        try:
            bot.infinity_polling(
                skip_pending=True,
                timeout=25,
                long_polling_timeout=20,
            )
            backoff = 3
        except Exception as e:
            err_text = str(e)
            m = re.search(r"retry after (\d+)", err_text, flags=re.IGNORECASE)
            if not m:
                try:
                    res = getattr(e, "result", None)
                    if isinstance(res, str):
                        ra = json.loads(res).get("parameters", {}).get("retry_after")
                        if ra is not None:
                            wait_s = float(ra) + 1.0
                        else:
                            wait_s = backoff
                    else:
                        wait_s = backoff
                except Exception:
                    wait_s = backoff
            else:
                wait_s = float(m.group(1)) + 1.0

            print(f"[{BOT_USERNAME}] Polling crashed, retrying in {wait_s:.1f}s: {e!r}", flush=True)
            time.sleep(wait_s)
            if wait_s == backoff:
                backoff = min(backoff * 2, 60)


if __name__ == "__main__":
    run_bot_watchdog()

