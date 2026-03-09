import asyncio
import sqlite3
import logging
import os
import re
from datetime import datetime, time, timedelta
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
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

# --- 2. БАЗА ДАНИХ ТА ЧАС ---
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
        "Знаменник": "1. 08:30 — Сільськогосподарські машини практика (к.11, ауд. 136)\n2. 10:10 — Сільськогосподарські машини лекція (к.11, ауд. 136)\n3. 11:50 — Агрометеорологія практика (к.4, ауд. 74)"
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

ONLINE_LINKS = {
    "ґрунтознавство": {
        "Лекція": {"Чисельник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH", "Знаменник": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH"},
        "Практика": {"Чисельник": "", "Знаменник": "https://us04web.zoom.us/j/9611234099?pwd=cWh5SnRhS2VJVG9sdkZKSTI2MDVvQT09&omn=77923259945"}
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
        "Практика": {"Чисельник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1", "Знаменник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1"},
        "Семінар": {"Чисельник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1", "Знаменник": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1"}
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

# --- 4. ХЕНДЛЕРИ РОЗКЛАДУ ---

@dp.message(F.text == "🏫 Очний розклад")
async def show_offline(message: types.Message):
    week = get_week_type()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][get_now_ua().weekday()]
    if get_now_ua().weekday() > 4: return await message.answer("Вихідний! 😊")
    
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
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][get_now_ua().weekday()]
    if get_now_ua().weekday() > 4: return await message.answer("Вихідний! 😊")
    
    day_data = SCHEDULE.get(day, {}).get(week, "")
    res = f"🌐 **ОНЛАЙН РОЗКЛАД ({week})**\n📅 {day}\n────────────────────\n"
    kb = []
    for lesson in day_data.split('\n'):
        if not lesson: continue
        l_type = "Практика"
        if "лекція" in lesson.lower(): l_type = "Лекція"
        elif "семінар" in lesson.lower(): l_type = "Семінар"
        clean = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', lesson).strip()
        teacher, link = "Не вказано", ""
        for key in TEACHERS_DATA:
            if key.lower() in clean.lower():
                teacher = TEACHERS_DATA[key].get(l_type, {}).get(week, "Не вказано")
                link = ONLINE_LINKS.get(key, {}).get(l_type, {}).get(week, "")
                break
        res += f"📘 **{clean}** ({l_type})\n👨‍🏫 {teacher}\n\n"
        if link: kb.append([InlineKeyboardButton(text=f"🔗 {clean[:15]}...", url=link)])
    await message.answer(res, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None, parse_mode="Markdown")

# --- 5. ДИНАМІКА ---

@dp.message(F.text == "🔎 Що зараз?")
async def what_is_now(message: types.Message):
    now = get_now_ua().time()
    week = get_week_type()
    day_name = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][get_now_ua().weekday()]
    if get_now_ua().weekday() > 4: return await message.answer("Вихідний! Відпочивайте. 😊")

    day_data = SCHEDULE.get(day_name, {}).get(week, "")
    curr_num = next((num for s, e, num in LESSON_TIMES if s <= now <= e), None)
    next_num = next((num for s, e, num in LESSON_TIMES if now < s), None)

    found_c = next((l for l in day_data.split('\n') if curr_num and l.strip().startswith(f"{curr_num}.")), None)
    found_n = next((l for l in day_data.split('\n') if next_num and l.strip().startswith(f"{next_num}.")), None)

    res = f"🕒 **Зараз: {now.strftime('%H:%M')}**\n\n"
    res += f"📘 **Йде пара:**\n{found_c if found_c else 'Зараз перерва або пар немає.'}\n\n"
    res += f"⏭ **Наступна пара:**\n{found_n if found_n else 'На сьогодні все!'}"
    await message.answer(res, parse_mode="Markdown")

# --- 6. ФІДБЕК ТА АДМІНКА ---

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

@dp.message(F.text == "⚙️ Адмінка", lambda m: m.from_user.id in ADMINS)
async def admin_panel(message: types.Message):
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="admin_start_roll")],
        [InlineKeyboardButton(text="📊 Присутні / Відсутні", callback_data="admin_show_roll")],
        [InlineKeyboardButton(text="👥 Список студентів", callback_data="admin_list_users")],
        [InlineKeyboardButton(text="🚫 Бан", callback_data="admin_ban"), 
         InlineKeyboardButton(text="🔓 Розбан", callback_data="admin_unban")],
        [InlineKeyboardButton(text="🧪 Діагностика", callback_data="admin_diag")]
    ]
    await message.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

# (ОБРОБНИКИ АДМІН-ФУНКЦІЙ)

@dp.callback_query(F.data == "admin_show_roll")
async def show_roll_report(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    all_users = conn.execute('SELECT user_id, name FROM users').fetchall()
    present_users = conn.execute('SELECT user_id, name FROM roll_call').fetchall()
    conn.close()
    if not all_users: return await cb.message.answer("База студентів порожня.")
    p_ids = {u[0] for u in present_users}
    absent = [u[1] for u in all_users if u[0] not in p_ids]
    res = f"📊 **ЗВІТ ПЕРЕКЛИЧКИ**\n✅ Присудні: {len(present_users)}\n❌ Відсутні: {len(absent)}\n\n"
    res += "**ВІДСУТНІ:**\n" + ("\n".join([f"{i+1}. {name}" for i, name in enumerate(absent)]) if absent else "_Всі є!_")
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

@dp.callback_query(F.data == "admin_list_users")
async def list_us_cb(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH); us = conn.execute('SELECT user_id, name FROM users').fetchall(); conn.close()
    res = "👥 **СТУДЕНТИ:**\n" + "\n".join([f"{i+1}. {u[1]} — ID: `{u[0]}`" for i, u in enumerate(us)])
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

@dp.callback_query(F.data == "admin_broadcast")
async def bc_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("Введіть текст оголошення:"); await state.set_state(States.waiting_for_broadcast); await cb.answer()

@dp.message(States.waiting_for_broadcast)
async def bc_send(message: types.Message, state: FSMContext):
    conn = sqlite3.connect(DB_PATH); us = conn.execute('SELECT user_id FROM users').fetchall(); conn.close()
    c = 0
    for u in us:
        try: await bot.send_message(u[0], f"📢 **ВАЖЛИВО:**\n\n{message.text}"); c += 1
        except: continue
    await message.answer(f"✅ Відправлено {c} студентам."); await state.clear()

@dp.callback_query(F.data == "admin_ban")
async def ban_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("ID для бану:"); await state.set_state(States.waiting_for_ban_id); await cb.answer()

@dp.message(States.waiting_for_ban_id)
async def ban_proc(message: types.Message, state: FSMContext):
    tid = int(message.text) if message.text.isdigit() else 0
    if tid in ADMINS: return await message.answer("❌ Адміна не можна.")
    conn = sqlite3.connect(DB_PATH); conn.execute('INSERT OR IGNORE INTO banned VALUES (?)', (tid,)); conn.commit(); conn.close()
    await message.answer(f"✅ ID {tid} в бані."); await state.clear()

@dp.callback_query(F.data == "admin_unban")
async def unban_start(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("ID для розбану:"); await state.set_state(States.waiting_for_unban_id); await cb.answer()

@dp.message(States.waiting_for_unban_id)
async def unban_proc(message: types.Message, state: FSMContext):
    conn = sqlite3.connect(DB_PATH); conn.execute('DELETE FROM banned WHERE user_id = ?', (int(message.text),)); conn.commit(); conn.close()
    await message.answer("✅ Розбанено."); await state.clear()

@dp.callback_query(F.data == "admin_start_roll")
async def roll_start_cb(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH); conn.execute('DELETE FROM roll_call'); conn.commit()
    us = conn.execute('SELECT user_id FROM users').fetchall(); conn.close()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🙋‍♂️ Я ТУТ!", callback_data="mark_present")]])
    for u in us:
        try: await bot.send_message(u[0], "🔔 **ПЕРЕКЛИЧКА!**", reply_markup=kb)
        except: continue
    await cb.message.answer("🚀 Запущено!"); await cb.answer()

@dp.callback_query(F.data == "mark_present")
async def mark_pr_cb(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH); conn.execute('INSERT OR IGNORE INTO roll_call VALUES (?, ?)', (cb.from_user.id, cb.from_user.full_name))
    conn.commit(); conn.close(); await cb.answer("✅ Відмічено!"); await cb.message.edit_text("✅ Ти відмітився.")

@dp.callback_query(F.data == "admin_diag")
async def diag_cb(cb: types.CallbackQuery):
    rep = "🧪 **ТЕХНІЧНИЙ ЗВІТ**\n\n"
    for d, w in SCHEDULE.items():
        rep += f"📅 **{d.upper()}**\n"
        for t, txt in w.items(): rep += f"🔹 *{t}:*\n`{txt}`\n"
        rep += "───────────────\n"
    await cb.message.answer(rep, parse_mode="Markdown"); await cb.answer()

# --- 7. ДОМАШНЄ ЗАВДАННЯ ---

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(message: types.Message):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("SELECT * FROM homework"); hws = cur.fetchall(); conn.close()
    if not hws: return await message.answer("Завдань немає! 🌴")
    res = "📝 **АКТУАЛЬНЕ ДЗ:**\n\n" + "\n".join([f"🔹 **{s}**:\n{t}" for s, t in hws])
    await message.answer(res, parse_mode="Markdown")

@dp.callback_query(F.data == "admin_edit_hw")
async def edit_hw_start(cb: types.CallbackQuery):
    subs = ["ґрунтознавство", "Ботаніка", "Філософія", "Сільськогосподарські машини", "Агрометеорологія", "Правова культура", "Агроекологія"]
    kb = [[InlineKeyboardButton(text=s, callback_data=f"edit_hw_{s}")] for s in subs]
    await cb.message.edit_text("Оберіть предмет:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data.startswith("edit_hw_"))
async def edit_hw_get(cb: types.CallbackQuery, state: FSMContext):
    s = cb.data.replace("edit_hw_", ""); await state.update_data(c=s); await state.set_state(States.waiting_for_hw_text)
    await cb.message.answer(f"Введіть ДЗ для {s}:"); await cb.answer()

@dp.message(States.waiting_for_hw_text)
async def hw_save(message: types.Message, state: FSMContext):
    data = await state.get_data(); s = data['c']
    conn = sqlite3.connect(DB_PATH); conn.execute("INSERT OR REPLACE INTO homework VALUES (?, ?)", (s, message.text)); conn.commit(); conn.close()
    await message.answer("✅ Оновлено!"); await state.clear()

# --- 8. ЗАПУСК ТА ЗАХИСТ ---

@dp.message(Command("start"))
async def start_cmd(message: types.Message):
    conn = sqlite3.connect(DB_PATH); conn.execute('INSERT OR IGNORE INTO users VALUES (?, ?)', (message.from_user.id, message.from_user.full_name)); conn.commit(); conn.close()
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    if message.from_user.id in ADMINS: kb.append([KeyboardButton(text="⚙️ Адмінка")])
    await message.answer("Бот 2-ї групи оновлений! 🚀", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

@dp.message(F.text == "📅 Який тиждень?")
async def week_cmd(message: types.Message):
    await message.answer(f"Зараз: **{get_week_type()}**", parse_mode="Markdown")

@dp.message()
async def check_ban_middleware(message: types.Message):
    conn = sqlite3.connect(DB_PATH)
    banned = conn.execute('SELECT 1 FROM banned WHERE user_id = ?', (message.from_user.id,)).fetchone()
    conn.close()
    if banned: return 

async def main():
    init_db(); await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO); asyncio.run(main())

