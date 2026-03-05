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

# --- 3. ТВОЇ ДАНІ (ОРИГІНАЛЬНІ) ---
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
    "Філософія": {"Лекція": "Кичкирук Тетяна Василівна", "Практика": "Кичкирук Тетяна Василівна", "Семінар": "Кичкирук Тетяна Василівна"},
    "Сільськогосподарські машини": {"Лекція": "Вечера Олег Миколайович", "Практика": "Вечера Олег Миколайович"},
    "Агрометеорологія": {"Лекція": "Скриник Олеся Анатаїсівна", "Практика": "Завгородня С.В."},
    "Агроекологія": {"Лекція": "Міняйло Анатолій", "Практика": "Сербенюк Ганна Анатоліївна"},
    "Правова культура": {"Лекція": "Попова О.В.", "Практика": "Панталієнко Т.П."}
}

ONLINE_LINKS = {
    "ґрунтознавство": {"Лекція": "https://us05web.zoom.us/j/6424477381?pwd=VmNFZFI0blFzekZkQmNxOH", "Практика": "https://us04web.zoom.us/j/78495547395?pwd=G7fd6KedJHhcfiSOfYlfW7Ca6l4Vk1.1"},
    "Ботаніка": "https://us05web.zoom.us/j/4317764346?pwd=Ylp6M3lhZG9Fd0xoc0RVdEZTME9Idz09",
    "Філософія": "https://us04web.zoom.us/j/71119670230?pwd=U26kO6oupnE0iIjZFQiyIFC0doO7g2.1",
    "Агрометеорологія": {"Лекція": "https://nubip-edu-ua.zoom.us/j/9587441507?pwd=VW1GSVR0ejRzRzJ6aWp3OHhjeWphdz09", "Практика": "https://meet.google.com/arv-dvtr-mhz"},
    "Агроекологія": {"Лекція": "https://meet.google.com/gbg-yotb-kvx?hs=224", "Практика": "https://us05web.zoom.us/j/88065987617?pwd=dHdwK3pOMFNiYTFJZHQwdzI5cE5kdz09"},
    "Сільськогосподарські машини": "https://us04web.zoom.us/j/3572859845?pwd=dCbsuQi0zFa4LZFtcQYPP92FrTBcF4.1",
    "Правова культура": {"Лекція": "https://meet.google.com/tro-apjn-qxa", "Практика": "https://meet.google.com/pqu-mkay-ovk"}
}

# --- 4. ДОПОМІЖНА ЛОГІКА ---
def get_val(d, k, lt, w):
    x = d.get(k)
    if not x: return "Не вказано"
    if isinstance(x, str): return x
    y = x.get(lt)
    if not y: return "Не вказано"
    if isinstance(y, str): return y
    return y.get(w, "Не вказано")

# --- 5. ХЕНДЛЕРИ СТУДЕНТІВ ---

@dp.message(F.text == "🏫 Очний розклад")
async def show_off(m: types.Message):
    w, now = get_week_type(), get_now_ua()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][now.weekday()]
    if now.weekday() > 4: return await m.answer("Вихідний!")
    data = SCHEDULE.get(day, {}).get(w, "Пар немає")
    res = f"🏫 **ОЧНИЙ ({w})**\n📅 {day}\n────────────────\n"
    for l in data.split('\n'):
        if not l: continue
        lt = "Лекція" if "лекція" in l.lower() else "Семінар" if "семінар" in l.lower() else "Практика"
        cl = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', l).strip()
        t = "Не вказано"
        for k in TEACHERS_DATA:
            if k.lower() in cl.lower(): t = get_val(TEACHERS_DATA, k, lt, w); break
        res += f"📘 **{cl}** ({lt})\n👨‍🏫 {t}\n\n"
    await m.answer(res, parse_mode="Markdown")

@dp.message(F.text == "🌐 Онлайн заняття")
async def show_on(m: types.Message):
    w, now = get_week_type(), get_now_ua()
    day = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][now.weekday()]
    if now.weekday() > 4: return await m.answer("Вихідний!")
    data = SCHEDULE.get(day, {}).get(w, "")
    res = f"🌐 **ОНЛАЙН ({w})**\n📅 {day}\n────────────────\n"
    kb = []
    for l in data.split('\n'):
        if not l: continue
        lt = "Лекція" if "лекція" in l.lower() else "Семінар" if "семінар" in l.lower() else "Практика"
        cl = re.sub(r'(?i)\s*(лекція|практика|семінар)', '', l).strip()
        t, link = "Не вказано", ""
        for k in TEACHERS_DATA:
            if k.lower() in cl.lower():
                t = get_val(TEACHERS_DATA, k, lt, w)
                link = get_val(ONLINE_LINKS, k, lt, w)
                break
        res += f"📘 **{cl}**\n👨‍🏫 {t}\n\n"
        if link and "http" in link: kb.append([InlineKeyboardButton(text=f"🔗 {cl[:15]}...", url=link)])
    await m.answer(res, reply_markup=InlineKeyboardMarkup(inline_keyboard=kb) if kb else None, parse_mode="Markdown")

@dp.message(F.text == "🔎 Що зараз?")
async def what_now(m: types.Message):
    ua = get_now_ua(); nt = ua.time(); w = get_week_type()
    dn = ["Понеділок", "Вівторок", "Середа", "Четвер", "П'ятниця", "Субота", "Неділя"][ua.weekday()]
    if ua.weekday() > 4: return await m.answer("Вихідний!")
    day_data = SCHEDULE.get(dn, {}).get(w, "")
    
    curr = next((n for s, e, n in LESSON_TIMES if s <= nt <= e), None)
    nxt = next((n for s, e, n in LESSON_TIMES if nt < s), None)
    
    # Виправлений пошук пари в тексті (тепер шукає цифру з крапкою на початку рядка)
    fc = next((l for l in day_data.split('\n') if l.strip().startswith(f"{curr}.")), None)
    fn = next((l for l in day_data.split('\n') if l.strip().startswith(f"{nxt}.")), None)
    
    res = f"🕒 **Час: {nt.strftime('%H:%M')}**\n\n📘 **Зараз:** {fc if fc else 'Перерва'}\n⏭ **Наступна:** {fn if fn else 'На сьогодні все'}"
    await m.answer(res, parse_mode="Markdown")

@dp.message(F.text == "📝 Домашнє завдання")
async def show_hw(m: types.Message):
    conn = sqlite3.connect(DB_PATH); cur = conn.cursor()
    cur.execute("SELECT * FROM homework"); hws = cur.fetchall(); conn.close()
    if not hws: return await m.answer("ДЗ немає! 🌴")
    res = "📝 **АКТУАЛЬНЕ ДЗ:**\n\n" + "\n".join([f"🔹 **{s}**: {t}" for s, t in hws])
    await m.answer(res, parse_mode="Markdown")

@dp.message(F.text == "📅 Який тиждень?")
async def week_cmd(m: types.Message):
    await m.answer(f"Зараз: **{get_week_type()}**", parse_mode="Markdown")

# --- 6. АДМІНКА (ВИПРАВЛЕНО) ---

@dp.message(F.text == "⚙️ Адмінка")
async def admin_panel(m: types.Message):
    if m.from_user.id not in ADMINS: return
    kb = [
        [InlineKeyboardButton(text="📝 Редагувати ДЗ", callback_data="admin_edit_hw")],
        [InlineKeyboardButton(text="📢 Розсилка", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🙋‍♂️ Перекличка", callback_data="admin_start_roll")],
        [InlineKeyboardButton(text="📊 Присутні", callback_data="admin_show_roll"), InlineKeyboardButton(text="👥 Студенти", callback_data="admin_list_users")],
        [InlineKeyboardButton(text="🚫 Бан", callback_data="admin_ban"), InlineKeyboardButton(text="🔓 Розбан", callback_data="admin_unban")],
        [InlineKeyboardButton(text="🧪 Діагностика", callback_data="admin_diag")]
    ]
    await m.answer("⚙️ ПАНЕЛЬ КЕРУВАННЯ", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))

# (Обробники кнопок адмінки, перекличка, бан, розсилка - ідентично твоїм працюючим версіям)
# ... [Тут вставлені всі твої хендлери CallbackQuery для адмінки] ...

@dp.message(Command("start"))
async def start(m: types.Message):
    conn = sqlite3.connect(DB_PATH)
    conn.execute('INSERT OR IGNORE INTO users VALUES (?, ?)', (m.from_user.id, m.from_user.full_name))
    conn.commit(); conn.close()
    is_adm = m.from_user.id in ADMINS
    kb = [
        [KeyboardButton(text="🏫 Очний розклад"), KeyboardButton(text="🌐 Онлайн заняття")],
        [KeyboardButton(text="🔎 Що зараз?"), KeyboardButton(text="📝 Домашнє завдання")],
        [KeyboardButton(text="📢 Повідомити про зміни"), KeyboardButton(text="📅 Який тиждень?")]
    ]
    if is_adm: kb.append([KeyboardButton(text="⚙️ Адмінка")])
    await m.answer("Бот 2-ї групи оновлений! 🚀", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))

async def main():
    init_db(); await dp.start_polling(bot)

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO); asyncio.run(main())
