import asyncio
import sqlite3
import logging
import os
import re
from datetime import datetime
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

# Стани для адмінки
class AdminStates(StatesGroup):
    waiting_for_hw_text = State()

# --- 2. БАЗА ДАНИХ ТА АВТОМАТИКА ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    # Створюємо таблицю ДЗ, якщо вона зникла
    cursor.execute('CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)')
    conn.commit()
    conn.close()

def get_week_type():
    week_num = datetime.now().isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. РОЗКЛАД (БЕЗ ЗМІН) ---
SCHEDULE = {
    "Понеділок": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини лекція (к.7а, ауд. 102)\n3. 11:50 — Ботаніка лекція (к.1, ауд. 111)\n4. 13:30 — Ботаніка лекція (к.1, ауд. 111)",
        "Знаменник": "1. 08:30 — ґрунтознавство лекція (к.2, ауд. 33,40)\n2. 10:10 — ґрунтознавство лекція (к.2, ауд. 33,40)\n3. 11:50 — Ботаніка лекція (к.1, ауд. 111)\n4. 13:30 — Ботаніка лекція (к.1, ауд. 111)"
    },
    "Вівторок": {
        "Чисельник": "2. 10:10 — Філософія лекція (к.4, ауд. 57к)\n3. 11:50 — Фізичне виховання\n4. 13:30 — Сільськогосподарські машини лекція (к.7а, ауд. 103)",
        "Знаменник": "2. 10:10 — Філософія лекція (к.4, ауд. 57к)\n3. 11:50 — Фізичне виховання\n4. 13:30 — Сільськогосподарські машини лекція (к.7а, ауд. 103)"
    },
    "Середа": {
        "Чисельник": "2. 10:10 — ґрунтознавство лекція (к.2, ауд. 53)\n3. 11:50 — Ботаніка лекція (к.2, ауд. 15)\n4. 13:30 — Ботаніка лекція (к.2, ауд. 15)",
        "Знаменник": "2. 10:10 — ґрунтознавство лекція (к.2, ауд. 53)\n3. 11:50 — Ботаніка лекція (к.2, ауд. 15)"
    },
    "Четвер": {
        "Чисельник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37)\n2. 10:10 — Агроекологія лекція (к.2, ауд. 15)\n3. 11:50 — Правова культура практика (к.2, ауд. 15)",
        "Знаменник": "1. 08:30 — Агрометеорологія лекція (к.4, ауд. 37)\n2. 10:10 — Філософія лекція (к.2, ауд. 36)\n3. 11:50 — Правова культура практика (к.2, ауд. 36)"
    },
    "П'ятниця": {
        "Чисельник": "2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика\n4. 13:30 — Агроекологія практика (к.4, ауд. 74)",
        "Знаменник": "1. 08:30 — Сільськогосподарські машини практика (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика"
    }
}

# --- 4. ХЕНДЛЕРИ ДЗ ТА АДМІНКИ (ПОВЕРНУТО) ---

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message):
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute("SELECT * FROM homework")
    hw_list = cursor.fetchall()
    conn.close()
    if not hw_list: return await message.answer("Завдань немає! 🌴")
    res = "📝 **АКТУАЛЬНЕ ДЗ:**\n\n"
    for sub, task in hw_list: res += f"🔹 **{sub}**:\n{task}\n\n"
    await message.answer(res, parse_mode="Markdown")

@dp.message(F.text == "⚙️ Адмінка")
async def admin_panel(message: types.Message):
    if message.from_user.id not in ADMINS: return
    kb = [[InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")]]
    await message.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data == "admin_edit_hw")
async def start_edit_hw(callback: types.CallbackQuery):
    subjects = ["ґрунтознавство", "Ботаніка", "Філософія", "Сільгосп машини", "Агрометеорологія", "Правова культура", "Агроекологія"]
    kb = [[InlineKeyboardButton(text=s, callback_data=f"edit_hw_{s}")] for s in subjects]
    await callback.message.edit_text("Обери предмет для ДЗ:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data.startswith("edit_hw_"))
async def get_subject_for_hw(callback: types.CallbackQuery, state: FSMContext):
    subject = callback.data.replace("edit_hw_", "")
    await state.update_data(curr_sub=subject)
    await state.set_state(AdminStates.waiting_for_hw_text)
    await callback.message.answer(f"Напиши ДЗ для **{subject}** (або '-' для видалення):")
    await callback.answer()

@dp.message(AdminStates.waiting_for_hw_text)
async def save_hw(message: types.Message, state: FSMContext):
    data = await state.get_data()
    sub = data['curr_sub']
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    if message.text == "-":
        cursor.execute("DELETE FROM homework WHERE subject = ?", (sub,))
    else:
        cursor.execute("INSERT OR REPLACE INTO homework VALUES (?, ?)", (sub, message.text))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(f"✅ Оновлено!")

# --- 5. ОНЛАЙН РОЗКЛАД (БЕЗ ЗМІН) ---
@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message):
    # (Тут залишається твоя робоча логіка з TEACHERS_DATA та LINKS_DATA)
    # ... скорочено для зручності, але в твоєму файлі все має бути повністю ...
    pass # Встав сюди свою функцію show_online повністю

@dp.message(Command("start"))
async def start(message: types.Message):
    is_admin = message.from_user.id in ADMINS
    kb = [[KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
          [KeyboardButton(text="📝 Домашнє завдання"), KeyboardButton(text="📅 Який тиждень?")]]
    if is_admin: kb.append([KeyboardButton(text="⚙️ Адмінка")])
    await message.answer("Бот працює! ДЗ та Адмінка полагоджені. 🚀", 
                         reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

async def main():
    init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
