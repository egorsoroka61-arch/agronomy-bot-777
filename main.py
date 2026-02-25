import asyncio
import sqlite3
import logging
import os
from datetime import datetime
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import ReplyKeyboardMarkup, KeyboardButton

# --- 1. НАЛАШТУВАННЯ ---
API_TOKEN = os.getenv('8665781518:AAHTbqZDoWo1KZGHOAYQXEoSd8pB_C-bLH4')
ADMINS = [595241633, 1604690472] # Твої ID зі скриншоту
DB_PATH = '/app/data/group_bot.db'

bot = Bot(token=API_TOKEN)
dp = Dispatcher()

# Стан для адмінки
class AdminStates(StatesGroup):
    waiting_for_hw_text = State()

# --- 2. АВТОМАТИКА ТИЖНІВ ---
def get_week_type():
    week_num = datetime.now().isocalendar()[1]
    return "Знаменник" if week_num % 2 == 0 else "Чисельник"

# --- 3. БАЗА ДАНИХ ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)')
    conn.commit()
    conn.close()

# --- 4. КЛАВІАТУРА ---
def main_menu():
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="📝 Домашнє завдання"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)

# --- 5. ОБРОБКА КОМАНД ---

@dp.message(Command("start"))
async def start(message: types.Message):
    await message.answer("Бот запущений та працює автономно! 🚀", reply_markup=main_menu())

@dp.message(F.text == "📅 Який тиждень?")
async def show_week(message: types.Message):
    current_week = get_week_type()
    await message.answer(f"📅 Зараз іде тиждень: **{current_week}**", parse_mode="Markdown")

@dp.message(F.text == "🌐 Онлайн заняття")
async def show_links(message: types.Message):
    text = "🔗 **Посилання на пари:**\n[Тут твої посилання з минулого коду]"
    await message.answer(text, parse_mode="Markdown")

# --- 6. ЗАПУСК ---
async def main():
    init_db()
    logging.info("Бот успішно стартував!")
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())

