import os
import re
import requests
import telebot

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()

if not TELEGRAM_TOKEN or not OPENROUTER_API_KEY:
    raise RuntimeError("Missing TELEGRAM_TOKEN or OPENROUTER_API_KEY in Environment")

bot = telebot.TeleBot(TELEGRAM_TOKEN, parse_mode=None)

MODEL_NAME = "openai/gpt-4o-mini"
SYSTEM_PROMPT = (
    "You are Moon Smile, a friendly Burmese assistant in a Telegram 2D group. "
    "Reply briefly in natural Burmese. Never output reasoning, thinking, or bulleted analysis."
)

def clean_reply(text: str) -> str:
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"^\s*\*?\s*(Persona|Constraint|User input|Context)\s*:.*$", "", text, flags=re.MULTILINE)
    return text.strip()

def ask_ai(user_text: str) -> str:
    res = requests.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={
            "Authorization": f"Bearer {OPENROUTER_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "model": MODEL_NAME,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_text},
            ],
            "max_tokens": 300,
            "temperature": 0.7,
        },
        timeout=45,
    )
    res.raise_for_status()
    data = res.json()
    raw = data["choices"][0]["message"]["content"] or ""
    reply = clean_reply(raw)
    return reply or "ခဏစောင့်ပြီး ထပ်မေးကြည့်ပါနော်။"

@bot.message_handler(func=lambda m: True)
def handle_message(message):
    if not message.text:
        return
    try:
        reply = ask_ai(message.text)
        bot.reply_to(message, reply)
    except Exception as e:
        bot.reply_to(message, f"အမှားတစ်ခု ဖြစ်သွားတယ်: {e}")

print("Moon Smile Bot running...")
bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)


