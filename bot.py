import datetime
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
import requests
import telebot

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()

_raw_group_id = os.getenv("GROUP_CHAT_ID", "").strip()
GROUP_CHAT_ID = int(_raw_group_id) if _raw_group_id.lstrip("-").isdigit() else None

MEMORY_FILE = "moon_memory.json"
MEMORY_LOCK = threading.Lock()
SESSION = requests.Session()

DEFAULT_MEMORY = {
    "2d_note": "ဒီနေ့ 2D အပ်ဒိတ် မတင်ရသေးပါဘူး။ (အပျော်တမ်း မှတ်စုသာ)",
    "မင်္ဂလာပါ": "မင်္ဂလာပါ 2D ဂရုက မိတ်ဆွေတို့ 😊",
    "ဟာ": "ဟာ 😂 ဘာဂဏန်း ကြည့်နေလဲ?",
}


def load_memory() -> dict:
    if not os.path.exists(MEMORY_FILE):
        with open(MEMORY_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_MEMORY, f, ensure_ascii=False, indent=2)
        return dict(DEFAULT_MEMORY)
    try:
        with open(MEMORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else dict(DEFAULT_MEMORY)
    except Exception:
        return dict(DEFAULT_MEMORY)


def save_memory(mem: dict):
    tmp_file = f"{MEMORY_FILE}.tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(mem, f, ensure_ascii=False, indent=2)
    os.replace(tmp_file, MEMORY_FILE)


def get_memory_value(key: str) -> str:
    with MEMORY_LOCK:
        return MEMORY.get(key, DEFAULT_MEMORY.get(key, ""))


MEMORY = load_memory()
COOLDOWN_UNTIL = 0.0

if not TELEGRAM_TOKEN:
    raise RuntimeError("TELEGRAM_TOKEN is missing in Environment Variables.")

bot = telebot.TeleBot(TELEGRAM_TOKEN, threaded=True)
ME = bot.get_me()
BOT_USERNAME = f"@{(ME.username or '').lower()}"


class KeepAliveHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format, *args):
        return


def run_keep_alive():
    port = int(os.environ.get("PORT", "8080"))
    server = HTTPServer(("0.0.0.0", port), KeepAliveHandler)
    print(f"Keep-alive server listening on port {port}")
    server.serve_forever()


def get_mmt_now() -> datetime.datetime:
    now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return now_utc + datetime.timedelta(hours=6, minutes=30)


def auto_scheduler():
    sent_today = set()
    last_day = None

    while True:
        try:
            if GROUP_CHAT_ID is None:
                time.sleep(60)
                continue

            now = get_mmt_now()
            today_str = now.strftime("%Y-%m-%d")
            if today_str != last_day:
                sent_today.clear()
                last_day = today_str

            weekday = now.weekday()
            hm = now.strftime("%H:%M")
            note = get_memory_value("2d_note") or DEFAULT_MEMORY["2d_note"]

            if weekday in (5, 6):
                if hm == "09:00" and "weekend" not in sent_today:
                    bot.send_message(
                        GROUP_CHAT_ID,
                        "📅 ဒီနေ့ စနေ/တနင်္ဂနွေ ဖြစ်လို့ မြန်မာ 2D ပိတ်ပါတယ်နော်။ အားလုံး ပျော်ရွှင်သော ပိတ်ရက် ဖြစ်ပါစေ 😊",
                    )
                    sent_today.add("weekend")
            else:
                if hm == "12:01" and "morning" not in sent_today:
                    bot.send_message(
                        GROUP_CHAT_ID,
                        "⏰ မနက်ပိုင်း 2D ထွက်ချိန် (12:01 PM) ရောက်ပါပြီ!\n"
                        f"လက်ရှိ မှတ်စု: {note}",
                    )
                    sent_today.add("morning")
                elif hm == "16:30" and "evening" not in sent_today:
                    bot.send_message(
                        GROUP_CHAT_ID,
                        "⏰ ညနေပိုင်း 2D ထွက်ချိန် (4:30 PM) ရောက်ပါပြီ!\n"
                        f"လက်ရှိ မှတ်စု: {note}",
                    )
                    sent_today.add("evening")
        except Exception as e:
            print("Scheduler error:", e)

        time.sleep(25)


def is_2d_number_question(text: str) -> bool:
    t = text.lower()
    keywords = ["2d", "ဂဏန်း", "ထွက်ဂဏန်း", "break", "power", "12:01", "4:30", "ဘာထွက်", "ပိတ်ရက်"]
    return any(k in t for k in keywords)


def ask_openrouter(prompt_text: str) -> str:
    global COOLDOWN_UNTIL

    cleaned = prompt_text.strip()
    with MEMORY_LOCK:
        if cleaned in MEMORY and cleaned != "2d_note":
            return MEMORY[cleaned]
        note = MEMORY.get("2d_note", DEFAULT_MEMORY["2d_note"])

    if is_2d_number_question(cleaned):
        now = get_mmt_now()
        if now.weekday() in (5, 6):
            return "📅 ဒီနေ့ စနေ/တနင်္ဂနွေ ဖြစ်လို့ 2D ပိတ်ပါတယ်နော် 😊"
        return (
            f"📊 2D မှတ်စု:\n{note}\n\n"
            "မှတ်ချက်: ဂဏန်းခန့်မှန်းချက်ကို အာမမခံပါ၊ ကိုယ့်ဆုံးဖြတ်ချက်နဲ့သာ ကြည့်ပါ။"
        )

    if not OPENROUTER_API_KEY:
        return "⚠️ OPENROUTER_API_KEY မရှိသေးပါဘူး။ Render Environment Variables မှာ ထည့်ပေးပါ။"

    now_ts = time.time()
    if now_ts < COOLDOWN_UNTIL:
        rem = int(COOLDOWN_UNTIL - now_ts)
        return f"⏳ Free AI ခဏနားထားတယ် ({rem}s)။ `/2d` သို့မဟုတ် `/teach` နဲ့ သင်ထားတာတွေကိုတော့ ဖြေပေးနိုင်ပါတယ်။"

    url = "https://openrouter.ai/api/v1/chat/completions"
    headers = {
        "Authorization": f"Bearer {OPENROUTER_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": "openrouter/free",
        "max_tokens": 180,
        "messages": [
            {
                "role": "system",
                "content": "You are Moon Smile, a friendly Burmese assistant in a 2D Telegram group. Never guarantee lottery numbers. Reply very briefly in Burmese.",
            },
            {"role": "user", "content": cleaned},
        ],
    }

    try:
        res = SESSION.post(url, headers=headers, json=payload, timeout=25)
        if res.status_code == 429:
            COOLDOWN_UNTIL = time.time() + 30
            return "⏳ Free AI rate limit (429) ပြည့်သွားလို့ ၃၀ စက္ကန့် နားလိုက်မယ်နော် 😊"

        if res.status_code in (401, 403):
            print("OpenRouter auth error:", res.status_code, res.text[:300])
            return "⚠️ OpenRouter API Key မမှန်ပါ (401/403)။ Key အသစ်ပြန်စစ်ပေးပါ။"

        res.raise_for_status()
        data = res.json()
        choices = data.get("choices") or []
        msg = (choices[0].get("message") or {}) if choices else {}

        content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content.strip()

        reasoning = msg.get("reasoning")
        if isinstance(reasoning, str) and reasoning.strip():
            return reasoning.strip()[:500]

        print("OpenRouter empty response:", data)
        return "⚠️ AI က စာသားဗလာပြန်လာလို့ ပြန်မဖြေနိုင်သေးပါဘူး။"
    except requests.RequestException as e:
        print("OpenRouter error:", e)
        return "⚠️ AI ချိတ်ဆက်မှု ခဏပြတ်သွားပါတယ်။"


@bot.message_handler(commands=["start", "2d"])
def send_2d_info(message):
    now = get_mmt_now()
    status = "ပိတ်ရက် (စနေ/တနင်္ဂနွေ)" if now.weekday() in (5, 6) else "ဖွင့်ရက် (12:01 PM / 4:30 PM)"
    note = get_memory_value("2d_note") or DEFAULT_MEMORY["2d_note"]
    bot.reply_to(
        message,
        f"Moon Smile 2D Bot 😊\n"
        f"ဒီနေ့: {status}\n"
        f"လက်ရှိ မှတ်စု: {note}\n"
        "Chat ID သိချင်ရင် /id လို့ ရိုက်ပါ။",
    )


@bot.message_handler(commands=["id"])
def send_chat_id(message):
    bot.reply_to(message, f"ဒီနေရာရဲ့ Chat ID က: `{message.chat.id}`", parse_mode="Markdown")


@bot.message_handler(commands=["set2d"])
def set_2d(message):
    raw = message.text.replace("/set2d", "", 1).strip()
    if not raw:
        bot.reply_to(message, "ဥပမာ: /set2d 12:01 PM: 12 | 4:30 PM: 85")
        return
    with MEMORY_LOCK:
        MEMORY["2d_note"] = raw
        save_memory(MEMORY)
    bot.reply_to(message, f"2D မှတ်စု အပ်ဒိတ်ဖြစ်ပြီ ✅\n{raw}")


@bot.message_handler(commands=["teach"])
def teach_bot(message):
    raw = message.text.replace("/teach", "", 1).strip()
    if "|" not in raw:
        bot.reply_to(message, "ဥပမာ: /teach မင်္ဂလာပါ | မင်္ဂလာပါ ညီလေး 😊")
        return
    q, a = [p.strip() for p in raw.split("|", 1)]
    if not q or not a:
        bot.reply_to(message, "မေးခွန်းနဲ့ အဖြေ နှစ်ခုလုံး ထည့်ပေးပါ။")
        return
    with MEMORY_LOCK:
        MEMORY[q] = a
        save_memory(MEMORY)
    bot.reply_to(message, f"မှတ်ထားပြီ 👍 '{q}' → '{a}'")


@bot.message_handler(func=lambda m: True)
def ai_reply(message):
    if not message.text or message.text.startswith("/"):
        return

    called = False
    if message.chat.type == "private":
        called = True
    else:
        text_lower = message.text.lower()
        is_mentioned = bool(BOT_USERNAME and BOT_USERNAME != "@" and BOT_USERNAME in text_lower)
        is_reply_to_bot = (
            message.reply_to_message is not None
            and message.reply_to_message.from_user is not None
            and message.reply_to_message.from_user.id == ME.id
        )
        if is_mentioned or is_reply_to_bot or "moon smile" in text_lower:
            called = True

    if not called:
        return

    try:
        bot.send_chat_action(message.chat.id, "typing")
        reply = ask_openrouter(message.text)
        bot.reply_to(message, (reply or "⚠️ အဖြေမရပါ။")[:4000])
    except Exception as e:
        print("Reply error:", e)


threading.Thread(target=run_keep_alive, daemon=True).start()
threading.Thread(target=auto_scheduler, daemon=True).start()

while True:
    try:
        print("Moon Smile 2D Auto Bot running...")
        bot.polling(none_stop=True, interval=1, timeout=25)
    except Exception as e:
        print("Polling error, retrying:", e)
        time.sleep(5)

