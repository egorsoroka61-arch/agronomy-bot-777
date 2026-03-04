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

# --- 3. ДАНІ РОЗКЛАДУ, ВИКЛАДАЧІВ ТА ЛІНКІВ ---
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
        "Чисельник": "2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика\n4. 13:30 — Агроекологія практика (к.4, ауд. 74)",
        "Знаменник": "1. 08:30 — Сільськогосподарські машини практика (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика"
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
        "Лекція": {"Чисельник": "Попова О.В.", "Знаменник": ""},
        "Практика": {"Чисельник": "", "Знаменник": "Панталієнко Т.П."}
     },
        "Філософія": {
            "Лекція": {"Чисельник": "Кичкирук Тетяна Василівна", "Знаменник": "Кичкирук Тетяна Василівна"},
            "Практика": {"Чисельник": "Кичкирук Тетяна Василівна", "Знаменник": "Кичкирук Тетяна Василівна"}
        },
        "Сільськогосподарські машини": {
            "Лекція": {"Чисельник": "Вечера Олег Миколайович", "Знаменник": "Вечера Олег Миколайович"},
            "Практика": {"Чисельник": "Вечера Олег Миколайович", "Знаменник": "Вечера Олег Миколайович"}
        },
        "Агрометеорологія": {
            "Лекція": {"Чисельник": "Скриник Олеся Анатаїсівна", "Знаменник": "Скриник Олеся Анатаїсівна"},
            "Практика": {"Чисельник": "Завгородня С.В.", "Знаменник": "Завгородня С.В."}
        },
        "Агроекологія": {
            "Лекція": {"Чисельник": "Міняйло Анатолій", "Знаменник": "Міняйло Анатолій"},
            "Практика": {"Чисельник": "Сербенюк Ганна Анатоліївна", "Знаменник": "Сербенюк Ганна Анатоліївна"}
    }
}

ONLINE_LINKS = {
    "ґрунтознавство": {
        "Лекція": {"Чисельник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH", "Знаменник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH"},
        "Практика": {"Чисельник": "", "Знаменник": "https://us04web.zoom.us/j/78495547395?pwd=G7fd6KedJHhcfiSOfYlfW7Ca6l4Vk1.1"}
         },
        "Ботаніка": {
            "Лекція": {"Чисельник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09", "Знаменник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09"},
            "Практика": {"Чисельник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09", "Знаменник": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09"}
        },
        "Правова культура": {
            "Лекція": {"Чисельник": "https://meet.google.com/tro-apjn-qxa", "Знаменник": "https://meet.google.com/tro-apjn-qxa"},
            "Практика": {"Чисельник": "https://meet.google.com/pqu-mkay-ovk", "Знаменник": "https://meet.google.com/pqu-mkay-ovk"}
        },
        "Філософія": {
            "Лекція": {"Чисельник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1", "Знаменник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1"},
            "Практика": {"Чисельник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1", "Знаменник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1"}
        },
        "Агрометеорологія": {
            "Лекція": {"Чисельник": "https://nubip-edu-ua.zoom.us/j/9587441507?pwd=VW1GSVR0ejRzRzJ6aWp3OHhjeWphdz09", "Знаменник": "https://nubip-edu-ua.zoom.us/j/9587441507?pwd=VW1GSVR0ejRzRzJ6aWp3OHhjeWphdz09"},
            "Практика": {"Чисельник": "https://meet.google.com/arv-dvtr-mhz", "Знаменник": "https://meet.google.com/arv-dvtr-mhz"}
        },
        "Агроекологія": {
            "Лекція": {"Чисельник": "https://meet.google.com/gbg-yotb-kvx?hs=224", "Знаменник": ""},
            "Практика": {"Чисельник": "https://us05web.zoom.us/j/88065987617?pwd=dHdwK3pOMFNiYTFJZHQwdzI5cE5kdz09", "Знаменник": ""}
        },
        "Сільськогосподарські машини": {
            "Лекція": {"Чисельник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1", "Знаменник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1"},
            "Практика": {"Чисельник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1", "Знаменник": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1"}

    }
}

# --- 4. РОБОТА З РОЗКЛАДОМ ---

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
        l_type = "Практика"
        if "лекція" in lesson.lower(): l_type = "Лекція"
        elif "семінар" in lesson.lower(): l_type = "Семінар"
        
        clean = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', lesson).strip()
        
        teacher = "Не вказано"
        link = ""
        for key in TEACHERS_DATA:
            if key.lower() in clean.lower():
                teacher = TEACHERS_DATA[key].get(l_type, {}).get(week, "Не вказано")
                link = ONLINE_LINKS.get(key, {}).get(l_type, {}).get(week, "")
                break
        
        res += f"📘 **{clean}** ({l_type})\n👨‍🏫 {teacher}\n\n"
        if link:
            kb.append([InlineKeyboardButton(text=f"🔗 {clean[:15]}...", url=link)])
            
    await message.answer(res, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None, parse_mode="Markdown")

# --- 5. АДМІНКА ТА ДЗ ---

@dp.message(F.text == "⚙️ Адмінка")
async def admin_panel(message: types.Message):
    if message.from_user.id not in ADMINS: return
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="🔍 Діагностика", callback_data="admin_diag")]
    ]
    await message.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data == "admin_diag")
async def diag_cb(callback: types.CallbackQuery):
    report = "🧪 **ТЕХНІЧНИЙ ЗВІТ**\n\n"
    for day, weeks in SCHEDULE.items():
        report += f"📅 **{day.upper()}**\n"
        for w, text in weeks.items(): report += f"🔹 *{w}:*\n`{text}`\n"
        report += "───────────────\n"
    await callback.message.answer(report, parse_mode="Markdown")
    await callback.answer()

@dp.callback_query(F.data == "admin_edit_hw")
async def edit_hw_cb(callback: types.CallbackQuery):
    subjects = list(TEACHERS_DATA.keys())
    kb = [[InlineKeyboardButton(text=s, callback_data=f"edit_hw_{s}")] for s in subjects]
    await callback.message.edit_text("Обери предмет:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data.startswith("edit_hw_"))
async def sub_hw_cb(callback: types.CallbackQuery, state: FSMContext):
    sub = callback.data.replace("edit_hw_", "")
    await state.update_data(curr_sub=sub)
    await state.set_state(AdminStates.waiting_for_hw_text)
    await callback.message.answer(f"Напиши ДЗ для **{sub}** (або '-' для видалення):")
    await callback.answer()

@dp.message(AdminStates.waiting_for_hw_text)
async def save_hw(message: types.Message, state: FSMContext):
    data = await state.get_data()
    sub = data['curr_sub']
    conn = sqlite3.connect(DB_PATH); cursor = conn.cursor()
    if message.text == "-": cursor.execute("DELETE FROM homework WHERE subject = ?", (sub,))
    else: cursor.execute("INSERT OR REPLACE INTO homework VALUES (?, ?)", (sub, message.text))
    conn.commit(); conn.close(); await state.clear()
    await message.answer("✅ Оновлено!")

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message):
    conn = sqlite3.connect(DB_PATH); cursor = conn.cursor()
    cursor.execute("SELECT * FROM homework"); hw_list = cursor.fetchall(); conn.close()
    if not hw_list: return await message.answer("Завдань немає! 🌴")
    res = "📝 **АКТУАЛЬНЕ ДЗ:**\n\n"
    for s, t in hw_list: res += f"🔹 **{s}**:\n{t}\n\n"
    await message.answer(res, parse_mode="Markdown")

# --- 6. ЗАПУСК ---

@dp.message(Command("start"))
async def start(message: types.Message):
    is_admin = message.from_user.id in ADMINS
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="📝 Домашнє завдання"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    if is_admin: kb.append([KeyboardButton(text="⚙️ Адмінка")])
    await message.answer("Бот 2-ї групи повністю відновлений! 🚀", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

@dp.message(F.text == "📅 Який тиждень?")
async def check_week(message: types.Message):
    await message.answer(f"Зараз іде: **{get_week_type()}**", parse_mode="Markdown")

async def main():
    init_db()
    await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
