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

class AdminStates(StatesGroup):
    waiting_for_hw_text = State()

# --- 2. БАЗА ДАНИХ ТА ТИЖДЕНЬ ---
def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('CREATE TABLE IF NOT EXISTS homework (subject TEXT PRIMARY KEY, task TEXT)')
    conn.commit()
    conn.close()

def get_week_type():
    week_num = datetime.now().isocalendar()[1]
    return "Знаменник" if week_num % 2 != 0 else "Чисельник"

# --- 3. ПОВНИЙ РОЗКЛАД (АГРО-25002б) ---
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

ONLINE_LINKS = {
    "ґрунтознавство": "https://us05web.zoom.us/j/6424477381",
    "Ботаніка": "https://us05web.zoom.us/j/4317764346",
    "Філософія": "https://us04web.zoom.us/j/71119670230",
    "Сільгосп машини": "https://us04web.zoom.us/j/3572859845",
    "Агрометеорологія": "https://nubip-edu-ua.zoom.us/j/9587441507",
    "Агроекологія": "https://meet.google.com/gbg-yotb-kvx",
    "Правова культура": "https://meet.google.com/tro-apjn-qxa"
}

# --- 4. АДМІНСЬКА ДІАГНОСТИКА ---

@dp.message(F.text == "🔍 Повна діагностика")
async def admin_full_diagnosis(message: types.Message):
    if message.from_user.id not in ADMINS: return
    
    report = "🧪 **ТЕХНІЧНИЙ ЗВІТ РОЗКЛАДУ (2 ГРУПА)**\n\n"
    for day, weeks in SCHEDULE.items():
        report += f"📅 --- **{day.upper()}** ---\n"
        for w_type, text in weeks.items():
            report += f"🔹 *{w_type}:*\n`{text}`\n"
        report += "────────────────────\n"
    
    report += "\n🌐 **ОНЛАЙН ПОСИЛАННЯ:**\n"
    for sub, link in ONLINE_LINKS.items():
        report += f"🔗 {sub}: `{link}`\n"
        
    if len(report) > 4096:
        for x in range(0, len(report), 4096):
            await message.answer(report[x:x+4096], parse_mode="Markdown")
    else:
        await message.answer(report, parse_mode="Markdown")

# --- 5. ХЕНДЛЕРИ РОЗКЛАДУ ---

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][datetime.now().weekday()]
    if datetime.now().weekday() > 4: return await message.answer("Вихідний! 😊")
    
    day_data = SCHEDULE.get(day, {})
    lessons_raw = day_data.get(week, "Занять немає")
    
    res = f"🏫 **ОЧНИЙ РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\n"
    for lesson in lessons_raw.split('\n'):
        if not lesson or "немає" in lesson: continue
        l_type = "ПРАКТИКА" if "практика" in lesson.lower() else "ЛЕКЦІЯ"
        clean = re.sub(r'(?i)\s*(лекція|практика)', '', lesson).strip()
        res += f"📘 {clean} — *{l_type}*\n"
    await message.answer(res, parse_mode="Markdown")

@dp.message(F.text == "🌐 Онлайн заняття")
async def show_online(message: types.Message):
    week = get_week_type()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][datetime.now().weekday()]
    if datetime.now().weekday() > 4: return await message.answer("Вихідний! 😊")
    
    day_data = SCHEDULE.get(day, {}).get(week, "")
    res = f"🌐 **ОНЛАЙН РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\n"
    kb = []
    
    for lesson in day_data.split('\n'):
        if not lesson: continue
        l_type = "Практика" if "практика" in lesson.lower() else "Лекція"
        clean = re.sub(r'(?i)\s*(лекція|практика)', '', lesson).strip()
        
        found_sub = next((s for s in ONLINE_LINKS if s.lower() in clean.lower()), None)
        if found_sub:
            link = ONLINE_LINKS[found_sub]
            res += f"📘 **{clean}** ({l_type})\n🔗 [Приєднатися]({link})\n\n"
            kb.append([InlineKeyboardButton(text=f"🔗 {found_sub}", url=link)])
            
    await message.answer(res, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None, parse_mode="Markdown", disable_web_page_preview=True)

# --- 6. ХЕНДЛЕРИ ДЗ ТА АДМІНКИ ---

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message):
    conn = sqlite3.connect(DB_PATH); cursor = conn.cursor()
    cursor.execute("SELECT * FROM homework"); hw_list = cursor.fetchall(); conn.close()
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
    await callback.message.edit_text("Обери предмет:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data.startswith("edit_hw_"))
async def get_subject_for_hw(callback: types.CallbackQuery, state: FSMContext):
    subject = callback.data.replace("edit_hw_", "")
    await state.update_data(curr_sub=subject); await state.set_state(AdminStates.waiting_for_hw_text)
    await callback.message.answer(f"Напиши ДЗ для **{subject}** (або '-' для видалення):"); await callback.answer()

@dp.message(AdminStates.waiting_for_hw_text)
async def save_hw(message: types.Message, state: FSMContext):
    data = await state.get_data(); sub = data['curr_sub']
    conn = sqlite3.connect(DB_PATH); cursor = conn.cursor()
    if message.text == "-": cursor.execute("DELETE FROM homework WHERE subject = ?", (sub,))
    else: cursor.execute("INSERT OR REPLACE INTO homework VALUES (?, ?)", (sub, message.text))
    conn.commit(); conn.close(); await state.clear(); await message.answer(f"✅ Оновлено!")

# --- 7. КОМАНДИ СТАРТУ ТА ТИЖНЯ ---

@dp.message(Command("start"))
async def start(message: types.Message):
    is_admin = message.from_user.id in ADMINS
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="📝 Домашнє завдання"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    if is_admin: kb.append([KeyboardButton(text="🔍 Повна діагностика"), KeyboardButton(text="⚙️ Адмінка")])
    await message.answer("Бот 2-ї групи готовий до роботи. 🚀", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

@dp.message(F.text == "📅 Який тиждень?")
async def check_week(message: types.Message):
    await message.answer(f"Зараз іде: **{get_week_type()}**", parse_mode="Markdown")

async def main():
    init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
