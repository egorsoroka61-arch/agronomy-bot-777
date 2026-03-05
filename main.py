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
    waiting_for_unban_id = State() # Нове: розбан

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
    now = datetime.now().time()
    week = get_week_type()
    day_name = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][datetime.now().weekday()]
    if datetime.now().weekday() > 4: return await message.answer("Вихідний! Відпочивайте. 😊")

    day_data = SCHEDULE.get(day_name, {}).get(week, "")
    curr_num = next((num for s, e, num in LESSON_TIMES if s <= now <= e), None)
    next_num = next((num for s, e, num in LESSON_TIMES if now < s), None)

    found_c = next((l for l in day_data.split('\n') if l.strip().startswith(f"{curr_num}.")), None) if curr_num else None
    found_n = next((l for l in day_data.split('\n') if l.strip().startswith(f"{next_num}.")), None) if next_num else None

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

# --- РОЗДІЛ: РОЗШИРЕНА АДМІНКА ---

@dp.message(F.text == "⚙️ Адмінка")
async def admin_panel(message: types.Message):
    if message.from_user.id not in ADMINS: return
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="📢 Розсилка групі", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Почати перекличку", callback_data="admin_start_roll")],
        [InlineKeyboardButton(text="📊 Присутні", callback_data="admin_show_roll"),
         InlineKeyboardButton(text="👥 Список студентів", callback_data="admin_list_users")],
        [InlineKeyboardButton(text="🚫 Бан", callback_data="admin_ban"), 
         InlineKeyboardButton(text="🔓 Розбан", callback_data="admin_unban")],
        [InlineKeyboardButton(text="🧪 Діагностика", callback_data="admin_diag")]
    ]
    await message.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

# 1. Розсилка
@dp.callback_query(F.data == "admin_broadcast")
async def broadcast_start_cb(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("Введіть текст оголошення для всієї групи:")
    await state.set_state(States.waiting_for_broadcast)
    await cb.answer()

@dp.message(States.waiting_for_broadcast)
async def broadcast_send_msg(message: types.Message, state: FSMContext):
    conn = sqlite3.connect(DB_PATH)
    users = conn.execute('SELECT user_id FROM users').fetchall()
    conn.close()
    count = 0
    for user in users:
        try:
            await bot.send_message(user[0], f"📢 **ВАЖЛИВЕ ОГОЛОШЕННЯ:**\n\n{message.text}")
            count += 1
        except: continue
    await message.answer(f"✅ Відправлено {count} студентам.")
    await state.clear()

# 2. Бан / Розбан
@dp.callback_query(F.data == "admin_ban")
async def ban_start_cb(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("Введіть Telegram ID для блокування:")
    await state.set_state(States.waiting_for_ban_id)
    await cb.answer()

@dp.message(States.waiting_for_ban_id)
async def ban_process(message: types.Message, state: FSMContext):
    if not message.text.isdigit(): return await message.answer("Введіть коректне ID.")
    tid = int(message.text)
    if tid in ADMINS: return await message.answer("❌ Неможливо забанити адміна.")
    conn = sqlite3.connect(DB_PATH)
    conn.execute('INSERT OR IGNORE INTO banned VALUES (?)', (tid,))
    conn.commit(); conn.close()
    await message.answer(f"✅ ID {tid} заблоковано."); await state.clear()

@dp.callback_query(F.data == "admin_unban")
async def unban_start_cb(cb: types.CallbackQuery, state: FSMContext):
    await cb.message.answer("🔓 Введіть ID для розблокування:")
    await state.set_state(States.waiting_for_unban_id)
    await cb.answer()

@dp.message(States.waiting_for_unban_id)
async def unban_process(message: types.Message, state: FSMContext):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('DELETE FROM banned WHERE user_id = ?', (int(message.text),))
    conn.commit(); conn.close()
    await message.answer("✅ Користувача розблоковано."); await state.clear()

# 3. Перекличка / Список
@dp.callback_query(F.data == "admin_start_roll")
async def roll_call_start(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('DELETE FROM roll_call')
    users = conn.execute('SELECT user_id FROM users').fetchall()
    conn.commit(); conn.close()
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🙋‍♂️ Я ТУТ!", callback_data="mark_present")]])
    for u in users:
        try: await bot.send_message(u[0], "🔔 **ПЕРЕКЛИЧКА!**\nНатисніть кнопку нижче.", reply_markup=kb)
        except: continue
    await cb.message.answer("🚀 Перекличка запущена!"); await cb.answer()

@dp.callback_query(F.data == "mark_present")
async def mark_present(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('INSERT OR IGNORE INTO roll_call VALUES (?, ?)', (cb.from_user.id, cb.from_user.full_name))
    conn.commit(); conn.close()
    await cb.answer("✅ Відмічено!"); await cb.message.edit_text("✅ Ти відмітився.")

@dp.callback_query(F.data == "admin_show_roll")
async def show_roll(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    prs = conn.execute('SELECT name FROM roll_call').fetchall()
    conn.close()
    if not prs: return await cb.message.answer("Ніхто не відмітився.")
    res = "📋 **ПРИСУТНІ:**\n" + "\n".join([f"{i+1}. {p[0]}" for i, p in enumerate(prs)])
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

@dp.callback_query(F.data == "admin_list_users")
async def list_users(cb: types.CallbackQuery):
    conn = sqlite3.connect(DB_PATH)
    usrs = conn.execute('SELECT user_id, name FROM users').fetchall()
    conn.close()
    res = "👥 **СТУДЕНТИ В БОТІ:**\n\n" + "\n".join([f"{i+1}. {u[1]} — ID: `{u[0]}`" for i, u in enumerate(usrs)])
    await cb.message.answer(res, parse_mode="Markdown"); await cb.answer()

# 4. Діагностика
@dp.callback_query(F.data == "admin_diag")
async def diag(cb: types.CallbackQuery):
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
    res = "📝 **АКТУАЛЬНЕ ДЗ:**\n\n"
    for s, t in hws: res += f"🔹 **{s}**:\n{t}\n\n"
    await message.answer(res, parse_mode="Markdown")

@dp.callback_query(F.data == "admin_edit_hw")
async def edit_hw(cb: types.CallbackQuery):
    subjects = ["ґрунтознавство", "Ботаніка", "Філософія", "Сільгосп машини", "Агрометеорологія", "Правова культура", "Агроекологія"]
    kb = [[InlineKeyboardButton(text=s, callback_data=f"edit_hw_{s}")] for s in subjects]
    await cb.message.edit_text("Оберіть предмет:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

@dp.callback_query(F.data.startswith("edit_hw_"))
async def get_hw(cb: types.CallbackQuery, state: FSMContext):
    sub = cb.data.replace("edit_hw_", ""); await state.update_data(c=sub)
    await state.set_state(States.waiting_for_hw_text)
    await cb.message.answer(f"Введіть ДЗ для **{sub}**:"); await cb.answer()

@dp.message(States.waiting_for_hw_text)
async def save_hw(message: types.Message, state: FSMContext):
    data = await state.get_data(); sub = data['c']
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("INSERT OR REPLACE INTO homework VALUES (?, ?)", (sub, message.text))
    conn.commit(); conn.close(); await state.clear(); await message.answer("✅ Оновлено!")

# --- 8. ЗАПУСК ТА ЗАХИСТ ---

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

@dp.message(F.text == "📅 Який тиждень?")
async def week_cmd(message: types.Message):
    await message.answer(f"Зараз: **{get_week_type()}**", parse_mode="Markdown")

@dp.message()
async def check_ban_and_other(message: types.Message):
    conn = sqlite3.connect(DB_PATH)
    banned = conn.execute('SELECT 1 FROM banned WHERE user_id = ?', (message.from_user.id,)).fetchone()
    conn.close()
    if banned: return 

async def main():
    init_db(); await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO); asyncio.run(main())
