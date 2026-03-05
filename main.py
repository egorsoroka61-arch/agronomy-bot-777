import asyncio
import sqlite3
import logging
import os
import re
from datetime import datetime, time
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

# Розклад дзвінків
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

def get_week_type():
    week_num = datetime.now().isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. ДАНІ РОЗКЛАДУ (БЕЗ ЗМІН) ---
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
        "Знаменник": "1. 08:30 — Сільськогосподарські машини practice (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика (к.4, ауд. 74)"
    }
}

TEACHERS_DATA = {
    "ґрунтознавство": {
        "Лекція": {"Чисельник": "Забалуєв В.О.", "Знаменник": "Забалуєв В.О."},
        "Практика": {"Чисельник": "Карабач К.С.", "Знаменник": "Карабач К.С."}
    },
    "Ботаніка": {
        "Лекція": {"Чисельник": "Меженська Л.О.", "Знаменник": "Меженська Л.О."},
        "Практика": {"Чисельник": "Меженська Л.О.", "Знаменник": "Меженська Л.О."}
    },
    "Правова культура": {
        "Лекція": {"Чисельник": "Попова О.В.", "Знаменник": "Попова О.В."},
        "Практика": {"Чисельник": "Панталієнко Т.П.", "Знаменник": "Панталієнко Т.П."}
    },
    "Філософія": {
        "Лекція": {"Чисельник": "Кичкирук Т.В.", "Знаменник": "Кичкирук Т.В."},
        "Практика": {"Чисельник": "Кичкирук Т.В.", "Знаменник": "Кичкирук Т.В."},
        "Семінар": {"Чисельник": "Кичкирук Т.В.", "Знаменник": "Кичкирук Т.В."}
    },
    "Сільськогосподарські машини": {
        "Лекція": {"Чисельник": "Вечера О.М.", "Знаменник": "Вечера О.М."},
        "Практика": {"Чисельник": "Вечера О.М.", "Знаменник": "Вечера О.М."}
    },
    "Агрометеорологія": {
        "Лекція": {"Чисельник": "Скриник О.А.", "Знаменник": "Скриник О.А."},
        "Практика": {"Чисельник": "Завгородня С.В.", "Знаменник": "Завгородня С.В."}
    },
    "Агроекологія": {
        "Лекція": {"Чисельник": "Міняйло А.", "Знаменник": "Міняйло А."},
        "Практика": {"Чисельник": "Сербенюк Г.А.", "Знаменник": "Сербенюк Г.А."}
    }
}

# (ONLINE_LINKS та інші розклади без змін...)

# --- 4. ХЕНДЛЕРИ РОЗКЛАДУ ---

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][datetime.now().weekday()]
    if datetime.now().weekday() > 4: return await message.answer("Вихідний! 😊")
    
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

# (Функції show_online, what_is_now, report_send залишаються без змін)

# --- 5. РОЗШИРЕНА АДМІНКА (З ІНТЕГРОВАНИМ ПУНКТОМ 3) ---

@dp.message(F.text == "⚙️ Адмінка")
async def admin_panel(message: types.Message):
    if message.from_user.id not in ADMINS: return
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="admin_start_roll")],
        [InlineKeyboardButton(text="📊 Звіт присутніх/відсутніх", callback_data="admin_show_roll"),
         InlineKeyboardButton(text="👥 Список студентів", callback_data="admin_list_users")],
        [InlineKeyboardButton(text="🚫 Бан", callback_data="admin_ban"), 
         InlineKeyboardButton(text="🔓 Розбан", callback_data="admin_unban")],
        [InlineKeyboardButton(text="🧪 Діагностика", callback_data="admin_diag")]
    ]
    await message.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

# ТУТ РЕАЛІЗОВАНО ПУНКТ 3: ЗВІТ ПРИСУТНІХ ТА ВІДСУТНІХ
@dp.callback_query(F.data == "admin_show_roll")
async def show_roll_with_absent(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    all_users = conn.execute('SELECT user_id, name FROM users').fetchall()
    present_users = conn.execute('SELECT user_id, name FROM roll_call').fetchall()
    conn.close()
    
    if not all_users:
        return await cb.message.answer("База студентів порожня. Нікого порівнювати. 🤷‍♂️")

    present_ids = {u[0] for u in present_users}
    absent_list = [u[1] for u in all_users if u[0] not in present_ids]
    
    res = "📊 **ІНТЕЛЕКТУАЛЬНИЙ ЗВІТ ПЕРЕКЛИЧКИ**\n"
    res += "────────────────────\n\n"
    
    res += f"✅ **ПРИСУТНІ ({len(present_users)}):**\n"
    if present_users:
        for i, u in enumerate(present_users, 1): res += f"{i}. {u[1]}\n"
    else: res += "_Ніхто не відмітився_\n"
        
    res += f"\n❌ **ВІДСУТНІ ({len(absent_list)}):**\n"
    if absent_list:
        for i, name in enumerate(absent_list, 1): res += f"{i}. {name}\n"
    else: res += "_Всі на місці!_ 🎉"
    
    res += f"\n\n🕒 _Звіт сформовано о {datetime.now().strftime('%H:%M')}_"
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

# (Решта адмінських функцій: розсилка, бан, список користувачів - залишаються як були)

# --- 6. ЗАПУСК ТА ЗАХИСТ ---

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
    await message.answer("Бот 2-ї групи оновлений! 🚀", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

# (Запуск бота без змін...)
async def main():
    init_db(); await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO); asyncio.run(main())
