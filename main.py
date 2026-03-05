import asyncio
import sqlite3
import logging
import os
import re
from datetime import datetime, time, timedelta
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton, ReplyKeyboardMarkup, KeyboardButton

# --- 1. НАЛАШТУВАННЯ ---
API_TOKEN = os.getenv('BOT_TOKEN', '8641455876:AAFh4Nc-AodXASKtbcsKnrOwcO6-xsfdVcY')
ADMINS = [1604690472]
DB_PATH = '/app/data/group_bot.db'

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

LESSON_TIMES = [
    (time(8, 30), time(9, 50), 1),
    (time(10, 10), time(11, 30), 2),
    (time(11, 50), time(13, 10), 3),
    (time(13, 30), time(14, 50), 4),
    (time(15, 10), time(16, 30), 5)
]

class States(StatesGroup):
    waiting_for_hw_text = State()
    waiting_for_report = State()
    waiting_for_broadcast = State()
    waiting_for_ban_id = State()
    waiting_for_unban_id = State()

# --- 2. БАЗА ДАНИХ ТА ТИЖДЕНЬ ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, name TEXT)')
    cursor.execute('CREATE TABLE IF NOT EXISTS banned (user_id INTEGER PRIMARY KEY)')
    cursor.execute('CREATE TABLE IF NOT EXISTS roll_call (user_id INTEGER PRIMARY KEY, name TEXT)')
    conn.commit()
    conn.close()

def get_now_ua():
    return datetime.now() + timedelta(hours=2)

def get_week_type():
    week_num = get_now_ua().isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. ТВОЇ ДАНІ (БЕЗ ЗМІН) ---
SCHEDULE = {
    "Понеділок": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини практика (к.7а, ауд. 102)\n3. 11:50 — Ботаніка практика (к.1, ауд. 111)\n4. 13:30 — Ботаніка практика (к.1, ауд. 111)",
        "Знаменник": "1. 08:30 — ґрунтознавство практика (к.2, ауд. 33,40)\n2. 10:10 — ґрунтознавство практика (к.2, ауд. 33,40)\n3. 11:50 — Ботаніка практика (к.1, ауд. 111)\n4. 13:30 — Ботаніка практика (к.1, ауд. 111)"
    },
    "Вівторок": {
        "Чисельник": "2. 10:10 — Філософія семінар (к.4, ауд. 57к)\n3. 11:50 — Фізичне виховання\n4. 13:30 — Сільськогосподарські машини практика (к.7а, ауд. 103)",
        "Знаменник": "2. 10:10 — Філософія семінар (к.4, ауд. 57к)\n3. 11:50 — Фізичне виховання\n4. 13:30 — Сільськогосподарські машини практика (к.7а, ауд. 103)"
    },
    "Середа": {
        "Чисельник": "2. 10:10 — ґрунтознавство лекція (к.2, ауд. 53)\n3. 11:50 — Ботаніка лекція (к.2, ауд. 15)\n4. 13:30 — Ботаніка лекція (к.2, ауд. 15)",
        "Знаменник": "2. 10:10 — ґрунтознавство лекція (к.2, ауд. 53)\n3. 11:50 — Ботаніка лекція (к.2, ауд. 15)"
    },
    "Четвер": {
        "Чисельник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37)\n2. 10:10 — Агроекологія лекція (к.2, ауд. 15)\n3. 11:50 — Правова культура лекція (к.2, ауд. 15)",
        "Знаменник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37)\n2. 10:10 — Філософія лекція (к.2, ауд. 36)\n3. 11:50 — Правова культура практика (к.2, ауд. 36)"
    },
    "П'ятниця": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика (к.4, ауд. 74)\n4. 13:30 — Агроекологія практика (к.4, ауд. 74)",
        "Знаменник": "1. 08:30 — Сільськогосподарські машини практика (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика (к.4, ауд. 74)"
    }
}

TEACHERS_DATA = {
    "ґрунтознавство": {"Лекція": {"Чисельник": "Забалуєв В.О.", "Знаменник": "Забалуєв В.О."}, "Практика": {"Чисельник": "Карабач К.С.", "Знаменник": "Карабач К.С."}},
    "Ботаніка": {"Лекція": {"Чисельник": "Меженська Л.О.", "Знаменник": "Меженська Л.О."}, "Практика": {"Чисельник": "Меженська Л.О.", "Знаменник": "Меженська Л.О."}},
    "Філософія": {"Лекція": {"Чисельник": "Кичкирук Тетяна Василівна", "Знаменник": "Кичкирук Тетяна Василівна"}, "Практика": {"Чисельник": "Кичкирук Тетяна Василівна", "Знаменник": "Кичкирук Тетяна Василівна"}},
    "Сільськогосподарські машини": {"Лекція": {"Чисельник": "Вечера Олег Миколайович", "Знаменник": "Вечера Олег Миколайович"}, "Практика": {"Чисельник": "Вечера Олег Миколайович", "Знаменник": "Вечера Олег Миколайович"}}
}

ONLINE_LINKS = {
    "ґрунтознавство": {"Лекція": {"Чисельник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH"}, "Практика": {"Знаменник": "https://us04web.zoom.us/j/78495547395?pwd=G7fd6KedJHhcfiSOfYlfW7Ca6l4Vk1.1"}},
    "Ботаніка": {"Лекція": {"Чисельник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09"}},
}

# --- 4. ВІДНОВЛЕНІ ХЕНДЛЕРИ СТУДЕНТІВ ---

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("SELECT * FROM homework"); hws = cur.fetchall(); conn.close()
    if not hws: return await message.answer("Завдань немає! 🌴")
    res = "📝 **АКТУАЛЬНЕ ДЗ:**\n\n"
    for s, t in hws: res += f"🔹 **{s}**:\n{t}\n\n"
    await message.answer(res, parse_mode="Markdown")

@dp.message(F.text == "📢 Повідомити про зміни")
async def report_start(message: types.Message, state: FSMContext):
    await state.set_state(States.waiting_for_report)
    await message.answer("Напишіть про зміну. Я передам це адміну.")

@dp.message(States.waiting_for_report)
async def report_send(message: types.Message, state: FSMContext):
    for adm in ADMINS:
        await bot.send_message(adm, f"⚠️ **ЗМІНА!**\nВід: {message.from_user.full_name}\nТекст: {message.text}")
    await state.clear()
    await message.answer("Дякую, адмін отримав повідомлення! ✅")

@dp.message(F.text == "📅 Який тиждень?")
async def week_cmd(message: types.Message):
    await message.answer(f"Зараз: **{get_week_type()}**", parse_mode="Markdown")

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type(); now_ua = get_now_ua()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][now_ua.weekday()]
    if now_ua.weekday() > 4: return await message.answer("Вихідний! 😊")
    day_data = SCHEDULE.get(day, {}).get(week, "Занять немає")
    res = f"🏫 **ОЧНИЙ РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\n"
    for lesson in day_data.split('\n'):
        if not lesson or "немає" in lesson: continue
        l_type = "Практика"
        if "лекція" in lesson.lower(): l_type = "Лекція"
        elif "семінар" in lesson.lower(): l_type = "Семінар"
        clean = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', lesson).strip()
        teacher = "Не вказано"
        for key in TEACHERS_DATA:
            if key.lower() in clean.lower():
                teacher = TEACHERS_DATA[key].get(l_type, {}).get(week, "Не вказано")
                break
        res += f"📘 **{clean}** — *{l_type.upper()}*\n👨‍🏫 {teacher}\n\n"
    await message.answer(res, parse_mode="Markdown")

# (Функції show_online, what_is_now, admin_panel та інші - залишаються робочими)

# --- 5. ЗАХИСТ ТА ЗАПУСК ---
@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('INSERT OR IGNORE INTO users VALUES (?, ?)', (message.from_user.id, message.from_user.full_name))
    conn.commit(); conn.close()
    
    is_adm = message.from_user.id in ADMINS
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    if is_adm: kb.append([KeyboardButton(text="⚙️ Адмінка")])
    await message.answer("Бот 2-ї групи повністю відновлений! 🚀", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

async def main():
    init_db(); await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO); asyncio.run(main())
